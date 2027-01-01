/* AWS EventStream framing for the delegated Bedrock Messages transport.
 * This decoder is selected by HTTP media type, never by payload sniffing. */
#include "internal/llm/providers/responses/responses.h"

#include <openssl/evp.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

#define BEDROCK_EVENT_PRELUDE 12u
#define BEDROCK_EVENT_OVERHEAD (BEDROCK_EVENT_PRELUDE + 4u)
#define BEDROCK_EVENT_HEADERS_MAX (128u * 1024u)
#define BEDROCK_EVENT_PAYLOAD_MAX (16u * 1024u * 1024u)

typedef struct {
    size_t total, headers;
    bool eof;
    unsigned char bytes[];
} BedrockEventFrame;

static int frame_error(Gpt *s, const char *message) {
    if (!s->error) s->error = message;
    s->failed = true;
    return -1;
}

static uint32_t be32(const unsigned char *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

typedef struct {
    const char *name;
    size_t name_len;
    bool seen;
    const unsigned char *value;
    size_t value_len;
} BedrockEventHeader;

static bool header_equals(const BedrockEventHeader *h, const char *value) {
    size_t len = strlen(value);
    return h->value && len == h->value_len && !memcmp(h->value, value, len);
}

static bool read_headers(const unsigned char *p, size_t left, BedrockEventHeader *keys, size_t count) {
    // Booleans are immediate; integers, timestamps and UUIDs are fixed width.
    // Types 6 (byte array) and 7 (string) carry a big-endian u16 byte count.
    static const unsigned char widths[] = {0, 0, 1, 2, 4, 8, 0, 0, 8, 16};
    while (left) {
        size_t name_len = *p++;
        --left;
        if (name_len >= left) return false;
        const unsigned char *name = p;
        p += name_len;
        unsigned type = *p++;
        left -= name_len + 1;
        if (type >= sizeof widths) return false;
        bool variable = type == 6 || type == 7;
        size_t width = widths[type];
        if (variable) {
            if (left < 2) return false;
            width = (size_t)p[0] * 256 + p[1];
            p += 2;
            left -= 2;
        }
        if (width > left) return false;
        for (size_t i = 0; i < count; ++i) {
            BedrockEventHeader *key = &keys[i];
            if (!key->seen && name_len == key->name_len && !memcmp(name, key->name, name_len)) {
                // Like Go, only the first matching value counts, and only
                // strings and byte arrays can supply a routing header.
                key->seen = true;
                if (variable) {
                    key->value = p;
                    key->value_len = width;
                }
                break;
            }
        }
        p += width;
        left -= width;
    }
    return true;
}

static bool base64_char(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
           (c >= '0' && c <= '9') || c == '+' || c == '/';
}

static json_t *chunk_event(const unsigned char *payload, size_t size) {
    json_t *envelope = json_loadb((const char *)payload, size, JSON_REJECT_DUPLICATES, NULL);
    json_t *bytes = json_object_get(envelope, "bytes");
    const char *encoded = json_string_value(bytes);
    size_t len = json_string_length(bytes);
    unsigned char *unwrapped = NULL, *decoded = NULL;
    json_t *event = NULL;
    if (!encoded || !len) goto done;

    // Go's StdEncoding ignores CR and LF only; EVP has different whitespace
    // and padding rules, so normalize and validate before using the decoder.
    if (memchr(encoded, '\r', len) || memchr(encoded, '\n', len)) {
        unwrapped = malloc(len);
        if (!unwrapped) goto done;
        size_t used = 0;
        for (size_t i = 0; i < len; ++i)
            if (encoded[i] != '\r' && encoded[i] != '\n') unwrapped[used++] = encoded[i];
        encoded = (const char *)unwrapped;
        len = used;
    }
    if (!len || len % 4) goto done;
    size_t symbols = 0;
    while (symbols < len && base64_char((unsigned char)encoded[symbols])) ++symbols;
    size_t padding = len - symbols;
    if (padding > 2) goto done;
    for (size_t i = symbols; i < len; ++i)
        if (encoded[i] != '=') goto done;
    size_t decoded_len = len / 4 * 3;
    decoded = malloc(decoded_len);
    if (!decoded || EVP_DecodeBlock(decoded, (const unsigned char *)encoded, (int)len) != (int)decoded_len)
        goto done;
    event = json_loadb((const char *)decoded, decoded_len - padding, JSON_REJECT_DUPLICATES, NULL);
done:
    free(decoded);
    free(unwrapped);
    json_decref(envelope);
    return event;
}

static int decode_frame(Gpt *s, const BedrockEventFrame *frame) {
    const unsigned char *bytes = frame->bytes;
    size_t checksum = frame->total - 4;
    if (crc32(0, bytes, (uInt)checksum) != be32(bytes + checksum))
        return frame_error(s, "Bedrock: event stream message CRC mismatch");
    enum { MESSAGE_TYPE, EVENT_TYPE, EXCEPTION_TYPE };
    BedrockEventHeader keys[] = {
        { .name = ":message-type", .name_len = sizeof ":message-type" - 1 },
        { .name = ":event-type", .name_len = sizeof ":event-type" - 1 },
        { .name = ":exception-type", .name_len = sizeof ":exception-type" - 1 }
    };
    if (!read_headers(bytes + BEDROCK_EVENT_PRELUDE, frame->headers, keys, sizeof keys / sizeof *keys) ||
        !keys[MESSAGE_TYPE].value)
        return frame_error(s, "Bedrock: invalid event stream headers");
    if (header_equals(&keys[MESSAGE_TYPE], "exception")) {
        if (!keys[EXCEPTION_TYPE].value) return frame_error(s, "Bedrock: invalid event stream exception header");
        // Errors are terminal; provider-supplied diagnostics must not cross
        // the private transport boundary.
        return frame_error(s, "Bedrock: event stream provider exception");
    }
    if (header_equals(&keys[MESSAGE_TYPE], "error"))
        return frame_error(s, "Bedrock: event stream provider error");
    if (!header_equals(&keys[MESSAGE_TYPE], "event")) return 0;
    if (!keys[EVENT_TYPE].value) return frame_error(s, "Bedrock: invalid event stream event header");
    if (!header_equals(&keys[EVENT_TYPE], "chunk")) return 0;
    size_t start = BEDROCK_EVENT_PRELUDE + frame->headers;
    json_t *event = chunk_event(bytes + start, checksum - start);
    int result = json_is_object(event) ? gpt_event(s, event) : -1;
    json_decref(event);
    if (result || s->failed) return frame_error(s, "Bedrock: invalid event stream chunk");
    return 0;
}

// The existing gpt_reset owns s->pending. A binary POST must use this decoder
// for its entire response; the SSE parser owns those fields on other turns.
int bedrock_event_feed(Gpt *s, const char *data, size_t n, bool eof) {
    if (s->failed) return -1;
    BedrockEventFrame *frame = (BedrockEventFrame *)s->pending;
    if (frame && frame->eof)
        return n ? frame_error(s, "Bedrock: unexpected bytes after event stream EOF") : 0;
    while (n) {
        if (!frame) {
            frame = malloc(sizeof *frame + BEDROCK_EVENT_PRELUDE);
            if (!frame) return frame_error(s, "Bedrock: cannot allocate event stream buffer");
            *frame = (BedrockEventFrame){0};
            s->pending = (char *)frame;
            s->capacity = BEDROCK_EVENT_PRELUDE;
        }
        size_t target = frame->total ? frame->total : BEDROCK_EVENT_PRELUDE;
        size_t available = target - s->used;
        size_t take = n < available ? n : available;
        size_t need = s->used + take;
        if (need > s->capacity) {
            size_t cap = s->capacity * 2;
            if (cap < need) cap = need;
            if (cap > target) cap = target;
            frame = realloc(frame, sizeof *frame + cap);
            if (!frame) return frame_error(s, "Bedrock: cannot allocate event stream frame");
            s->pending = (char *)frame;
            s->capacity = cap;
        }
        memcpy(frame->bytes + s->used, data, take);
        s->used = need;
        data += take;
        n -= take;
        if (need != target) continue;
        if (!frame->total) {
            const unsigned char *p = frame->bytes;
            if (crc32(0, p, 8) != be32(p + 8))
                return frame_error(s, "Bedrock: event stream prelude CRC mismatch");
            size_t total = be32(p), headers = be32(p + 4);
            if (total < BEDROCK_EVENT_OVERHEAD || headers > BEDROCK_EVENT_HEADERS_MAX || headers > total - BEDROCK_EVENT_OVERHEAD ||
                total - BEDROCK_EVENT_OVERHEAD - headers > BEDROCK_EVENT_PAYLOAD_MAX)
                return frame_error(s, "Bedrock: invalid event stream frame lengths");
            frame->total = total;
            frame->headers = headers;
        } else {
            if (decode_frame(s, frame)) return -1;
            s->used = frame->total = 0;
        }
    }
    if (eof) {
        if (s->used) return frame_error(s, "Bedrock: truncated event stream frame");
        if (!s->completed) return frame_error(s, "Bedrock: event stream did not complete");
        if (frame) frame->eof = true;
    }
    return 0;
}
