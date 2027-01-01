#ifndef TERM_SESSION_DB_H
#define TERM_SESSION_DB_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include <jansson.h>
#include <sqlite3.h>

#define SESSION_APPLICATION_ID 0x424C4453
#define SESSION_SCHEMA_VERSION 1
#define SESSION_NAMED_SCHEMA_VERSION 2
#define SESSION_MAX_NAME 256
#define SESSION_MAX_FILE_BYTES (256LL * 1024 * 1024)

/* SQLite stores these declarations (without the trailing semicolon) verbatim. */
#define SESSION_TABLE_SESSIONS \
    "CREATE TABLE blood_sessions(number INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, " \
    "mode TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, " \
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
#define SESSION_TABLE_TURNS \
    "CREATE TABLE blood_turns(session_number INTEGER NOT NULL REFERENCES blood_sessions(number), " \
    "seq INTEGER NOT NULL, model TEXT NOT NULL, user_text TEXT NOT NULL, " \
    "assistant_text TEXT NOT NULL, tools_json TEXT NOT NULL, PRIMARY KEY(session_number,seq))"
#define SESSION_TABLE_NAMES \
    "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY REFERENCES blood_sessions(number), " \
    "name TEXT NOT NULL)"

#define SESSION_ERR_UNAVAILABLE "session storage unavailable"
#define SESSION_ERR_NOT_FOUND "session not found"
#define SESSION_ERR_AMBIGUOUS "ambiguous session selector"
#define SESSION_ERR_TOO_LARGE "session result too large"

/* Prepare returns a heap absolute path on success, 1 if missing, -1 if rejected. */
int session_prepare(const char *path, bool create, char **absolute, bool *created,
                    const char **err);
/* Helpers run inside the broker's transaction and return a new JSON reference. */
struct stat;
int journal_append_lock(sqlite3 *db, bool go, char *path, const struct stat *identity, json_t *in);
json_t *session_write(sqlite3 *db, json_t *in, const char **err);
json_t *session_reserve_write(sqlite3 *db, json_t *in, const char **err);
json_t *session_branch_write(sqlite3 *db, json_t *in, const char **err);
json_t *session_rename_write(sqlite3 *db, json_t *in, const char **err);
bool session_name_valid(const char *name, size_t n);
json_t *session_read(sqlite3 *db, const char *op, json_t *in, size_t budget,
                      const char **err, bool named);
json_t *session_inspect_go(sqlite3 *db, const char *op, json_t *in, size_t budget,
                           const char **err);
uint64_t term_session_db(const uint8_t *op, size_t op_n, const uint8_t *path,
                         size_t path_n, const uint8_t *payload, size_t payload_n,
                         uint8_t *out, size_t cap);

#endif
