#define _GNU_SOURCE
#include "internal/codemode/images.h"
#include "internal/tools/media.h"

#include <gif_lib.h>
#include <openssl/evp.h>
#include <png.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <unistd.h>

// The sole host owner serializes cell operations across this session.
static size_t queued_bytes;

static const char *value(json_t *object, const char *key) {
    return json_string_value(json_object_get(object, key));
}

struct gif_bytes { const unsigned char *data; size_t length; };

static int read_gif(GifFileType *file, GifByteType *out, int count) {
    struct gif_bytes *bytes = file->UserData;
    size_t n = (size_t)count > bytes->length ? bytes->length : (size_t)count;
    memcpy(out, bytes->data, n);
    bytes->data += n;
    bytes->length -= n;
    return (int)n;
}

static const char *validate_gif(const unsigned char *data, size_t size, const char *mime) {
    struct gif_bytes bytes = {data, size};
    int error;
    GifFileType *file = DGifOpen(&bytes, read_gif, &error);
    if (!file) return "image decode/pixel limit";
    const char *message = "image decode/pixel limit";
    if (file->SWidth <= 0 || file->SHeight <= 0 || (uint64_t)file->SWidth * file->SHeight > 16777216) goto done;
    if (strcmp(mime, "image/gif")) { message = "image MIME mismatch"; goto done; }
    message = "invalid image: GIF could not be decoded";
    GifRecordType kind;
    while (DGifGetRecordType(file, &kind) == GIF_OK) {
        if (kind == TERMINATE_RECORD_TYPE) break;
        if (kind == EXTENSION_RECORD_TYPE) {
            int code;
            GifByteType *ext;
            if (DGifGetExtension(file, &code, &ext) != GIF_OK) break;
            while (ext) if (DGifGetExtensionNext(file, &ext) != GIF_OK) goto done;
        } else if (kind == IMAGE_DESC_RECORD_TYPE) {
            if (DGifGetImageDesc(file) != GIF_OK) break;
            int w = file->Image.Width, h = file->Image.Height;
            if (w <= 0 || h <= 0 || (uint64_t)w * h > 16777216 ||
                file->Image.Left + w > file->SWidth || file->Image.Top + h > file->SHeight) break;
            GifPixelType *row = malloc((size_t)w);
            if (!row) break;
            int y = 0;
            for (; y < h && DGifGetLine(file, row, w) == GIF_OK; ++y) {}
            free(row);
            if (y == h) message = NULL;
            break;
        } else break;
    }
done:
    DGifCloseFile(file, &error);
    return message;
}

static const char *validate_image(const unsigned char *raw, size_t bytes, const char *mime) {
    if (bytes >= 8 && !png_sig_cmp(raw, 0, 8)) {
        extern uint64_t term_img_pixels(const uint8_t *, size_t, uint64_t, uint64_t, uint8_t *, size_t);
        png_image config = {0};
        config.version = PNG_IMAGE_VERSION;
        bool known = png_image_begin_read_from_memory(&config, raw, bytes) && config.width &&
                     config.height && (uint64_t)config.width * config.height <= 16777216;
        png_image_free(&config);
        if (!known) return "image decode/pixel limit";
        if (strcmp(mime, "image/png")) return "image MIME mismatch";
        return term_img_pixels(raw, bytes, 0, 0, NULL, 0) ? NULL : "invalid image: PNG could not be decoded";
    }
    if (bytes >= 6 && (!memcmp(raw, "GIF87a", 6) || !memcmp(raw, "GIF89a", 6)))
        return validate_gif(raw, bytes, mime);
    // Never launch a host decoder with arbitrary guest-supplied encoded bytes.
    return "image decode/pixel limit";
}

static const char *save_image(struct cm_images *images, const char *data, const char *mime,
                              char handle[60], bool decoded_by_tool) {
    size_t length = data ? strlen(data) : 0;
    if (length > CM_IMAGE_WIRE - 1024u) return "image byte limit";
    if (!mime || (strcmp(mime, "image/png") && strcmp(mime, "image/jpeg") &&
                  strcmp(mime, "image/gif") && strcmp(mime, "image/webp")))
        return "unsupported image MIME type";

    // Go's StdEncoding skips CR and LF, but neither spaces nor other whitespace.
    char *clean = data ? malloc(length + 1) : NULL;
    if (data && !clean) return "image artifact limit";
    size_t n = 0;
    for (size_t i = 0; i < length; ++i)
        if (data[i] != '\n' && data[i] != '\r') clean[n++] = data[i];
    if (clean) clean[n] = 0;
    if (!n) { free(clean); return "image decode/pixel limit"; }
    size_t encoded = n;
    while (n && clean[n - 1] == '=') --n;
    static const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t at = strspn(clean, alphabet);
    if (at != n || encoded % 4 || encoded - n > 2) {
        static char message[108];
        if (at == n && encoded % 4) at = n & ~(size_t)3;
        snprintf(message, sizeof message, "invalid base64 image: illegal base64 data at input byte %zu", at);
        free(clean);
        return message;
    }
    unsigned char *raw = malloc(encoded / 4 * 3);
    if (!raw) { free(clean); return "image artifact limit"; }
    int decoded = EVP_DecodeBlock(raw, (const unsigned char *)clean, (int)encoded);
    const char *err = "image decode/pixel limit";
    if (decoded < 0) goto done;
    size_t bytes = (size_t)decoded - (encoded - n);
    err = decoded_by_tool ? NULL : validate_image(raw, bytes, mime);
    if (err) goto done;
    err = "image artifact limit";
    if (json_object_size(images->artifacts) >= CM_MAX_BRIDGE_CALLS ||
        bytes > CM_IMAGE_BYTES - images->artifact_bytes) goto done;
    unsigned char random[24];
    if (getentropy(random, sizeof random)) goto done;
    memcpy(handle, "cell-image:", 11);
    for (size_t i = 0; i < sizeof random; ++i) {
        const char hex[] = "0123456789abcdef";
        handle[11 + 2 * i] = hex[random[i] >> 4];
        handle[12 + 2 * i] = hex[random[i] & 15];
    }
    handle[59] = 0;
    if (!images->artifacts) images->artifacts = json_object();
    if (images->artifacts && !json_object_get(images->artifacts, handle) &&
        json_object_set_new(images->artifacts, handle,
            json_pack("{s:s,s:s,s:I}", "data", clean, "mimeType", mime, "bytes", (json_int_t)bytes)) == 0) {
        images->artifact_bytes += bytes;
        err = NULL;
    }
done:
    free(raw);
    free(clean);
    return err;
}

void cm_images_close(struct cm_images *images) {
    json_decref(images->artifacts);
    images->artifacts = NULL;
    free(images->wire);
    images->wire = NULL;
    images->size = images->capacity = 0;
}

void cm_images_clear(struct cm_images *images) {
    cm_images_close(images);
    for (unsigned i = images->read; i < images->count; ++i) {
        queued_bytes -= (size_t)json_integer_value(json_object_get(images->emitted[i],"bytes"));
        json_decref(images->emitted[i]);
    }
    memset(images, 0, sizeof *images);
}

static bool image_string_field(json_t *block, const char *key) {
    json_t *field=json_object_get(block,key);
    return !field || json_is_null(field) || json_is_string(field);
}

static const char *emit_image(struct cm_images *images, json_t *block, size_t offset) {
    const char *handle = json_is_null(block) ? "" : json_string_value(block);
    char saved[60];
    if (!handle) {
        const char *type = value(block, "type");
        if (!type || strcmp(type, "image") ||
            !image_string_field(block,"handle") || !image_string_field(block,"data") ||
            !image_string_field(block,"mimeType"))
            return "image expects an MCP image block or current-cell host handle";
        handle = value(block, "handle");
        if (!handle || !*handle) {
            const char *err = save_image(images, value(block, "data"), value(block, "mimeType"), saved, false);
            if (err) return err;
            handle = saved;
        }
    }
    json_t *image = json_object_get(images->artifacts, handle);
    if (!image) return "forged, expired or cross-cell image handle";
    size_t bytes = (size_t)json_integer_value(json_object_get(image, "bytes"));
    if (bytes > CM_IMAGE_BYTES - images->emitted_bytes || bytes > 2u * CM_IMAGE_BYTES - queued_bytes) {
        ++images->omitted;
        return NULL;
    }
    queued_bytes += bytes;
    images->offsets[images->count] = offset;
    images->emitted[images->count++] = json_incref(image);
    images->emitted_bytes += bytes;
    return NULL;
}

const char *cm_images_frame(struct cm_images *images, const char *wire, size_t length, size_t text_offset) {
    if (length <= 2 || length > CM_IMAGE_FRAME || (wire[1] != '+' && wire[1] != '.'))
        return "invalid image frame";
    size_t n = length - 2;
    if (n > CM_IMAGE_WIRE - images->size) return "image byte limit";
    // Grow geometrically and only on demand. Large images arrive in many
    // bounded socket frames; reallocating each prefix would be quadratic.
    size_t need=images->size+n;
    if (need>images->capacity) {
        size_t cap=images->capacity?2*images->capacity:CM_IMAGE_FRAME;
        if (cap<need) cap=need;
        if (cap>CM_IMAGE_WIRE) cap=CM_IMAGE_WIRE;
        char *next=realloc(images->wire,cap);
        if (!next) return "image artifact limit";
        images->wire=next;
        images->capacity=cap;
    }
    if (n) memcpy(images->wire+images->size,wire+2,n);
    images->size=need;
    if (wire[1] == '+') return NULL;

    const char *error = NULL;
    if (images->count >= CM_IMAGE_COUNT || images->size > CM_IMAGE_BYTES) {
        ++images->omitted;
    } else {
        json_t *item = json_loadb(images->wire, images->size, JSON_REJECT_DUPLICATES | JSON_DECODE_ANY, NULL);
        error = emit_image(images, item, text_offset);
        json_decref(item);
    }
    free(images->wire);
    images->wire = NULL;
    images->size = images->capacity = 0;
    return error;
}

static const char *project_block(struct cm_images *images, json_t *block, bool decoded_by_tool) {
    if (!value(block, "data") || !value(block, "mimeType")) return "invalid image block";
    char handle[60];
    const char *error = save_image(images, value(block, "data"), value(block, "mimeType"), handle, decoded_by_tool);
    if (error) return error;
    if (json_object_set_new(block, "handle", json_string(handle))) return "image artifact limit";
    json_object_del(block, "data");
    return NULL;
}

const char *cm_images_project(struct cm_images *images, json_t *reply, const char *native_call_id) {
    json_t *native = tool_media_take(native_call_id);
    json_t *blocks = json_object_get(reply, "content");
    const char *error = NULL;
    bool native_output=native && json_is_string(json_object_get(reply,"text"));
    if (native_output) {
        if (!blocks) {
            blocks = json_array();
            if (json_object_set_new(reply, "content", blocks)) { error = "image artifact limit"; goto done; }
        }
        size_t i;
        json_t *part;
        json_array_foreach(native, i, part) {
            const char *url = value(json_object_get(part, "image_url"), "url");
            const char *sep = url ? strchr(url, ';') : NULL;
            if (!sep || strncmp(url, "data:", 5) || strncmp(sep, ";base64,", 8)) continue;
            json_int_t pixels=json_integer_value(json_object_get(part,"pixels"));
            if (pixels<=0 || pixels>16777216) { error="image decode/pixel limit"; goto done; }
            json_t *block=json_pack("{s:s,s:s#,s:s}","type","image","mimeType",
                url+5,(int)(sep-(url+5)),"data",sep+8);
            error=block?project_block(images,block,true):"image artifact limit";
            if (error) { json_decref(block); goto done; }
            if (json_array_append_new(blocks,block)) { error="image artifact limit"; goto done; }

        }
    }
    size_t i;
    json_t *block;
    json_array_foreach(blocks, i, block) {
        const char *type = value(block, "type");
        if (type && !strcmp(type, "image") && !native_output && (error = project_block(images, block, false))) break;
    }
done:
    json_decref(native);
    return error;
}

void cm_images_observe(struct cm_images *images, json_t *receipt, size_t offset, const char *call_id) {
    if (!call_id || !*call_id) return;
    if (images->read < images->count && images->offsets[images->read] <= offset) {
        const char *err = NULL;
        unsigned attached=0;
        tool_media_begin(call_id);
        while (images->read < images->count && images->offsets[images->read] <= offset) {
            json_t *image = images->emitted[images->read++];
            size_t bytes=(size_t)json_integer_value(json_object_get(image,"bytes"));
            queued_bytes-=bytes;
            if (tool_attach_base64(value(image,"mimeType"),value(image,"data"),bytes,&err)) ++images->omitted;
            else ++attached;
            json_decref(image);
        }
        if (!tool_media_end(true,&err)) images->omitted+=attached;
    }
    if (images->read < images->count) json_object_set_new(receipt, "has_more_output", json_true());
    if (images->omitted) {
        json_object_set_new(receipt, "output_truncated", json_true());
        json_object_set_new(receipt, "output_omitted_images", json_integer(images->omitted));
        images->omitted = 0;
    }
}
