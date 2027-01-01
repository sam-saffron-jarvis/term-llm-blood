#pragma once

// The worker's only connection to its parent, on every platform.
#define CM_WORKER_FD 3

#ifdef __APPLE__
#include <sys/types.h>
#include "internal/codemode/code.h"

#define CM_WORKER_EVAL_MS 2000
#define CM_WORKER_BRIDGE_SECONDS 180

// Start a clean executable image with a single private stream descriptor.
int cm_darwin_start(pid_t *pid, int *fd, const char *code, const char *snapshot,
                    const char *roster, bool bridged);
// A complete bounded frame must be present before the parent admits a call.
ssize_t cm_darwin_peek(int fd, char *tag);
ssize_t cm_darwin_take(int fd, char *data, size_t capacity);
int cm_darwin_send(int fd, const char *data, size_t size, bool nonblock);
ssize_t cm_darwin_reply(char *data, size_t capacity, const struct timespec *deadline);
// Test for failure of the private worker connection without consuming input.
bool cm_darwin_worker_closed(int wait_ms);
#endif
