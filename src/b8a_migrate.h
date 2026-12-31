#pragma once
#include <stddef.h>
#include <sqlite3.h>

/* SQLite result codes; all schema names and SQL fragments are compiled in. */
int b8a_exec(sqlite3 *, const char *sql);
int b8a_has_table(sqlite3 *, const char *table, int *out);
int b8a_has_column(sqlite3 *, const char *table, const char *column, int *out);
int b8a_add_column(sqlite3 *, const char *table, const char *column, const char *definition);

/* Target versions, inclusive: 01–16, 17–29, 30–41, 42–52, 53–63, 64–72, 73–79, 80–87. */
int b8a_s01(sqlite3 *, int step);
int b8a_s17(sqlite3 *, int step);
int b8a_s30(sqlite3 *, int step);
int b8a_s42(sqlite3 *, int step);
int b8a_s53(sqlite3 *, int step);
int b8a_s64(sqlite3 *, int step);
int b8a_s73(sqlite3 *, int step);
int b8a_s80(sqlite3 *, int step);
int b8a_message_count_v27(sqlite3 *);
int b8a_change_log_v52(sqlite3 *);
int b8a_rush_v57(sqlite3 *);
int b8a_usage_v58(sqlite3 *);

/* Plain Go session DB only, on an unpublished private copy. */
int b8a_migrate(sqlite3 *);
