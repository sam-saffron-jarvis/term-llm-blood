#include <ctype.h>
#include <errno.h>
#include "internal/app/proxy/requesthistory/record.h"

static int hex_digit(unsigned char ch) {
    if (ch >= '0' && ch <= '9')
        return ch - '0';
    if (ch >= 'a' && ch <= 'f')
        return ch - 'a' + 10;
    if (ch >= 'A' && ch <= 'F')
        return ch - 'A' + 10;
    return -1;
}

static char *decode_part(const char *part, size_t len) {
    char *decoded = malloc(len + 1);
    if (!decoded)
        return NULL;
    size_t n = 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char ch = part[i];
        if (ch == '%') {
            if (len - i < 3)
                goto invalid;
            int hi = hex_digit(part[i + 1]);
            int lo = hex_digit(part[i + 2]);
            if (hi < 0 || lo < 0)
                goto invalid;
            ch = 16 * hi + lo;
            i += 2;
        } else if (ch == '+') {
            ch = ' ';
        }
        if (!ch)
            goto invalid;
        decoded[n++] = ch;
    }
    decoded[n] = '\0';
    return decoded;

invalid:
    free(decoded);
    return NULL;
}

static const char *filter_key(const char *part, size_t len) {
    static const char *const keys[] = {"id",      "caller", "route", "method",
                                       "outcome", "path",   "before", "since", "until"};
    /* No allowed key needs more than seven decoded ASCII bytes. */
    if (len > 3 * (sizeof("outcome") - 1))
        return NULL;
    char *decoded = decode_part(part, len);
    if (!decoded)
        return NULL;
    const char *key = NULL;
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++) {
        if (strcmp(decoded, keys[i]) == 0) {
            key = keys[i];
            break;
        }
    }
    free(decoded);
    return key;
}

static int valid_before(const char *value) {
    int64_t seq = 0;
    for (; *value; value++) {
        if (*value < '0' || *value > '9')
            return 0;
        int digit = *value - '0';
        if (seq > (INT64_MAX - digit) / 10)
            return 0;
        seq = seq * 10 + digit;
    }
    return seq > 0;
}

json_t *pr_filters(const char *query) {
    json_t *filters = json_object();
    if (!filters)
        return NULL;
    while (query && *query) {
        size_t len = strcspn(query, "&");
        if (len) {
            if (memchr(query, ';', len))
                goto invalid;
            const char *eq = memchr(query, '=', len);
            const char *key = filter_key(query, eq ? (size_t)(eq - query) : len);
            if (!key || json_object_get(filters, key))
                goto invalid;
            char *value =
                eq ? decode_part(eq + 1, (size_t)(query + len - (eq + 1))) : decode_part("", 0);
            if (!value)
                goto invalid;
            json_t *str = NULL;
            if (!strcmp(key,"since") || !strcmp(key,"until")) {
                char *end=NULL;errno=0;
                long long stamp=strtoll(value,&end,10);
                if (!*value) str=json_string("");
                else if (!errno && !*end && !isspace((unsigned char)*value)) str=json_string(stamp>0 ? value : "");
            } else if (strcmp(key, "before") != 0 || valid_before(value))
                str = json_string(value);
            free(value);
            if (!str || json_object_set_new(filters, key, str) != 0)
                goto invalid;
        }
        query += len;
        if (*query == '&')
            query++;
    }
    return filters;

invalid:
    json_decref(filters);
    return NULL;
}
