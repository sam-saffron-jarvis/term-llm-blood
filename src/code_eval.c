#define _POSIX_C_SOURCE 200809L
#include "code.h"
#include "vendor/quickjs/quickjs.h"
#include "code_prelude.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

extern int cm_bind_sleep(JSContext *ctx);

static int cm_deadline_expired(const struct timespec *deadline) {
    struct timespec now;
    return clock_gettime(CLOCK_MONOTONIC, &now) != 0 ||
           now.tv_sec > deadline->tv_sec ||
           (now.tv_sec == deadline->tv_sec && now.tv_nsec >= deadline->tv_nsec);
}

static int cm_expired(JSRuntime *rt, void *opaque) {
    (void)rt;
    return cm_deadline_expired(opaque);
}

#define CM_EVAL_ERROR(text) "{\"ok\":false,\"output\":\"\",\"writes\":{},\"error\":\"Error: " text "\"}"

struct cm_eval_rpc {
    const struct timespec *deadline;
    const struct cm_reply *reply;
    uint32_t sent;
    size_t received;
    bool broken;
    bool limited;
};

static JSValue cm_call_error(JSContext *ctx, const char *message) {
    JSValue error = JS_NewError(ctx);
    if (JS_IsException(error))
        return error;
    JSValue value = JS_NewString(ctx, message);
    if (JS_IsException(value) ||
        JS_DefinePropertyValueStr(ctx, error, "message", value,
                                  JS_PROP_WRITABLE | JS_PROP_CONFIGURABLE) < 0) {
        JS_FreeValue(ctx, error);
        return JS_EXCEPTION;
    }
    return JS_Throw(ctx, error);
}

static JSValue cm_transport_error(JSContext *ctx, struct cm_eval_rpc *rpc) {
    rpc->broken = true;
    return cm_call_error(ctx, "code tool transport failed");
}

static bool cm_tool_name(const char *name) {
    return !strcmp(name, "read_file") || !strcmp(name, "grep") || !strcmp(name, "glob");
}

static JSValue cm_read_reply(JSContext *ctx, struct cm_eval_rpc *rpc) {
    const struct timespec pause = { .tv_nsec = 1000000L };
    const struct cm_reply *reply = rpc->reply;
    for (;;) {
        if (cm_deadline_expired(rpc->deadline))
            return cm_transport_error(ctx, rpc);
        uint32_t published = atomic_load_explicit(&reply->id, memory_order_acquire);
        if (published == rpc->sent)
            break;
        if (published != rpc->sent - 1 || (nanosleep(&pause, NULL) < 0 && errno != EINTR))
            return cm_transport_error(ctx, rpc);
    }

    // The parent publishes once per request and cannot advance the mailbox
    // before this cell sends another request. Never parse from shared memory.
    size_t length = reply->len;
    if (!length || length > CM_MAX_REPLY)
        return cm_transport_error(ctx, rpc);
    if (length > CM_MAX_REPLY_TOTAL - rpc->received)
        return cm_transport_error(ctx, rpc);
    rpc->received += length;
    char copy[CM_MAX_REPLY + 1];
    memcpy(copy, reply->data, length);
    copy[length] = '\0';
    if (cm_deadline_expired(rpc->deadline) || memchr(copy, '\0', length))
        return cm_transport_error(ctx, rpc);

    json_t *wire = json_loadb(copy, length, JSON_REJECT_DUPLICATES, NULL);
    if (!json_is_object(wire)) {
        json_decref(wire);
        return cm_transport_error(ctx, rpc);
    }
    json_t *error = json_object_get(wire, "error");
    json_t *text = json_object_get(wire, "text");
    JSValue result;
    if (json_object_size(wire) == 1 && json_is_string(error) &&
        json_string_length(error) > 0 && json_string_length(error) <= 4089) {
        const char *message = json_string_value(error);
        if (!strcmp(message, "limit_exceeded")) rpc->limited = true;
        result = cm_call_error(ctx, message);
    } else if (json_object_size(wire) == 3 && json_is_string(text) &&
               json_string_length(text) <= CM_MAX_REPLY_TEXT &&
               json_is_boolean(json_object_get(wire, "isError")) &&
               json_is_boolean(json_object_get(wire, "timedOut"))) {
        result = JS_ParseJSON(ctx, copy, length, "<code tool reply>");
        if (JS_IsException(result))
            rpc->broken = true;
    } else {
        result = cm_transport_error(ctx, rpc);
    }
    json_decref(wire);
    return result;
}

static JSValue cm_native_call(JSContext *ctx, JSValueConst this_value,
                             int argc, JSValueConst *argv) {
    (void)this_value;
    struct cm_eval_rpc *rpc = JS_GetContextOpaque(ctx);
    if (!rpc || !rpc->reply)
        return cm_call_error(ctx, "code tool transport unavailable");
    if (rpc->broken || cm_deadline_expired(rpc->deadline))
        return cm_transport_error(ctx, rpc);
    if (rpc->limited || rpc->sent >= CM_MAX_CALLS || rpc->received >= CM_MAX_REPLY_TOTAL)
        return cm_call_error(ctx, "limit_exceeded");
    if (argc != 2 || !JS_IsString(argv[0]) || !JS_IsString(argv[1]))
        return cm_call_error(ctx, "invalid code tool request");

    size_t name_len, args_len;
    const char *name = JS_ToCStringLen(ctx, &name_len, argv[0]);
    if (!name)
        return JS_EXCEPTION;
    char packet[CM_MAX_REQUEST];
    uint32_t id = rpc->sent + 1;
    int prefix = -1;
    if (!memchr(name, '\0', name_len) && cm_tool_name(name))
        prefix = snprintf(packet, sizeof(packet), "Q{\"id\":%u,\"name\":\"%s\",\"arguments\":", (unsigned)id, name);
    JS_FreeCString(ctx, name);
    if (prefix < 0 || (size_t)prefix >= sizeof(packet))
        return cm_call_error(ctx, "unknown_tool");
    const char *args = JS_ToCStringLen(ctx, &args_len, argv[1]);
    if (!args)
        return JS_EXCEPTION;
    bool fits = args_len < sizeof(packet) - (size_t)prefix;
    bool valid = fits && args_len >= 2 && args[0] == '{' && args[args_len - 1] == '}' &&
                 !memchr(args, '\0', args_len);
    if (valid)
        memcpy(packet + prefix, args, args_len);
    JS_FreeCString(ctx, args);
    if (!valid)
        return cm_call_error(ctx, fits ? "invalid code tool arguments" : "code tool request byte limit exceeded");
    size_t length = (size_t)prefix + args_len;
    packet[length++] = '}';
    if (cm_deadline_expired(rpc->deadline) || write(3, packet, length) != (ssize_t)length)
        return cm_transport_error(ctx, rpc);
    rpc->sent = id;
    return cm_read_reply(ctx, rpc);
}

char *cm_eval(const char *code, const char *snapshot, unsigned timeout_ms,
              const char *roster_json, const struct cm_reply *reply) {
    if (!code || !snapshot)
        return NULL;

    struct timespec deadline;
    if (clock_gettime(CLOCK_MONOTONIC, &deadline) != 0)
        return NULL;
    if (timeout_ms > 2000)
        timeout_ms = 2000;
    deadline.tv_sec += timeout_ms / 1000;
    deadline.tv_nsec += (timeout_ms % 1000) * 1000000L;
    if (deadline.tv_nsec >= 1000000000L) {
        deadline.tv_sec++;
        deadline.tv_nsec -= 1000000000L;
    }

    JSRuntime *rt = JS_NewRuntime();
    if (!rt)
        return NULL;
    JS_SetMemoryLimit(rt, 32u * 1024u * 1024u);
    JS_SetCanBlock(rt, false);
    JS_SetInterruptHandler(rt, cm_expired, &deadline);

    struct cm_eval_rpc rpc = { .deadline = &deadline, .reply = reply };
    char *packet = NULL;
    const char *failure = CM_EVAL_ERROR("script evaluation failed");
    JSContext *ctx = JS_NewContext(rt);
    JSValue fn = JS_UNDEFINED, promise = JS_UNDEFINED, result = JS_UNDEFINED;
    JSValue args[4] = {JS_UNDEFINED, JS_UNDEFINED, JS_UNDEFINED, JS_UNDEFINED};
    if (!ctx || cm_expired(rt, &deadline) || cm_bind_sleep(ctx) != 0)
        goto done;

    if (roster_json) {
        args[2] = JS_ParseJSON(ctx, roster_json, strlen(roster_json), "<code tool roster>");
        if (!JS_IsArray(args[2]))
            goto done;
        if (!reply) {
            JSValue size = JS_GetPropertyStr(ctx, args[2], "length");
            uint32_t count;
            int rc = JS_ToUint32(ctx, &count, size);
            JS_FreeValue(ctx, size);
            if (rc < 0 || count != 0)
                goto done;
        }
    } else if (reply) {
        goto done;
    }
    if (reply) {
        JS_SetContextOpaque(ctx, &rpc);
        args[3] = JS_NewCFunction(ctx, cm_native_call, "callCodeTool", 2);
        if (JS_IsException(args[3]))
            goto done;
    }

    // Force expression parsing even for an anonymous async function.
    char source[sizeof(cm_prelude) + 3];
    source[0] = '(';
    memcpy(source + 1, cm_prelude, sizeof(cm_prelude) - 1);
    memcpy(source + sizeof(cm_prelude), "\n)", 3);
    fn = JS_Eval(ctx, source, sizeof(source) - 1, "<code prelude>", JS_EVAL_TYPE_GLOBAL);
    if (JS_IsException(fn) || !JS_IsFunction(ctx, fn))
        goto done;
    args[0] = JS_NewString(ctx, code);
    if (JS_IsException(args[0]))
        goto done;
    args[1] = JS_ParseJSON(ctx, snapshot, strlen(snapshot), "<code snapshot>");
    if (!JS_IsObject(args[1]) || JS_IsArray(args[1]) || cm_expired(rt, &deadline))
        goto done;

    promise = JS_Call(ctx, fn, JS_UNDEFINED, 4, args);
    JSPromiseStateEnum state;
    while ((state = JS_PromiseState(ctx, promise)) == JS_PROMISE_PENDING) {
        JSContext *job_ctx;
        if (cm_expired(rt, &deadline))
            goto done;
        int ran = JS_ExecutePendingJob(rt, &job_ctx);
        if (ran == 0) {
            // No native async scheduler: nothing can resolve this promise now.
            failure = CM_EVAL_ERROR("script promise did not settle");
            goto done;
        }
        if (ran < 0)
            goto done;
    }
    if (state != JS_PROMISE_FULFILLED || cm_expired(rt, &deadline))
        goto done;

    result = JS_PromiseResult(ctx, promise);
    if (JS_IsString(result)) {
        size_t length;
        const char *bytes = JS_ToCStringLen(ctx, &length, result);
        if (bytes) {
            if (length > 0 && length <= CM_MAX_PACKET && !memchr(bytes, '\0', length)) {
                packet = malloc(length + 1);
                if (packet)
                    memcpy(packet, bytes, length + 1);
            }
            JS_FreeCString(ctx, bytes);
        }
    }

done:
    if (ctx) {
        JS_FreeValue(ctx, result);
        JS_FreeValue(ctx, promise);
        JS_FreeValue(ctx, args[3]);
        JS_FreeValue(ctx, args[2]);
        JS_FreeValue(ctx, args[1]);
        JS_FreeValue(ctx, args[0]);
        JS_FreeValue(ctx, fn);
        JS_FreeContext(ctx);
    }
    JS_FreeRuntime(rt);
    if (cm_expired(NULL, &deadline)) {
        free(packet);
        return strdup(CM_EVAL_ERROR("script timed out"));
    }
    if (rpc.broken) {
        free(packet);
        return strdup(CM_EVAL_ERROR("code tool transport failed"));
    }
    return packet ? packet : strdup(failure);
}
