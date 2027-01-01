#pragma once
#include <sqlite3.h>
#include "internal/app/proxy/legacyconfig/migrate_config.h"

/* Go-compatible field matching against a fixed ASCII name. */
int migration_equal_fold(const char *value, const char *ascii);

/* SQLite result codes. Each step runs within the dispatcher's transaction;
 * the steps must not commit, roll back or set the database version. */
int proxy_migrate_accounts(sqlite3 *, int step); /* 2–8 */
int proxy_migrate_usage(sqlite3 *, int step); /* 10, 12–17 */

/* Proxy v1–17 only, on an unpublished, independently validated copy. */
int proxy_migrate(sqlite3 *);
