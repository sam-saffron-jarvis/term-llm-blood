#define _GNU_SOURCE
#include "db22.h"
#include "db22_pin.inc"
#include <errno.h>
#include <unistd.h>
#include <openssl/evp.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <limits.h>
#include <sys/prctl.h>
// The only Go dependency for the DB commands is the explicitly requested
// historical migrator. It cannot be reached from serve, ask, chat or check.
static int pinned_helper(void) {
    char path[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", path, sizeof(path) - 1);
    if (n < 1 || n >= (ssize_t)sizeof(path) - 1)
        return -1;
    path[n] = 0;
    char *leaf = strrchr(path, '/');
    if (!leaf || leaf - path > PATH_MAX - 48)
        return -1;
    strcpy(leaf + 1, "term-llm-db-migrate");
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0)
        return -1;
    struct stat st;
    int ok = !fstat(fd, &st) && S_ISREG(st.st_mode) && (st.st_uid == geteuid() || st.st_uid == 0) &&
             !(st.st_mode & 022) && st.st_size == D22_SIZE;
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    unsigned char buf[32768], sum[32];
    unsigned int len = 0;
    ok = ok && md && EVP_DigestInit_ex(md, EVP_sha256(), NULL);
    while (ok && (n = read(fd, buf, sizeof buf)) > 0)
        ok = EVP_DigestUpdate(md, buf, n);
    ok = ok && !n && EVP_DigestFinal_ex(md, sum, &len) && len == 32 && !memcmp(sum, d22_pin, 32);
    EVP_MD_CTX_free(md);
    if (!ok) {
        close(fd);
        return -1;
    }
    return fd;
}
static int migrate(const char *kind, char *copy) {
    int fd = pinned_helper();
    if (fd < 0)
        return -1;
    pid_t child = fork();
    if (child == 0) {
        char *args[] = {"term-llm-db-migrate", (char *)kind, copy, NULL};
        char *env[] = {"PATH=/usr/bin:/bin", "HOME=/nonexistent", "GOMAXPROCS=2", NULL};
        int out = open("/dev/null", O_RDWR);
        if (out < 0 || dup2(out, 0) < 0 || dup2(out, 1) < 0 || dup2(out, 2) < 0 ||
            prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
            _exit(126);
        if (fd != 3 && dup3(fd, 3, O_CLOEXEC) < 0)
            _exit(126);
        if (close_range(4, ~0u, 0))
            _exit(126);
        fexecve(3, args, env);
        _exit(127);
    }
    close(fd);
    if (child < 0)
        return -1;
    int status = 0;
    pid_t p;
    do {
        p = waitpid(child, &status, 0);
    } while (p < 0 && errno == EINTR);
    return p == child && WIFEXITED(status) && !WEXITSTATUS(status) ? 0 : -1;
}
static int legacy_session(sqlite3 *db) {
    // Private Blood CLI schemas v1/v2. Transcribe only after validating the
    // original broker layout. Original private source never changes.
    if (d22_num(db, "PRAGMA application_id") != 0x424c4453)
        return -1;
    int v = d22_num(db, "PRAGMA user_version");
    if (v != 1 && v != 2)
        return -1;
    if (d22_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='table'") != v + 1 ||
        d22_num(db, "SELECT count(*) FROM sqlite_schema WHERE type IN ('trigger','view')") != 0)
        return -1;
    if (d22_exec(db, "PRAGMA foreign_keys=ON;BEGIN IMMEDIATE;") || d22_fresh(db, "sessions") ||
        d22_exec(db, "PRAGMA application_id=0;PRAGMA user_version=0;CREATE TEMP TABLE d22_before(number "
                     "INTEGER,id TEXT,turns INTEGER,name TEXT);") ||
        (v == 1 &&
         d22_exec(db,
                  "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY,name TEXT NOT NULL)")) ||
        d22_flush(db, NULL))
        return -1;
    if (d22_num(db, "SELECT (SELECT count(*) FROM sessions)=(SELECT count(*) FROM blood_sessions) AND "
                    "(SELECT count(*) FROM messages)=2*(SELECT count(*) FROM blood_turns)") != 1)
        return -1;
    return d22_exec(
        db, "DROP TABLE blood_session_names;DROP TABLE blood_turns;DROP TABLE blood_sessions;COMMIT");
}
static int upgrade_copy(const char *kind, char *file) {
    sqlite3 *db = NULL;
    int rc = -1;
    if (sqlite3_open_v2(file, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW, NULL) ||
        d22_exec(db, "PRAGMA trusted_schema=OFF;") || d22_integrity(db))
        goto done;
    int count = d22_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='table'");
    if (count < 1)
        goto done;
    int private_session = !strcmp(kind, "sessions") && d22_table(db, "blood_sessions") == 1;
    if (private_session) {
        if (legacy_session(db))
            goto done;
    } else if (!strcmp(kind, "sessions") && d22_table(db, "chats") == 1) {
        if (d22_web_open(db))
            goto done;
    } else if (!strcmp(kind, "jobs") && (d22_table(db, "jobs") == 1 || d22_table(db, "jobs_v2") == 1)) {
        if (d22_exec(db, "PRAGMA foreign_keys=ON;BEGIN IMMEDIATE;") || d22_job_schema(db) ||
            d22_exec(db, "COMMIT"))
            goto done;
    } else if (!strcmp(kind, "sessions") && d22_num(db, "SELECT version FROM schema_version") == 86) {
        if (d22_exec(db, "BEGIN IMMEDIATE; CREATE TABLE session_spill_counters (session_id TEXT PRIMARY "
                         "KEY REFERENCES sessions(id) ON DELETE CASCADE,last_reserved INTEGER NOT NULL "
                         "DEFAULT 0 CHECK (last_reserved >= 0));UPDATE schema_version SET version=87 "
                         "WHERE version=86;COMMIT"))
            goto done;
    } else if (d22_current(db, kind)) {
        if (d22_num(db, "PRAGMA application_id") != 0)
            goto done;
        if (!strcmp(kind, "jobs") && d22_table(db, "jobs_v2") != 1)
            goto done;
        if (!strcmp(kind, "proxy") &&
            (d22_table(db, "configuration") != 1 || d22_num(db, "PRAGMA user_version") < 1))
            goto done;
        if (!strcmp(kind, "sessions") &&
            (d22_table(db, "sessions") != 1 || d22_table(db, "messages") != 1))
            goto done;
        if (sqlite3_close(db))
            goto done;
        db = NULL;
        if (migrate(kind, file) ||
            sqlite3_open_v2(file, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW, NULL))
            goto done;
    }
    rc = d22_current(db, kind) || d22_shape(db, kind) || d22_integrity(db) ? -1 : 0;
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
int d22_copy(const char *kind, const char *src, const char *dest) {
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
    strcat(base, "/.db22-XXXXXX");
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
