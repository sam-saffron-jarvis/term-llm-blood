// Private, single-writer web store using the pinned Go session schema. Anonymous
// in-memory storage when sessions.enabled is false. A client ID is consumed
// before dispatch, even when the upstream connection ends ambiguously.
#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/sqliteutil/store.h"
#include "internal/app/serve/uploads/upload_store.h"
#include <sqlite3.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/file.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>
static sqlite3 *db;
static char process_owner[32];
static int execute(const char *sql) { return sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK; }
static int path_contains(const char *outer, const char *inner) {
    size_t n = strlen(outer);
    return n && !strncmp(outer, inner, n) &&
           (outer[n - 1] == '/' || inner[n] == '\0' || inner[n] == '/');
}
static int paths_overlap(const char *a, const char *b) {
    return path_contains(a, b) || path_contains(b, a);
}
static int store_open(int persist, const char *workspace, const char *custom_path) {
    if (db)
        return 0;
    char path[4096] = ":memory:";
    if (persist) {
        const char *home = getenv("HOME"), *xdg = getenv("XDG_DATA_HOME");
        if (!home || *home != '/')
            return 0;
        char dir[4040];
        if (custom_path && *custom_path) {
            if (!strcmp(custom_path, ":memory:")) {
                strcpy(path, ":memory:");
                persist = 0;
            } else {
                int n;
                if (custom_path[0] == '~' && custom_path[1] == '/')
                    n = snprintf(path, sizeof path, "%s%s", home, custom_path + 1);
                else if (custom_path[0] == '/')
                    n = snprintf(path, sizeof path, "%s", custom_path);
                else
                    return 0;
                if (n < 1 || n >= (int)sizeof path || strstr(path, "/../") || strstr(path, "/./"))
                    return 0;
                char *slash = strrchr(path, '/');
                if (!slash || slash == path || (size_t)(slash - path) >= sizeof dir)
                    return 0;
                memcpy(dir, path, (size_t)(slash - path));
                dir[slash - path] = 0;
            }
        } else {
            int n = xdg && *xdg == '/' ? snprintf(dir, sizeof dir, "%s/term-llm", xdg)
                                       : snprintf(dir, sizeof dir, "%s/.local/share/term-llm", home);
            if (n < 0 || n >= (int)sizeof dir)
                return 0;
            snprintf(path, sizeof path, "%s/sessions.db", dir);
        }
        if (persist) {
            if (workspace && paths_overlap(dir, workspace))
                return 0;
            for (char *p = dir + 1; *p; p++)
                if (*p == '/') {
                    *p = 0;
                    mkdir(dir, 0700);
                    *p = '/';
                }
            mkdir(dir, 0700);
            struct stat s;
            if (lstat(dir, &s) || !S_ISDIR(s.st_mode) || s.st_uid != geteuid() || (s.st_mode & 022))
                return 0;
            if (workspace) {
                char *physical = realpath(dir, NULL);
                int separate = physical && !paths_overlap(physical, workspace);
                free(physical);
                if (!separate)
                    return 0;
            }
            int fd = open(path, O_CLOEXEC | O_RDWR | O_CREAT | O_NOFOLLOW, 0600);
            if (fd < 0 || fstat(fd, &s) || !S_ISREG(s.st_mode) || s.st_uid != geteuid() ||
                (s.st_mode & 022) || s.st_nlink != 1) {
                if (fd >= 0)
                    close(fd);
                return 0;
            }
            close(fd);
        }
    }
    if (sqlite3_open_v2(path, &db,
                        SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE |
                            SQLITE_OPEN_PRIVATECACHE,
                        NULL) != SQLITE_OK)
        return 0;
    sqlite3_busy_timeout(db, 5000);
    sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 16777216);
    if (db_web_open(db) != 0)
        return 0;
    if (persist) {
        int persist_wal = 0;
        sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist_wal);
        sqlite3_exec(db, "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;", NULL, NULL, NULL);
    }
    unsigned char ob[9];
    if (getrandom(ob, sizeof ob, 0) != sizeof ob)
        return 0;
    memcpy(process_owner, "owner_", 6);
    for (int i = 0; i < 9; i++)
        snprintf(process_owner + 6 + i * 2, 3, "%02x", ob[i]);
    return 1;
}
// Immutable startup binding. Keep these out of the public API: only the
// installed agent label is part of the frontend's session metadata.
static json_t *binding;
static const char *getstr(json_t *j, const char *key) {
    json_t *field = json_object_get(j, key);
    const char *s = json_string_value(field);
    return s && strlen(s) == json_string_length(field) ? s : NULL;
}
static const char *bound(const char *key) { return binding ? getstr(binding, key) : ""; }
static uint64_t open_store(const uint8_t *data, size_t len) {
    if (db)
        return 0;
    if (!len || (len == 4 && !memcmp(data, "disk", 4)))
        return store_open(len != 0, NULL, NULL);
    json_t *arg = json_loadb((const char *)data, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *persist = json_object_get(arg, "persist");
    const char *custom_path = getstr(arg, "path");
    const char *agent = getstr(arg, "agent"), *root = getstr(arg, "root"),
               *workspace = getstr(arg, "workspace");
    if (!agent && !root && !workspace && json_is_boolean(persist)) {
        int ok = store_open(json_is_true(persist), NULL, custom_path);
        json_decref(arg);
        return ok;
    }
    if (!agent || !*agent || !root || (*root != '/' && strcmp(root, "builtin")) || !workspace || *workspace != '/' ||
        !json_is_boolean(persist) || !store_open(json_is_true(persist), workspace, custom_path)) {
        json_decref(arg);
        return 0;
    }
    binding = arg;
    return 1;
}

// 1 = owned session, 0 = absent ID, -1 = different binding, archived, or error.
static int owned_info(const char *id, char *agent_out, size_t agent_cap, char *cwd_out, size_t cwd_cap) {
    static const char query[] =
        "SELECT COALESCE(agent,''),COALESCE(cwd,''),origin,COALESCE(archived,0),"
        "COALESCE((SELECT value FROM metadata WHERE key='blood.web.root.'||s.id),'') "
        "FROM sessions s WHERE id=?1";
    sqlite3_stmt *s = NULL;
    int result = -1;
    if (agent_out && agent_cap) agent_out[0] = '\0';
    if (cwd_out && cwd_cap) cwd_out[0] = '\0';
    if (sqlite3_prepare_v2(db, query, -1, &s, NULL) != SQLITE_OK ||
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK) goto done;
    int rc = sqlite3_step(s);
    if (rc == SQLITE_DONE) { result = 0; }
    else if (rc == SQLITE_ROW) {
        const char *agent = (const char *)sqlite3_column_text(s, 0);
        const char *cwd = (const char *)sqlite3_column_text(s, 1);
        const char *origin = (const char *)sqlite3_column_text(s, 2);
        const char *root = (const char *)sqlite3_column_text(s, 4);
        if (agent && cwd && origin && root && !sqlite3_column_int(s, 3) &&
            ((!binding && !*root) ||
             (binding && !strcmp(agent, bound("agent")) && !strcmp(origin, "web") &&
              !strcmp(root, bound("root")) && !strcmp(cwd, bound("workspace"))))) {
            if (agent_out && agent_cap) snprintf(agent_out, agent_cap, "%s", agent);
            if (cwd_out && cwd_cap) snprintf(cwd_out, cwd_cap, "%s", cwd);
            result = 1;
        }
    }
done:
    sqlite3_finalize(s);
    return result;
}
static int owned(const char *id) { return owned_info(id, NULL, 0, NULL, 0); }

static int owned_search(const char *id, int allow_archived);

static json_t *list(json_t *arg) {
    json_t *rows = db_web_list_filtered(db, arg, binding);
    if (!rows)
        return NULL;
    int allow_archived = arg && (json_is_true(json_object_get(arg, "archived")) ||
                                 (getstr(arg, "ids_json") && *getstr(arg, "ids_json")));
    for (size_t i = json_array_size(rows); i > 0; --i) {
        json_t *row = json_array_get(rows, i - 1);
        const char *id = getstr(row, "id");
        int ok = id && (arg ? owned_search(id, allow_archived) : owned(id) == 1);
        if (!ok) {
            json_array_remove(rows, i - 1);
        }
    }
    return rows;
}

static int attachment_refs(json_t *refs, json_t *index) {
    size_t i, count = json_array_size(refs);
    json_t *ref;
    if (!json_is_array(refs) || !count || count > WEB_UPLOAD_MAX_COUNT || !json_is_integer(index) ||
        json_integer_value(index) < 0 || json_integer_value(index) > (json_int_t)count)
        return 0;
    json_array_foreach(refs, i, ref) {
        const char *id = getstr(ref, "upload_id");
        const char *name = getstr(ref, "filename"), *mime = getstr(ref, "media_type");
        json_t *size = json_object_get(ref, "size_bytes");
        if (!id || strlen(id) != WEB_UPLOAD_ID_CAP - 1 || strncmp(id, "upl_", 4) || !name || !*name ||
            !mime || (strcmp(mime, "image/png") && strcmp(mime, "text/plain")) ||
            !json_is_integer(size) || json_integer_value(size) < 1 || json_integer_value(size) > WEB_UPLOAD_MAX_BYTES)
            return 0;
    }
    return 1;
}

static int load_attachments(sqlite3_stmt *s, const char *session, json_t *turn) {
    if (sqlite3_column_type(s, 1) == SQLITE_NULL)
        return 1; // Web tools, or an ordinary text turn.
    const char *data = (const char *)sqlite3_column_text(s, 1);
    size_t len = (size_t)sqlite3_column_bytes(s, 1);
    json_t *packet = data && len <= 8192 ? json_loadb(data, len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    json_t *refs = json_object_get(packet, "attachments");
    json_t *index = json_object_get(packet, "prompt_index");
    int ok = 0;
    if (!attachment_refs(refs, index))
        goto done;
    size_t i;
    json_t *ref;
    json_array_foreach(refs, i, ref) {
        // Never accept payloads from SQLite. Only the live, exact-session store
        // may supply media bytes and only when its attested metadata matches.
        json_object_del(ref, "data");
        json_t *upload = web_upload_store_attachment(bound("agent"), session, getstr(ref, "upload_id"));
        const char *name = getstr(upload, "filename"), *mime = getstr(upload, "media_type");
        json_t *payload = json_object_get(upload, "data");
        int matches = name && !strcmp(name, getstr(ref, "filename")) &&
                      mime && !strcmp(mime, getstr(ref, "media_type")) &&
                      json_equal(json_object_get(upload, "size_bytes"), json_object_get(ref, "size_bytes")) &&
                      json_is_string(payload) && json_string_length(payload);
        int failed = matches && json_object_set(ref, "data", payload);
        json_decref(upload);
        if (failed)
            goto done;
    }
    ok = !json_object_set(turn, "attachments", refs) &&
         !json_object_set(turn, "attachment_prompt_index", index);
done:
    json_decref(packet);
    return ok;
}

static json_t *load(const char *selector) {
    json_t *chat = db_web_read(db, selector);
    const char *id = getstr(chat, "id");
    sqlite3_stmt *s = NULL;
    char agent[256] = "", cwd[4096] = "";
    if (!id || owned_info(id, agent, sizeof agent, cwd, sizeof cwd) != 1) goto fail;
    if (!binding && !*agent) return chat;
    if (json_object_set_new(chat, "agent", json_string(binding ? bound("agent") : agent)) ||
        json_object_set_new(chat, "root", json_string(binding ? bound("root") : "")) ||
        json_object_set_new(chat, "workspace", json_string(binding ? bound("workspace") : cwd)) ||
        sqlite3_prepare_v2(db, "SELECT value,(SELECT value FROM metadata WHERE "
                               "key='blood.web.attachments.'||?1||'.'||?2) FROM metadata WHERE "
                               "key='blood.web.rounds.'||?1||'.'||?2",
                           -1, &s, NULL) != SQLITE_OK ||
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK) goto fail;
    size_t i;
    json_t *turn;
    json_array_foreach(json_object_get(chat, "turns"), i, turn) {
        const char *response = getstr(turn, "response");
        if (!response || sqlite3_bind_text(s, 2, response, -1, SQLITE_TRANSIENT) != SQLITE_OK) goto fail;
        int step = sqlite3_step(s);
        if (step == SQLITE_DONE && !binding) {
            // Started elsewhere, or by an older build: its tool steps are unknown.
            if (sqlite3_reset(s) != SQLITE_OK || json_object_set_new(chat, "incomplete", json_true())) goto fail;
            continue;
        }
        if (step != SQLITE_ROW) goto fail;
        const char *data = (const char *)sqlite3_column_text(s, 0);
        size_t bytes = (size_t)sqlite3_column_bytes(s, 0);
        json_t *rounds = data && bytes <= 32800 ? json_loadb(data, bytes, JSON_REJECT_DUPLICATES, NULL) : NULL;
        if (!json_is_array(rounds)) { json_decref(rounds); goto fail; }
        if (json_object_set_new(turn, "rounds", rounds) || (binding && !load_attachments(s, id, turn)) ||
            sqlite3_reset(s) != SQLITE_OK) goto fail;
    }
    sqlite3_finalize(s);
    return chat;
fail:
    sqlite3_finalize(s);
    json_decref(chat);
    return NULL;
}

static json_t *admit(json_t *arg) {
    const char *id = getstr(arg, "id"), *client = getstr(arg, "client");
    if (!id || !client || strlen(client) > 256 || (*id && owned(id) != 1))
        return NULL;
    struct timespec t;
    struct tm tm;
    unsigned char bytes[32];
    char random[65], fresh[40], response[44];
    if (clock_gettime(CLOCK_REALTIME, &t) || !gmtime_r(&t.tv_sec, &tm) ||
        getrandom(bytes, sizeof bytes, 0) != sizeof bytes)
        return NULL;
    for (int i = 0; i < 32; i++)
        snprintf(random + i * 2, 3, "%02x", bytes[i]);
    snprintf(response, sizeof response, "resp_%.32s", random + 16);
    if (!*client)
        client = random + 48;
    sqlite3_int64 number = json_integer_value(json_object_get(arg, "number"));
    sqlite3_stmt *s = NULL;
    if (!*id) {
        if (!strftime(fresh, sizeof fresh, "%Y%m%d-%H%M%S-", &tm))
            return NULL;
        strncat(fresh, random, 16);
        id = fresh;
        if (sqlite3_prepare_v2(db, "SELECT COALESCE(MAX(number),0)+1 FROM sessions", -1, &s, NULL) !=
            SQLITE_OK)
            return NULL;
        if (sqlite3_step(s) == SQLITE_ROW)
            number = sqlite3_column_int64(s, 0);
        sqlite3_finalize(s);
    }
    if (number < 1 ||
        sqlite3_prepare_v2(db, "INSERT INTO metadata(key,value) VALUES('blood.web.admit.'||?,'1')", -1,
                           &s, NULL) != SQLITE_OK)
        return NULL;
    sqlite3_bind_text(s, 1, client, -1, SQLITE_TRANSIENT);
    int rc = sqlite3_step(s);
    sqlite3_finalize(s);
    if (rc == SQLITE_CONSTRAINT)
        return json_object();
    if (rc != SQLITE_DONE)
        return NULL;
    return json_pack("{s:s,s:I,s:s,s:s,s:I}", "id", id, "number", (json_int_t)number, "client", client,
                     "response", response, "at", (json_int_t)t.tv_sec * 1000 + t.tv_nsec / 1000000);
}
static int first_binding(const char *id, const char *agent, const char *ws, const char *root) {
    sqlite3_stmt *s = NULL;
    static const char sql[] = "UPDATE sessions SET agent=?2,cwd=?3,approval_mode='prompt' WHERE id=?1";
    int ok = sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
             sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 2, agent, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 3, ws, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_step(s) == SQLITE_DONE && sqlite3_changes(db) == 1;
    sqlite3_finalize(s);
    if (!ok || !root || !*root) return ok;
    s = NULL;
    ok = sqlite3_prepare_v2(db, "INSERT INTO metadata VALUES('blood.web.root.'||?1,?2)", -1, &s, NULL) == SQLITE_OK &&
         sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
         sqlite3_bind_text(s, 2, root, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
         sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    return ok;
}

static int save_rounds(const char *id, json_t *turn) {
    const char *response = getstr(turn, "response");
    json_t *rounds = json_object_get(turn, "rounds");
    if (!response || !json_is_array(rounds))
        return 0;
    char *json = json_dumps(rounds, JSON_COMPACT);
    sqlite3_stmt *s = NULL;
    static const char sql[] = "INSERT INTO metadata VALUES('blood.web.rounds.'||?1||'.'||?2,?3) ON CONFLICT(key) DO UPDATE SET value=excluded.value";
    int ok = json && strlen(json) <= 32800 &&
             sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
             sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 2, response, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 3, json, -1, SQLITE_STATIC) == SQLITE_OK &&
             sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    free(json);
    return ok;
}

static int save_attachments(const char *id, json_t *turn) {
    const char *response = getstr(turn, "response");
    json_t *attachments = json_object_get(turn, "attachments");
    if (!json_array_size(attachments))
        return !attachments || json_is_array(attachments);
    json_t *index = json_object_get(turn, "attachment_prompt_index");
    if (!response || !attachment_refs(attachments, index))
        return 0;
    json_t *refs = json_array();
    if (!refs)
        return 0;
    size_t i;
    json_t *attachment;
    json_array_foreach(attachments, i, attachment) {
        // Allowlist exactly the immutable, bounded metadata. Do not include
        // data even if accidentally supplied by the caller.
        json_t *ref = json_pack("{s:s,s:s,s:s,s:O}", "upload_id", getstr(attachment, "upload_id"),
                                "filename", getstr(attachment, "filename"), "media_type",
                                getstr(attachment, "media_type"), "size_bytes",
                                json_object_get(attachment, "size_bytes"));
        if (!ref || json_array_append_new(refs, ref)) {
            json_decref(refs);
            return 0;
        }
    }
    json_t *packet = json_pack("{s:o,s:O}", "attachments", refs, "prompt_index", index);
    char *json = packet ? json_dumps(packet, JSON_COMPACT) : NULL;
    json_decref(packet);
    sqlite3_stmt *s = NULL;
    static const char sql[] = "INSERT INTO metadata VALUES('blood.web.attachments.'||?1||'.'||?2,?3)";
    int ok = json && strlen(json) <= 8192 &&
             sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
             sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 2, response, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
             sqlite3_bind_text(s, 3, json, -1, SQLITE_STATIC) == SQLITE_OK &&
             sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    free(json);
    return ok;
}

static json_t *save(json_t *val) {
    json_t *chat = json_object_get(val, "chat");
    json_t *turns = json_object_get(chat, "turns");
    const char *id = getstr(chat, "id"), *agent = getstr(chat, "agent"), *ws = getstr(chat, "workspace");
    size_t count = json_array_size(turns);
    if (!id || !*id || !count || !execute("BEGIN IMMEDIATE")) return NULL;
    int owner = owned(id);
    json_t *last = json_array_get(turns, count - 1);
    int finish = json_is_true(json_object_get(val, "finish_switch"));
    if (owner >= 0 && !db_web_save(db, val) &&
        (binding
             ? ((owner == 1 || first_binding(id, bound("agent"), bound("workspace"), bound("root"))) &&
                save_rounds(id, last) && (finish || save_attachments(id, last)))
             : (!agent || !*agent || ((owner == 1 || first_binding(id, agent, ws ? ws : "", "")) && save_rounds(id, last)))) &&
        execute("COMMIT"))
        return json_object();
    execute("ROLLBACK");
    return NULL;
}
static int owned_search(const char *id, int allow_archived) {
    static const char query[] =
        "SELECT COALESCE(agent,''),COALESCE(cwd,''),origin,COALESCE(archived,0),"
        "COALESCE((SELECT value FROM metadata WHERE key='blood.web.root.'||s.id),'') "
        "FROM sessions s WHERE id=?1";
    sqlite3_stmt *s = NULL;
    int result = 0;
    if (sqlite3_prepare_v2(db, query, -1, &s, NULL) != SQLITE_OK ||
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK)
        goto done;
    if (sqlite3_step(s) == SQLITE_ROW) {
        const char *agent = (const char *)sqlite3_column_text(s, 0);
        const char *cwd = (const char *)sqlite3_column_text(s, 1);
        const char *origin = (const char *)sqlite3_column_text(s, 2);
        const char *root = (const char *)sqlite3_column_text(s, 4);
        if (agent && cwd && origin && root && (allow_archived || !sqlite3_column_int(s, 3)) &&
            ((!binding && !*root) ||
             (binding && !strcmp(agent, bound("agent")) && !strcmp(origin, "web") &&
              !strcmp(root, bound("root")) && !strcmp(cwd, bound("workspace")))))
            result = 1;
    }
done:
    sqlite3_finalize(s);
    return result;
}

static json_t *search_op(int step, json_t *arg) {
    json_t *rows = db_web_search(db, step, arg);
    if (!rows || step != 1)
        return rows;
    int archived = json_is_true(json_object_get(arg, "archived"));
    for (size_t i = json_array_size(rows); i > 0; --i) {
        const char *id = getstr(json_array_get(rows, i - 1), "id");
        if (!id || !owned_search(id, archived))
            json_array_remove(rows, i - 1);
    }
    return rows;
}

static json_t *mutate_op(int step, json_t *arg) {
    if (step == 2) {
        const char *id = getstr(arg, "id");
        if (!id || !owned_search(id, 1))
            return json_pack("{s:b}", "not_found", 1);
    }
    json_t *out = db_web_mutate(db, step, arg);
    if (!out)
        return NULL;
    if (step == 1 && !json_is_true(json_object_get(out, "not_found"))) {
        const char *id = getstr(out, "id");
        if (!id || !owned_search(id, 1)) {
            json_decref(out);
            return json_pack("{s:b}", "not_found", 1);
        }
    }
    if (step == 3) {
        json_t *b = json_pack("{s:b,s:s,s:s,s:s}", "active", binding != NULL,
                              "agent", bound("agent"), "root", bound("root"), "workspace", bound("workspace"));
        if (!b || json_object_set_new(out, "bound", b)) {
            json_decref(b);
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

uint64_t term_web_store(uint64_t op, const uint8_t *data, size_t len, uint8_t *out, size_t cap) {
    if (op == 0)
        return open_store(data, len);
    if (!db)
        return 0;
    if (op == 5 || op == 6)
        return binding ? web_upload_pending(bound("agent"), op == 6, data, len, out, cap) : 0;
    json_t *v = NULL,
           *arg = len ? json_loadb((const char *)data, len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (op == 1)
        v = list(arg);
    if (op == 2 && getstr(arg, "id"))
        v = load(getstr(arg, "id"));
    if (op == 3 && arg)
        v = admit(arg);
    if (op == 4 && arg)
        v = save(arg);
    if (op == 7 && getstr(arg, "id") && owned(getstr(arg, "id")) == 1)
        v = db_web_preview(db, getstr(arg, "id"));
    if (op >= 8 && op <= 10 && arg)
        v = search_op((int)(op - 7), arg);
    if (op >= 11 && op <= 14 && arg)
        v = mutate_op((int)(op - 10), arg);
    if (op == 25 && arg)
        v = db_web_session_workspace(db, arg, binding);
    if (op == 26 && arg) {
        json_t *stmts = json_object_get(arg, "stmts");
        int write = json_is_true(json_object_get(arg, "write"));
        if (json_is_array(stmts) && execute(write ? "BEGIN IMMEDIATE" : "BEGIN")) {
            char errbuf[512] = "";
            json_t *res = db_sql_batch(db, stmts, errbuf, sizeof errbuf);
            if (res && execute(write ? "COMMIT" : "ROLLBACK")) {
                v = json_pack("{s:b,s:o,s:s,s:{s:b,s:s,s:s,s:s}}", "ok", 1, "results", res,
                              "owner", process_owner,
                              "bound", "active", binding != NULL, "agent", bound("agent"),
                              "root", bound("root"), "workspace", bound("workspace"));
            } else {
                json_decref(res);
                execute("ROLLBACK");
                v = json_pack("{s:b,s:s}", "ok", 0, "error", *errbuf ? errbuf : "sqlite batch failed");
            }
        }
    }
    json_decref(arg);
    if (!v)
        return 0;
    size_t n = json_dumpb(v, (char *)out, cap, JSON_COMPACT);
    json_decref(v);
    return n <= cap ? n : 0;
}
