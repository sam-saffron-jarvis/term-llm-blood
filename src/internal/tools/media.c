#define _GNU_SOURCE
#include "internal/tools/local_tools.h"

#include <stdlib.h>
#include <string.h>

#define LT_MEDIA_BYTES (1024u * 1024u)
#define LT_MEDIA_COUNT 256u

static json_t *images;
static size_t image_bytes;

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

int lt_attach(const char *mime, const unsigned char *data, size_t len, const char **err) {
    if (err) *err = NULL;
    if (!mime || (strcmp(mime, "image/png") && strcmp(mime, "image/jpeg") &&
                  strcmp(mime, "image/webp") && strcmp(mime, "image/gif"))) {
        if (err) *err = "Unsupported tool image MIME type";
        return -1;
    }
    if (!data || !len) {
        if (err) *err = "Missing tool image data";
        return -1;
    }
    // Limit message overhead separately from the cumulative raw image bytes.
    if (len > LT_MEDIA_BYTES - image_bytes || json_array_size(images) >= LT_MEDIA_COUNT) {
        if (err) *err = "Tool image attachment limit exceeded";
        return -1;
    }
    char *url = data_url(mime, data, len);
    if (!url) goto oom;
    json_t *message = json_pack("{s:s,s:[{s:s,s:{s:s}}]}",
        "role", "user", "content", "type", "image_url", "image_url", "url", url);
    free(url);
    if (!message) goto oom;
    if (!images) images = json_array();
    int rc = json_array_append_new(images, message);
    if (rc) goto oom;
    image_bytes += len;
    return 0;

oom:
    if (err) *err = "Cannot store tool image attachment";
    return -1;
}

char *lt_enrich(const char *body, const char **err) {
    if (err) *err = NULL;
    if (!body) {
        if (err) *err = "Invalid request for tool image attachments";
        return NULL;
    }
    if (!json_array_size(images)) {
        char *copy = strdup(body);
        if (!copy && err) *err = "Cannot copy request for tool image attachments";
        return copy;
    }

    // The plain body remains the source of truth; weave images only into a
    // fresh outbound copy after the complete batch of tool response messages.
    json_t *request = json_loads(body, JSON_REJECT_DUPLICATES, NULL);
    json_t *messages = json_object_get(request, "messages");
    char *out = NULL;
    if (!json_is_array(messages)) {
        if (err) *err = "Invalid request for tool image attachments";
    } else {
        if (!json_array_extend(messages, images)) out = json_dumps(request, JSON_COMPACT);
        if (!out && err) *err = "Cannot append tool image attachments";
    }
    json_decref(request);
    return out;
}

void lt_media_close(void) {
    json_decref(images);
    images = NULL;
    image_bytes = 0;
}
