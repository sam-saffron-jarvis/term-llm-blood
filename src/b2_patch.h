#pragma once

#include <jansson.h>
#include <stddef.h>

enum { B2_PATCH_LIMIT = 8192 };

enum b2_patch_status {
    B2_PATCH_OK, B2_PATCH_EMPTY, B2_PATCH_UNSUPPORTED, B2_PATCH_OVERFLOW, B2_PATCH_ERROR
};

struct b2_patch {
    enum b2_patch_status status;
    char *text;
    size_t size, changed_files;
    const char *error;
};

/* Compare only the borrowed snapshot/workspace directory descriptors, after
 * worker mutation has stopped. No writes or subprocesses. On success text is
 * a complete verified patch; on any failure there is no partial evidence.
 * Pass a fresh output object and release it with b2_patch_free. */
enum b2_patch_status b2_patch_collect(int baseline_fd, int workspace_fd, struct b2_patch *out);
void b2_patch_free(struct b2_patch *patch);

/* Owned JSON receipt, or NULL on allocation failure. */
json_t *b2_patch_json(int baseline_fd, int workspace_fd);
