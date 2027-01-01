#pragma once
#include "internal/sqliteutil/store.h"
#include <ctype.h>
#include <limits.h>
#include <math.h>
typedef struct {
    sqlite3 *db;
    const char *agent, *arg, *content, *source, *filter, *compact, *category, *trigger, *now, *op;
    int limit, touch, decay, freshness, preview, remove, dry, as_json, no_path, tokens;
    double half, confidence, min_conf;
    long long since;
} Mem;
// query helpers: ?1.. positional parameters in order. fmt chars s=const char*, i=int, l=long long,
// d=double, no separators. '' for none.
json_t *mm_rows(Mem *m, const char *sql, const char *fmt,
                ...);                                      // owned array of objects; NULL on error
int mm_run(Mem *m, const char *sql, const char *fmt, ...); // 0 success, -1 error
const char *mm_s(json_t *obj, const char *key);            // borrowed, "" absent
json_t *mm_get(Mem *m); // owned fragment fields exact DB names incl rowid, NULL missing/ambiguous
char *mm_query(const char *input);    // malloc FTS query or NULL
int mm_safe(const char *path);        // 1 safe
int mm_drop(Mem *m, json_t *row);     // 0 success, -1 error
int mm_touch(Mem *m, const char *id); // 0 success
json_t *mm_add(Mem *);
json_t *mm_update(Mem *);
json_t *mm_list(Mem *);
json_t *mm_sources(Mem *);
json_t *mm_search(Mem *);
json_t *mm_gc(Mem *);
json_t *mm_status(Mem *);
json_t *mm_iadd(Mem *);
json_t *mm_iupdate(Mem *);
json_t *mm_idelete(Mem *);
json_t *mm_ireinforce(Mem *);
json_t *mm_ilist(Mem *);
json_t *mm_iexpand(Mem *);
json_t *mm_idecay(Mem *);
json_t *mm_igc(Mem *);
int mm_idrop(Mem *, long long);
int mm_duration(const char *, long long *);
int mm_render(Mem *, json_t *);
