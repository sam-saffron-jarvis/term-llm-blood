#pragma once
#include <jansson.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
// All parameters borrowed. Return owned values, or NULL on error. Errors
// static and safe for display, no provider response or private config data.
const char *guardian_mode(json_t *root,const char *surface,const char *cli,bool resume,const char **err);
json_t *guardian_target(json_t *root,const char **err);
char *guardian_policy(const char *path,const char **err);
char *guardian_transcript(json_t *messages,const char **err);
json_t *guardian_action(const char *name,json_t *args,const char **err);
char *guardian_prompt(const char *transcript,json_t *action);
char *guardian_body(const char *model, const char *policy, const char *prompt);
int guardian_compat_body(json_t *body);
const char *guardian_trim_space(const char *text, size_t *length);
char *guardian_prompt_json(json_t *value, size_t flags, size_t limit);
int guardian_decision(const char *content,json_t **decision);
void guardian_snapshot(json_t *root);
char *guardian_control(const char *op,json_t *req,const char **err);
void guardian_abort(void);
bool guardian_unattended(const char *name);
char *guardian_log(const char *configured,const char *fields);
const char *guardian_push(json_t *root,const char *name,const char *model,const char *path);
void guardian_pop(void);
json_t *guardian_take(json_t *req,const char **err);
void guardian_close(void);
