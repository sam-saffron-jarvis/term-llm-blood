#define _GNU_SOURCE
#include "internal/tools/local_tools.h"
#include "internal/tools/media.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define TOOL_MEDIA_BYTES (1024u * 1024u)
#define TOOL_MEDIA_COUNT 256u

static json_t *images, *pending;
static const char *pending_id;
static size_t image_bytes, image_count, pending_bytes;

void tool_media_begin(const char *id) {
    pending_id = id;
}

bool tool_media_end(bool success, const char **err) {
    bool ok = true;
    size_t count = json_array_size(pending);
    if (success && count) {
        if (!images) images = json_object();
        ok = images && json_object_set(images, pending_id, pending) == 0;
        if (ok) {
            image_bytes += pending_bytes;
            image_count += count;
        } else if (err) {
            *err = "Cannot retain tool image attachments";
        }
    }
    json_decref(pending);
    pending = NULL;
    pending_id = NULL;
    pending_bytes = 0;
    return ok;
}

static char *data_url(const char *mime, const unsigned char *data, size_t len) {
    static const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    static const char prefix[] = "data:";
    static const char suffix[] = ";base64,";
    size_t mime_len = strlen(mime);
    size_t header_len = sizeof prefix - 1 + mime_len + sizeof suffix - 1;
    char *url = malloc(header_len + 4 * ((len + 2) / 3) + 1);
    if (!url) return NULL;

    char *p = url;
    memcpy(p, prefix, sizeof prefix - 1);
    p += sizeof prefix - 1;
    memcpy(p, mime, mime_len);
    p += mime_len;
    memcpy(p, suffix, sizeof suffix - 1);
    p += sizeof suffix - 1;
    for (size_t i = 0; i < len; i += 3) {
        size_t remaining = len - i;
        unsigned bits = (unsigned)data[i] << 16;
        if (remaining > 1) bits |= (unsigned)data[i + 1] << 8;
        if (remaining > 2) bits |= data[i + 2];
        *p++ = alphabet[bits >> 18];
        *p++ = alphabet[(bits >> 12) & 63];
        *p++ = remaining > 1 ? alphabet[(bits >> 6) & 63] : '=';
        *p++ = remaining > 2 ? alphabet[bits & 63] : '=';
    }
    *p = '\0';
    return url;
}

// Decode no bytes here: callers either just encoded trusted pixels or have
// already validated this image. Every attachment still shares the tool cap.
static int attach_url(const char *url, size_t len, const char *detail, uint64_t pixels, const char **err) {
    if (err) *err = NULL;
    if (!pending_id || !*pending_id) {
        if (err) *err = "Tool image has no matching tool call";
        return -1;
    }
    if (len > TOOL_MEDIA_BYTES - image_bytes - pending_bytes ||
        image_count + json_array_size(pending) >= TOOL_MEDIA_COUNT) {
        if (err) *err = "Tool image attachment limit exceeded";
        return -1;
    }
    if (!pending) pending = json_array();
    json_t *part = url ? json_pack("{s:s,s:{s:s,s:s}}", "type", "image_url", "image_url",
                                  "url", url, "detail", detail) : NULL;
    if (part && pixels && json_object_set_new(part,"pixels",json_integer((json_int_t)pixels))) {
        json_decref(part);
        part=NULL;
    }
    if (!pending || !part || json_array_append_new(pending, part)) {
        if (!pending) json_decref(part);
        if (err) *err = "Cannot store tool image attachment";
        return -1;
    }
    pending_bytes += len;
    return 0;
}

int tool_attach_detail(const char *mime, const unsigned char *data, size_t len,
                       const char *detail, uint64_t pixels, const char **err) {
    if (!mime || (strcmp(mime, "image/png") && strcmp(mime, "image/jpeg") &&
                  strcmp(mime, "image/webp") && strcmp(mime, "image/gif"))) {
        if (err) *err = "Unsupported tool image MIME type";
        return -1;
    }
    if (!data || !len) {
        if (err) *err = "Missing tool image data";
        return -1;
    }
    char *url = len <= TOOL_MEDIA_BYTES ? data_url(mime, data, len) : NULL;
    int result = attach_url(url, len, detail, pixels, err);
    free(url);
    return result;
}

int tool_attach_base64(const char *mime, const char *encoded, size_t len, const char **err) {
    char *url = NULL;
    if (len <= TOOL_MEDIA_BYTES && asprintf(&url, "data:%s;base64,%s", mime, encoded) < 0) url = NULL;
    int result = attach_url(url, len, "auto", 0, err);
    free(url);
    return result;
}

json_t *tool_media_take(const char *id) {
    if (!id) return NULL;
    json_t *parts = json_incref(json_object_get(images, id));
    if (!parts) return NULL;
    json_object_del(images, id);
    size_t i;
    json_t *part;
    json_array_foreach(parts, i, part) {
        const char *url = tool_str(json_object_get(part, "image_url"), "url");
        const char *encoded = url ? strchr(url, ',') : NULL;
        if (!encoded) continue;
        size_t n = strlen(++encoded);
        if (n >= 4) image_bytes -= n / 4 * 3 - (encoded[n-1] == '=') - (encoded[n-2] == '=');
    }
    image_count -= json_array_size(parts);
    return parts;
}

int tool_attach(const char *mime, const unsigned char *data, size_t len, const char **err) {
    return tool_attach_detail(mime, data, len, "auto", 0, err);
}

static int flush_images(json_t *messages, json_t **group) {
    if (!*group) return 0;
    json_t *user = json_pack("{s:s,s:o}", "role", "user", "content", *group);
    *group = NULL;
    return user ? json_array_append_new(messages, user) : -1;
}

char *tool_enrich(const char *body, const char **err) {
    if (err) *err = NULL;
    if (!body) {
        if (err) *err = "Invalid request for tool image attachments";
        return NULL;
    }
    if (!json_object_size(images)) {
        char *copy = strdup(body);
        if (!copy && err) *err = "Cannot copy request for tool image attachments";
        return copy;
    }

    // Project onto a fresh wire copy. Keep results contiguous and flush one
    // image-only user turn before the next assistant or real user message.
    json_t *request = json_loads(body, JSON_REJECT_DUPLICATES, NULL);
    json_t *messages = json_object_get(request, "messages");
    json_t *wire = json_array(), *latest = json_object(), *group = NULL;
    char *out = NULL;
    if (!json_is_array(messages) || !wire || !latest) goto done;
    size_t i;
    json_t *message;
    json_array_foreach(messages, i, message) {
        const char *role = tool_str(message, "role"), *id = tool_str(message, "tool_call_id");
        // If a provider reuses an ID, do not replay the new bytes at its earlier result.
        if (role && !strcmp(role, "tool") && id && json_object_get(images, id) &&
            json_object_set(latest, id, message)) goto done;
    }
    json_array_foreach(messages, i, message) {
        const char *role = tool_str(message, "role");
        bool tool = role && !strcmp(role, "tool");
        if ((!tool && flush_images(wire, &group)) || json_array_append(wire, message)) goto done;
        const char *id = tool ? tool_str(message, "tool_call_id") : NULL;
        if (!id || json_object_get(latest, id) != message) continue;
        if (!group) group = json_array();
        if (!group) goto done;
        size_t j;
        json_t *part;
        json_array_foreach(json_object_get(images,id),j,part) {
            json_t *projected=json_pack("{s:s,s:O}","type","image_url","image_url",json_object_get(part,"image_url"));
            if (!projected || json_array_append_new(group,projected)) goto done;
        }
    }
    if (!flush_images(wire, &group) && !json_object_set(request, "messages", wire))
        out = json_dumps(request, JSON_COMPACT);
done:
    if (!out && err) *err = "Cannot project tool image attachments";
    json_decref(group);
    json_decref(latest);
    json_decref(wire);
    json_decref(request);
    return out;
}

void tool_media_close(void) {
    tool_media_end(false, NULL);
    json_decref(images);
    images = NULL;
    image_bytes = 0;
    image_count = 0;
}
