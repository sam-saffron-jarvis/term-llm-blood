/* Share the checkpoint path/projection, legacy stamp, and record validation. The old
 * named entry point stays available when linked alongside continuity_store.c. */
#define term_continuity_checkpoint __attribute__((visibility("hidden"))) journal_legacy_entry
#include "macos/compat.h"
#include "internal/session/continuity/store.c"
#undef term_continuity_checkpoint

#define JOURNAL_FILE_MAX (256u * 1024u)
#define JOURNAL_EVENTS_MAX (16u * 1024u)
#define JOURNAL_TRANSCRIPT_MAX (16u * 1024u)
#define JOURNAL_TURNS_MAX 1000000
#define NUM(o, k) json_integer_value(FIELD((o), (k)))

static bool journal_string(json_t *object, const char *key, size_t max) {
    json_t *field = FIELD(object, key);
    const char *value = json_string_value(field);
    return value && json_string_length(field) <= max && strlen(value) == json_string_length(field);
}

static bool journal_token(const char *value, size_t n) {
    return value && strlen(value) == n && strspn(value, "0123456789abcdef") == n;
}

static bool journal_record(json_t *r, const char *id, bool persisted) {
    return json_object_size(r) == 10 && same(id, STR(r, "id")) &&
           journal_string(r, "owner", 255) && journal_string(r, "root", PATH_MAX) &&
           (*STR(r, "owner") == 0) == (*STR(r, "root") == 0) &&
           journal_string(r, "provider", 256) && *STR(r, "provider") && journal_string(r, "model", 256) &&
           journal_string(r, "nonce", 32) &&
           ((!persisted && !*STR(r, "nonce")) || journal_token(STR(r, "nonce"), 32)) &&
           json_is_integer(FIELD(r, "turns")) && NUM(r, "turns") >= 0 && NUM(r, "turns") <= JOURNAL_TURNS_MAX &&
           json_is_object(FIELD(r, "context")) && journal_string(r, "events", JOURNAL_EVENTS_MAX) &&
           json_is_integer(FIELD(r, "cursor")) && NUM(r, "cursor") >= -1 && NUM(r, "cursor") <= NUM(r, "turns");
}

static bool journal_binding(json_t *a, json_t *b) {
    return same(STR(a, "id"), STR(b, "id")) && same(STR(a, "provider"), STR(b, "provider")) &&
           same(STR(a, "model"), STR(b, "model")) && same(STR(a, "owner"), STR(b, "owner")) &&
           same(STR(a, "root"), STR(b, "root")) && same(STR(a, "nonce"), STR(b, "nonce"));
}

/* The only allowed route change is a committed refusal marker naming both
 * ends of the same fenced journal transition. */
static bool journal_switch(json_t *previous, json_t *next, const char *raw) {
    if (!raw) return journal_binding(previous, next);
    if (!bounded(raw, 65536) || !same(STR(previous, "id"), STR(next, "id")) ||
        !same(STR(previous, "owner"), STR(next, "owner")) || !same(STR(previous, "root"), STR(next, "root")) ||
        !same(STR(previous, "nonce"), STR(next, "nonce"))) return false;
    json_t *marker = json_loads(raw, JSON_REJECT_DUPLICATES, NULL);
    bool ok = same(STR(marker, "type"), "model_swap") && same(STR(marker, "status"), "succeeded") &&
        json_is_object(FIELD(marker, "refusal")) &&
        same(STR(marker, "from_provider"), STR(previous, "provider")) && same(STR(marker, "from_model"), STR(previous, "model")) &&
        same(STR(marker, "to_provider"), STR(next, "provider")) && same(STR(marker, "to_model"), STR(next, "model"));
    json_decref(marker);
    return ok;
}

static bool journal_file(const struct stat *s) {
    return S_ISREG(s->st_mode) && s->st_uid == geteuid() && s->st_nlink == 1 &&
           (s->st_mode & 07777) == 0600 && s->st_size > 0 && s->st_size <= JOURNAL_FILE_MAX;
}

static bool journal_transfer(int fd, void *buf, size_t n, bool sending) {
    char *p = buf;
    while (n) {
        ssize_t size = sending ? write(fd, p, n) : read(fd, p, n);
        if (size == -1 && errno == EINTR) continue;
        if (size <= 0) return false;
        p += size;
        n -= (size_t)size;
    }
    return true;
}

static json_t *journal_read(int dir, const char *name, bool *missing) {
    struct stat before, after;
    if (fstatat(dir, name, &before, AT_SYMLINK_NOFOLLOW)) {
        *missing = errno == ENOENT;
        return NULL;
    }
    if (!journal_file(&before)) return NULL;
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return NULL;
    json_t *doc = NULL;
    if (!fstat(fd, &after) && journal_file(&after) && before.st_dev == after.st_dev &&
        before.st_ino == after.st_ino && before.st_size == after.st_size) {
        size_t n = (size_t)before.st_size;
        char *buf = malloc(n), extra;
        if (buf && journal_transfer(fd, buf, n, false)) {
            ssize_t end;
            do { end = read(fd, &extra, 1); } while (end < 0 && errno == EINTR);
            if (end == 0) doc = json_loadb(buf, n, JSON_REJECT_DUPLICATES, NULL);
        }
        free(buf);
    }
    close(fd);
    return doc;
}

static bool journal_publish(int dir, const char *name, bool missing, json_t *doc, const char *nonce) {
    char tmp[64];
    snprintf(tmp, sizeof(tmp), ".undo-%s.tmp", nonce);
    char *data = json_dumps(doc, JSON_COMPACT);
    bool ok = false;
    if (bounded(data, JOURNAL_FILE_MAX)) {
        int fd = openat(dir, tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd >= 0) {
            struct stat st;
            size_t n = strlen(data);
            bool wrote = journal_transfer(fd, data, n, true) && !fstat(fd, &st) && journal_file(&st) &&
                         st.st_size == (off_t)n && !fsync(fd);
            if (!close(fd) && wrote && !renameat2(dir, tmp, dir, name, missing ? RENAME_NOREPLACE : 0))
                ok = !fsync(dir);
            else
                unlinkat(dir, tmp, 0);
        }
    }
    free(data);
    return ok;
}

static char *journal_tools(json_t *tools) {
    if (!json_is_array(tools) || json_array_size(tools) > 64) return NULL;
    size_t index;
    json_t *field;
    json_array_foreach(tools, index, field) {
        const char *s = json_string_value(field);
        size_t n = json_string_length(field);
        if (!s || n < 1 || n > 64 ||
            strspn(s, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") != n)
            return NULL;
    }
    return json_dumps(tools, JSON_COMPACT);
}

static bool journal_markers(sqlite3 *db, const char *id, const char *extra, EVP_MD_CTX *md, sqlite3_int64 *count) {
    static const char sql[] = "SELECT m.text_content FROM main.messages m WHERE m.session_id=?1 AND "
        SESSION_REFUSAL_ROW("m") " ORDER BY m.sequence";
    sqlite3_stmt *stmt = NULL;
    bool skipped = false;
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK;
    int rc = SQLITE_ERROR;
    while (ok && (rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *text = (const char *)sqlite3_column_text(stmt, 0);
        size_t n = (size_t)sqlite3_column_bytes(stmt, 0);
        ++*count;
        if (!text || n > 65536 || memchr(text, 0, n)) { ok = false; break; }
        if (extra && same(text, extra) && !skipped) { skipped = true; continue; }
        ok = digest(md, text, n);
    }
    return sqlite3_finalize(stmt) == SQLITE_OK && ok && rc == SQLITE_DONE && (!extra || skipped);
}

/* The uncommitted visible pair is compared by digest, not retained a second
 * time. A stage is accepted only against its exact previous prefix and either
 * no append, or the one visible append which was staged. */
static bool journal_append_hash(const char *model, const char *user, const char *assistant, const char *tools,
                            char out[65]) {
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    unsigned char sum[EVP_MAX_MD_SIZE];
    unsigned len = 0;
    bool ok = md && EVP_DigestInit_ex(md, EVP_sha256(), NULL) && model && user && assistant && tools &&
              digest(md, model, strlen(model)) && digest(md, user, strlen(user)) &&
              digest(md, assistant, strlen(assistant)) && digest(md, tools, strlen(tools)) &&
              EVP_DigestFinal_ex(md, sum, &len) && len == 32;
    if (ok) hex(sum, len, out);
    EVP_MD_CTX_free(md);
    return ok;
}

static const char *journal_text(sqlite3_stmt *st, int col) {
    if (sqlite3_column_type(st, col) != SQLITE_TEXT) return NULL;
    const char *p = (const char *)sqlite3_column_text(st, col);
    return p && !memchr(p, 0, (size_t)sqlite3_column_bytes(st, col)) ? p : NULL;
}

/* Stamp the exact owner/route/session, including on zero-turn rows, and the
 * completed transcript prefix. The seal detects damage, not an adversarial
 * OS account: the same validated private-directory boundary as for checkpoints applies. */
static bool journal_stamp(sqlite3 *db, bool go, const char *path, const struct stat *st, json_t *payload,
                      bool *appended, char out[65]) {
    static const char private_query[] =
        "SELECT s.provider,s.model,'',s.created_at,s.number,t.seq,t.model,t.user_text,t.assistant_text,t.tools_json "
        "FROM blood_sessions s LEFT JOIN blood_turns t ON t.session_number=s.number "
        "WHERE s.id=? AND s.mode='chat' ORDER BY t.seq";
    static const char go_query[] =
        "SELECT s.provider,s.model,coalesce(g.agent,''),s.created_at,s.number,t.seq,t.model,t.user_text,"
        "t.assistant_text,t.tools_json,g.user_turns,g.transcript_rev "
        "FROM blood_sessions s JOIN main.sessions g ON g.id=s.id "
        "LEFT JOIN blood_turns t ON t.session_number=s.number "
        "WHERE s.id=? AND s.mode='chat' AND g.provider=s.provider AND g.provider_key=s.provider "
        "AND NOT EXISTS(SELECT 1 FROM main.messages m WHERE m.session_id=s.id AND "
        "(m.role='system' OR m.text_content IS NOT json_extract(m.parts,'$[0].Text'))) ORDER BY t.seq";
    json_t *record = FIELD(payload, "record");
    sqlite3_int64 turns = NUM(record, "turns"), seen = 0, declared = -1;
    const char *append_hash = STR(payload, "append"), *marker = STR(payload, "switch");
    sqlite3_stmt *stmt = NULL;
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    char *canonical = json_dumps(payload, JSON_COMPACT | JSON_SORT_KEYS);
    unsigned char sum[EVP_MAX_MD_SIZE];
    unsigned len = 0;
    bool ok = false;
    if (!md || !canonical || !EVP_DigestInit_ex(md, EVP_sha256(), NULL) ||
        !digest(md, path, strlen(path)) || !digest(md, &st->st_dev, sizeof(st->st_dev)) ||
        !digest(md, &st->st_ino, sizeof(st->st_ino)) || !digest(md, &st->st_uid, sizeof(st->st_uid)) ||
        !digest(md, canonical, strlen(canonical)) ||
        sqlite3_prepare_v2(db, go ? go_query : private_query, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, STR(record, "id"), -1, SQLITE_STATIC) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) goto done;
    if (go) {
        sqlite3_int64 markers = 0;
        declared = sqlite3_column_int64(stmt, 10);
        if (sqlite3_column_type(stmt, 10) != SQLITE_INTEGER || sqlite3_column_type(stmt, 11) != SQLITE_INTEGER ||
            (declared != turns && (!append_hash || declared != turns + 1)) ||
            !journal_markers(db, STR(record, "id"), declared > turns ? marker : NULL, md, &markers) ||
            sqlite3_column_int64(stmt, 11) != 2 * declared + markers)
            goto done;
    } else if (marker) goto done;
    json_t *route = marker && declared > turns ? FIELD(payload, "next") : record;
    if (!same(journal_text(stmt, 0), STR(route, "provider")) || !same(journal_text(stmt, 1), STR(route, "model")) ||
        (go && !same(journal_text(stmt, 2), STR(record, "owner")))) goto done;
    const char *provider = STR(record, "provider"), *model = STR(record, "model");
    if (!digest(md, provider, strlen(provider)) || !digest(md, model, strlen(model))) goto done;
    for (int i = 2; i < 5; i++) {
        const unsigned char *p = sqlite3_column_text(stmt, i);
        size_t n = (size_t)sqlite3_column_bytes(stmt, i);
        if (!p || memchr(p, 0, n) || !digest(md, p, n)) goto done;
    }
    if (sqlite3_column_type(stmt, 5) == SQLITE_NULL) {
        rc = sqlite3_step(stmt);
    } else {
        do {
            if (sqlite3_column_type(stmt, 5) != SQLITE_INTEGER || sqlite3_column_int64(stmt, 5) != ++seen)
                goto done;
            if (seen > turns) {
                char actual[65];
                if (seen != turns + 1 || !append_hash ||
                    !journal_append_hash(journal_text(stmt, 6), journal_text(stmt, 7), journal_text(stmt, 8),
                                     journal_text(stmt, 9), actual) ||
                    !same(actual, append_hash))
                    goto done;
            } else {
                for (int i = 6; i < 10; i++) {
                    // The compact projection labels all old turns with the
                    // session's latest model. Use the pre-switch label on
                    // both sides of this staged append.
                    const char *s = marker && i == 6 ? model : journal_text(stmt, i);
                    if (!s || !digest(md, s, strlen(s))) goto done;
                }
            }
        } while ((rc = sqlite3_step(stmt)) == SQLITE_ROW);
    }
    if (rc != SQLITE_DONE || seen < turns || (go && seen != declared) ||
        !EVP_DigestFinal_ex(md, sum, &len) || len != 32)
        goto done;
    *appended = seen > turns;
    hex(sum, len, out);
    ok = true;
done:
    free(canonical);
    EVP_MD_CTX_free(md);
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static bool journal_payload(json_t *payload, const char *id) {
    json_t *previous = FIELD(payload, "record"), *next = FIELD(payload, "next");
    if (!journal_record(previous, id, true)) return false;
    if (json_object_size(payload) == 1) return true;
    const char *marker = STR(payload, "switch");
    return json_object_size(payload) == (marker ? 4u : 3u) && journal_record(next, id, true) &&
           journal_switch(previous, next, marker) &&
           NUM(next, "turns") == NUM(previous, "turns") + 1 &&
           journal_string(payload, "append", 64) &&
           journal_token(STR(payload, "append"), 64);
}

/* A restart can acquire the prepared generation while the original editor
 * is waiting for SQLite. Recheck the exact stage inside BEGIN IMMEDIATE and
 * fence companion replacements through COMMIT. A superseded editor must not
 * append even when the DB still has the old number of exchanges. */
int journal_append_lock(sqlite3 *db, bool go, char *path, const struct stat *identity, json_t *in) {
    char *slash = strrchr(path, '/');
    const char *id = STR(in, "id");
    char file[NAME_MAX + 1], hash[65], append[65];
    if (!slash || !session_key(id) || !journal_token(STR(in, "expected_nonce"), 32) ||
        snprintf(file, sizeof(file), "%s.b5a-%s.json", slash + 1, id) > NAME_MAX)
        return -1;
    *slash = 0;
    int dir = open(*path ? path : "/", O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    *slash = '/';
    if (dir < 0) return -1;
    bool missing = false, appended = false;
    json_t *doc = !flock(dir, LOCK_EX | LOCK_NB) ? journal_read(dir, file, &missing) : NULL;
    json_t *stage = FIELD(doc, "payload");
    char *tools = journal_tools(FIELD(in, "tools"));
    bool ok = NUM(doc, "version") == 2 && json_object_size(doc) == 3 &&
              journal_payload(stage, id) && same(STR(FIELD(stage, "record"), "nonce"), STR(in, "expected_nonce")) &&
              NUM(FIELD(stage, "record"), "turns") == NUM(in, "expected_turns") &&
              same(STR(FIELD(stage, "next"), "provider"), STR(in, "provider")) &&
              same(STR(FIELD(stage, "next"), "model"), STR(in, "model")) &&
              journal_append_hash(STR(in, "model"), STR(in, "user_text"), STR(in, "assistant_text"), tools, append) &&
              same(STR(in, "model_switch") ? STR(in, "model_switch") : "",
                   STR(stage, "switch") ? STR(stage, "switch") : "") &&
              same(append, STR(stage, "append")) && journal_stamp(db, go, path, identity, stage, &appended, hash) &&
              !appended && same(hash, STR(doc, "stamp"));
    free(tools);
    json_decref(doc);
    if (ok) return dir;
    close(dir);
    return -1;
}

uint64_t term_continuity_store(const uint8_t *op, size_t op_n, const uint8_t *path, size_t path_n,
                        const uint8_t *body, size_t body_n, uint8_t *out, size_t cap) {
    if (!op) return 0;
    bool load = op_n == 4 && !memcmp(op, "load", 4), put = op_n == 3 && !memcmp(op, "put", 3);
    bool drop = op_n == 4 && !memcmp(op, "drop", 4), prepare = op_n == 7 && !memcmp(op, "prepare", 7);
    if (!out || cap < 64 || !path || !path_n || path_n >= PATH_MAX || memchr(path, 0, path_n) ||
        !body || body_n > JOURNAL_FILE_MAX || (!load && !put && !drop && !prepare))
        return 0;
    const char *error = "continuity unavailable", *reason = NULL;
    bool created = false, missing = false, go = false, appended = false;
    char raw[PATH_MAX], *absolute = NULL, file[NAME_MAX + 1], hash[65];
    memcpy(raw, path, path_n);
    raw[path_n] = 0;
    struct stat identity;
    int dir = -1;
    sqlite3 *db = NULL;
    char *reply = NULL;
    json_t *in = json_loadb((const char *)body, body_n, JSON_REJECT_DUPLICATES, NULL);
    json_t *doc = NULL, *current = NULL, *payload = NULL, *successor = NULL;
    json_t *r = prepare ? FIELD(in, "record") : in;
    const char *marker = prepare ? STR(in, "model_switch") : NULL;
    const char *id = STR(r, "id");
    if (!journal_string(r, "id", 32) || !session_key(id) ||
        ((put || prepare) && !journal_record(r, id, prepare)) ||
        session_prepare(raw, false, &absolute, &created, &reason))
        goto done;
    char *slash = strrchr(absolute, '/');
    if (!slash) goto done;
    if (snprintf(file, sizeof(file), "%s.b5a-%s.json", slash + 1, id) > NAME_MAX) {
        if (load) error = "continuity not found";
        goto done;
    }
    *slash = 0;
    dir = open(*absolute ? absolute : "/", O_DIRECTORY | (load ? O_PATH : O_RDONLY) | O_NOFOLLOW | O_CLOEXEC);
    *slash = '/';
    if (dir < 0 || (!load && flock(dir, LOCK_EX | LOCK_NB)) ||
        fstatat(dir, slash + 1, &identity, AT_SYMLINK_NOFOLLOW))
        goto done;
    doc = journal_read(dir, file, &missing);
    if (!doc && !missing) goto done;
    if (missing && load) {
        error = "continuity not found";
        goto done;
    }
    if (missing && drop) {
        error = NULL;
        reply = strdup("{}");
        goto done;
    }
    db = continuity_projection(absolute, &identity, &go, id);
    if (!db) goto done;
    error = "continuity stale";
    if (!missing) {
        if (json_object_size(doc) != 3 || !json_is_integer(FIELD(doc, "version")) ||
            !journal_string(doc, "stamp", 64) || !journal_token(STR(doc, "stamp"), 64))
            goto done;
        if (NUM(doc, "version") == 1) {
            json_t *legacy = FIELD(doc, "record");
            if (!valid(legacy, id) || !journal_token(STR(legacy, "nonce"), 32) ||
                !stamp(db, go, absolute, &identity, legacy, 0, hash) || !same(hash, STR(doc, "stamp")))
                goto done;
            current = json_copy(legacy);
            if (!current || json_object_set_new(current, "events", json_string("")) ||
                json_object_set_new(current, "cursor", json_integer(-1)) || !journal_record(current, id, true))
                goto done;
        } else if (NUM(doc, "version") == 2) {
            // Preserve the ordinary top-level record shape outside the
            // two-checkpoint prepare transition.
            json_t *saved = FIELD(doc, "payload");
            if (!saved) {
                payload = json_pack("{s:O}", "record", FIELD(doc, "record"));
                saved = payload;
            }
            if (!journal_payload(saved, id) || !journal_stamp(db, go, absolute, &identity, saved, &appended, hash) ||
                !same(hash, STR(doc, "stamp")))
                goto done;
            current = json_incref(FIELD(saved, appended ? "next" : "record"));
            json_decref(payload);
            payload = NULL;
        } else {
            goto done;
        }
        if (drop && (!same(STR(current, "nonce"), STR(in, "nonce")) ||
                     !same(STR(current, "owner"), STR(in, "owner")) || !same(STR(current, "root"), STR(in, "root"))))
            goto done;
        if ((put || prepare) && (!journal_switch(current, r, marker) ||
                                 NUM(r, "turns") != NUM(current, "turns") + (prepare ? 1 : 0)))
            goto done;
    } else if (!put || *STR(r, "nonce")) {
        goto done;
    }
    if (put || prepare) {
        char append[65], nonce[33];
        unsigned char bytes[16];
        if (prepare) {
            // Check the exact pre-append ledger. The successor may settle
            // receipts against its pairs; the stamp covers both projections.
            if (json_object_size(in) != (marker ? 6u : 5u) || !journal_string(in, "user_text", JOURNAL_TRANSCRIPT_MAX) ||
                !journal_string(in, "assistant_text", JOURNAL_TRANSCRIPT_MAX) || !*STR(in, "assistant_text") ||
                !journal_string(in, "previous_events", JOURNAL_EVENTS_MAX) ||
                !same(STR(current, "events"), STR(in, "previous_events")))
                goto done;
            char *tools = journal_tools(FIELD(in, "tools"));
            bool matched = journal_append_hash(STR(r, "model"), STR(in, "user_text"), STR(in, "assistant_text"),
                                           tools, append);
            free(tools);
            if (!matched) goto done;
        }
        error = "continuity unavailable";
        if (getrandom(bytes, sizeof(bytes), 0) != sizeof(bytes)) goto done;
        hex(bytes, sizeof(bytes), nonce);
        if (json_object_set_new(r, "nonce", json_string(nonce)) ||
            (prepare && json_object_set_new(current, "nonce", json_string(nonce))))
            goto done;
        payload = prepare ? json_pack("{s:O,s:O,s:s}", "record", current, "next", r, "append", append)
                          : json_pack("{s:O}", "record", r);
        if (marker && (!payload || json_object_set(payload, "switch", FIELD(in, "model_switch")))) goto done;
        if (!payload || !journal_stamp(db, go, absolute, &identity, payload, &appended, hash) || appended)
            goto done;
        successor = json_pack("{s:i,s:s,s:O}", "version", 2, "stamp", hash,
                              prepare ? "payload" : "record", prepare ? payload : r);
        reply = json_dumps(r, JSON_COMPACT);
        if (!successor || !bounded(reply, cap - 1) || !journal_publish(dir, file, missing, successor, nonce))
            goto done;
    } else {
        error = "continuity unavailable";
        reply = drop ? strdup("{}") : json_dumps(current, JSON_COMPACT);
        if (!bounded(reply, cap - 1) || (drop && (unlinkat(dir, file, 0) || fsync(dir))))
            goto done;
    }
    error = NULL;
done:
    sqlite3_close_v2(db);
    if (dir >= 0) close(dir);
    free(absolute);
    json_decref(successor);
    json_decref(payload);
    json_decref(current);
    json_decref(doc);
    json_decref(in);
    if (!reply && !error) error = "continuity unavailable";
    const char *message = error ? error : reply;
    size_t n = strlen(message);
    out[0] = error ? '-' : '+';
    memcpy(out + 1, message, n);
    free(reply);
    return n + 1;
}
