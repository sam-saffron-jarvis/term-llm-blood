#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/session/db.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <openssl/evp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

/* Versioned private companion, never a second writer to the session DB. The
 * transcript always commits first. A crash between commits is therefore a
 * detectable stale snapshot, not a reason to reconstruct or run a tool. */
#define MAX_PACKET (128u * 1024u)
#define FIELD(o, k) json_object_get((o), (k))
#define STR(o, k) json_string_value(FIELD((o), (k)))
extern sqlite3 *continuity_projection(const char *, const struct stat *, bool *, const char *);

static bool same(const char *a, const char *b) { return a && b && !strcmp(a, b); }
static bool bounded(const char *s, size_t lim) { return s && strlen(s) <= lim; }
static bool session_key(const char *id) {
    if (!id || strlen(id) != 32)
        return false;
    for (int i = 0; i < 32; ++i) {
        if (i == 8 || i == 15) {
            if (id[i] != '-')
                return false;
        } else if (!strchr(i < 16 ? "0123456789" : "0123456789abcdef", id[i]))
            return false;
    }
    return true;
}

static void hex(const unsigned char *bytes, size_t n, char *out) {
    const char *alphabet = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) {
        *out++ = alphabet[bytes[i] >> 4];
        *out++ = alphabet[bytes[i] & 15];
    }
    *out = 0;
}

static bool digest(EVP_MD_CTX *md, const void *p, size_t n) {
    return EVP_DigestUpdate(md, &n, sizeof(n)) && EVP_DigestUpdate(md, p, n);
}

/* Bind to the exact database, profile, route, row, revision and visible
 * transcript. For an append also check the previous prefix before publishing
 * the successor. The digest detects damage; it is NOT a MAC. As with sessions,
 * the private directory and current OS user are the trust boundary. */
static bool stamp(sqlite3 *db, bool go, const char *path, const struct stat *st, json_t *record, int extra,
                  char out[65]) {
    static const char private_query[] =
        "SELECT s.provider,s.model,'',s.created_at,s.number,t.seq,t.user_text,t.assistant_text,t.tools_json "
        "FROM blood_sessions s JOIN blood_turns t ON t.session_number=s.number "
        "WHERE s.id=? AND s.mode='chat' ORDER BY t.seq";
    static const char go_query[] =
        "SELECT "
        "s.provider,s.model,coalesce(g.agent,''),s.created_at,s.number,t.seq,t.user_text,t.assistant_text,t."
        "tools_json "
        "FROM blood_sessions s JOIN blood_turns t ON t.session_number=s.number "
        "JOIN main.sessions g ON g.id=s.id WHERE s.id=? AND s.mode='chat' AND g.user_turns=? "
        "AND g.transcript_rev=? AND g.provider=s.provider AND g.provider_key=s.provider "
        "AND NOT EXISTS(SELECT 1 FROM main.messages m WHERE m.session_id=s.id AND "
        "(m.role='system' OR m.text_content IS NOT json_extract(m.parts,'$[0].Text'))) ORDER BY t.seq";
    sqlite3_stmt *stmt = NULL;
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    char *canonical = json_dumps(record, JSON_COMPACT | JSON_SORT_KEYS);
    sqlite3_int64 turns = json_integer_value(FIELD(record, "turns"));
    int rc, seen = 0;
    bool ok = false;
    unsigned char sum[EVP_MAX_MD_SIZE];
    unsigned len = 0;
    if (!md || !canonical || turns < 1 || turns > 1000000 || !EVP_DigestInit_ex(md, EVP_sha256(), NULL) ||
        !digest(md, path, strlen(path)) || !digest(md, &st->st_dev, sizeof(st->st_dev)) ||
        !digest(md, &st->st_ino, sizeof(st->st_ino)) || !digest(md, canonical, strlen(canonical)) ||
        sqlite3_prepare_v2(db, go ? go_query : private_query, -1, &stmt, NULL) ||
        sqlite3_bind_text(stmt, 1, STR(record, "id"), -1, SQLITE_STATIC))
        goto done;
    if (go &&
        (sqlite3_bind_int64(stmt, 2, turns + extra) || sqlite3_bind_int64(stmt, 3, 2 * (turns + extra))))
        goto done;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (++seen != sqlite3_column_int64(stmt, 5) || seen > turns + extra)
            goto done;
        if (seen > turns)
            continue;
        // A private v1/v2 store has no agent column. Only a newly created
        // chat can enroll; its owner is bound by the stamped record and
        // rechecked against the trusted installed registry on cold startup.
        if (!same((const char *)sqlite3_column_text(stmt, 0), STR(record, "provider")) ||
            !same((const char *)sqlite3_column_text(stmt, 1), STR(record, "model")) ||
            (go && !same((const char *)sqlite3_column_text(stmt, 2), STR(record, "owner"))))
            goto done;
        for (int i = 0; i < 9; i++) {
            const unsigned char *p = sqlite3_column_text(stmt, i);
            size_t n = sqlite3_column_bytes(stmt, i);
            if (!p || memchr(p, 0, n) || !digest(md, p, n))
                goto done;
        }
    }
    if (rc != SQLITE_DONE || seen != turns + extra || !EVP_DigestFinal_ex(md, sum, &len) || len != 32)
        goto done;
    hex(sum, len, out);
    ok = true;
done:
    free(canonical);
    EVP_MD_CTX_free(md);
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static bool private(const struct stat *s) {
    return S_ISREG(s->st_mode) && s->st_uid == geteuid() && s->st_nlink == 1 &&
           (s->st_mode & 07777) == 0600 && s->st_size > 0 && s->st_size <= MAX_PACKET;
}

static json_t *read_record(int dir, const char *name, bool *missing) {
    struct stat s, actual;
    if (fstatat(dir, name, &s, AT_SYMLINK_NOFOLLOW) < 0) {
        *missing = errno == ENOENT;
        return NULL;
    }
    if (!private(&s))
        return NULL;
    int fd = openat(dir, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0)
        return NULL;
    json_t *doc = NULL;
    if (!fstat(fd, &actual) && private(&actual) && actual.st_dev == s.st_dev && actual.st_ino == s.st_ino) {
        char *buf = malloc(s.st_size);
        if (buf && read(fd, buf, s.st_size) == s.st_size)
            doc = json_loadb(buf, s.st_size, JSON_REJECT_DUPLICATES, NULL);
        free(buf);
    }
    close(fd);
    return doc;
}

static bool publish(int dir, const char *name, bool first, json_t *record, const char *stamp) {
    char tmp[64];
    snprintf(tmp, sizeof(tmp), ".b5a-%s.tmp", STR(record, "nonce"));
    json_t *doc = json_pack("{s:i,s:s,s:O}", "version", 1, "stamp", stamp, "record", record);
    char *data = doc ? json_dumps(doc, JSON_COMPACT) : NULL;
    json_decref(doc);
    bool ok = false;
    if (bounded(data, MAX_PACKET)) {
        int fd = openat(dir, tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd >= 0) {
            size_t n = strlen(data);
            struct stat st;
            bool wrote = write(fd, data, n) == (ssize_t)n && !fstat(fd, &st) && private(&st) && !fsync(fd);
            if (!close(fd) && wrote && !renameat2(dir, tmp, dir, name, first ? RENAME_NOREPLACE : 0))
                ok = !fsync(dir);
            else
                unlinkat(dir, tmp, 0);
        }
    }
    free(data);
    return ok;
}

static bool valid(json_t *r, const char *id) {
    return json_object_size(r) == 8 && same(id, STR(r, "id")) && bounded(STR(r, "owner"), 255) &&
           bounded(STR(r, "root"), PATH_MAX) && bounded(STR(r, "nonce"), 32) &&
           bounded(STR(r, "provider"), 256) && bounded(STR(r, "model"), 256) &&
           json_is_integer(FIELD(r, "turns")) && json_is_object(FIELD(r, "context"));
}

uint64_t term_continuity_checkpoint(const uint8_t *op, size_t op_n, const uint8_t *path, size_t path_n,
                        const uint8_t *body, size_t body_n, uint8_t *out, size_t cap) {
    bool load = op_n == 4 && !memcmp(op, "load", 4), put = op_n == 3 && !memcmp(op, "put", 3);
    bool drop = op_n == 4 && !memcmp(op, "drop", 4);
    if (!out || cap < MAX_PACKET + 1 || !path || !path_n || path_n >= PATH_MAX || memchr(path, 0, path_n) ||
        !body || body_n > MAX_PACKET || (!load && !put && !drop))
        return 0;
    const char *error = "continuity unavailable", *reason = NULL;
    json_t *in = json_loadb((const char *)body, body_n, JSON_REJECT_DUPLICATES, NULL), *doc = NULL;
    const char *id = STR(in, "id");
    bool created = false, missing = false, go = false;
    char raw[PATH_MAX], *absolute = NULL, file[NAME_MAX + 1], hash[65];
    memcpy(raw, path, path_n);
    raw[path_n] = 0;
    int dir = -1;
    sqlite3 *db = NULL;
    struct stat identity;
    char *reply = NULL;
    if (!session_key(id) || (put && !valid(in, id)) ||
        session_prepare(raw, false, &absolute, &created, &reason))
        goto done;
    char *slash = strrchr(absolute, '/');
    if (!slash)
        goto done;
    // Existing journals already carry the .b5a- suffix on disk; keep it.
    if (snprintf(file, sizeof(file), "%s.b5a-%s.json", slash + 1, id) > NAME_MAX) {
        if (load)
            error = "continuity not found"; // No such leaf can exist here.
        goto done;
    }
    *slash = 0;
    dir = open(*absolute ? absolute : "/", O_DIRECTORY | (load ? O_PATH : O_RDONLY) | O_NOFOLLOW | O_CLOEXEC);
    *slash = '/';
    // Readers pin one complete file via openat. Only CAS writers and
    // removals need the nonblocking directory lock; unrelated legacy loads
    // require neither a readable directory nor a new lock file.
    if (dir < 0 || (!load && flock(dir, LOCK_EX | LOCK_NB)) ||
        fstatat(dir, slash + 1, &identity, AT_SYMLINK_NOFOLLOW))
        goto done;
    doc = read_record(dir, file, &missing);
    if (!doc && !missing)
        goto done;
    if (missing && load) {
        error = "continuity not found";
        goto done;
    }
    json_t *old = FIELD(doc, "record");
    if (!missing && (json_object_size(doc) != 3 || json_integer_value(FIELD(doc, "version")) != 1 ||
                     !valid(old, id) || !STR(doc, "stamp")))
        goto done;
    db = continuity_projection(absolute, &identity, &go, id);
    if (!db)
        goto done;
    error = "continuity stale";
    if (!missing) {
        int extra = 0;
        if (!load && (!same(STR(old, "nonce"), STR(in, "nonce")) ||
                      !same(STR(old, "owner"), STR(in, "owner")) || !same(STR(old, "root"), STR(in, "root"))))
            goto done;
        if (put && json_integer_value(FIELD(in, "turns")) > json_integer_value(FIELD(old, "turns")))
            extra = 1;
        if (!stamp(db, go, absolute, &identity, old, extra, hash) || !same(hash, STR(doc, "stamp")))
            goto done;
    } else if (put && (!same(STR(in, "nonce"), "") || json_integer_value(FIELD(in, "turns")) != 1))
        goto done;
    if (put) {
        unsigned char bytes[16];
        char nonce[33];
        if (getrandom(bytes, sizeof(bytes), 0) != sizeof(bytes))
            goto done;
        hex(bytes, sizeof(bytes), nonce);
        if (json_object_set_new(in, "nonce", json_string(nonce)) ||
            !stamp(db, go, absolute, &identity, in, 0, hash))
            goto done;
    }
    error = "continuity unavailable";
    reply = drop ? strdup("{}") : json_dumps(load ? old : in, JSON_COMPACT);
    if (!bounded(reply, MAX_PACKET) || (put && !publish(dir, file, missing, in, hash)) ||
        (drop && !missing && (unlinkat(dir, file, 0) || fsync(dir))))
        goto done;
    error = NULL;
done:
    sqlite3_close_v2(db);
    if (dir >= 0)
        close(dir);
    free(absolute);
    json_decref(doc);
    json_decref(in);
    const char *message = error ? error : reply;
    size_t n = strlen(message);
    out[0] = error ? '-' : '+';
    memcpy(out + 1, message, n);
    free(reply);
    return n + 1;
}
