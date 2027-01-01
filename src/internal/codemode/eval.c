#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/codemode/bridge_rpc.h"
#include "internal/codemode/darwin_worker.h"
#include "vendor/quickjs/quickjs.h"
#include "internal/codemode/prelude.h"
#include "internal/codemode/sleep.h"
#include "internal/codemode/images.h"
#include "internal/codemode/module_worker.h"

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int cm_deadline_expired(const struct timespec *deadline) {
    struct timespec now;
    return clock_gettime(CLOCK_MONOTONIC, &now) != 0 ||
           now.tv_sec > deadline->tv_sec ||
           (now.tv_sec == deadline->tv_sec && now.tv_nsec >= deadline->tv_nsec);
}

#define CM_EVAL_ERROR(text) "{\"ok\":false,\"output\":\"\",\"writes\":{},\"error\":\"Error: " text "\"}"

struct cm_guest_call {
    JSValue settle[2];
    bool active;
    bool typed;
};

#ifdef __APPLE__
struct cm_deferred_reply {
    struct cm_deferred_reply *next;
    size_t len;
    char data[];
};
#endif

struct cm_eval_rpc {
    struct timespec deadline;
    struct timespec wall;
    const struct cm_reply *reply;
    bool can_call;
    uint32_t sent;
    uint32_t module_sent;
#ifdef __APPLE__
    struct cm_deferred_reply *deferred, *deferred_tail;
    size_t deferred_bytes;
#endif
    unsigned pending;
    struct cm_guest_call calls[CM_MAX_BRIDGE_CALLS];
    size_t received;
    size_t roster_count;
    char names[CM_RPC_MAX_ROSTER][CM_RPC_MAX_NAME + 1];
    bool bridged;
    bool broken;
    bool limited;
    bool active_interrupted;
    JSValue interrupted_exception;
};

static bool cm_active_expired(const struct cm_eval_rpc *rpc) {
#ifdef __linux__
    if (rpc->bridged && cm_linux_cpu_expired()) return true;
#endif
    return cm_deadline_expired(&rpc->deadline);
}

static int cm_expired(JSRuntime *rt, void *opaque) {
    (void)rt;
    const struct cm_eval_rpc *rpc = opaque;
#ifdef __APPLE__
    if (cm_darwin_worker_closed(0)) return 1;
#endif
    return (rpc->bridged && cm_deadline_expired(&rpc->wall)) || cm_active_expired(rpc);
}

static int cm_cell_interrupt(JSRuntime *rt, void *opaque) {
    struct cm_eval_rpc *rpc=opaque;
    if (!cm_expired(rt,rpc)) return 0;
    if (rpc->bridged && cm_active_expired(rpc)) rpc->active_interrupted=true;
    return 1;
}

// Only actual bridged waits pause the active script deadline; the absolute
// wall deadline and the parent's independent deadline remain in force.
static int cm_resume(struct cm_eval_rpc *rpc, const struct timespec *sent_at) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
        return -1;
    rpc->deadline.tv_sec += now.tv_sec - sent_at->tv_sec;
    rpc->deadline.tv_nsec += now.tv_nsec - sent_at->tv_nsec;
    if (rpc->deadline.tv_nsec < 0) {
        rpc->deadline.tv_sec--;
        rpc->deadline.tv_nsec += 1000000000L;
    } else if (rpc->deadline.tv_nsec >= 1000000000L) {
        rpc->deadline.tv_sec++;
        rpc->deadline.tv_nsec -= 1000000000L;
    }
    return 0;
}

#ifdef __APPLE__
// A synchronous QuickJS loader must not resolve JS promises reentrantly.
// Preserve ordinary replies in arrival order until the normal async pump.
static bool cm_defer_reply(struct cm_eval_rpc *rpc, const char *wire, size_t len) {
    uint32_t id;
    if (len <= CM_REPLY_HEADER || len - CM_REPLY_HEADER > CM_MAX_REPLY || wire[0] != 'R' ||
        len > CM_MAX_REPLY_TOTAL + CM_MAX_BRIDGE_CALLS * CM_REPLY_HEADER - rpc->deferred_bytes)
        return false;
    memcpy(&id, wire + 1, sizeof id);
    if (!id || id > rpc->sent || !rpc->calls[id - 1].active) return false;
    struct cm_deferred_reply *item = malloc(sizeof *item + len);
    if (!item) return false;
    item->next = NULL;
    item->len = len;
    memcpy(item->data, wire, len);
    if (rpc->deferred_tail) rpc->deferred_tail->next = item;
    else rpc->deferred = item;
    rpc->deferred_tail = item;
    rpc->deferred_bytes += len;
    return true;
}

static ssize_t cm_take_deferred(struct cm_eval_rpc *rpc, char *wire) {
    struct cm_deferred_reply *item = rpc->deferred;
    if (!item) return 0;
    size_t len = item->len;
    if (wire) memcpy(wire, item->data, len);
    rpc->deferred = item->next;
    if (!rpc->deferred) rpc->deferred_tail = NULL;
    rpc->deferred_bytes -= len;
    free(item);
    return (ssize_t)len;
}
#endif

// Separate from the model-visible tool bridge: resolves only immutable
// admitted source, with an independent quota and no tool dispatch.
static size_t cm_exchange_module(void *opaque, const char *packet, size_t len, char *out) {
    struct cm_eval_rpc *rpc = opaque;
    struct timespec sent_at;
    if (rpc->broken || cm_expired(NULL, rpc) || rpc->module_sent >= CM_MODULE_CALLS ||
        clock_gettime(CLOCK_MONOTONIC, &sent_at) != 0) return 0;
    uint32_t id = ++rpc->module_sent;
    size_t length = 0;
#ifdef __APPLE__
    if (cm_darwin_send(CM_WORKER_FD, packet, len, false)) goto failed;
    char copy[CM_MAX_REPLY + CM_REPLY_HEADER];
    for (;;) {
        ssize_t got = cm_darwin_reply(copy, sizeof copy, &rpc->wall);
        if (got <= CM_REPLY_HEADER) goto failed;
        if (copy[0] == 'R') {
            if (!cm_defer_reply(rpc, copy, (size_t)got)) goto failed;
            continue;
        }
        uint32_t received;
        memcpy(&received, copy + 1, sizeof received);
        length = (size_t)got - CM_REPLY_HEADER;
        if (copy[0] != 'M' || received != id || length > CM_MODULE_CHUNK) goto failed;
        memcpy(out, copy + CM_REPLY_HEADER, length);
        break;
    }
#else
    if (!rpc->reply || write(CM_WORKER_FD, packet, len) != (ssize_t)len) goto failed;
    const struct timespec pause = { .tv_nsec = 1000000L };
    for (;;) {
        if (cm_deadline_expired(&rpc->wall)) goto failed;
        uint32_t published = atomic_load_explicit(&rpc->reply->module_id, memory_order_acquire);
        if (published == id) break;
        if (published != id - 1 || (nanosleep(&pause, NULL) != 0 && errno != EINTR)) goto failed;
    }
    length = rpc->reply->module_len;
    if (!length || length > CM_MODULE_CHUNK) goto failed;
    memcpy(out, rpc->reply->module_data, length);
#endif
    if (cm_resume(rpc, &sent_at) || cm_expired(NULL, rpc)) goto failed;
    return length;
failed:
    rpc->broken = true;
    return 0;
}

// Validate and copy the launch-time names independently of guest JS. The
// parent checks the same roster and current policy before any real effect.
static bool cm_eval_roster(struct cm_eval_rpc *rpc, const char *roster_wire) {
    if (!roster_wire)
        return !rpc->can_call;
    size_t len = strnlen(roster_wire, CM_MAX_STATE + 1);
    if (!len || len > CM_MAX_STATE)
        return false;
    json_t *roster = json_loadb(roster_wire, len, JSON_REJECT_DUPLICATES, NULL);
    bool ok = false;
    if (!json_is_array(roster) || json_array_size(roster) > CM_RPC_MAX_ROSTER ||
        (json_array_size(roster) && !rpc->can_call))
        goto done;
    size_t i;
    json_t *entry;
    json_array_foreach(roster, i, entry) {
        json_t *key = json_object_get(entry, "name");
        const char *name = json_string_value(key);
        size_t n = json_string_length(key);
        if (!cm_rpc_request_name(name, n))
            goto done;
        for (size_t j = 0; j < i; ++j)
            if (!strcmp(rpc->names[j], name))
                goto done;
        memcpy(rpc->names[i], name, n + 1);
    }
    rpc->roster_count = json_array_size(roster);
    ok = true;
done:
    json_decref(roster);
    return ok;
}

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
    // Only stable broker codes become machine-readable properties. Free-form
    // tool and transport messages stay messages, never guest authority.
    static const char *const codes[] = {
        "invalid_swarm", "permission_denied", "outcome_unknown", "unknown_tool",
        "invalid_arguments", "limit_exceeded", "deadline_exceeded", "tool_unavailable",
    };
    for (size_t i = 0; i < sizeof(codes) / sizeof(*codes); ++i) {
        if (!strcmp(message, codes[i])) {
            JSValue code = JS_NewString(ctx, codes[i]);
            if (JS_IsException(code) || JS_DefinePropertyValueStr(ctx, error, "code", code, 0) < 0) {
                JS_FreeValue(ctx, error);
                return JS_EXCEPTION;
            }
            break;
        }
    }
    return JS_Throw(ctx, error);
}

static JSValue cm_transport_error(JSContext *ctx, struct cm_eval_rpc *rpc) {
    rpc->broken = true;
    return cm_call_error(ctx, "code tool transport failed");
}

static bool cm_tool_name(const struct cm_eval_rpc *rpc, const char *name, size_t len) {
    if (memchr(name, '\0', len))
        return false;
    if (rpc->bridged) {
        for (size_t i = 0; i < rpc->roster_count; ++i)
            if (!strcmp(name, rpc->names[i]))
                return true;
        return false;
    }
    return !strcmp(name, "read_file") || !strcmp(name, "grep") || !strcmp(name, "glob");
}

static JSValue cm_decode_reply(JSContext *ctx, struct cm_eval_rpc *rpc,
                               char *copy, size_t length, bool typed) {
    if (!length || length > CM_MAX_REPLY || length > CM_MAX_REPLY_TOTAL - rpc->received)
        return cm_transport_error(ctx, rpc);
    rpc->received += length;
    copy[length] = 0;
    if (memchr(copy, '\0', length))
        return cm_transport_error(ctx, rpc);

    json_t *wire = rpc->bridged ? cm_rpc_reply(copy, length, typed)
                               : json_loadb(copy, length, JSON_REJECT_DUPLICATES, NULL);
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
    } else if (rpc->bridged || (json_object_size(wire) == 3 && json_is_string(text) &&
               json_string_length(text) <= CM_MAX_REPLY_TEXT &&
               json_is_boolean(json_object_get(wire, "isError")) &&
               json_is_boolean(json_object_get(wire, "timedOut")))) {
        result = JS_ParseJSON(ctx, copy, length, "<code tool reply>");
        if (JS_IsException(result))
            rpc->broken = true;
    } else {
        result = cm_transport_error(ctx, rpc);
    }
    json_decref(wire);
    return result;
}

#ifndef __APPLE__
// Zero means not yet published. Each slot, once acquired, stays immutable.
static ssize_t cm_copy_reply(const struct cm_eval_rpc *rpc, uint32_t id, char *copy) {
    const struct cm_reply_slot *slot = &rpc->reply->slots[id - 1];
    uint32_t len = atomic_load_explicit(&slot->len, memory_order_acquire);
    if (!len) return 0;
    if (len > CM_MAX_REPLY || slot->offset > CM_MAX_REPLY_TOTAL - len) return -1;
    memcpy(copy, rpc->reply->data + slot->offset, len);
    return len;
}
#endif

static JSValue cm_local_reply(JSContext *ctx, struct cm_eval_rpc *rpc) {
    char copy[CM_MAX_REPLY + 1];
#ifdef __APPLE__
    ssize_t got = cm_darwin_reply(copy, CM_MAX_REPLY, &rpc->deadline);
#else
    const struct timespec pause = { .tv_nsec = 1000000L };
    ssize_t got;
    do {
        if (cm_deadline_expired(&rpc->deadline)) return cm_transport_error(ctx, rpc);
        got = cm_copy_reply(rpc, rpc->sent, copy);
    } while (!got && (nanosleep(&pause, NULL) == 0 || errno == EINTR));
#endif
    return got > 0 ? cm_decode_reply(ctx, rpc, copy, (size_t)got, false)
                   : cm_transport_error(ctx, rpc);
}

static int cm_settle_reply(JSContext *ctx, struct cm_eval_rpc *rpc) {
    char copy[CM_MAX_REPLY + CM_REPLY_HEADER + 1];
    uint32_t id;
    ssize_t got = 0;
    char *wire = copy;
#ifdef __APPLE__
    got = cm_take_deferred(rpc, copy);
    if (!got) {
        char tag;
        got = cm_darwin_peek(CM_WORKER_FD, &tag);
        if (got < 0 && (errno == EAGAIN || errno == EINTR)) return 0;
        if (got <= CM_REPLY_HEADER || (size_t)got >= sizeof copy || tag != 'R' ||
            cm_darwin_take(CM_WORKER_FD, copy, sizeof copy) != got) goto invalid;
    }
    memcpy(&id, copy + 1, sizeof id);
    wire += CM_REPLY_HEADER;
    got -= CM_REPLY_HEADER;
#else
    uint32_t first = CM_MAX_REPLY_TOTAL;
    id = 0;
    for (uint32_t i = 0; i < rpc->sent; ++i) {
        const struct cm_reply_slot *slot = &rpc->reply->slots[i];
        if (rpc->calls[i].active && atomic_load_explicit(&slot->len, memory_order_acquire) &&
            slot->offset < first) {
            first = slot->offset;
            id = i + 1;
        }
    }
    if (!id) return 0;
    got = cm_copy_reply(rpc, id, copy);
#endif
    if (got < 0 || !id || id > rpc->sent || !rpc->calls[id - 1].active) goto invalid;
    struct cm_guest_call *call = &rpc->calls[id - 1];
    JSValue value = cm_decode_reply(ctx, rpc, wire, (size_t)got, call->typed);
    bool error = JS_IsException(value);
    if (error) value = JS_GetException(ctx);
    JSValue settled = JS_Call(ctx, call->settle[error], JS_UNDEFINED, 1, &value);
    JS_FreeValue(ctx, value);
    JS_FreeValue(ctx, call->settle[0]);
    JS_FreeValue(ctx, call->settle[1]);
    call->active = false;
    rpc->pending--;
    if (JS_IsException(settled)) goto invalid;
    JS_FreeValue(ctx, settled);
    return rpc->broken ? -1 : 1;
invalid:
    rpc->broken = true;
    return -1;
}

// Wait only while JS has no runnable jobs. Use the same bounded timer check
// for mixed sleep/reply races, and never extend the independent wall limit.
static int cm_wait_work(JSContext *ctx, struct cm_eval_rpc *rpc) {
    struct timespec start;
    if (clock_gettime(CLOCK_MONOTONIC, &start) != 0) return -1;
    const struct timespec *end = rpc->bridged ? &rpc->wall : &rpc->deadline;
    int ran;
    if (!rpc->pending) {
        ran = cm_sleep_wait(ctx, end);
    } else {
        for (;;) {
            if (cm_deadline_expired(end)) return -1;
            if (cm_resume(rpc, &start) != 0 || clock_gettime(CLOCK_MONOTONIC, &start) != 0)
                return -1;
            ran = cm_settle_reply(ctx, rpc);
            if (ran) return ran;
            int timers = cm_sleep_pending(ctx);
            if (timers) {
                struct timespec tick;
                if (clock_gettime(CLOCK_MONOTONIC, &tick) != 0) return -1;
                tick.tv_nsec += 5000000L;
                if (tick.tv_nsec >= 1000000000L) {
                    tick.tv_sec++;
                    tick.tv_nsec -= 1000000000L;
                }
                ran = cm_sleep_wait(ctx, &tick);
                // sleep_wait also reports success when its temporary wait
                // deadline expires; only a removed timer made progress.
                if (ran < 0 || timers != cm_sleep_pending(ctx)) break;
            } else {
                const struct timespec pause = { .tv_nsec = 5000000L };
                if (nanosleep(&pause, NULL) < 0 && errno != EINTR) return -1;
            }
        }
    }
    if (ran > 0 && rpc->bridged && cm_resume(rpc, &start) != 0) return -1;
    return ran;
}

static JSValue cm_native_call(JSContext *ctx, JSValueConst this_value,
                             int argc, JSValueConst *argv) {
    (void)this_value;
    struct cm_eval_rpc *rpc = JS_GetContextOpaque(ctx);
    if (!rpc || !rpc->can_call)
        return cm_call_error(ctx, "code tool transport unavailable");
    if (argc == 0) return JS_NewUint32(ctx, rpc->pending);
    if (rpc->broken || cm_expired(NULL, rpc))
        return cm_transport_error(ctx, rpc);
    if (rpc->limited || rpc->sent >= (rpc->bridged ? CM_MAX_BRIDGE_CALLS : CM_MAX_CALLS) || rpc->received >= CM_MAX_REPLY_TOTAL)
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
    const bool typed = rpc->bridged && name_len == sizeof(CM_RPC_SWARM) - 1 &&
                       !strcmp(name, CM_RPC_SWARM);
    if (cm_tool_name(rpc, name, name_len))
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
    struct cm_guest_call *call = &rpc->calls[id - 1];
    JSValue promise = JS_UNDEFINED;
    if (rpc->bridged) {
        promise = JS_NewPromiseCapability(ctx, call->settle);
        if (JS_IsException(promise)) return promise;
        call->active = true;
        call->typed = typed;
        rpc->pending++;
    }
    if (cm_expired(NULL, rpc) ||
#ifdef __APPLE__
        cm_darwin_send(CM_WORKER_FD, packet, length, false) != 0)
#else
        write(CM_WORKER_FD, packet, length) != (ssize_t)length)
#endif
    {
        JS_FreeValue(ctx, promise);
        return cm_transport_error(ctx, rpc);
    }
    rpc->sent = id;
    return rpc->bridged ? promise : cm_local_reply(ctx, rpc);
}

// Text uses the already isolated worker result socket. The native callable
// is captured by the prelude, never put on the guest global object.
static JSValue cm_native_emit(JSContext *ctx, JSValueConst self,
                             int argc, JSValueConst *argv) {
    (void)self;
    struct cm_eval_rpc *rpc=JS_GetContextOpaque(ctx);
    if (!rpc || !rpc->bridged || rpc->broken || argc!=1 || !JS_IsString(argv[0]))
        return cm_call_error(ctx,"invalid output frame");
    size_t length;
    const char *text=JS_ToCStringLen(ctx,&length,argv[0]);
    if (!text) return JS_EXCEPTION;
    char packet[CM_MAX_OUT+1];
    bool valid=length>0 && length<=CM_MAX_OUT && !memchr(text,0,length);
    if (valid) {
        packet[0]='O';
        memcpy(packet+1,text,length);
    }
    JS_FreeCString(ctx,text);
    if (!valid) return cm_call_error(ctx,"invalid output frame");
    struct timespec sent_at;
    if (cm_expired(NULL,rpc) || clock_gettime(CLOCK_MONOTONIC,&sent_at)!=0 ||
#ifdef __APPLE__
        cm_darwin_send(CM_WORKER_FD,packet,length+1,false)!=0 ||
#else
        write(CM_WORKER_FD,packet,length+1)!=(ssize_t)(length+1) ||
#endif
        cm_resume(rpc,&sent_at)!=0)
        return cm_transport_error(ctx,rpc);
    return JS_UNDEFINED;
}

// A separate one-way frame leaves every tool request/reply ID untouched.
// The parent resolves handles and validates blocks before committing state.
static JSValue cm_native_image(JSContext *ctx, JSValueConst self,
                               int argc, JSValueConst *argv) {
    (void)self;
    struct cm_eval_rpc *rpc=JS_GetContextOpaque(ctx);
    if (!rpc || !rpc->bridged || rpc->broken || argc!=1 || !JS_IsString(argv[0]))
        return cm_call_error(ctx,"invalid image frame");
    size_t size;
    const char *wire=JS_ToCStringLen(ctx,&size,argv[0]);
    if (!wire) return JS_EXCEPTION;
    if (!size || size>CM_IMAGE_WIRE) {
        JS_FreeCString(ctx,wire);
        return cm_call_error(ctx,"image byte limit");
    }
    struct timespec sent_at;
    bool ok=!cm_expired(NULL,rpc) && clock_gettime(CLOCK_MONOTONIC,&sent_at)==0;
    for (size_t offset=0; ok && offset<size;) {
        char frame[CM_IMAGE_FRAME];
        size_t n=size-offset;
        if (n>sizeof frame-2) n=sizeof frame-2;
        frame[0]='I';
        frame[1]=n==size-offset?'.':'+';
        memcpy(frame+2,wire+offset,n);
#ifdef __APPLE__
        ok=cm_darwin_send(CM_WORKER_FD,frame,n+2,false)==0;
#else
        ok=write(CM_WORKER_FD,frame,n+2)==(ssize_t)(n+2);
#endif
        offset+=n;
    }
    JS_FreeCString(ctx,wire);
    if (!ok || cm_resume(rpc,&sent_at)!=0) return cm_transport_error(ctx,rpc);
    return JS_UNDEFINED;
}

static JSValue cm_stack_getter(JSContext *ctx) {
    JSValue global=JS_GetGlobalObject(ctx);
    JSValue error=JS_GetPropertyStr(ctx,global,"Error");
    JSValue proto=JS_GetPropertyStr(ctx,error,"prototype");
    JSAtom key=JS_NewAtom(ctx,"stack");
    JSValue getter=JS_UNDEFINED;
    JSPropertyDescriptor desc;
    if (key!=JS_ATOM_NULL && JS_GetOwnProperty(ctx,&desc,proto,key)>0) {
        getter=desc.getter;
        JS_FreeValue(ctx,desc.value);
        JS_FreeValue(ctx,desc.setter);
    }
    JS_FreeAtom(ctx,key);
    JS_FreeValue(ctx,proto);
    JS_FreeValue(ctx,error);
    JS_FreeValue(ctx,global);
    return getter;
}

static char *cm_timeout_packet(JSContext *ctx, JSValueConst stack_getter, JSValueConst exception) {
    char message[4096]="script_error: InternalError: interrupted";
    size_t used=strlen(message);
    // Read QuickJS's internal ErrorData with the captured built-in getter,
    // never a guest replacement or access through a guest prototype.
    if (JS_IsFunction(ctx,stack_getter) && JS_IsError(exception)) {
        JSValue stack=JS_Call(ctx,stack_getter,exception,0,NULL);
        size_t length=0;
        const char *start=JS_IsString(stack)?JS_ToCStringLen(ctx,&length,stack):NULL;
        if (start && length && !memchr(start,0,length)) {
            const char *line=start,*end=start+length;
            while (line<end) {
                const char *newline=memchr(line,'\n',(size_t)(end-line));
                size_t n=newline?(size_t)(newline-line):(size_t)(end-line);
                const char *prelude=strstr(line,"(<code prelude>:");
                const char *saved=line;
                if (prelude && prelude<line+n) {
                    if (n<11 || memcmp(line,"    at run ",11)) break;
                    saved="    at run (prelude.js:193:5)";
                    n=strlen(saved);
                }
                if (n+2>=sizeof message-used) break;
                message[used++]='\n';
                memcpy(message+used,saved,n);
                used+=n;
                message[used]=0;
                if (!newline) break;
                line=newline+1;
            }
            if (used>strlen("script_error: InternalError: interrupted")) {
                message[used++]='\n';
                message[used]=0;
            }
        }
        if (start) JS_FreeCString(ctx,start);
        JS_FreeValue(ctx,stack);
    }
    json_t *result=json_pack("{s:b,s:s,s:{},s:s}","ok",0,"output","","writes","error",message);
    char *wire=json_dumps(result,JSON_COMPACT);
    json_decref(result);
    return wire;
}

// Evaluate only inside the isolated worker. A real filename lets QuickJS
// report guest lines for both parser failures and exceptions after await.
static JSValue cm_compile_body(JSContext *ctx, JSValueConst this_value,
                               int argc, JSValueConst *argv) {
    (void)this_value;
    if (argc != 1 || !JS_IsString(argv[0])) return JS_ThrowTypeError(ctx, "invalid code");
    const char prefix[] = "(async function(){", suffix[] = "\n})";
    size_t length;
    const char *body = JS_ToCStringLen(ctx, &length, argv[0]);
    if (!body) return JS_EXCEPTION;
    if (length > CM_MAX_CODE || memchr(body, '\0', length)) {
        JS_FreeCString(ctx, body);
        return JS_ThrowRangeError(ctx, "code_limit");
    }
    char *source = malloc(sizeof(prefix) - 1 + length + sizeof(suffix));
    if (!source) {
        JS_FreeCString(ctx, body);
        return JS_ThrowOutOfMemory(ctx);
    }
    memcpy(source, prefix, sizeof(prefix) - 1);
    memcpy(source + sizeof(prefix) - 1, body, length);
    memcpy(source + sizeof(prefix) - 1 + length, suffix, sizeof(suffix));
    JS_FreeCString(ctx, body);
    JSValue result = JS_Eval(ctx, source, sizeof(prefix) - 1 + length + sizeof(suffix) - 1,
                             "cell.js", JS_EVAL_TYPE_GLOBAL | JS_EVAL_FLAG_STRICT);
    free(source);
    return result;
}

// Only the host-only manifest entry point below can supply a non-JSON
// snapshot. Ordinary cell snapshots are serialized JSON objects. Do not
// grant this mode a roster, reply mailbox, bridge, or persistent state.
#define CM_MANIFEST_MODE "inline swarm manifest"

static char *cm_manifest_no_import(JSContext *ctx, const char *base,
                                   const char *name, void *opaque) {
    (void)base; (void)name; (void)opaque;
    JS_ThrowReferenceError(ctx, "swarm manifest imports are not allowed");
    return NULL;
}

#include "internal/codemode/swarm_manifest.h"
#include "internal/agents/profile/tool_schema.h"

static char *cm_swarm_packet(char tag, const char *text, size_t n) {
    if (!text || !n || n >= CM_MAX_PACKET || memchr(text, '\0', n)) return NULL;
    char *out = malloc(n + 2);
    if (out) {
        out[0] = tag;
        memcpy(out + 1, text, n);
        out[n + 1] = 0;
    }
    return out;
}

static char *cm_swarm_error(const char *message) {
    return cm_swarm_packet('-', message, strlen(message));
}

static int cm_swarm_wait(JSRuntime *rt, JSContext *ctx, JSValue promise, struct cm_eval_rpc *rpc) {
    JSPromiseStateEnum state;
    while ((state = JS_PromiseState(ctx, promise)) == JS_PROMISE_PENDING) {
        JSContext *job_ctx;
        if (cm_expired(rt, rpc) || JS_ExecutePendingJob(rt, &job_ctx) <= 0)
            return -1;
    }
    return state == JS_PROMISE_FULFILLED ? 0 : 1;
}

#define CM_SWARM_PREFIX "swarm tool: "

static char *cm_eval_manifest(const char *source, const char *request, struct cm_eval_rpc *rpc) {
    JSRuntime *rt = JS_NewRuntime();
    if (!rt) return NULL;
    JS_SetMemoryLimit(rt, 32u * 1024u * 1024u);
    JS_SetCanBlock(rt, false);
    JS_SetInterruptHandler(rt, cm_expired, rpc);
    JS_SetModuleLoaderFunc(rt, cm_manifest_no_import, NULL, NULL);
    JSContext *ctx = JS_NewContext(rt);
    char *packet = NULL;
    if (!ctx) goto done;
    JSValue inspect = JS_UNDEFINED, module = JS_UNDEFINED, promise = JS_UNDEFINED;
    JSValue ns = JS_UNDEFINED, argv[] = { JS_UNDEFINED, JS_UNDEFINED };
    JSValue wire = JS_UNDEFINED, error = JS_UNDEFINED;
    inspect = JS_Eval(ctx, cm_manifest_validate, sizeof(cm_manifest_validate) - 1,
                      "manifest-validator.js", JS_EVAL_TYPE_GLOBAL | JS_EVAL_FLAG_STRICT);
    if (!JS_IsFunction(ctx, inspect)) goto exception;
    module = JS_Eval(ctx, source, strlen(source), "swarm-manifest.js",
                     JS_EVAL_TYPE_MODULE | JS_EVAL_FLAG_COMPILE_ONLY);
    if (JS_IsException(module)) goto exception;
    promise = JS_EvalFunction(ctx, JS_DupValue(ctx, module));
    if (JS_IsException(promise)) goto exception;
    int pending = cm_swarm_wait(rt, ctx, promise, rpc);
    if (pending < 0) goto release;
    if (pending > 0) { error = JS_PromiseResult(ctx, promise); goto rejected; }
    ns = JS_GetModuleNamespace(ctx, JS_VALUE_GET_PTR(module));
    if (JS_IsException(ns)) goto exception;
    argv[0] = JS_GetPropertyStr(ctx, ns, "default");
    if (JS_IsException(argv[0])) goto exception;
    if (JS_IsUndefined(argv[0])) {
        packet = cm_swarm_error("manifest must have a default export");
        goto release;
    }
    if (request) argv[1] = JS_NewString(ctx, request);
    if (JS_IsException(argv[1])) goto exception;
    wire = JS_Call(ctx, inspect, JS_UNDEFINED, 2, argv);
    if (JS_IsException(wire)) goto exception;
    if (request) {
        pending = cm_swarm_wait(rt, ctx, wire, rpc);
        if (pending < 0) goto release;
        if (pending > 0) { error = JS_PromiseResult(ctx, wire); goto rejected; }
        JSValue result = JS_PromiseResult(ctx, wire);
        JS_FreeValue(ctx, wire);
        wire = result;
    }
    if (JS_IsString(wire) && !cm_expired(rt, rpc)) {
        size_t n;
        const char *text = JS_ToCStringLen(ctx, &n, wire);
        if (text) { packet = cm_swarm_packet('+', text, n); JS_FreeCString(ctx, text); }
        if (!packet) packet = cm_swarm_error("swarm JavaScript result exceeds byte limit");
    }
    goto release;
exception:
    error = JS_GetException(ctx);
rejected:
    if (!cm_expired(rt, rpc)) {
        size_t n;
        const char *text = JS_ToCStringLen(ctx, &n, error);
        if (text) {
            if (n <= 4096) packet = cm_swarm_packet('-', text, n);
            JS_FreeCString(ctx, text);
        }
    }
release:
    if (!packet) packet = cm_swarm_error(cm_expired(rt, rpc) ?
        "context deadline exceeded" : "swarm JavaScript did not complete");
    JS_FreeValue(ctx, error);
    JS_FreeValue(ctx, wire);
    JS_FreeValue(ctx, argv[1]);
    JS_FreeValue(ctx, argv[0]);
    JS_FreeValue(ctx, ns);
    JS_FreeValue(ctx, promise);
    JS_FreeValue(ctx, module);
    JS_FreeValue(ctx, inspect);
    JS_FreeContext(ctx);
done:
    JS_FreeRuntime(rt);
    return packet;
}

static size_t cm_swarm_failure(uint8_t *out, size_t cap, const char *message) {
    size_t n = strlen(message);
    if (n + 1 >= cap) return 0;
    out[0] = '-';
    memcpy(out + 1, message, n + 1);
    return n + 1;
}

// Pure argument validation uses the schema from trusted preflight, not the
// re-evaluated module. The guest can never override what the provider was offered.
static char *cm_swarm_request(const uint8_t *request, size_t len, uint8_t *out, size_t cap) {
    json_t *doc = json_loadb((const char *)request, len, JSON_REJECT_DUPLICATES | JSON_ALLOW_NUL, NULL);
    json_t *schema = json_object_get(doc, "schema");
    json_t *args = json_object_get(doc, "args");
    const char *error = profile_schema_validate(schema, args);
    char *snapshot = NULL;
    if (!error) {
        json_object_del(doc, "schema");
        char *wire = json_dumps(doc, JSON_COMPACT);
        if (wire) {
            size_t n = strlen(wire) + sizeof(CM_SWARM_PREFIX) - 1;
            if (n <= CM_MAX_STATE) {
                snapshot = malloc(n + 1);
                if (snapshot) snprintf(snapshot, n + 1, "%s%s", CM_SWARM_PREFIX, wire);
            }
            free(wire);
        }
        if (!snapshot) error = "swarm JavaScript input exceeds byte limit";
    } else {
        error = json_is_object(args) ?
            "arguments: output does not match the declared schema; correct the arguments and resubmit without repeating the task" :
            "arguments: structured output must be a JSON object";
    }
    json_decref(doc);
    if (error) cm_swarm_failure(out, cap, error);
    return snapshot;
}

// Isolate source evaluation just like a Code Mode cell, but without a tool
// mailbox, file access, environment, or loadable modules.
uint64_t term_code_manifest(const uint8_t *source, size_t n, const uint8_t *request, size_t request_len,
                            uint64_t budget_ms, uint8_t *out, size_t cap) {
#if CM_ISOLATION_AVAILABLE
    if (n > CM_MAX_CODE || memchr(source, '\0', n) || cap < CM_MAX_PACKET || budget_ms == 0)
        return 0;
    if (request_len > CM_MAX_PACKET)
        return cm_swarm_failure(out, cap, "swarm JavaScript input exceeds byte limit");
    out[0] = 0;
    // A failed argument check writes a diagnostic without starting a worker.
    char *snapshot = request_len ? cm_swarm_request(request, request_len, out, cap) : NULL;
    if (request_len && !snapshot) return strnlen((const char *)out, cap);
    struct timespec deadline;
    if (clock_gettime(CLOCK_MONOTONIC, &deadline) != 0) { free(snapshot); return 0; }
    if (budget_ms > 5000) budget_ms = 5000;
    deadline.tv_sec += budget_ms / 1000;
    deadline.tv_nsec += (budget_ms % 1000) * 1000000;
    if (deadline.tv_nsec >= 1000000000) { deadline.tv_sec++; deadline.tv_nsec -= 1000000000; }
    char code[CM_MAX_CODE + 1];
    memcpy(code, source, n);
    code[n] = '\0';
    pid_t pid;
    int fd;
    const char *input = snapshot ? snapshot : CM_MANIFEST_MODE;
#ifdef __APPLE__
    int started = cm_darwin_start(&pid, &fd, code, input, NULL, false);
#else
    int started = cm_linux_start(&pid, &fd, code, input, NULL, -1, false);
#endif
    free(snapshot);
    if (started) return 0;
    ssize_t len = -1;
    struct pollfd ready = {fd, POLLIN, 0};
    while (!cm_deadline_expired(&deadline) && !cm_local_stop()) {
        sigset_t pending;
        if (sigpending(&pending) || sigismember(&pending, SIGINT) || sigismember(&pending, SIGTERM) ||
            sigismember(&pending, SIGHUP) || sigismember(&pending, SIGQUIT))
            break;
        int polled = poll(&ready, 1, 20);
        if (polled <= 0) {
            if (polled < 0 && errno != EINTR) break;
            continue;
        }
#ifdef __APPLE__
        char tag;
        len = cm_darwin_peek(fd, &tag);
        if (len > 0) len = cm_darwin_take(fd, (char *)out, CM_MAX_PACKET);
#else
        len = recv(fd, out, CM_MAX_PACKET, MSG_TRUNC | MSG_DONTWAIT);
#endif
        if (len < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        break;
    }
    close(fd);
    kill(pid, SIGKILL);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    if (cm_deadline_expired(&deadline)) return cm_swarm_failure(out, cap, "context deadline exceeded");
    if (len <= 1 || len > CM_MAX_PACKET || memchr(out, 0, (size_t)len)) return 0;
    if (out[0] == '-') return len <= 4097 ? (uint64_t)len : 0;
    if (out[0] != '+') return 0;
    json_t *doc = json_loadb((char *)out + 1, (size_t)len - 1, JSON_REJECT_DUPLICATES | JSON_ALLOW_NUL, NULL);
    if (!json_is_object(doc)) { json_decref(doc); return 0; }
    if (!request_len) {
        json_t *tools = json_object_get(doc, "tools"), *tool;
        size_t i;
        json_array_foreach(tools, i, tool) {
            json_t *schema = json_object_get(tool, "parameters");
            if (!schema) continue;
            const char *root = json_string_value(json_object_get(schema, "type"));
            if (!root || strcmp(root, "object")) continue; // Blood reports the root-type error.
            if (profile_schema_check(schema)) {
                const char *name = json_string_value(json_object_get(tool, "name"));
                char message[256];
                snprintf(message, sizeof(message), "swarm manifest tools: swarm tool \"%.64s\" parameters: unsupported or invalid schema", name ? name : "");
                json_decref(doc);
                return cm_swarm_failure(out, cap, message);
            }
        }
    } else {
        json_t *state = json_object_get(doc, "state"), *value = json_object_get(doc, "value");
        char *state_wire = json_dumps(state, JSON_COMPACT | JSON_ENCODE_ANY);
        char *value_wire = json_dumps(value, JSON_COMPACT | JSON_ENCODE_ANY);
        const char *error = !state_wire || strlen(state_wire) > CM_MAX_STATE - 23 ? "swarm JavaScript state exceeds byte limit" :
            !value_wire || strlen(value_wire) > 65536 ? "swarm JavaScript output exceeds byte limit" : NULL;
        free(state_wire);
        free(value_wire);
        if (error) { json_decref(doc); return cm_swarm_failure(out, cap, error); }
    }
    json_decref(doc);
    return (uint64_t)len;
#else
    (void)source; (void)n; (void)request; (void)request_len; (void)budget_ms; (void)out; (void)cap;
    return 0;
#endif
}

char *cm_eval(const char *code, const char *snapshot, unsigned timeout_ms,
              const char *roster_json, const struct cm_reply *reply, bool bridged) {
    if (!code || !snapshot)
        return NULL;

    struct cm_eval_rpc rpc = { .reply = reply, .bridged = bridged, .interrupted_exception = JS_UNDEFINED,
#ifdef __APPLE__
        .can_call = roster_json != NULL,
#else
        .can_call = reply != NULL,
#endif
    };
    if (clock_gettime(CLOCK_MONOTONIC, &rpc.deadline) != 0)
        return NULL;
    rpc.wall = rpc.deadline;
    rpc.wall.tv_sec += 180; // Independent backstop for orphaned bridges.
    if (bridged && !cm_eval_roster(&rpc, roster_json))
        return strdup(CM_EVAL_ERROR("invalid tool roster"));
    if (timeout_ms > 2000)
        timeout_ms = 2000;
    rpc.deadline.tv_sec += timeout_ms / 1000;
    rpc.deadline.tv_nsec += (timeout_ms % 1000) * 1000000L;
    if (rpc.deadline.tv_nsec >= 1000000000L) {
        rpc.deadline.tv_sec++;
        rpc.deadline.tv_nsec -= 1000000000L;
    }

    const bool manifest = !strcmp(snapshot, CM_MANIFEST_MODE);
    const bool swarm_tool = !strncmp(snapshot, CM_SWARM_PREFIX, sizeof(CM_SWARM_PREFIX) - 1);
    if (manifest || swarm_tool)
        return !bridged && !roster_json && !reply ? cm_eval_manifest(code,
            swarm_tool ? snapshot + sizeof(CM_SWARM_PREFIX) - 1 : NULL, &rpc) : NULL;

    JSRuntime *rt = JS_NewRuntime();
    if (!rt)
        return NULL;
    JS_SetMemoryLimit(rt, 32u * 1024u * 1024u);
    JS_SetCanBlock(rt, false);
    JS_SetInterruptHandler(rt, cm_cell_interrupt, &rpc);
    struct cm_module_transport modules = { .data = &rpc, .exchange = bridged ? cm_exchange_module : NULL };
    JS_SetModuleLoaderFunc(rt, cm_module_normalize, cm_module_load, &modules);

    char *packet = NULL;
    const char *failure = CM_EVAL_ERROR("script evaluation failed");
    JSContext *ctx = JS_NewContext(rt);
    JSValue fn = JS_UNDEFINED, promise = JS_UNDEFINED, result = JS_UNDEFINED;
    JSValue stack_getter=JS_UNDEFINED;
    JSValue args[8];
    for (size_t i=0;i<8;++i) args[i]=JS_UNDEFINED;
    if (!ctx || cm_expired(rt, &rpc) || cm_bind_sleep(ctx) != 0)
        goto done;

    if (roster_json) {
        args[2] = JS_ParseJSON(ctx, roster_json, strlen(roster_json), "<code tool roster>");
        if (!JS_IsArray(args[2]))
            goto done;
        if (!rpc.can_call) {
            JSValue size = JS_GetPropertyStr(ctx, args[2], "length");
            uint32_t count;
            int rc = JS_ToUint32(ctx, &count, size);
            JS_FreeValue(ctx, size);
            if (rc < 0 || count != 0)
                goto done;
        }
    } else if (rpc.can_call) {
        goto done;
    }
    JS_SetContextOpaque(ctx, &rpc);
    if (rpc.can_call) {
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
    if (!JS_IsObject(args[1]) || JS_IsArray(args[1]) || cm_expired(rt, &rpc))
        goto done;

    args[4] = JS_NewBool(ctx, bridged);
    args[5] = JS_NewCFunction(ctx, cm_compile_body, "compileCell", 1);
    if (JS_IsException(args[5]))
        goto done;
    if (bridged) {
        args[6]=JS_NewCFunction(ctx,cm_native_emit,"emitCellText",1);
        args[7]=JS_NewCFunction(ctx,cm_native_image,"emitCellImage",1);
        stack_getter=cm_stack_getter(ctx);
        if (JS_IsException(args[6]) || JS_IsException(args[7])) goto done;
    }
    promise = JS_Call(ctx, fn, JS_UNDEFINED, 8, args);
    if (JS_IsException(promise)) {
        if (rpc.active_interrupted) rpc.interrupted_exception=JS_GetException(ctx);
        goto done;
    }
    JSPromiseStateEnum state;
    while ((state = JS_PromiseState(ctx, promise)) == JS_PROMISE_PENDING) {
        JSContext *job_ctx;
        if (cm_expired(rt, &rpc))
            goto done;
        int ran = JS_ExecutePendingJob(rt, &job_ctx);
        if (ran < 0) {
            if (rpc.active_interrupted && job_ctx && JS_IsUndefined(rpc.interrupted_exception))
                rpc.interrupted_exception=JS_GetException(job_ctx);
            goto done;
        }
        if (ran == 0) {
            ran = cm_wait_work(ctx, &rpc);
            if (ran < 0)
                goto done;
            if (ran == 0) {
                failure = "{\"ok\":false,\"output\":\"\",\"writes\":{},\"error\":"
                          "\"unresolved_promise: no host work or pending jobs\"}";
                goto done;
            }
        }
    }
    if (state != JS_PROMISE_FULFILLED || cm_expired(rt, &rpc))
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
    if (ctx && rpc.active_interrupted) {
        free(packet);
        packet=cm_timeout_packet(ctx,stack_getter,rpc.interrupted_exception);
    }
    if (ctx) {
        for (size_t i = 0; i < CM_MAX_BRIDGE_CALLS; ++i) {
            if (!rpc.calls[i].active) continue;
            JS_FreeValue(ctx, rpc.calls[i].settle[0]);
            JS_FreeValue(ctx, rpc.calls[i].settle[1]);
        }
        cm_sleep_release(ctx);
        JS_FreeValue(ctx, result);
        JS_FreeValue(ctx, promise);
        JS_FreeValue(ctx,rpc.interrupted_exception);
        JS_FreeValue(ctx,stack_getter);
        JS_FreeValue(ctx, args[7]);
        JS_FreeValue(ctx, args[6]);
        JS_FreeValue(ctx, args[5]);
        JS_FreeValue(ctx, args[4]);
        JS_FreeValue(ctx, args[3]);
        JS_FreeValue(ctx, args[2]);
        JS_FreeValue(ctx, args[1]);
        JS_FreeValue(ctx, args[0]);
        JS_FreeValue(ctx, fn);
        JS_FreeContext(ctx);
    }
#ifdef __APPLE__
    while (cm_take_deferred(&rpc, NULL)) {}
#endif
    JS_FreeRuntime(rt);
    if (cm_expired(NULL, &rpc) && !rpc.active_interrupted) {
        free(packet);
        return strdup(CM_EVAL_ERROR("script timed out"));
    }
    if (rpc.broken) {
        free(packet);
        return strdup(CM_EVAL_ERROR("code tool transport failed"));
    }
    return packet ? packet : strdup(failure);
}
