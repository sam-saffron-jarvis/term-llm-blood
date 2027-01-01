#pragma once

#include <jansson.h>
#include <stddef.h>

enum { BUILD_PATCH_LIMIT = 8192 };

enum build_patch_status {
    BUILD_PATCH_OK, BUILD_PATCH_EMPTY, BUILD_PATCH_UNSUPPORTED, BUILD_PATCH_OVERFLOW, BUILD_PATCH_ERROR
};

struct build_patch {
    enum build_patch_status status;
    char *text;
    size_t size, changed_files;
    const char *error;
};

/* Compare only the borrowed snapshot/workspace directory descriptors, after
 * worker mutation has stopped. No writes or subprocesses. On success text is
 * a complete verified patch; on any failure there is no partial evidence.
 * Pass a fresh output object and release it with build_patch_free. */
enum build_patch_status build_patch_collect(int baseline_fd, int workspace_fd, struct build_patch *out);
void build_patch_free(struct build_patch *patch);

/* Owned JSON receipt, or NULL on allocation failure. */
json_t *build_patch_json(int baseline_fd, int workspace_fd);
