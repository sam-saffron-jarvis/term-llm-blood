#define _POSIX_C_SOURCE 200809L
#include "internal/codemode/sleep.h"
#include "internal/codemode/darwin_worker.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>

#define CM_TIMER_LIMIT 64

struct cm_timer {
    struct timespec due;
    JSValue resolve;
};

struct cm_timers {
    int count;
    struct cm_timer items[CM_TIMER_LIMIT];
};

static struct cm_timers *timers_for(JSContext *ctx) {
    return JS_GetRuntimeOpaque(JS_GetRuntime(ctx));
}

static int before(const struct timespec *a, const struct timespec *b) {
    return a->tv_sec < b->tv_sec || (a->tv_sec == b->tv_sec && a->tv_nsec < b->tv_nsec);
}

static JSValue cm_sleep(JSContext *ctx, JSValueConst this_val, int argc, JSValueConst *argv) {
    (void)this_val;
    struct cm_timers *timers = timers_for(ctx);
    if (argc == 0) return JS_NewInt32(ctx, timers ? timers->count : 0);
    double ms;
    if (argc != 1 || !JS_IsNumber(argv[0]) || JS_ToFloat64(ctx, &ms, argv[0]) < 0 ||
        !(ms >= 0 && ms <= 1000))
        return JS_ThrowRangeError(ctx, "invalid_sleep: max 1000ms");

    if (!timers || timers->count >= CM_TIMER_LIMIT)
        return JS_ThrowInternalError(ctx, "call_limit");
    struct timespec due;
    if (clock_gettime(CLOCK_MONOTONIC, &due) != 0)
        return JS_ThrowInternalError(ctx, "sleep failed");
    due.tv_nsec += (long)(ms * 1000000.0);
    if (due.tv_nsec >= 1000000000L) {
        due.tv_sec++;
        due.tv_nsec -= 1000000000L;
    }

    JSValue resolving[2];
    JSValue promise = JS_NewPromiseCapability(ctx, resolving);
    if (JS_IsException(promise))
        return promise;
    JS_FreeValue(ctx, resolving[1]);
    timers->items[timers->count++] = (struct cm_timer){ due, resolving[0] };
    return promise;
}

int cm_sleep_pending(JSContext *ctx) {
    struct cm_timers *timers = timers_for(ctx);
    return timers ? timers->count : 0;
}

int cm_sleep_wait(JSContext *ctx, const struct timespec *deadline) {
    struct cm_timers *timers = timers_for(ctx);
    if (!timers || !timers->count)
        return 0;
    int next = 0;
    for (int i = 1; i < timers->count; ++i) {
        if (before(&timers->items[i].due, &timers->items[next].due))
            next = i;
    }
    struct cm_timer timer = timers->items[next];
    int expires = before(deadline, &timer.due);
    const struct timespec *wake = expires ? deadline : &timer.due;
    for (;;) {
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
            return -1;
        if (!before(&now, wake))
            break;
        struct timespec delay = { wake->tv_sec - now.tv_sec, wake->tv_nsec - now.tv_nsec };
        if (delay.tv_nsec < 0) {
            delay.tv_sec--;
            delay.tv_nsec += 1000000000L;
        }
#ifdef __APPLE__
        // Timer delays are at most 1s; wake immediately if the owner dies.
        int wait_ms = (int)(delay.tv_sec * 1000 + (delay.tv_nsec + 999999) / 1000000);
        if (cm_darwin_worker_closed(wait_ms))
            return -1;
#else
        if (nanosleep(&delay, NULL) != 0 && errno != EINTR)
            return -1;
#endif
    }
    if (expires)
        return 1;

    timers->count--;
    memmove(timers->items + next, timers->items + next + 1,
            (size_t)(timers->count - next) * sizeof(timer));
    JSValue value = JS_NULL;
    JSValue result = JS_Call(ctx, timer.resolve, JS_UNDEFINED, 1, &value);
    JS_FreeValue(ctx, timer.resolve);
    if (JS_IsException(result))
        return -1;
    JS_FreeValue(ctx, result);
    return 1;
}

void cm_sleep_release(JSContext *ctx) {
    struct cm_timers *timers = timers_for(ctx);
    if (!timers) return;
    for (int i = 0; i < timers->count; ++i)
        JS_FreeValue(ctx, timers->items[i].resolve);
    JS_SetRuntimeOpaque(JS_GetRuntime(ctx), NULL);
    free(timers);
}

int cm_bind_sleep(JSContext *ctx) {
    struct cm_timers *timers = calloc(1, sizeof(*timers));
    if (!timers) return -1;
    JS_SetRuntimeOpaque(JS_GetRuntime(ctx), timers);
    JSValue sleep_fn = JS_NewCFunction(ctx, cm_sleep, "__cm_sleep", 1);
    if (JS_IsException(sleep_fn))
        return -1;
    JSValue global = JS_GetGlobalObject(ctx);
    int result = JS_SetPropertyStr(ctx, global, "__cm_sleep", sleep_fn);
    JS_FreeValue(ctx, global);
    return result > 0 ? 0 : -1;
}
