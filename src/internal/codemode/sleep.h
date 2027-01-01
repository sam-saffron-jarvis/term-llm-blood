#pragma once
#include <time.h>

#include "vendor/quickjs/quickjs.h"

int cm_bind_sleep(JSContext *ctx);
int cm_sleep_pending(JSContext *ctx);
// Wait on the earliest timer, but not past the evaluator's deadline.
// Returns 0 if no timer is pending, 1 on progress, -1 on failure.
int cm_sleep_wait(JSContext *ctx, const struct timespec *deadline);
void cm_sleep_release(JSContext *ctx);
