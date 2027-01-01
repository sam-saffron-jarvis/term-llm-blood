#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/app/serve/uploads/upload_store.h"
#include <errno.h>
#include <openssl/evp.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/random.h>
#include <time.h>

#define SLOT_COUNT 32u
#define PENDING_SECONDS 600
#define COMMITTED_SECONDS 3600
#define OWNER_CAP 256u
#define SESSION_CAP 129u
#define NAME_CAP 201u
#define ADMISSION_CAP 1024u
#define PNG_DIMENSION_LIMIT 2048u

extern uint64_t term_img_pixels(const uint8_t *, size_t, uint64_t, uint64_t, uint8_t *, size_t);

// No filesystem paths, persistent bytes, eviction of live IDs or global lookup.
// Empty id marks spare capacity; empty session means the ID is still pending.
// The event-loop owner serializes access (including all-or-none admission).
struct upload {
    char id[WEB_UPLOAD_ID_CAP], owner[OWNER_CAP], session[SESSION_CAP], name[NAME_CAP];
    time_t deadline;
    size_t len;
    int png;
    uint8_t bytes[WEB_UPLOAD_MAX_BYTES];
};
static struct upload slots[SLOT_COUNT];
static const char id_alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-";

static int valid_id(const char *id) {
    return id && strlen(id) == WEB_UPLOAD_ID_CAP - 1 && !strncmp(id, "upl_", 4) &&
           strspn(id + 4, id_alphabet) == WEB_UPLOAD_ID_CAP - 5;
}

static int valid_owner(const char *owner) { return owner && *owner && strlen(owner) < OWNER_CAP; }

static int valid_session(const char *session) {
    return session && *session && strlen(session) < SESSION_CAP &&
           strspn(session, id_alphabet) == strlen(session);
}

static int expire(time_t *now) {
    struct timespec t;
    if (clock_gettime(CLOCK_BOOTTIME, &t))
        return 0;
    *now = t.tv_sec;
    for (size_t i = 0; i < SLOT_COUNT; ++i)
        if (slots[i].id[0] && slots[i].deadline <= *now)
            explicit_bzero(&slots[i], sizeof slots[i]);
    return 1;
}

static struct upload *find(const char *id) {
    for (size_t i = 0; i < SLOT_COUNT; ++i)
        if (slots[i].id[0] && !strcmp(slots[i].id, id))
            return &slots[i];
    return NULL;
}

static int random_id(char id[WEB_UPLOAD_ID_CAP]) {
    uint8_t random[32];
    unsigned char b64[45];
    for (int attempt = 0; attempt < 8; ++attempt) {
        size_t pos = 0;
        while (pos < sizeof random) {
            ssize_t n = getrandom(random + pos, sizeof random - pos, GRND_NONBLOCK);
            if (n < 0 && errno == EINTR)
                continue;
            if (n <= 0)
                return 0;
            pos += (size_t)n;
        }
        if (EVP_EncodeBlock(b64, random, sizeof random) != 44)
            return 0;
        memcpy(id, "upl_", 4);
        for (size_t i = 0; i < 43; ++i)
            id[4 + i] = b64[i] == '+' ? '-' : b64[i] == '/' ? '_' : (char)b64[i];
        id[47] = '\0';
        if (!find(id))
            return 1;
    }
    return 0;
}

static int utf8(const char *bytes, size_t len) {
    json_t *value = json_stringn(bytes, len);
    int valid = value != NULL;
    json_decref(value);
    return valid;
}

static int valid_name(const char *name) {
    if (!name || !*name || strlen(name) >= NAME_CAP || !utf8(name, strlen(name)))
        return 0;
    for (const unsigned char *p = (const unsigned char *)name; *p; ++p)
        if (*p < 32 || *p == 127 || *p == '/' || *p == '\\')
            return 0;
    return 1;
}

static uint32_t be32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static int valid_png(const uint8_t *bytes, size_t len) {
    // Check a tighter dimension cap before invoking the existing complete
    // bounded PNG decode. The decoder also verifies signature and framing.
    if (len < 33 || be32(bytes + 8) != 13 || memcmp(bytes + 12, "IHDR", 4))
        return 0;
    uint32_t w = be32(bytes + 16), h = be32(bytes + 20);
    return w && h && w <= PNG_DIMENSION_LIMIT && h <= PNG_DIMENSION_LIMIT &&
           term_img_pixels(bytes, len, 0, 0, NULL, 0) != 0;
}

int web_upload_store_put(const char *owner, const char *name, const char *mime, const void *bytes,
                  size_t len, char id[WEB_UPLOAD_ID_CAP]) {
    if (len > WEB_UPLOAD_MAX_BYTES)
        return 413;
    if (!id || !valid_owner(owner) || !valid_name(name) || !bytes || !len)
        return 400;
    const char *ext = strrchr(name, '.');
    if (!ext || !mime)
        return 415;
    int png = !strcasecmp(mime, "image/png") && !strcasecmp(ext, ".png");
    if (!png && (strcasecmp(mime, "text/plain") || strcasecmp(ext, ".txt")))
        return 415;
    time_t now;
    if (!expire(&now))
        return 500;
    struct upload *slot = NULL;
    for (size_t i = 0; i < SLOT_COUNT; ++i)
        if (!slots[i].id[0]) {
            slot = &slots[i];
            break;
        }
    if (!slot)
        return 503;
    if (png ? !valid_png(bytes, len) : (memchr(bytes, '\0', len) || !utf8(bytes, len)))
        return 400;
    if (!random_id(id))
        return 500;
    strcpy(slot->id, id);
    strcpy(slot->owner, owner);
    strcpy(slot->name, name);
    slot->deadline = now + PENDING_SECONDS;
    slot->len = len;
    slot->png = png;
    memcpy(slot->bytes, bytes, len);
    return 201;
}

static json_t *attachment(const struct upload *slot) {
    json_t *data = NULL;
    if (slot->png) {
        size_t len = 4 * ((slot->len + 2) / 3);
        unsigned char *b64 = malloc(len + 1);
        if (!b64)
            return NULL;
        if (EVP_EncodeBlock(b64, slot->bytes, (int)slot->len) == (int)len)
            data = json_stringn((const char *)b64, len);
        free(b64);
    } else {
        data = json_stringn((const char *)slot->bytes, slot->len);
    }
    if (!data)
        return NULL;
    json_t *result = json_pack("{s:s,s:s,s:s,s:I,s:O}", "upload_id", slot->id, "filename",
                               slot->name, "media_type", slot->png ? "image/png" : "text/plain",
                               "size_bytes", (json_int_t)slot->len, "data", data);
    json_decref(data);
    return result;
}

json_t *web_upload_store_attachment(const char *owner, const char *session, const char *id) {
    time_t now;
    if (!valid_owner(owner) || !valid_session(session) || !valid_id(id) || !expire(&now))
        return NULL;
    struct upload *slot = find(id);
    if (!slot || strcmp(slot->owner, owner) || strcmp(slot->session, session))
        return NULL;
    return attachment(slot);
}

uint64_t web_upload_pending(const char *owner, int consume, const uint8_t *data, size_t len,
                     uint8_t *out, size_t cap) {
    time_t now;
    if (!valid_owner(owner) || !data || !len || len > ADMISSION_CAP || !out || !cap || !expire(&now))
        return 0;
    json_t *arg = json_loadb((const char *)data, len, JSON_REJECT_DUPLICATES, NULL);
    const char *session = json_string_value(json_object_get(arg, "session"));
    json_t *ids = json_object_get(arg, "ids");
    size_t count = json_array_size(ids), written = 0;
    struct upload *batch[WEB_UPLOAD_MAX_COUNT];
    json_t *result = NULL;
    if (json_object_size(arg) != (consume ? 2u : 1u) || (consume && !valid_session(session)) ||
        !count || count > WEB_UPLOAD_MAX_COUNT)
        goto done;
    for (size_t i = 0; i < count; ++i) {
        const char *id = json_string_value(json_array_get(ids, i));
        if (!valid_id(id))
            goto done;
        batch[i] = find(id);
        if (!batch[i] || batch[i]->session[0] || strcmp(batch[i]->owner, owner))
            goto done;
        for (size_t j = 0; j < i; ++j)
            if (batch[i] == batch[j])
                goto done;
    }
    if (consume) {
        // Rechecked after sizing and reservation. No fallible work between
        // binding the first and last ID; never roll back an admitted request.
        if (cap < 2)
            goto done;
        for (size_t i = 0; i < count; ++i) {
            strcpy(batch[i]->session, session);
            batch[i]->deadline = now + COMMITTED_SECONDS;
        }
        memcpy(out, "{}", 2);
        written = 2;
        goto done;
    }
    result = json_array();
    if (!result)
        goto done;
    for (size_t i = 0; i < count; ++i) {
        json_t *value = attachment(batch[i]);
        if (!value || json_array_append_new(result, value))
            goto done;
    }
    size_t size = json_dumpb(result, (char *)out, cap, JSON_COMPACT);
    if (!size || size > cap)
        goto done;
    written = size;
done:
    json_decref(result);
    json_decref(arg);
    return written;
}
