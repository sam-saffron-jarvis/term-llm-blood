#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "session_db.h"
#include "db_store.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SESSION_MAX_PATH 4096u
#define SESSION_MAX_PACKET (256u * 1024u)
#define SESSION_MAX_ROW (128u * 1024u)
#define SESSION_STRINGIFY_(x) #x
#define SESSION_STRINGIFY(x) SESSION_STRINGIFY_(x)

enum session_op_kind { SESSION_READ, SESSION_INSPECT, SESSION_SAVE, SESSION_BRANCH, SESSION_RENAME,
                       SESSION_RESERVE, SESSION_APPEND, SESSION_CONTINUITY_BRANCH };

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
    {"rename", 4u * 1024u, SESSION_RENAME},
    {"list", 1024u * 1024u, SESSION_READ},
    {"show", 8u * 1024u * 1024u, SESSION_READ},
    {"inspect_list", 1024u * 1024u, SESSION_INSPECT},
    {"inspect_show", 8u * 1024u * 1024u, SESSION_INSPECT},
    {"search", 256u * 1024u, SESSION_READ},
};

static bool sql(sqlite3 *db, const char *statement) {
    return sqlite3_exec(db, statement, NULL, NULL, NULL) == SQLITE_OK;
}

static bool open_db(const char *path, bool write, sqlite3 **db) {
    int flags = SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_PRIVATECACHE |
                (write ? SQLITE_OPEN_READWRITE : SQLITE_OPEN_READONLY);
    // A checkpointed Go database may still have WAL mode in its header.
    // A read-only WAL handle otherwise creates -wal and -shm on first read,
    // preventing the next offline open. Never interpret user URI parameters.
    char uri[SESSION_MAX_PATH*3+64];const char *name=path;
    if(!write){
        if(strlen(path)>SESSION_MAX_PATH)return false;
        char *to=uri;memcpy(to,"file:",5);to+=5;
        for(const unsigned char *ch=(const unsigned char*)path;*ch;ch++){
            if(*ch=='%'||*ch=='?'||*ch=='#'){static const char hex[]="0123456789ABCDEF";*to++='%';*to++=hex[*ch>>4];*to++=hex[*ch&15];}
            else *to++=*ch;
        }
        strcpy(to,"?mode=ro&immutable=1");name=uri;flags|=SQLITE_OPEN_URI;
    }
    if (sqlite3_open_v2(name, db, flags, NULL) != SQLITE_OK) return false;
    sqlite3_limit(*db, SQLITE_LIMIT_LENGTH, SESSION_MAX_ROW);
    int extensions = 1, trusted = 1, foreign_keys = 0;
    return sqlite3_db_readonly(*db, "main") == (write ? 0 : 1) &&
           sqlite3_busy_timeout(*db, 1000) == SQLITE_OK &&
           sqlite3_db_config(*db, SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, 0, &extensions) == SQLITE_OK &&
           !extensions &&
           sqlite3_db_config(*db, SQLITE_DBCONFIG_TRUSTED_SCHEMA, 0, &trusted) == SQLITE_OK &&
           !trusted &&
           sqlite3_db_config(*db, SQLITE_DBCONFIG_ENABLE_FKEY, 1, &foreign_keys) == SQLITE_OK &&
           foreign_keys && sql(*db, "PRAGMA temp_store=MEMORY");
}

static bool private_identity(const char *path, struct stat *st) {
    return lstat(path, st) == 0 && S_ISREG(st->st_mode) &&
           st->st_uid == geteuid() && st->st_nlink == 1 && !(st->st_mode & (07777 & ~0600)) &&
           st->st_size <= SESSION_MAX_FILE_BYTES;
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
        {"table", "blood_session_names", "blood_session_names", SESSION_TABLE_NAMES},
    };
    enum { capacity = sizeof(objects) / sizeof(objects[0]) };
    /* Only v2 has (and must have) the last object. */
    const unsigned count = named ? capacity : capacity - 1;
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
    ok = rc == SQLITE_DONE && seen == ((1u << count) - 1u);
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
static bool bounded_request(const uint8_t *bytes, size_t n) {
    if (!bytes || !n || n > SESSION_MAX_PACKET) return false;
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
            if (++depth > 2) return false;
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

uint64_t term_session_db(const uint8_t *op, size_t op_n, const uint8_t *path,
                         size_t path_n, const uint8_t *payload, size_t payload_n,
                         uint8_t *out, size_t cap) {
    if (!out || !cap) return 0;
    const struct session_op *operation = find_op(op, op_n);
    if (!operation || !path || !path_n || path_n > SESSION_MAX_PATH ||
        memchr(path, '\0', path_n) || !bounded_request(payload, payload_n))
        return error_reply(out, cap, NULL);

    const bool inspect = operation->kind == SESSION_INSPECT;
    const bool write = !inspect && operation->kind != SESSION_READ;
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
    bool create = false;
    const char *agent = NULL;
    if (operation->kind == SESSION_RESERVE || operation->kind == SESSION_CONTINUITY_BRANCH) {
        json_t *owner = json_object_get(in, "agent");
        if (json_object_size(in) != 3 || !valid_agent(owner)) goto done;
        create = operation->kind == SESSION_RESERVE;
        if (json_string_length(owner)) agent = json_string_value(owner);
    } else if (operation->kind == SESSION_BRANCH && json_object_size(in) != 2) {
        goto done;
    } else if (operation->kind == SESSION_SAVE || operation->kind == SESSION_APPEND) {
        bool append = operation->kind == SESSION_APPEND;
        json_t *id = json_object_get(in, "id");
        json_t *input_tokens = json_object_get(in, "input_tokens");
        json_t *output_tokens = json_object_get(in, "output_tokens");
        json_t *owner = json_object_get(in, "agent");
        if (json_object_size(in) != (append ? 14 : 12) || !json_is_string(id) || !json_is_string(owner) ||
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
        // A fresh installed chat needs a canonical store: the private v1/v2
        // schema has no owner field. Never convert or claim legacy rows here.
        if (created && agent) go_store = true;
        if (!created) {
            if (!open_db(absolute, false, &db) || !same_file(absolute, &identity) ||
                !sql(db, "BEGIN"))
                goto done;
            go_store = db_table(db,"schema_version")==1;
            if(go_store){
                if (db_current(db, "sessions") || (!write && !inspect && db_projection(db)))
                    goto done;
                named=true;
            }else if(!verify_store(db,&named))goto done;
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
                (go_store ? db_projection(db)!=0 : !verify_store(db, &named)))
                goto done;
            if (operation->kind == SESSION_RENAME) {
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
        } else if (go_store && inspect) {
            result = session_inspect_go(db, operation->name, in, reply.cap - 1, &err);
        } else {
            if (recovery_show && sqlite3_create_function_v2(db, "blood_continuity_present", 1,
                    SQLITE_UTF8 | SQLITE_DIRECTONLY, absolute, continuity_present, NULL, NULL, NULL) != SQLITE_OK)
                goto done;
            result = session_read(db, legacy_op, in, reply.cap - 1, &err, named);
        }
    }

    if (!result || (write && go_store && db_flush(db, agent)) || (write && !bounded_file(db))) goto done;
    /* Check encoding and size before committing a write; never retry it. */
    if (json_dump_callback(result, append_reply, &reply, JSON_COMPACT) != 0) {
        err = SESSION_ERR_TOO_LARGE;
        goto done;
    }
    if (db && !sql(db, "COMMIT")) {
        err = NULL;
        goto done;
    }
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
sqlite3 *continuity_projection(const char *path, const struct stat *identity, bool *go) {
    sqlite3 *db = NULL;
    bool named = false;
    if (!open_db(path, false, &db) || !same_file(path, identity) || !sql(db, "BEGIN"))
        goto failed;
    *go = db_table(db, "schema_version") == 1;
    if (*go ? db_projection(db) != 0 : !verify_store(db, &named)) goto failed;
    return db;
failed:
    close_db(db);
    return NULL;
}
