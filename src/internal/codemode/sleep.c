#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <time.h>

#include "vendor/quickjs/quickjs.h"

static JSValue cm_sleep(JSContext *ctx, JSValueConst this_val, int argc, JSValueConst *argv) {
    (void)this_val;
    if (argc < 1 || !JS_IsNumber(argv[0]))
        return JS_ThrowTypeError(ctx, "sleep requires a number of milliseconds");

    double ms;
    if (JS_ToFloat64(ctx, &ms, argv[0]) < 0)
        return JS_EXCEPTION;
    if (!(ms >= 0 && ms <= 1000) || ms != (int)ms)
        return JS_ThrowRangeError(ctx, "sleep requires an integer between 0 and 1000 milliseconds");

    int delay = (int)ms;
    struct timespec remaining = { delay / 1000, (delay % 1000) * 1000000L };
    while (nanosleep(&remaining, &remaining) != 0) {
        if (errno != EINTR)
            return JS_ThrowInternalError(ctx, "sleep failed");
    }
    return JS_UNDEFINED;
}

int cm_bind_sleep(JSContext *ctx) {
    JSValue sleep_fn = JS_NewCFunction(ctx, cm_sleep, "__cm_sleep", 1);
    if (JS_IsException(sleep_fn))
        return -1;
    JSValue global = JS_GetGlobalObject(ctx);
    int result = JS_SetPropertyStr(ctx, global, "__cm_sleep", sleep_fn);
    JS_FreeValue(ctx, global);
    return result > 0 ? 0 : -1;
}
