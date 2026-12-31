#pragma once
#include "js.h"

/* Private scheduler RPC: one read-only snapshot of at most eight exact IDs. */
json_t *b7b_wait_snapshot(sqlite3 *, json_t *, int *);
