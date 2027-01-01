#include "internal/app/serve/uploads/upload_http.h"
#include "internal/app/serve/uploads/upload_store.h"
#include <event2/buffer.h>
#include <event2/http.h>
#include <event2/keyvalq_struct.h>
#include <stdint.h>
#include <string.h>
#include <strings.h>

enum { FILENAME_MAX_BYTES = 200 };
#define FILENAME_HEADER "X-Term-LLM-Upload-Filename"

static const char *single_header(const struct evkeyvalq *headers, const char *name) {
    const char *value = NULL;
    for (const struct evkeyval *kv = headers->tqh_first; kv; kv = kv->next.tqe_next) {
        if (strcasecmp(kv->key, name)) continue;
        if (value) return NULL;
        value = kv->value;
    }
    return value;
}

static int hex_digit(unsigned char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int upload_filename(const char *raw, char name[FILENAME_MAX_BYTES + 1]) {
    if (!raw || !*raw || strlen(raw) > 3 * FILENAME_MAX_BYTES) return 0;
    size_t written = 0;
    for (const unsigned char *p = (const unsigned char *)raw; *p; ++p) {
        unsigned char c = *p;
        if (c == '%') {
            if (!p[1] || !p[2]) return 0;
            int hi = hex_digit(p[1]), lo = hex_digit(p[2]);
            if (hi < 0 || lo < 0) return 0;
            c = (unsigned char)((hi << 4) | lo);
            p += 2;
        } else if (c <= ' ' || c >= 0x7f) {
            // The composer uses encodeURIComponent, not form encoding. A
            // literal plus is never transformed into a space.
            return 0;
        }
        if (written == FILENAME_MAX_BYTES || c < 0x20 || c == 0x7f || c == '/' || c == '\\') return 0;
        name[written++] = (char)c;
    }
    name[written] = 0;
    if (!strcmp(name, ".") || !strcmp(name, "..")) return 0;
    json_t *utf8 = json_stringn(name, written);
    if (!utf8) return 0;
    json_decref(utf8);
    // Do not let controls, line separators, or bidi overrides change the
    // appearance of a filename. The label is never opened as a path.
    for (size_t i = 0; i < written;) {
        const unsigned char *p = (const unsigned char *)name + i;
        uint32_t cp = p[0];
        unsigned n = cp < 0x80 ? 1 : cp < 0xe0 ? 2 : cp < 0xf0 ? 3 : 4;
        if (n > 1) {
            cp &= 0x7f >> n;
            for (unsigned j = 1; j < n; ++j) cp = (cp << 6) | (p[j] & 0x3f);
        }
        if ((cp >= 0x80 && cp <= 0x9f) || cp == 0x061c || cp == 0x200e || cp == 0x200f ||
            (cp >= 0x2028 && cp <= 0x202e) || (cp >= 0x2066 && cp <= 0x206f)) return 0;
        i += n;
    }
    return 1;
}

static json_t *upload_error(int *status, int code, const char *key, const char *message) {
    *status = code;
    return json_pack("{s:{s:s,s:s,s:s}}", "error", "type", "invalid_request_error",
                     "code", key, "message", message);
}

json_t *web_upload_http_handle(struct evhttp_request *request, const char *owner, int *status) {
    struct evkeyvalq *headers = evhttp_request_get_input_headers(request);
    struct evbuffer *input = evhttp_request_get_input_buffer(request);
    size_t len = evbuffer_get_length(input);
    if (len > WEB_UPLOAD_MAX_BYTES)
        return upload_error(status, 413, "upload_too_large", "Attachments are limited to 64 KiB each");

    // The pinned browser sends a Blob of known size. Require one complete,
    // unencoded body; never stage a partial stream or reinterpret it as JSON.
    const char *length = single_header(headers, "Content-Length");
    size_t declared = 0;
    if (!length || !*length || evhttp_find_header(headers, "Transfer-Encoding") ||
        evhttp_find_header(headers, "Content-Encoding"))
        return upload_error(status, 400, "invalid_upload", "Send raw bytes with a single Content-Length and no encoding");
    for (const char *p = length; *p; ++p) {
        if (*p < '0' || *p > '9')
            return upload_error(status, 400, "invalid_upload", "Invalid upload Content-Length");
        declared = declared * 10 + (size_t)(*p - '0');
        if (declared > WEB_UPLOAD_MAX_BYTES)
            return upload_error(status, 413, "upload_too_large", "Attachments are limited to 64 KiB each");
    }
    if (!len || declared != len)
        return upload_error(status, 400, "invalid_upload", "The attachment must have a complete, nonempty body");

    char name[FILENAME_MAX_BYTES + 1];
    if (!upload_filename(single_header(headers, FILENAME_HEADER), name))
        return upload_error(status, 400, "invalid_upload", "Supply one safe URI-encoded filename (up to 200 UTF-8 bytes, no paths or controls)");

    const char *content_type = single_header(headers, "Content-Type");
    const char *mime = NULL;
    if (content_type && !strcasecmp(content_type, "text/plain")) mime = "text/plain";
    if (content_type && !strcasecmp(content_type, "image/png")) mime = "image/png";
    if (!mime)
        return upload_error(status, 415, "unsupported_upload_type", "Unsupported upload type; use text/plain .txt or image/png .png");

    const unsigned char *bytes = evbuffer_pullup(input, (ev_ssize_t)len);
    if (!bytes)
        return upload_error(status, 500, "upload_error", "Could not buffer the attachment");
    char id[WEB_UPLOAD_ID_CAP];
    int stored = web_upload_store_put(owner, name, mime, bytes, len, id);
    switch (stored) {
    case 201:
        *status = 201;
        return json_pack("{s:s,s:s,s:s,s:I}", "upload_id", id, "filename", name,
                         "media_type", mime, "size_bytes", (json_int_t)len);
    case 400:
        return upload_error(status, 400, "invalid_upload", "Invalid attachment bytes for the supplied filename and media type");
    case 413:
        return upload_error(status, 413, "upload_too_large", "Attachment exceeds the local byte or image size limit");
    case 415:
        return upload_error(status, 415, "unsupported_upload_type", "Unsupported upload type; use valid UTF-8 .txt or PNG .png");
    case 503:
        evhttp_add_header(evhttp_request_get_output_headers(request), "Retry-After", "1");
        return upload_error(status, 503, "uploads_busy", "The local upload store is full; retry when a slot is free");
    default:
        return upload_error(status, 500, "upload_error", "Could not store the attachment");
    }
}
