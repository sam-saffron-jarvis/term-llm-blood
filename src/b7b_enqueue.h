#pragma once
#include "js.h"

/* Private B7a scheduler store opener. Only its owning process holds the lock. */
sqlite3 *js_open_store(const char *leaf, int (*recover)(sqlite3 *));

/* Only reachable over the installed-profile scheduler socket, not js_dispatch. */
sqlite3 *b7b_open(const char *file, const char *parent, const char *workspace);
json_t *b7b_dispatch(sqlite3 *, json_t *, int *);
int b7b_launch_allowed(sqlite3 *, json_t *job, const char *cfg);

/* Full native run document, pinned by its owned job or run ID. */
json_t *b7b_owned_run(sqlite3 *, const char *session, const char *agent, const char *id, int *error);
