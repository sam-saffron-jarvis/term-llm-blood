#pragma once
#include <jansson.h>
#include <sqlite3.h>
#include <stdint.h>
#include <time.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>
void js_now(time_t, char[32]);
const char *js_text(json_t *, const char *);
int js_id(const char *, char[40]);
int js_put(sqlite3 *, const char *, json_t *, time_t);
int js_cron(const char *, const char *, time_t, time_t *);
int js_zone(const char *);
int js_once(const char *, time_t *);
json_t *js_list(sqlite3 *, const char *, const char *, json_t *);
json_t *js_summary(json_t *);
int js_event(sqlite3 *, const char *, const char *, const char *);
int js_recover(sqlite3 *);
json_t *js_queue(sqlite3 *, json_t *, const char *, time_t);
json_t *js_merge(json_t *, json_t *);
int js_finish(sqlite3 *, json_t *, const char *, int, const char *, const char *, int, int);
int js_sql(sqlite3 *, const char *);
sqlite3 *js_open(void);
json_t *js_one(sqlite3 *, const char *, const char *);
int js_due(sqlite3 *, int);
json_t *js_dispatch(sqlite3 *, json_t *, int *);
