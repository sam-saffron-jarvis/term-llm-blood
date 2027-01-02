#define _POSIX_C_SOURCE 200809L
#include "internal/config/scalar.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

enum config_scalar_kind { DENIED, ID, SUGGESTIONS, TURNS, BOOLEAN, REFUSAL };

static bool name_char(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '_' || c == '-';
}

/* Keep the native boundary restricted even if called outside the CLI. */
static enum config_scalar_kind split_key(char *key, config_scalar_key *out) {
    out->count = 1;
    out->part[0] = key;
    for (char *p = key; *p; ++p) {
        if (*p != '.') continue;
        if (p == out->part[out->count - 1] || !p[1] || out->count == 4) return DENIED;
        *p = '\0';
        out->part[out->count++] = p + 1;
    }

    const char *root = out->part[0];
    if (out->count == 1) return !strcmp(root, "default_provider") ? ID : DENIED;
    const char *second = out->part[1];
    if (out->count >= 3) {
        if (strcmp(root, "providers") || strlen(second) > 128) return DENIED;
        for (const char *p = second; *p; ++p) if (!name_char(*p)) return DENIED;
        if (out->count == 3 && !strcmp(out->part[2], "model")) return ID;
        if (strcmp(out->part[2], "on_refusal")) return DENIED;
        if (out->count == 3 || !strcmp(out->part[3], "cyber") || !strcmp(out->part[3], "policy") ||
            !strcmp(out->part[3], "default")) return REFUSAL;
        return DENIED;
    }
    if (!strcmp(root, "sessions") && !strcmp(second, "enabled")) return BOOLEAN;
    const bool exec = !strcmp(root, "exec");
    if (!exec && strcmp(root, "ask") && strcmp(root, "chat")) return DENIED;
    if (!strcmp(second, "provider") || !strcmp(second, "model")) return ID;
    if (exec && !strcmp(second, "suggestions")) return SUGGESTIONS;
    if (!exec && !strcmp(second, "max_turns")) return TURNS;
    return DENIED;
}

static bool valid_value(enum config_scalar_kind kind, const char *s, size_t n) {
    if (!n) return false;
    if (kind == REFUSAL && ((n == 4 && !memcmp(s, "true", 4)) || s[0] == ':' ||
                           s[n - 1] == ':')) return false;
    if (kind == ID || kind == REFUSAL) {
        if (n > 256 || s[0] == '-') return false;
        for (size_t i = 0; i < n; ++i) {
            unsigned char c = s[i];
            if (!name_char(c) && (!c || !strchr("._-:/+@", c))) return false;
            if (c == ':' && n - i >= 3 && s[i + 1] == '/' && s[i + 2] == '/') return false;
        }
        return true;
    }
    if (kind == BOOLEAN)
        return (n == 4 && !memcmp(s, "true", 4)) || (n == 5 && !memcmp(s, "false", 5));
    if (kind != TURNS && kind != SUGGESTIONS) return false;
    if (n > 10 || (n > 1 && s[0] == '0')) return false;
    uint64_t value = 0;
    for (size_t i = 0; i < n; ++i) {
        if (s[i] < '0' || s[i] > '9') return false;
        value = value * 10 + (unsigned)(s[i] - '0');
    }
    return kind == SUGGESTIONS ? value >= 1 && value <= 20 : value <= 2147483647u;
}

static void wipe(void *data, size_t len) {
    volatile unsigned char *p = data;
    while (len--) *p++ = 0;
}

uint64_t term_config_scalar_edit(const uint8_t *path, size_t path_len, const uint8_t *key, size_t key_len,
                       const uint8_t *encoded, size_t encoded_len, uint8_t *out, size_t cap) {
    char filename[PATH_MAX], key_text[sizeof("providers..on_refusal.default") + 128], scalar[259];
    const bool write_mode = encoded_len != 0;
    if (!path || !path_len || path_len >= sizeof filename || memchr(path, 0, path_len) ||
        !key || !key_len || key_len >= sizeof key_text || memchr(key, 0, key_len) ||
        (!write_mode && (!out || !cap)) ||
        (write_mode && (!encoded || encoded_len >= sizeof scalar || memchr(encoded, 0, encoded_len))))
        return 0;

    memcpy(key_text, key, key_len);
    key_text[key_len] = '\0';
    config_scalar_key parsed_key;
    enum config_scalar_kind kind = split_key(key_text, &parsed_key);
    if (kind == DENIED) return 0;

    const char *expected = scalar;
    size_t expected_len = encoded_len;
    if (write_mode) {
        memcpy(scalar, encoded, encoded_len);
        scalar[encoded_len] = '\0';
        if (kind == ID || (kind == REFUSAL && strcmp(scalar, "false"))) {
            if (encoded_len < 3 || scalar[0] != '"' || scalar[encoded_len - 1] != '"') return 0;
            expected++;
            expected_len -= 2;
        }
        if (!valid_value(kind, expected, expected_len)) return 0;
    }

    memcpy(filename, path, path_len);
    filename[path_len] = '\0';
    const char *original = NULL;
    size_t original_len = 0;
    config_scalar_file *file = config_scalar_begin(filename, write_mode, &original, &original_len);
    if (!file) return 0;

    uint64_t result = 0;
    config_scalar_site site = {0};
    if (original_len <= CONFIG_SCALAR_LIMIT && config_scalar_scan(original, original_len, &parsed_key, &site)) {
        if (write_mode) {
            char *updated = NULL;
            size_t updated_len = 0;
            if (site.action != CONFIG_SCALAR_READ_ONLY &&
                config_scalar_patch(original, original_len, &parsed_key, &site, scalar, &updated, &updated_len)) {
                /* Validate the actual bytes before any replacement of the file. */
                config_scalar_site confirmed = {0};
                if (updated_len <= CONFIG_SCALAR_LIMIT && config_scalar_scan(updated, updated_len, &parsed_key, &confirmed) &&
                    confirmed.action == CONFIG_SCALAR_REPLACE &&
                    !memcmp(confirmed.value, expected, expected_len) && !confirmed.value[expected_len] &&
                    config_scalar_commit(file, updated, updated_len)) result = 1;
                wipe(&confirmed, sizeof confirmed);
                wipe(updated, updated_len);
                free(updated);
            }
        } else if (site.action == CONFIG_SCALAR_REPLACE || site.action == CONFIG_SCALAR_READ_ONLY) {
            const char *end = memchr(site.value, 0, sizeof site.value);
            size_t n = end ? (size_t)(end - site.value) : 0;
            if (n <= cap && valid_value(kind, site.value, n)) {
                memcpy(out, site.value, n);
                result = n;
            }
        }
    }
    wipe(&site, sizeof site);
    config_scalar_end(file);
    return result;
}
