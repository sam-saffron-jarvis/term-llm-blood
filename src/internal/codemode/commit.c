#include "internal/codemode/code.h"

#include <string.h>

#define CM_MAX_KEY 256

static int count_state_bytes(const char *buffer, size_t size, void *data)
{
    (void)buffer;
    size_t *remaining = data;
    if (size > *remaining)
        return -1;
    *remaining -= size;
    return 0;
}

int cm_commit(json_t **state, json_t *writes)
{
    if (!state || !json_is_object(*state) || !json_is_object(writes))
        return -1;

    json_t *next = json_copy(*state);
    if (!next)
        return -1;

    const char *key;
    size_t len;
    json_t *value;
    json_object_keylen_foreach(writes, key, len, value) {
        if (len > CM_MAX_KEY || memchr(key, '\0', len))
            goto fail;
        if (json_is_null(value)) {
            if (json_object_getn(next, key, len) && json_object_deln(next, key, len))
                goto fail;
        } else {
            if (!json_is_array(value) || json_array_size(value) != 1 ||
                json_object_setn(next, key, len, json_array_get(value, 0)))
                goto fail;
        }
    }

    for (void *iter = json_object_iter(next); iter; iter = json_object_iter_next(next, iter)) {
        len = json_object_iter_key_len(iter);
        if (len > CM_MAX_KEY || memchr(json_object_iter_key(iter), '\0', len))
            goto fail;
    }

    size_t remaining = CM_MAX_STATE;
    if (json_dump_callback(next, count_state_bytes, &remaining, JSON_COMPACT))
        goto fail;

    json_t *old = *state;
    *state = next;
    json_decref(old);
    return 0;

fail:
    json_decref(next);
    return -1;
}
