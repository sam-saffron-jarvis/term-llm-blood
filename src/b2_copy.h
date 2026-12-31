#pragma once

#include <stddef.h>

typedef struct b2_copy b2_copy;

enum {
    B2_COPY_MAX_ENTRIES = 4096,
    B2_COPY_MAX_FILE = 8 * 1024 * 1024,
    B2_COPY_MAX_BYTES = 32 * 1024 * 1024,
    B2_COPY_MAX_DEPTH = 24,
};

/* Use b1_workspace_pin for interactive relative cwd validation. This helper
 * takes an already approved absolute directory and returns an owned O_PATH fd. */
int b2_copy_pin(const char *absolute_path, char *error, size_t cap);
/* Borrow a pinned O_PATH directory. For approvals, pass the exact original
 * absolute path to _at; use create for an earlier private baseline or when
 * the caller independently revalidates the approved path before and after.
 * On success the caller owns *out; failure leaves it NULL. */
int b2_copy_create_at(int source_fd, const char *approved, b2_copy **out, char *error, size_t cap);
int b2_copy_create(int source_fd, b2_copy **out, char *error, size_t cap);
/* Borrowed CLOEXEC O_PATH directories. Never give baseline to a worker/test.
 * The baseline has matching modes and is sealed by capability separation. */
int b2_copy_workspace_fd(const b2_copy *copy);
int b2_copy_baseline_fd(const b2_copy *copy);
const char *b2_copy_workspace(const b2_copy *copy);
/* Stop/reap all users of the copy first. Safe on NULL and partial creation. */
void b2_copy_free(b2_copy *copy);
