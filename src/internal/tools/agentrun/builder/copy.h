#pragma once

#include <stddef.h>

typedef struct build_copy build_copy;

enum {
    BUILD_COPY_MAX_ENTRIES = 4096,
    BUILD_COPY_MAX_FILE = 8 * 1024 * 1024,
    BUILD_COPY_MAX_BYTES = 32 * 1024 * 1024,
    BUILD_COPY_MAX_DEPTH = 24,
};

/* Use workspace_pin for interactive relative cwd validation. This helper
 * takes an already approved absolute directory and returns an owned O_PATH fd. */
int build_copy_pin(const char *absolute_path, char *error, size_t cap);
/* Borrow a pinned O_PATH directory. For approvals, pass the exact original
 * absolute path to _at; use create for an earlier private baseline or when
 * the caller independently revalidates the approved path before and after.
 * On success the caller owns *out; failure leaves it NULL. */
int build_copy_create_at(int source_fd, const char *approved, build_copy **out, char *error, size_t cap);
int build_copy_create(int source_fd, build_copy **out, char *error, size_t cap);
/* Borrowed CLOEXEC O_PATH directories. Never give baseline to a worker/test.
 * The baseline has matching modes and is sealed by capability separation. */
int build_copy_workspace_fd(const build_copy *copy);
int build_copy_baseline_fd(const build_copy *copy);
const char *build_copy_workspace(const build_copy *copy);
/* Stop/reap all users of the copy first. Safe on NULL and partial creation. */
void build_copy_free(build_copy *copy);
