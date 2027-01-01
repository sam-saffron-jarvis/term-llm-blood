#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/sqliteutil/store.h"
#include "internal/session/migrate/session_migrate.h"
#include "internal/app/proxy/legacyconfig/migrate.h"
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <limits.h>
static int legacy_session(sqlite3 *db) {
    // Private Blood CLI schemas v1/v2. Transcribe only after validating the
    // original broker layout. Original private source never changes.
    if (db_num(db, "PRAGMA application_id") != 0x424c4453)
        return -1;
    int v = db_num(db, "PRAGMA user_version");
    if (v != 1 && v != 2)
        return -1;
    if (db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='table'") != v + 1 ||
        db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type IN ('trigger','view')") != 0)
        return -1;
    if (db_exec(db, "PRAGMA foreign_keys=ON;BEGIN IMMEDIATE;") || db_fresh(db, "sessions") ||
        db_exec(db, "PRAGMA application_id=0;PRAGMA user_version=0;CREATE TEMP TABLE db_session_snapshot(number "
                     "INTEGER,id TEXT,turns INTEGER,name TEXT);") ||
        (v == 1 &&
         db_exec(db,
                  "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY,name TEXT NOT NULL)")) ||
        db_flush(db, NULL))
        return -1;
    if (db_num(db, "SELECT (SELECT count(*) FROM sessions)=(SELECT count(*) FROM blood_sessions) AND "
                    "(SELECT count(*) FROM messages)=2*(SELECT count(*) FROM blood_turns)") != 1)
        return -1;
    return db_exec(
        db, "DROP TABLE blood_session_names;DROP TABLE blood_turns;DROP TABLE blood_sessions;COMMIT");
}
static int upgrade_copy(const char *kind, char *file) {
    sqlite3 *db = NULL;
    int rc = -1;
    if (sqlite3_open_v2(file, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW, NULL) ||
        db_exec(db, "PRAGMA trusted_schema=OFF;") || db_integrity(db))
        goto done;
    int count = db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='table'");
    if (count < 1)
        goto done;
    int private_session = !strcmp(kind, "sessions") && db_table(db, "blood_sessions") == 1;
    if (private_session) {
        if (legacy_session(db))
            goto done;
    } else if (!strcmp(kind, "sessions") && db_table(db, "chats") == 1) {
        if (db_web_open(db))
            goto done;
    } else if (!strcmp(kind, "jobs") && (db_table(db, "jobs") == 1 || db_table(db, "jobs_v2") == 1)) {
        if (db_exec(db, "PRAGMA foreign_keys=ON;BEGIN IMMEDIATE;") || db_job_schema(db) ||
            db_exec(db, "COMMIT"))
            goto done;
    } else if (!strcmp(kind, "sessions")) {
        if (session_migrate(db) != SQLITE_OK)
            goto done;
    } else if (!strcmp(kind, "proxy")) {
        if (proxy_migrate(db) == SQLITE_OK)
            rc = 0;
        goto done; /* proxy_migrate validates the upgraded copy before commit. */
    }
    rc = db_current(db, kind) || db_shape(db, kind) || db_integrity(db) ? -1 : 0;
done:
    if (db && sqlite3_close(db))
        return -1;
    return rc;
}
static int quiet_file(const char *name) {
    char p[PATH_MAX];
    struct stat st;
    const char *suffix[] = {"-wal", "-shm", "-journal"};
    for (int i = 0; i < 3; i++) {
        if (snprintf(p, sizeof p, "%s%s", name, suffix[i]) >= (int)sizeof p || !lstat(p, &st) ||
            errno != ENOENT)
            return 0;
    }
    return 1;
}
int db_copy(const char *kind, const char *src, const char *dest) {
    if (*src != '/' || *dest != '/' || !quiet_file(src) || !quiet_file(dest) ||
        strlen(dest) > PATH_MAX - 100 || !strrchr(dest, '/')[1])
        return -1;
    int fd = open(src, O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK | O_RDONLY);
    if (fd < 0)
        return -1;
    struct stat a, b;
    int rc = -1, out = -1;
    char base[PATH_MAX], tmp[PATH_MAX + 40], p[PATH_MAX + 50];
    strcpy(base, dest);
    *strrchr(base, '/') = 0;
    if (fstat(fd, &a) || !S_ISREG(a.st_mode) || a.st_uid != geteuid() || a.st_nlink != 1 ||
        (a.st_mode & 077) || a.st_size < 100 || !lstat(dest, &b) || errno != ENOENT || lstat(base, &b) ||
        !S_ISDIR(b.st_mode) || b.st_uid != geteuid() || (b.st_mode & 077))
        goto done;
    strcat(base, "/.dbcp-XXXXXX");
    if (!mkdtemp(base))
        goto done;
    snprintf(tmp, sizeof tmp, "%s/copy.db", base);
    out = open(tmp, O_WRONLY | O_CLOEXEC | O_CREAT | O_EXCL, 0600);
    if (out < 0)
        goto cleanup;
    char buf[65536];
    ssize_t n;
    off_t size = 0;
    while ((n = read(fd, buf, sizeof buf)) > 0) {
        if (write(out, buf, n) != n)
            goto cleanup;
        size += n;
    }
    if (n < 0 || size != a.st_size || fsync(out) || fstat(fd, &b) || a.st_size != b.st_size ||
        a.st_mtim.tv_sec != b.st_mtim.tv_sec || a.st_mtim.tv_nsec != b.st_mtim.tv_nsec ||
        !quiet_file(src))
        goto cleanup;
    close(out);
    out = -1;
    if (upgrade_copy(kind, tmp) || !quiet_file(tmp) || !quiet_file(dest) || link(tmp, dest))
        goto cleanup;
    rc = 0;
cleanup:
    if (out >= 0)
        close(out);
    const char *suffix[] = {"", "-shm", "-wal", "-journal"};
    for (int i = 0; i < 4; i++) {
        snprintf(p, sizeof p, "%s%s", tmp, suffix[i]);
        unlink(p);
    }
    rmdir(base);
done:
    close(fd);
    return rc;
}
