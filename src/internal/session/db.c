#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "internal/session/db.h"
#include "internal/session/migrate/session_migrate.h"
#include "internal/sqliteutil/store.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SESSION_MAX_PATH 4096u
#define SESSION_MAX_PACKET (256u * 1024u)
#define SESSION_MAX_ROW (256u * 1024u * 1024u)
#define SESSION_STRINGIFY_(x) #x
#define SESSION_STRINGIFY(x) SESSION_STRINGIFY_(x)

enum session_op_kind { SESSION_READ, SESSION_INSPECT, SESSION_SAVE, SESSION_BRANCH, SESSION_RENAME,
                       SESSION_RESERVE, SESSION_APPEND, SESSION_CONTINUITY_BRANCH,
                       SESSION_AGENT_READ, SESSION_AGENT_WRITE, SESSION_RECALL,
                       SESSION_GOAL_READ, SESSION_GOAL_WRITE, SESSION_SHARE_READ, SESSION_SHARE_WRITE,
                       SESSION_BRANCH_PATHS, SESSION_WORKTREE_READ, SESSION_WORKTREE_WRITE,
                       SESSION_UNSENT_READ, SESSION_UNSENT_WRITE };

#define SHARE_CAP 8192u
#define SHARE_TABLE "CREATE TABLE blood_session_shares(" \
    "number INTEGER PRIMARY KEY REFERENCES blood_sessions(number) ON DELETE CASCADE,share TEXT NOT NULL) WITHOUT ROWID"

#define BRANCH_TABLE "CREATE TABLE blood_session_branches(" \
    "child_session_id TEXT PRIMARY KEY REFERENCES blood_sessions(id)," \
    "parent_session_id TEXT NOT NULL REFERENCES blood_sessions(id),fork_after_sequence INTEGER NOT NULL) WITHOUT ROWID"

#define WORKTREE_TABLE "CREATE TABLE blood_session_worktrees(" \
    "number INTEGER PRIMARY KEY REFERENCES blood_sessions(number) ON DELETE CASCADE," \
    "cwd TEXT NOT NULL,worktree_dir TEXT NOT NULL) WITHOUT ROWID"

struct session_op {
    const char *name;
    size_t reply_cap; /* Includes the status byte. */
    enum session_op_kind kind;
};

static const struct session_op operations[] = {
    {"save", 4u * 1024u, SESSION_SAVE},
    {"continuity_reserve", 4u * 1024u, SESSION_RESERVE},
    {"continuity_append", 4u * 1024u, SESSION_APPEND},
    {"continuity_branch", 4u * 1024u, SESSION_CONTINUITY_BRANCH},
    {"continuity_show", 8u * 1024u * 1024u, SESSION_READ},
    {"branch", 4u * 1024u, SESSION_BRANCH},
    {"branch_paths", 128u * 1024u, SESSION_BRANCH_PATHS},
    {"worktree_get", 64u * 1024u, SESSION_WORKTREE_READ},
    {"worktree_in_use", 8u * 1024u * 1024u, SESSION_WORKTREE_READ},
    {"worktree_set", 4u * 1024u, SESSION_WORKTREE_WRITE},
    {"share_get", 16u * 1024u, SESSION_SHARE_READ},
    {"share_set", 4u * 1024u, SESSION_SHARE_WRITE},
    {"unsent_list", 8u * 1024u * 1024u, SESSION_UNSENT_READ},
    {"unsent_put", 4u * 1024u, SESSION_UNSENT_WRITE},
    {"unsent_delete", 4u * 1024u, SESSION_UNSENT_WRITE},
    {"goal_get", 128u * 1024u, SESSION_GOAL_READ},
    {"goal_set", 4u * 1024u, SESSION_GOAL_WRITE},
    {"rename", 4u * 1024u, SESSION_RENAME},
    {"list", 1024u * 1024u, SESSION_READ},
    {"show", 8u * 1024u * 1024u, SESSION_READ},
    {"recall_probe", 4096u, SESSION_RECALL},
    {"recall_rows", 8u * 1024u * 1024u, SESSION_RECALL},
    {"inspect_list", 1024u * 1024u, SESSION_INSPECT},
    {"inspect_show", 8u * 1024u * 1024u, SESSION_INSPECT},
    {"search", 256u * 1024u, SESSION_READ},
    {"agent_put", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_list", 8u * 1024u * 1024u, SESSION_AGENT_READ},
    {"agent_history", 8u * 1024u * 1024u, SESSION_AGENT_READ},
    {"agent_collect", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_notify", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_suppress", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_watch_list", 8u * 1024u * 1024u, SESSION_AGENT_READ},
    {"agent_watch_put", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_watch_retire", 4u * 1024u, SESSION_AGENT_WRITE},
    {"agent_wake_claim", 4u * 1024u, SESSION_AGENT_WRITE},
};

static bool sql(sqlite3 *db, const char *statement) {
    return sqlite3_exec(db, statement, NULL, NULL, NULL) == SQLITE_OK;
}

static int read_only_main_authorizer(void *ctx, int action, const char *arg1,
                                     const char *arg2, const char *db_name,
                                     const char *trigger) {
    (void)ctx;
    (void)arg1;
    (void)arg2;
    (void)trigger;
    switch (action) {
    case SQLITE_SELECT:
    case SQLITE_READ:
    case SQLITE_FUNCTION:
    case SQLITE_TRANSACTION:
    case SQLITE_SAVEPOINT:
    case SQLITE_RECURSIVE:
        return SQLITE_OK;
    case SQLITE_PRAGMA:
        /* Allow read-only pragmas and temp_store=MEMORY; block schema/write pragmas. */
        if (arg1 && (!sqlite3_stricmp(arg1, "temp_store") ||
                     !sqlite3_stricmp(arg1, "application_id") ||
                     !sqlite3_stricmp(arg1, "user_version") ||
                     !sqlite3_stricmp(arg1, "journal_mode") ||
                     !sqlite3_stricmp(arg1, "table_info") ||
                     !sqlite3_stricmp(arg1, "table_xinfo") ||
                     !sqlite3_stricmp(arg1, "index_list") ||
                     !sqlite3_stricmp(arg1, "index_xinfo") ||
                     !sqlite3_stricmp(arg1, "foreign_key_list") ||
                     !sqlite3_stricmp(arg1, "page_count") ||
                     !sqlite3_stricmp(arg1, "page_size") ||
                     !sqlite3_stricmp(arg1, "integrity_check") ||
                     !sqlite3_stricmp(arg1, "foreign_key_check") ||
                     !sqlite3_stricmp(arg1, "table_list")))
            return SQLITE_OK;
        return SQLITE_DENY;
    case SQLITE_CREATE_TEMP_TABLE:
    case SQLITE_CREATE_TEMP_VIEW:
    case SQLITE_CREATE_TEMP_INDEX:
    case SQLITE_DROP_TEMP_TABLE:
    case SQLITE_DROP_TEMP_VIEW:
    case SQLITE_DROP_TEMP_INDEX:
        return SQLITE_OK;
    case SQLITE_INSERT:
    case SQLITE_UPDATE:
    case SQLITE_DELETE:
    case SQLITE_REINDEX:
        return (db_name && !strcmp(db_name, "temp")) ? SQLITE_OK : SQLITE_DENY;
    default:
        return SQLITE_DENY;
    }
}

static bool has_wal_sidecar(const char *path) {
    char buf[SESSION_MAX_PATH + 16];
    struct stat st;
    if (strlen(path) > SESSION_MAX_PATH) return false;
    snprintf(buf, sizeof buf, "%s-wal", path);
    if (lstat(buf, &st) == 0) return true;
    snprintf(buf, sizeof buf, "%s-shm", path);
    if (lstat(buf, &st) == 0) return true;
    return false;
}

static bool open_db(const char *path, bool write, sqlite3 **db) {
    int flags = SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_PRIVATECACHE;
    int ro_fallback = 0;
    bool use_immutable = !write && !has_wal_sidecar(path);
    if (use_immutable) {
        /* Checkpointed snapshot with no -wal/-shm sidecars: open immutable so
         * reading never creates -wal/-shm sidecars on disk. */
        if (strlen(path) > SESSION_MAX_PATH) return false;
        char uri[SESSION_MAX_PATH * 3 + 64];
        char *to = uri;
        memcpy(to, "file:", 5);
        to += 5;
        for (const unsigned char *ch = (const unsigned char *)path; *ch; ch++) {
            if (*ch == '%' || *ch == '?' || *ch == '#') {
                static const char hex[] = "0123456789ABCDEF";
                *to++ = '%';
                *to++ = hex[*ch >> 4];
                *to++ = hex[*ch & 15];
            } else {
                *to++ = (char)*ch;
            }
        }
        strcpy(to, "?mode=ro&immutable=1");
        if (sqlite3_open_v2(uri, db, flags | SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, NULL) != SQLITE_OK)
            return false;
        ro_fallback = 1;
    } else {
        /* Live DB (write or active WAL with -wal/-shm present): open READWRITE
         * so SQLite reads live WAL frames cleanly, and enforce read_only_main_authorizer
         * on read operations so main is never modified. */
        if (sqlite3_open_v2(path, db, flags | SQLITE_OPEN_READWRITE, NULL) != SQLITE_OK) {
            if (*db) {
                sqlite3_close_v2(*db);
                *db = NULL;
            }
            if (write || sqlite3_open_v2(path, db, flags | SQLITE_OPEN_READONLY, NULL) != SQLITE_OK)
                return false;
            ro_fallback = 1;
        }
        if (!ro_fallback) {
            int persist_wal = 0;
            sqlite3_file_control(*db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist_wal);
        }
    }
    sqlite3_limit(*db, SQLITE_LIMIT_LENGTH, SESSION_MAX_ROW);
    int trusted = 1, foreign_keys = 0;
    bool ok = (write ? sqlite3_db_readonly(*db, "main") == 0 : true) &&
              sqlite3_busy_timeout(*db, 5000) == SQLITE_OK &&
              db_extensions_off(*db) &&
              sqlite3_db_config(*db, SQLITE_DBCONFIG_TRUSTED_SCHEMA, 0, &trusted) == SQLITE_OK &&
              !trusted &&
              sqlite3_db_config(*db, SQLITE_DBCONFIG_ENABLE_FKEY, 1, &foreign_keys) == SQLITE_OK &&
              foreign_keys && sql(*db, "PRAGMA temp_store=MEMORY");
    if (ok && !write && !ro_fallback)
        ok = sqlite3_set_authorizer(*db, read_only_main_authorizer, NULL) == SQLITE_OK;
    return ok;
}

static bool private_identity(const char *path, struct stat *st) {
    return lstat(path, st) == 0 && S_ISREG(st->st_mode) &&
           st->st_uid == geteuid() && st->st_nlink == 1 && !(st->st_mode & (07777 & ~0644)) &&
           st->st_size <= SESSION_MAX_FILE_BYTES;
}

static void ensure_go_wal(sqlite3 *db) {
    int persist = 0;
    sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist);
    sqlite3_stmt *st = NULL;
    bool is_wal = false;
    if (sqlite3_prepare_v2(db, "PRAGMA main.journal_mode", -1, &st, NULL) == SQLITE_OK &&
        sqlite3_step(st) == SQLITE_ROW) {
        const char *mode = (const char *)sqlite3_column_text(st, 0);
        is_wal = mode && sqlite3_stricmp(mode, "wal") == 0;
    }
    sqlite3_finalize(st);
    if (!is_wal)
        sql(db, "PRAGMA main.journal_mode=WAL");
    sql(db, "PRAGMA main.synchronous=NORMAL");
}

static bool same_file(const char *path, const struct stat *expected) {
    struct stat st;
    return private_identity(path, &st) && st.st_dev == expected->st_dev && st.st_ino == expected->st_ino;
}

static void close_db(sqlite3 *db) {
    if (db) {
        if (!sqlite3_get_autocommit(db)) sql(db, "ROLLBACK");
        sqlite3_close_v2(db);
    }
}

static bool maybe_migrate_go_sessions(const char *path, const struct stat *identity) {
    sqlite3 *mig = NULL;
    bool migrated = false;
    if (!same_file(path, identity) || !open_db(path, true, &mig) || !same_file(path, identity))
        goto done;
    if (db_num(mig, "PRAGMA main.application_id") == 0 &&
        db_num(mig, "PRAGMA main.user_version") == 0 &&
        db_table(mig, "sessions") == 1 && db_table(mig, "messages") == 1 &&
        db_current(mig, "sessions") != 0) {
        if (session_migrate(mig) == SQLITE_OK) {
            ensure_go_wal(mig);
            migrated = true;
        }
    }
done:
    close_db(mig);
    return migrated;
}

static bool column_is(sqlite3_stmt *st, int i, const char *expected) {
    if (!expected) return sqlite3_column_type(st, i) == SQLITE_NULL;
    if (sqlite3_column_type(st, i) != SQLITE_TEXT) return false;
    const unsigned char *text = sqlite3_column_text(st, i);
    size_t n = strlen(expected);
    return text && (size_t)sqlite3_column_bytes(st, i) == n &&
           memcmp(text, expected, n) == 0;
}

static bool pragma_int(sqlite3 *db, const char *pragma, sqlite3_int64 *value) {
    sqlite3_stmt *st = NULL;
    bool ok = sqlite3_prepare_v2(db, pragma, -1, &st, NULL) == SQLITE_OK &&
              sqlite3_step(st) == SQLITE_ROW &&
              sqlite3_column_type(st, 0) == SQLITE_INTEGER;
    if (ok) {
        *value = sqlite3_column_int64(st, 0);
        ok = sqlite3_step(st) == SQLITE_DONE;
    }
    return sqlite3_finalize(st) == SQLITE_OK && ok;
}

static bool bounded_file(sqlite3 *db) {
    sqlite3_stmt *st = NULL;
    bool ok = sqlite3_prepare_v2(db,
                  "SELECT page_count * page_size FROM pragma_page_count('main'),pragma_page_size('main')",
                  -1, &st, NULL) == SQLITE_OK && sqlite3_step(st) == SQLITE_ROW &&
              sqlite3_column_type(st, 0) == SQLITE_INTEGER &&
              sqlite3_column_int64(st, 0) <= SESSION_MAX_FILE_BYTES;
    return sqlite3_finalize(st) == SQLITE_OK && ok;
}

static bool rollback_mode(sqlite3 *db) {
    sqlite3_stmt *st = NULL;
    bool ok = sqlite3_prepare_v2(db, "PRAGMA main.journal_mode", -1, &st, NULL) == SQLITE_OK &&
              sqlite3_step(st) == SQLITE_ROW && column_is(st, 0, "delete") &&
              sqlite3_step(st) == SQLITE_DONE;
    return sqlite3_finalize(st) == SQLITE_OK && ok;
}

static bool canonical_schema(sqlite3 *db, bool named) {
    static const struct {
        const char *type, *name, *table, *ddl;
    } objects[] = {
        {"table", "blood_sessions", "blood_sessions", SESSION_TABLE_SESSIONS},
        {"table", "blood_turns", "blood_turns", SESSION_TABLE_TURNS},
        {"index", "sqlite_autoindex_blood_sessions_1", "blood_sessions", NULL},
        {"index", "sqlite_autoindex_blood_turns_1", "blood_turns", NULL},
        {"table", "blood_session_shares", "blood_session_shares", SHARE_TABLE},
        {"table", "blood_session_goals", "blood_session_goals", SESSION_TABLE_GOALS},
        {"table", "blood_session_branches", "blood_session_branches", BRANCH_TABLE},
        {"table", "blood_session_worktrees", "blood_session_worktrees", WORKTREE_TABLE},
        {"table", "blood_session_unsent", "blood_session_unsent", SESSION_TABLE_UNSENT},
        {"table", "blood_session_names", "blood_session_names", SESSION_TABLE_NAMES},
    };
    enum { capacity = sizeof(objects) / sizeof(objects[0]) };
    /* Supplemental tables are optional in both legacy layouts. */
    const unsigned count = named ? capacity : capacity - 1;
    const unsigned optional = ((1u << (capacity - 1)) - 1u) & ~15u;
    const unsigned required = ((1u << count) - 1u) & ~optional;
    sqlite3_stmt *st = NULL;
    bool ok = false;
    unsigned seen = 0;
    sqlite3_int64 roots[capacity] = {0};
    if (sqlite3_prepare_v2(db, "SELECT type,name,tbl_name,sql,rootpage FROM main.sqlite_schema",
                           -1, &st, NULL) != SQLITE_OK)
        goto done;
    int rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        unsigned i;
        for (i = 0; i < count; i++) {
            if (column_is(st, 0, objects[i].type) && column_is(st, 1, objects[i].name) &&
                column_is(st, 2, objects[i].table) && column_is(st, 3, objects[i].ddl))
                break;
        }
        if (i == count || (seen & (1u << i)) || sqlite3_column_type(st, 4) != SQLITE_INTEGER)
            goto done;
        sqlite3_int64 root = sqlite3_column_int64(st, 4);
        if (root <= 1) goto done;
        for (unsigned j = 0; j < count; j++) {
            if (roots[j] == root) goto done;
        }
        roots[i] = root;
        seen |= 1u << i;
    }
    ok = rc == SQLITE_DONE && (seen & ~optional) == required;
done:
    return sqlite3_finalize(st) == SQLITE_OK && ok;
}

static bool verify_store(sqlite3 *db, bool *named) {
    sqlite3_int64 application_id, version;
    if (!pragma_int(db, "PRAGMA main.application_id", &application_id) ||
        application_id != SESSION_APPLICATION_ID ||
        !pragma_int(db, "PRAGMA main.user_version", &version) ||
        (version != SESSION_SCHEMA_VERSION && version != SESSION_NAMED_SCHEMA_VERSION))
        return false;
    bool has_names = version == SESSION_NAMED_SCHEMA_VERSION;
    if (!rollback_mode(db) || !canonical_schema(db, has_names)) return false;
    *named = has_names;
    return true;
}

static bool init_store(sqlite3 *db) {
    return sql(db, SESSION_TABLE_SESSIONS ";" SESSION_TABLE_TURNS ";"
                   "PRAGMA main.application_id=" SESSION_STRINGIFY(SESSION_APPLICATION_ID) ";"
                   "PRAGMA main.user_version=" SESSION_STRINGIFY(SESSION_SCHEMA_VERSION));
}

static bool enable_names(sqlite3 *db) {
    return sql(db, SESSION_TABLE_NAMES ";"
                   "PRAGMA main.user_version=" SESSION_STRINGIFY(SESSION_NAMED_SCHEMA_VERSION));
}

static const struct session_op *find_op(const uint8_t *name, size_t n) {
    if (name) {
        for (size_t i = 0; i < sizeof(operations) / sizeof(operations[0]); i++) {
            if (n == strlen(operations[i].name) && memcmp(name, operations[i].name, n) == 0)
                return &operations[i];
        }
    }
    return NULL;
}

/* Fixed request objects, with at most one nested array (save's tools). */
static bool bounded_request(const uint8_t *bytes, size_t n, size_t cap, unsigned max_depth) {
    if (!bytes || !n || n > cap) return false;
    unsigned depth = 0;
    bool quoted = false, escaped = false;
    for (size_t i = 0; i < n; i++) {
        uint8_t ch = bytes[i];
        if (!ch) return false;
        if (quoted) {
            if (escaped) escaped = false;
            else if (ch == '\\') escaped = true;
            else if (ch == '"') quoted = false;
        } else if (ch == '"') {
            quoted = true;
        } else if (ch == '{' || ch == '[') {
            if (++depth > max_depth) return false;
        } else if (ch == '}' || ch == ']') {
            if (!depth) return false;
            depth--;
        }
    }
    return !quoted && depth == 0;
}

struct reply_buffer {
    uint8_t *out;
    size_t cap, used;
};

static int append_reply(const char *bytes, size_t n, void *data) {
    struct reply_buffer *reply = data;
    if (n > reply->cap - reply->used) return -1;
    memcpy(reply->out + reply->used, bytes, n);
    reply->used += n;
    return 0;
}

static uint64_t error_reply(uint8_t *out, size_t cap, const char *err) {
    static const char *const allowed[] = {
        SESSION_ERR_NOT_FOUND, SESSION_ERR_AMBIGUOUS, SESSION_ERR_TOO_LARGE,
        "invalid session save", "cannot save session",
        "invalid session branch", "cannot branch session",
    };
    const char *message = SESSION_ERR_UNAVAILABLE;
    if (err) {
        for (size_t i = 0; i < sizeof(allowed) / sizeof(allowed[0]); i++) {
            if (strcmp(err, allowed[i]) == 0) {
                message = allowed[i];
                break;
            }
        }
    }
    size_t n = strlen(message);
    if (n >= cap) return 0;
    out[0] = '-';
    memcpy(out + 1, message, n);
    return n + 1;
}

// An interrupted first turn is selectable only when there is a companion
// leaf to validate. If present but unsafe or corrupted, cold resume must fail
// closed rather than silently replace it with another conversation.
static void continuity_present(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    (void)argc;
    const char *id = (const char *)sqlite3_value_text(args[0]);
    if (!id || sqlite3_value_bytes(args[0]) != 32 || strlen(id) != 32) {
        sqlite3_result_int(ctx, 0);
        return;
    }
    for (int i = 0; i < 32; ++i) {
        if ((i == 8 || i == 15) ? id[i] != '-' : !strchr(i < 16 ? "0123456789" : "0123456789abcdef", id[i])) {
            sqlite3_result_int(ctx, 0);
            return;
        }
    }
    char *leaf = sqlite3_mprintf("%s.b5a-%s.json", (const char *)sqlite3_user_data(ctx), id);
    if (!leaf) {
        sqlite3_result_error_nomem(ctx);
        return;
    }
    struct stat st;
    bool exists = lstat(leaf, &st) == 0 || (errno != ENOENT && errno != ENAMETOOLONG);
    sqlite3_free(leaf);
    sqlite3_result_int(ctx, exists);
}

static bool valid_agent(json_t *value) {
    if (!json_is_string(value) || json_string_length(value) > 255) return false;
    const char *agent = json_string_value(value);
    return strlen(agent) == json_string_length(value) && !strpbrk(agent, "/\\") &&
        strcmp(agent, ".") && strcmp(agent, "..");
}

static bool branch_owner_matches(sqlite3 *db, json_t *in) {
    const char *id = json_string_value(json_object_get(in, "source_id"));
    const char *agent = json_string_value(json_object_get(in, "agent"));
    sqlite3_stmt *stmt = NULL;
    bool ok = id && agent && sqlite3_prepare_v2(db,
        "SELECT 1 FROM main.sessions WHERE id=?1 AND mode='chat' AND coalesce(agent,'')=?2",
        -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, agent, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_ROW && sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static bool branch_table_exists(sqlite3 *db) {
    return sqlite3_table_column_metadata(db, "main", "blood_session_branches", "child_session_id",
                                         NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
}

/* Store the edge in the same transaction as the copied turns and child row. */
static bool branch_record(sqlite3 *db, json_t *in, json_t *reply, bool go) {
    const char *child = json_string_value(json_object_get(reply, "id"));
    const char *parent = json_string_value(json_object_get(in, "source_id"));
    sqlite3_int64 through = json_integer_value(json_object_get(in, "through"));
    if (!child || !parent || through < 0 ||
        (!go && !branch_table_exists(db) && !sql(db, BRANCH_TABLE))) return false;
    const char *statement = !go ?
        "INSERT INTO main.blood_session_branches VALUES(?1,?2,?3)" : through == 0 ?
        "INSERT INTO main.session_branches(child_session_id,parent_session_id,fork_after_sequence) VALUES(?1,?2,-1)" :
        "INSERT INTO main.session_branches(child_session_id,parent_session_id,fork_after_message_id,fork_after_sequence) "
        "SELECT ?1,?2,m.id,m.sequence FROM main.messages m WHERE m.session_id=?2 AND m.role='assistant' "
        "ORDER BY m.sequence LIMIT 1 OFFSET ?3-1";
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, statement, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, child, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, parent, -1, SQLITE_STATIC) == SQLITE_OK &&
        ((go && through == 0) || sqlite3_bind_int64(stmt, 3, through) == SQLITE_OK) &&
        sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 1;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

#define BRANCH_WALK(table) \
    "WITH RECURSIVE paths(id) AS (VALUES(?1) UNION " \
    "SELECT b.parent_session_id FROM paths p JOIN main." table " b ON b.child_session_id=p.id UNION " \
    "SELECT b.child_session_id FROM paths p JOIN main." table " b ON b.parent_session_id=p.id LIMIT 101) "
#define BRANCH_LABEL(sql) "substr(coalesce(" sql ",'Untitled'),1,150)"
#define LEGACY_BRANCH_ROWS(sql) \
    "SELECT s.id,s.number," BRANCH_LABEL(sql) ",coalesce(e.parent_session_id,'')," \
    "coalesce(e.fork_after_sequence,0) FROM paths p JOIN main.blood_sessions s ON s.id=p.id " \
    "LEFT JOIN main.blood_session_branches e ON e.child_session_id=s.id "

static json_t *branch_paths(sqlite3 *db, json_t *in, bool go, bool named) {
    const char *id = json_string_value(json_object_get(in, "id"));
    if (!id || strlen(id) != 32 || json_object_size(in) != 1) return NULL;
    const char *statement;
    if (go) {
        statement = BRANCH_WALK("session_branches")
            "SELECT s.id,s.number," BRANCH_LABEL("nullif(s.name,''),nullif(s.generated_short_title,''),nullif(s.summary,'')")
            ",coalesce(e.parent_session_id,''),coalesce(e.fork_after_sequence+1,0) "
            "FROM paths p JOIN main.sessions s ON s.id=p.id "
            "LEFT JOIN main.session_branches e ON e.child_session_id=s.id "
            "WHERE s.mode='chat' ORDER BY s.number";
    } else if (!branch_table_exists(db)) {
        return json_array();
    } else if (named) {
        statement = BRANCH_WALK("blood_session_branches") LEGACY_BRANCH_ROWS("nullif(n.name,'')")
            "LEFT JOIN main.blood_session_names n ON n.number=s.number WHERE s.mode='chat' ORDER BY s.number";
    } else {
        statement = BRANCH_WALK("blood_session_branches") LEGACY_BRANCH_ROWS("NULL")
            "WHERE s.mode='chat' ORDER BY s.number";
    }
    sqlite3_stmt *stmt = NULL;
    json_t *rows = json_array();
    bool ok = rows && sqlite3_prepare_v2(db, statement, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK;
    int rc = SQLITE_ERROR;
    while (ok && (rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *node = (const char *)sqlite3_column_text(stmt, 0);
        const char *title = (const char *)sqlite3_column_text(stmt, 2);
        const char *parent = (const char *)sqlite3_column_text(stmt, 3);
        json_t *value = node && title && parent && json_array_size(rows) < 100 ?
            json_pack("{s:s,s:I,s:s,s:s,s:b}", "id", node, "number", (json_int_t)sqlite3_column_int64(stmt, 1),
                "title", title, "parent", parent, "empty_anchor", sqlite3_column_int64(stmt, 4) == 0) : NULL;
        ok = value && json_array_append_new(rows, value) == 0;
    }
    ok = sqlite3_finalize(stmt) == SQLITE_OK && ok && rc == SQLITE_DONE;
    if (!ok) { json_decref(rows); return NULL; }
    return rows;
}

static const char *share_string(json_t *record, const char *key, size_t cap) {
    json_t *value = json_object_get(record, key);
    const char *text = json_string_value(value);
    return text && json_string_length(value) <= cap && strlen(text) == json_string_length(value) ? text : NULL;
}

static bool share_table_exists(sqlite3 *db) {
    return sqlite3_table_column_metadata(db, "main", "blood_session_shares", "share",
                                         NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
}

static json_t *session_share_read(sqlite3 *db, json_t *in, bool go) {
    const char *id = share_string(in, "id", 128);
    if (!id || !*id) return NULL;
    const char *sql = go ? "SELECT share FROM main.sessions WHERE id=?1 AND mode='chat'" :
        (share_table_exists(db) ? "SELECT x.share FROM main.blood_sessions s "
         "LEFT JOIN main.blood_session_shares x USING(number) WHERE s.id=?1 AND s.mode='chat'" :
         "SELECT NULL FROM main.blood_sessions WHERE id=?1 AND mode='chat'");
    sqlite3_stmt *stmt = NULL;
    json_t *result = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_ROW) {
        const char *value = (const char *)sqlite3_column_text(stmt, 0);
        size_t len = (size_t)sqlite3_column_bytes(stmt, 0);
        if (len <= SHARE_CAP && (!value || !memchr(value, '\0', len)))
            result = json_pack("{s:s}", "share", value ? value : "");
    }
    if (sqlite3_finalize(stmt) == SQLITE_OK) return result;
    json_decref(result);
    return NULL;
}

static json_t *session_share_write(sqlite3 *db, json_t *in, bool go) {
    if (sqlite3_get_autocommit(db) || json_object_size(in) != 3) return NULL;
    const char *id = share_string(in, "id", 128);
    const char *expected = share_string(in, "expected", SHARE_CAP);
    const char *share = share_string(in, "share", SHARE_CAP);
    if (!id || !*id || !expected || !share || !*share) return NULL;
    json_t *record = json_loads(share, JSON_REJECT_DUPLICATES, NULL);
    bool valid = json_string_length(json_object_get(record, "provider")) > 0 &&
                 json_string_length(json_object_get(record, "id")) > 0;
    json_decref(record);
    if (!valid) return NULL;
    json_t *current = session_share_read(db, in, go);
    const char *wire = json_string_value(json_object_get(current, "share"));
    bool unchanged = wire && strcmp(wire, expected) == 0;
    json_decref(current);
    if (!unchanged || (!go && !share_table_exists(db) && !sql(db, SHARE_TABLE))) return NULL;
    const char *statement = go ? "UPDATE main.sessions SET share=?2 WHERE id=?1 AND mode='chat'" :
        "INSERT INTO main.blood_session_shares(number,share) SELECT number,?2 FROM main.blood_sessions "
        "WHERE id=?1 AND mode='chat' ON CONFLICT(number) DO UPDATE SET share=excluded.share";
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, statement, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, share, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 1;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok ? json_object() : NULL;
}

static bool worktree_table_exists(sqlite3 *db) {
    return sqlite3_table_column_metadata(db, "main", "blood_session_worktrees", "cwd",
                                         NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
}

static const char *worktree_column(sqlite3_stmt *st, int col) {
    const char *value = (const char *)sqlite3_column_text(st, col);
    if (!value) return "";
    int bytes = sqlite3_column_bytes(st, col);
    return bytes <= (int)SESSION_MAX_PATH && !memchr(value, 0, (size_t)bytes) ? value : NULL;
}

static json_t *session_worktree_read(sqlite3 *db, json_t *in, bool go, bool named, bool usage) {
    const char *id = share_string(in, "id", 128);
    if (!id || json_object_size(in) != 1) return NULL;
    bool has = go || worktree_table_exists(db);
    if (!has) return usage ? json_array() : json_object();
    const char *statement = go ? (usage ?
        "SELECT id,number,COALESCE(name,''),worktree_dir FROM main.sessions "
        "WHERE id<>?1 AND status='active' AND archived=0 AND length(worktree_dir)>0 ORDER BY updated_at DESC LIMIT 10000" :
        "SELECT cwd,worktree_dir FROM main.sessions WHERE id=?1 AND mode='chat'") : (usage ? (named ?
        "SELECT s.id,s.number,COALESCE(n.name,''),w.worktree_dir FROM main.blood_session_worktrees w "
        "JOIN main.blood_sessions s USING(number) LEFT JOIN main.blood_session_names n USING(number) "
        "WHERE s.id<>?1 AND length(w.worktree_dir)>0 ORDER BY s.updated_at DESC LIMIT 10000" :
        "SELECT s.id,s.number,'',w.worktree_dir FROM main.blood_session_worktrees w JOIN main.blood_sessions s USING(number) "
        "WHERE s.id<>?1 AND length(w.worktree_dir)>0 ORDER BY s.updated_at DESC LIMIT 10000") :
        "SELECT w.cwd,w.worktree_dir FROM main.blood_sessions s LEFT JOIN main.blood_session_worktrees w USING(number) "
        "WHERE s.id=?1 AND s.mode='chat'");
    sqlite3_stmt *st = NULL;
    json_t *result = NULL;
    bool ok = false;
    if (sqlite3_prepare_v2(db, statement, -1, &st, NULL) != SQLITE_OK ||
        sqlite3_bind_text(st, 1, id, -1, SQLITE_STATIC) != SQLITE_OK) goto done;
    if (usage) {
        result = json_array();
        if (!result) goto done;
        int rc;
        while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
            const char *sid = worktree_column(st, 0), *name = worktree_column(st, 2), *dir = worktree_column(st, 3);
            if (!sid || !name || !dir) goto done;
            json_t *row = json_pack("{s:s,s:I,s:s,s:s}", "id", sid, "number",
                (json_int_t)sqlite3_column_int64(st, 1), "name", name, "worktree_dir", dir);
            if (!row || json_array_append_new(result, row)) goto done;
        }
        ok = rc == SQLITE_DONE;
    } else {
        int rc = sqlite3_step(st);
        if (rc == SQLITE_ROW) {
            const char *cwd = worktree_column(st, 0), *dir = worktree_column(st, 1);
            if (cwd && dir) result = json_pack("{s:s,s:s}", "cwd", cwd, "worktree_dir", dir);
            ok = sqlite3_step(st) == SQLITE_DONE;
        } else if (rc == SQLITE_DONE) { result = json_object(); ok = true; }
    }
done:
    if (sqlite3_finalize(st) == SQLITE_OK && ok) return result;
    json_decref(result);
    return NULL;
}

static json_t *session_worktree_write(sqlite3 *db, json_t *in, bool go) {
    if (sqlite3_get_autocommit(db) || json_object_size(in) != 3) return NULL;
    const char *id = share_string(in, "id", 128);
    const char *cwd = share_string(in, "cwd", SESSION_MAX_PATH);
    const char *dir = share_string(in, "worktree_dir", SESSION_MAX_PATH);
    if (!id || !*id || !cwd || *cwd != '/' || !dir || (*dir && strcmp(cwd, dir))) return NULL;
    if (!go && !worktree_table_exists(db) && !sql(db, WORKTREE_TABLE)) return NULL;
    const char *statement = go ? "UPDATE main.sessions SET cwd=?2,worktree_dir=NULLIF(?3,'') WHERE id=?1 AND mode='chat'" :
        "INSERT INTO main.blood_session_worktrees(number,cwd,worktree_dir) "
        "SELECT number,?2,?3 FROM main.blood_sessions WHERE id=?1 AND mode='chat' "
        "ON CONFLICT(number) DO UPDATE SET cwd=excluded.cwd,worktree_dir=excluded.worktree_dir";
    sqlite3_stmt *st = NULL;
    bool ok = sqlite3_prepare_v2(db, statement, -1, &st, NULL) == SQLITE_OK &&
        sqlite3_bind_text(st, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(st, 2, cwd, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(st, 3, dir, -1, SQLITE_STATIC) == SQLITE_OK && sqlite3_step(st) == SQLITE_DONE &&
        sqlite3_changes(db) == 1;
    return sqlite3_finalize(st) == SQLITE_OK && ok ? json_object() : NULL;
}

uint64_t term_session_db(const uint8_t *op, size_t op_n, const uint8_t *path,
                         size_t path_n, const uint8_t *payload, size_t payload_n,
                         uint8_t *out, size_t cap) {
    if (!out || !cap) return 0;
    const struct session_op *operation = find_op(op, op_n);
    if (!operation || !path || !path_n || path_n > SESSION_MAX_PATH) return error_reply(out, cap, NULL);
    size_t packet_cap = operation->kind == SESSION_UNSENT_WRITE ? 8u * 1024u * 1024u :
        !strcmp(operation->name, "agent_put") ? 4u * 1024u * 1024u : SESSION_MAX_PACKET;
    if (memchr(path, '\0', path_n) || !bounded_request(payload, payload_n, packet_cap,
            (!strcmp(operation->name, "agent_watch_put") || !strcmp(operation->name, "agent_wake_claim")) ? 3u : 2u))
        return error_reply(out, cap, NULL);

    const bool inspect = operation->kind == SESSION_INSPECT;
    const bool agent_op = operation->kind == SESSION_AGENT_READ || operation->kind == SESSION_AGENT_WRITE;
    const bool recall = operation->kind == SESSION_RECALL;
    const bool goal_op = operation->kind == SESSION_GOAL_READ || operation->kind == SESSION_GOAL_WRITE;
    const bool share_op = operation->kind == SESSION_SHARE_READ || operation->kind == SESSION_SHARE_WRITE;
    const bool tree_op = operation->kind == SESSION_BRANCH_PATHS;
    const bool unsent_op = operation->kind == SESSION_UNSENT_READ || operation->kind == SESSION_UNSENT_WRITE;
    const bool worktree_op = operation->kind == SESSION_WORKTREE_READ || operation->kind == SESSION_WORKTREE_WRITE;
    const bool write = !tree_op && operation->kind != SESSION_UNSENT_READ && operation->kind != SESSION_WORKTREE_READ && operation->kind != SESSION_SHARE_READ && operation->kind != SESSION_GOAL_READ && !recall && !inspect && operation->kind != SESSION_READ && operation->kind != SESSION_AGENT_READ;
    const bool recovery_show = !strcmp(operation->name, "continuity_show");
    const char *legacy_op = operation->name + (inspect ? sizeof("inspect_") - 1 : 0);
    struct reply_buffer reply = {out, cap < operation->reply_cap ? cap : operation->reply_cap, 1};
    json_t *in = json_loadb((const char *)payload, payload_n, JSON_REJECT_DUPLICATES, NULL);
    json_t *result = NULL;
    sqlite3 *db = NULL;
    char *absolute = NULL;
    int append_lock = -1;
    bool created = false, ok = false, go_store=false;
    const char *err = NULL;
    if (!json_is_object(in)) goto done;
    bool create = false, child_lifecycle = false, time_grounded = false;
    const char *agent = NULL;
    if (operation->kind == SESSION_AGENT_WRITE) {
        create = !strcmp(operation->name, "agent_put");
    } else if (operation->kind == SESSION_RESERVE || operation->kind == SESSION_CONTINUITY_BRANCH) {
        json_t *owner = json_object_get(in, "agent");
        create = operation->kind == SESSION_RESERVE;
        child_lifecycle = create && json_is_true(json_object_get(in, "child_lifecycle"));
        if (json_object_size(in) != (child_lifecycle ? 4u : 3u) || !valid_agent(owner)) goto done;
        if (json_string_length(owner)) agent = json_string_value(owner);
    } else if (operation->kind == SESSION_BRANCH && json_object_size(in) != 2) {
        goto done;
    } else if (operation->kind == SESSION_SAVE || operation->kind == SESSION_APPEND) {
        bool append = operation->kind == SESSION_APPEND;
        json_t *id = json_object_get(in, "id");
        json_t *input_tokens = json_object_get(in, "input_tokens");
        json_t *output_tokens = json_object_get(in, "output_tokens");
        json_t *owner = json_object_get(in, "agent");
        json_t *start = json_object_get(in, "conversation_start");
        json_t *change = json_object_get(in, "model_switch");
        time_grounded = start != NULL;
        if (json_object_size(in) != (size_t)((append ? 14 : 12) + time_grounded + (change != NULL)) ||
            (change && (!json_is_string(change) || !json_string_length(change) || json_string_length(change) > 65536)) ||
            (start && (!json_is_string(start) || !json_string_length(start) || json_string_length(start) > 256)) ||
            !json_is_string(id) || !json_is_string(owner) ||
            (append ? (!json_string_length(id) || json_string_length(owner) ||
                       !json_is_integer(json_object_get(in, "expected_turns")))
                    : json_object_get(in, "expected_turns") != NULL) ||
            json_string_length(owner) > 255 ||
            !json_is_boolean(json_object_get(in, "usage_measured")) ||
            !json_is_integer(input_tokens) || json_integer_value(input_tokens) < 0 ||
            !json_is_integer(output_tokens) || json_integer_value(output_tokens) < 0) {
            err = "invalid session save";
            goto done;
        }
        /* Appending never creates a database, even if the old path vanished. */
        create = json_string_length(id) == 0;
        if (json_string_length(owner)) {
            const char *mode = json_string_value(json_object_get(in, "mode"));
            agent = json_string_value(owner);
            if (!create || !mode || strcmp(mode, "chat") || strpbrk(agent, "/\\") ||
                !strcmp(agent, ".") || !strcmp(agent, "..")) goto done;
        }
    }

    char name[SESSION_MAX_PATH + 1];
    memcpy(name, path, path_n);
    name[path_n] = '\0';
    /* The POSIX gate checks the fixed header before SQLite sees the path. */
    int prepared = session_prepare(name, create, &absolute, &created, &err);
    if (prepared == 1) {
        if (write || recovery_show || strcmp(legacy_op, "show") == 0)
            err = SESSION_ERR_NOT_FOUND;
        else result = json_array();
    } else if (prepared == 0) {
        struct stat identity;
        bool named = false;
        if (!private_identity(absolute, &identity)) goto done;
        // Always create new session databases in canonical Go v87 format so Go
        // and Blood CLIs are 100% interchangeable. Legacy Blood stores remain readable.
        if (created) go_store = true;
        if (!created) {
            if (!open_db(absolute, false, &db) || !same_file(absolute, &identity) ||
                !sql(db, "BEGIN"))
                goto done;
            bool is_go_candidate = db_num(db, "PRAGMA main.application_id") == 0 &&
                db_num(db, "PRAGMA main.user_version") == 0 &&
                (db_table(db, "schema_version") == 1 ||
                 (db_table(db, "sessions") == 1 && db_table(db, "messages") == 1));
            if (is_go_candidate && db_current(db, "sessions") != 0) {
                sql(db, "COMMIT");
                close_db(db);
                db = NULL;
                if (!maybe_migrate_go_sessions(absolute, &identity)) goto done;
                if (!open_db(absolute, false, &db) || !same_file(absolute, &identity) ||
                    !sql(db, "BEGIN"))
                    goto done;
            }
            go_store = db_table(db,"schema_version")==1;
            if(go_store){
                if (db_current(db, "sessions") || db_objects_match(db, "sessions"))
                    goto done;
                named=true;
            }else if(recall || agent_op || !verify_store(db,&named))goto done;
            if (write) {
                if (!sql(db, "COMMIT")) goto done;
                close_db(db);
                db = NULL;
            }
        }
        if (write) {
            /* Validate again under the writer lock before touching existing data. */
            if (!same_file(absolute, &identity) || !open_db(absolute, true, &db) ||
                !same_file(absolute, &identity) || !sql(db, "BEGIN IMMEDIATE") ||
                (created && (go_store ? db_fresh(db, "sessions") != 0 : !init_store(db))) ||
                (go_store ? (db_current(db, "sessions") != 0 || db_shape(db, "sessions") != 0)
                          : !verify_store(db, &named)))
                goto done;
            if (go_store && !(agent_op || goal_op || share_op || worktree_op || unsent_op)) {
                int proj_rc;
                if (operation->kind == SESSION_RESERVE || (operation->kind == SESSION_SAVE && create)) {
                    proj_rc = db_projection_empty(db);
                } else if (operation->kind == SESSION_BRANCH || operation->kind == SESSION_CONTINUITY_BRANCH) {
                    proj_rc = db_projection_for_id(db, json_string_value(json_object_get(in, "source_id")));
                } else {
                    proj_rc = db_projection_for_id(db, json_string_value(json_object_get(in, "id")));
                }
                if (proj_rc != 0) goto done;
            }
            if (unsent_op) {
                sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 1024u * 1024u);
                result = session_unsent(db, operation->name, in, go_store, reply.cap - 1);
            } else if (agent_op) {
                result = session_agent_runs(db, operation->name, in, reply.cap - 1);
            } else if (operation->kind == SESSION_WORKTREE_WRITE) {
                result = session_worktree_write(db, in, go_store);
            } else if (operation->kind == SESSION_SHARE_WRITE) {
                result = session_share_write(db, in, go_store);
            } else if (operation->kind == SESSION_GOAL_WRITE) {
                result = session_goal_write(db, in, go_store);
            } else if (operation->kind == SESSION_RENAME) {
                /* Upgrade and rename are one transaction, including reply validation. */
                if (!named && !enable_names(db)) goto done;
                result = session_rename_write(db, in, &err);
            } else if (operation->kind == SESSION_BRANCH || operation->kind == SESSION_CONTINUITY_BRANCH) {
                if (go_store && operation->kind == SESSION_CONTINUITY_BRANCH && !branch_owner_matches(db, in))
                    goto done;
                result = session_branch_write(db, in, &err);
            } else if (operation->kind == SESSION_RESERVE) {
                result = session_reserve_write(db, in, &err);
            } else {
                if (operation->kind == SESSION_APPEND) {
                    append_lock = journal_append_lock(db, go_store, absolute, &identity, in);
                    if (append_lock < 0 || json_object_del(in, "expected_nonce")) goto done;
                }
                result = session_write(db, in, &err);
            }
        } else if (unsent_op) {
            sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 1024u * 1024u);
            result = session_unsent(db, operation->name, in, go_store, reply.cap - 1);
        } else if (worktree_op) {
            result = session_worktree_read(db, in, go_store, named, !strcmp(operation->name, "worktree_in_use"));
        } else if (tree_op) {
            result = branch_paths(db, in, go_store, named);
        } else if (operation->kind == SESSION_SHARE_READ) {
            if (json_object_size(in) == 1) result = session_share_read(db, in, go_store);
        } else if (operation->kind == SESSION_GOAL_READ) {
            const char *id = json_string_value(json_object_get(in, "id"));
            if (id && json_object_size(in) == 1) result = session_goal_read(db, id, go_store);
        } else if (recall) {
            result = session_recall(db, in, !strcmp(operation->name, "recall_probe"));
        } else if (agent_op) {
            result = session_agent_runs(db, operation->name, in, reply.cap - 1);
        } else if (go_store && inspect) {
            result = session_inspect_go(db, operation->name, in, reply.cap - 1, &err);
        } else if (go_store && !strcmp(operation->name, "search")) {
            result = session_inspect_go(db, "inspect_search", in, reply.cap - 1, &err);
        } else {
            if (sqlite3_create_function_v2(db, "blood_goal_present", 1, SQLITE_UTF8 | SQLITE_DIRECTONLY,
                    go_store ? db : NULL, session_goal_present, NULL, NULL, NULL) != SQLITE_OK) goto done;
            if (sqlite3_create_function_v2(db, "blood_unsent_present", 1, SQLITE_UTF8 | SQLITE_DIRECTONLY,
                    go_store ? db : NULL, session_unsent_present, NULL, NULL, NULL) != SQLITE_OK) goto done;
            if (recovery_show && sqlite3_create_function_v2(db, "blood_continuity_present", 1,
                    SQLITE_UTF8 | SQLITE_DIRECTONLY, absolute, continuity_present, NULL, NULL, NULL) != SQLITE_OK)
                goto done;
            if (go_store) {
                int proj_rc = !strcmp(legacy_op, "list")
                    ? db_projection_for_list(db, in)
                    : db_projection_for_show(db, json_string_value(json_object_get(in, "selector")), recovery_show);
                if (proj_rc != 0) goto done;
            }
            result = session_read(db, legacy_op, in, reply.cap - 1, &err, named);
            if (result && go_store && (recovery_show || !strcmp(legacy_op, "show"))) {
                const char *id = json_string_value(json_object_get(json_object_get(result, "session"), "id"));
                json_t *start = id ? session_start_read(db, id) : NULL;
                if (start && json_object_set_new(result, "conversation_start", start)) goto done;
                if (!session_refusal_project(db, id, json_object_get(result, "turns"))) goto done;
            }
        }
    }

    bool branch = operation->kind == SESSION_BRANCH || operation->kind == SESSION_CONTINUITY_BRANCH;
    const char *marker = operation->kind == SESSION_SAVE || operation->kind == SESSION_APPEND
        ? json_string_value(json_object_get(in, "model_switch")) : NULL;
    if (!result || (write && go_store && !agent_op && !goal_op && !share_op && !worktree_op && !unsent_op &&
                    db_flush_with_start(db, agent, (branch || time_grounded) ? in : NULL, result, branch)) ||
        (marker && go_store && db_switch_write(db, json_string_value(json_object_get(result, "id")), marker)) ||
        (branch && !branch_record(db, in, result, go_store)) || (write && !bounded_file(db))) goto done;
    /* Check encoding and size before committing a write; never retry it. */
    if (json_dump_callback(result, append_reply, &reply, JSON_COMPACT | (agent_op ? JSON_ENCODE_ANY : 0)) != 0) {
        err = SESSION_ERR_TOO_LARGE;
        goto done;
    }
    if (db && !sql(db, "COMMIT")) {
        err = NULL;
        goto done;
    }
    if (db && write && go_store)
        ensure_go_wal(db);
    ok = true;

done:
    close_db(db);
    if (append_lock >= 0) close(append_lock);
    free(absolute);
    json_decref(result);
    json_decref(in);
    if (!ok) {
        memset(out + 1, 0, reply.used - 1);
        if (operation->kind == SESSION_RENAME && err && strcmp(err, SESSION_ERR_NOT_FOUND) != 0)
            err = NULL;
        if (go_store && inspect && err && strcmp(err, SESSION_ERR_NOT_FOUND) != 0 &&
            strcmp(err, SESSION_ERR_AMBIGUOUS) != 0)
            err = NULL;
        return error_reply(out, cap, err);
    }
    out[0] = '+';
    return reply.used;
}

/* Continuity reads precisely the broker's verified private/offline projection.
 * No migration, attaching another DB, or new schema objects on disk. */
sqlite3 *continuity_projection(const char *path, const struct stat *identity, bool *go,
                               const char *id) {
    sqlite3 *db = NULL;
    bool named = false;
    if (!open_db(path, false, &db) || !same_file(path, identity) || !sql(db, "BEGIN"))
        goto failed;
    *go = db_table(db, "schema_version") == 1;
    if (*go ? db_projection_for_id(db, id) != 0 : !verify_store(db, &named)) goto failed;
    return db;
failed:
    close_db(db);
    return NULL;
}
