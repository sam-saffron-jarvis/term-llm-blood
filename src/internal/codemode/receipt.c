#include "internal/codemode/code.h"
#include <string.h>

// If a byte limit ends inside a code point, exclude that whole code point.
// Jansson validates the resulting prefix (including all uncut strings).
static size_t utf8_prefix(const char *s, size_t length, size_t limit) {
    if (length <= limit) return length;
    while (limit && ((unsigned char)s[limit] & 0xc0) == 0x80) --limit;
    return limit;
}

json_t *cm_receipt(const char *status, const char *id, const char *output,
                   const char *error, unsigned max_output_tokens) {
    if (!status || !*status) status = "failed";
    if (!output) output = "";
    if (!error) error = "";

    size_t length = strlen(output);
    size_t shown = length;
    // Compare before multiplying so even an unchecked token count cannot wrap.
    if (max_output_tokens <= length / 4)
        shown = utf8_prefix(output, length, (size_t)max_output_tokens * 4);

    json_t *receipt = json_object();
    if (!receipt) return NULL;

    if (json_object_set_new(receipt, "status", json_string(status)) ||
        json_object_set_new(receipt, "cell_id", json_string(id ? id : "")))
        goto fail;

    if (json_object_set_new(receipt, "output", json_stringn(output, shown))) {
        if (json_object_set_new(receipt, "output", json_string(""))) goto fail;
        shown = 0;
        if (!*error) error = "Error: cell output unavailable";
    }
    if (!*error && strcmp(status, "failed") == 0)
        error = "Error: cell failed";
    size_t error_len = utf8_prefix(error, strlen(error), 2048);
    if (json_object_set_new(receipt, "error", json_stringn(error, error_len)) &&
        json_object_set_new(receipt, "error", json_string("Error: cell diagnostic unavailable")))
        goto fail;

    // This receipt drops clipped bytes; it does not promise another page.
    if (json_object_set_new(receipt, "output_limited", json_boolean(shown < length)))
        goto fail;
    return receipt;

fail:
    json_decref(receipt);
    return NULL;
}
