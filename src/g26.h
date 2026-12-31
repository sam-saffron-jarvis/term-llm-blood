#pragma once
#include <jansson.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
// All parameters borrowed. Return owned values, or NULL on error. Errors
// static and safe for display, no provider response or private config data.
const char *g26_mode(json_t *root,const char *surface,const char *cli,bool resume,const char **err);
json_t *g26_target(json_t *root,const char **err);
char *g26_policy(const char *path,const char **err);
char *g26_transcript(json_t *messages,const char **err);
json_t *g26_action(const char *name,json_t *args,const char **err);
char *g26_prompt(const char *transcript,json_t *action);
char *g26_body(const char *model,const char *policy,const char *prompt);
int g26_decision(const char *content,json_t **decision);
void g26_snapshot(json_t *root);
char *g26_control(const char *op,json_t *req,const char **err);
void g26_abort(void);
const char *g26_push(json_t *root,const char *name,const char *model,const char *path);
void g26_pop(void);
json_t *g26_take(json_t *req,const char **err);
void g26_close(void);
