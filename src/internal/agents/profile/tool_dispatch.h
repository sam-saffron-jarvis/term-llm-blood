#pragma once
#include <stdbool.h>
#include <jansson.h>

// The roster is private native state; only schemas enter provider definitions.
bool profile_host_open(json_t *grant, const json_t *builtin_catalog, int mode, const char **err);
void profile_host_close(void);
void profile_host_forget(void);
bool profile_host_has(const char *name);
bool profile_host_add(const char *name, json_t *defs, json_t *enabled);
bool profile_host_all_added(void);
char *profile_host_call(const char *op, const char *name, const json_t *args,
                    int mode, bool reviewed, const char **err);
