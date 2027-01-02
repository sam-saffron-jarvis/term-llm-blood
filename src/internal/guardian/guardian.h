#pragma once
#include <jansson.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
// External C prototypes for llm/factory/host.c and tools/host.c.
// All parameters borrowed. Return owned values, or NULL on error. Errors
// are static and safe for display, no provider response or private config data.
int guardian_compat_body(json_t *body);
void guardian_snapshot(json_t *root);
char *guardian_control(const char *op, json_t *req, const char **err);
void guardian_abort(void);
bool guardian_unattended(const char *name);
const char *guardian_push(json_t *root, const char *name, const char *model, const char *path);
void guardian_pop(void);
json_t *guardian_take(json_t *req, const char **err);
void guardian_close(void);
