#include "internal/codemode/module_worker.h"

#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

static size_t exchange(struct cm_module_transport *transport, json_t *request, char *out) {
    char wire[CM_MODULE_REQUEST];
    wire[0] = 'M';
    size_t n = request ? json_dumpb(request, wire + 1, sizeof wire - 1, JSON_COMPACT) : 0;
    json_decref(request);
    if (!n || n >= sizeof wire || !transport->exchange) return 0;
    return transport->exchange(transport->data, wire, n + 1, out);
}

static void module_error(JSContext *ctx, const char *reply, size_t n, const char *fallback) {
    // The pinned Go guest rejects with the broker's string, not Error(...).
    JS_Throw(ctx, n > 1 && reply[0] == '-' ? JS_NewStringLen(ctx, reply + 1, n - 1) : JS_NewString(ctx, fallback));
}

char *cm_module_normalize(JSContext *ctx, const char *base, const char *spec, void *opaque) {
    struct cm_module_transport *transport = opaque;
    if (!transport || !transport->exchange) {
        const char prefix[] = "module not admitted: ";
        size_t n = strlen(spec);
        if (n >= CM_MODULE_REQUEST) n = CM_MODULE_REQUEST - 1;
        char message[sizeof prefix + CM_MODULE_REQUEST];
        memcpy(message, prefix, sizeof prefix - 1);
        memcpy(message + sizeof prefix - 1, spec, n);
        JS_Throw(ctx, JS_NewStringLen(ctx, message, sizeof prefix - 1 + n));
        return NULL;
    }
    char reply[CM_MODULE_CHUNK];
    size_t n = exchange(transport, json_pack("{s:s,s:s}", "base", base, "name", spec), reply);
    if (n <= 1 || n > sizeof reply || reply[0] != '+' || memchr(reply + 1, 0, n - 1)) {
        module_error(ctx, reply, n <= sizeof reply ? n : 0, "code module transport failed");
        return NULL;
    }
    char *name = js_malloc(ctx, n);
    if (name) {
        memcpy(name, reply + 1, n - 1);
        name[n - 1] = '\0';
    }
    return name;
}

JSModuleDef *cm_module_load(JSContext *ctx, const char *name, void *opaque) {
    struct cm_module_transport *transport = opaque;
    if (!transport || !transport->exchange) {
        module_error(ctx, NULL, 0, "code module transport unavailable");
        return NULL;
    }
    char *reply = js_malloc(ctx, CM_MODULE_CHUNK);
    if (!reply) return NULL;
    size_t used = 0;
    char *source = NULL;
    bool done = false;
    for (;;) {
        size_t n = exchange(transport, json_pack("{s:s,s:I}", "name", name, "offset", (json_int_t)used), reply);
        if (!n || n > CM_MODULE_CHUNK || (reply[0] != '=' && reply[0] != '~') ||
            n - 1 > CM_MODULE_BYTES - used || (reply[0] == '~' && n != CM_MODULE_CHUNK)) {
            module_error(ctx, reply, n <= CM_MODULE_CHUNK ? n : 0, "code module transport failed");
            break;
        }
        // Charge temporary source buffers to the same QuickJS memory limit.
        char *next = js_realloc(ctx, source, used + n);
        if (!next) break;
        source = next;
        memcpy(source + used, reply + 1, n - 1);
        used += n - 1;
        if (reply[0] == '=') { done = true; break; }
    }
    js_free(ctx, reply);
    JSModuleDef *module = NULL;
    if (done) {
        source[used] = '\0'; // lexer reads a sentinel even with an explicit length
        JSValue compiled = JS_Eval(ctx, source, used, name, JS_EVAL_TYPE_MODULE | JS_EVAL_FLAG_COMPILE_ONLY);
        if (!JS_IsException(compiled)) {
            module = JS_VALUE_GET_PTR(compiled);
            JS_FreeValue(ctx, compiled);
        }
    }
    js_free(ctx, source);
    return module;
}
