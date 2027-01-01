#pragma once
#include "internal/codemode/modules.h"
#include "vendor/quickjs/quickjs.h"

struct cm_module_transport {
    void *data;
    size_t (*exchange)(void *data, const char *packet, size_t len, char *reply);
};

char *cm_module_normalize(JSContext *ctx, const char *base, const char *spec, void *transport);
JSModuleDef *cm_module_load(JSContext *ctx, const char *name, void *transport);
