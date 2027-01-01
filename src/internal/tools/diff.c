#include "internal/tools/local_tools.h"
#include <stdlib.h>
#include <string.h>

#define FILE_LIMIT (4u * 1024u * 1024u)
#define PATH_LIMIT 4096u

/* internal/udiff/apply.blood. Each returns the length written to out, negated
 * when out holds an error message, or 0 when the reply does not fit. */
int64_t term_udiff_path(const uint8_t *diff, size_t n, uint8_t *out, size_t cap);
int64_t term_udiff_apply(const uint8_t *diff, size_t n, const uint8_t *source, size_t source_n,
                         uint8_t *out, size_t cap);

static const char *udiff_error(const char *out, int64_t n) {
    static char message[160];
    size_t len = (size_t)-n;
    if (!n || len >= sizeof message) return "Cannot apply unified diff";
    memcpy(message, out, len);
    message[len] = '\0';
    return message;
}

/* Blood parses and applies the patch. Resolving, loading and saving the file
 * stay with the scoped file helpers. */
TOOL_HANDLER(unified_diff) {
    json_t *value = json_object_get(args, "diff");
    const uint8_t *diff = (const uint8_t *)json_string_value(value);
    size_t n = json_string_length(value), bytes = 0;
    if (!diff || json_object_size(args) != 1) {
        *err = "Expected a nonempty text diff of at most 1 MiB";
        return NULL;
    }
    char name[PATH_LIMIT + 1], *result = NULL, *path = NULL, *input = NULL, *out = NULL;
    int64_t len = term_udiff_path(diff, n, (uint8_t *)name, PATH_LIMIT);
    if (len <= 0) {
        *err = udiff_error(name, len);
        return NULL;
    }
    name[len] = '\0';
    path = tool_path(name, true, false, err);
    if (!path || !(input = tool_load(path, FILE_LIMIT, &bytes, err))) goto done;

    *err = "Out of memory";
    if (!(out = malloc(FILE_LIMIT))) goto done;
    len = term_udiff_apply(diff, n, (const uint8_t *)input, bytes, (uint8_t *)out, FILE_LIMIT);
    if (len <= 0) {
        *err = udiff_error(out, len);
        goto done;
    }
    bool changed = bytes != (size_t)len || memcmp(input, out, bytes);
    result = strdup(changed ? "Applied unified diff." : "No changes to apply.");
    if (!result) goto done;
    if (changed && tool_save(path, out, (size_t)len, err)) {
        free(result);
        result = NULL;
        goto done;
    }
    *err = NULL;
 done:
    free(out);
    free(input);
    free(path);
    return result;
}
