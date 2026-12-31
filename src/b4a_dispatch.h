#pragma once
#include <stdbool.h>
#include <jansson.h>

// The roster is private native state; only schemas enter provider definitions.
bool b4a_host_open(json_t *grant, const json_t *builtin_catalog, int mode, const char **err);
void b4a_host_close(void);
void b4a_host_forget(void);
bool b4a_host_has(const char *name);
bool b4a_host_add(const char *name, json_t *defs, json_t *enabled);
bool b4a_host_all_added(void);
char *b4a_host_call(const char *op, const char *name, const json_t *args,
                    int mode, bool reviewed, const char **err);
