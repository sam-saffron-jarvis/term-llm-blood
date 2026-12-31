#pragma once
#include <sqlite3.h>
#include "b8b_v09.h"

/* Go-compatible field matching against a fixed ASCII name. */
int b8b_folded_ascii(const char *value, const char *ascii);

/* SQLite result codes. Each step runs within the dispatcher's transaction;
 * the steps must not commit, roll back or set the database version. */
int b8b_v02(sqlite3 *, int step); /* 2–8 */
int b8b_v10(sqlite3 *, int step); /* 10, 12–17 */

/* Proxy v1–17 only, on an unpublished, independently validated copy. */
int b8b_migrate(sqlite3 *);
