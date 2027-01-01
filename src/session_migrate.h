#pragma once
#include <stddef.h>
#include <sqlite3.h>

/* SQLite result codes; all schema names and SQL fragments are compiled in. */
int migration_exec(sqlite3 *, const char *sql);
int migration_has_table(sqlite3 *, const char *table, int *out);
int migration_has_column(sqlite3 *, const char *table, const char *column, int *out);
int migration_add_column(sqlite3 *, const char *table, const char *column, const char *definition);

/* Target versions, inclusive: 01–16, 17–29, 30–41, 42–52, 53–63, 64–72, 73–79, 80–87. */
int session_migrate_settings(sqlite3 *, int step);
int session_migrate_messages(sqlite3 *, int step);
int session_migrate_history(sqlite3 *, int step);
int session_migrate_sync(sqlite3 *, int step);
int session_migrate_activity(sqlite3 *, int step);
int session_migrate_notifications(sqlite3 *, int step);
int session_migrate_search(sqlite3 *, int step);
int session_migrate_usage(sqlite3 *, int step);
int session_schema_message_count_v27(sqlite3 *);
int session_schema_change_log_v52(sqlite3 *);
int session_schema_rush_v57(sqlite3 *);
int session_schema_usage_v58(sqlite3 *);

/* Plain Go session DB only, on an unpublished private copy. */
int session_migrate(sqlite3 *);
