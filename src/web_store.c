// Private, single-writer web store using the pinned Go session schema. Anonymous
// in-memory storage when sessions.enabled is false. A client ID is consumed
// before dispatch, even when the upstream connection ends ambiguously.
#define _GNU_SOURCE
#include "db22.h"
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
static int lockfd = -1;
static int execute(const char *sql) { return sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK; }
static int store_open(int persist) {
    if (db)
        return 0;
    char path[4096] = ":memory:";
    if (persist) {
        const char *home = getenv("HOME"), *xdg = getenv("XDG_DATA_HOME");
        if (!home || *home != '/')
            return 0;
        char dir[4040];
        int n = xdg && *xdg == '/' ? snprintf(dir, sizeof dir, "%s/term-llm-blood", xdg)
                                   : snprintf(dir, sizeof dir, "%s/.local/share/term-llm-blood", home);
        if (n < 0 || n >= (int)sizeof dir)
            return 0;
        for (char *p = dir + 1; *p; p++)
            if (*p == '/') {
                *p = 0;
                mkdir(dir, 0700);
                *p = '/';
            }
        mkdir(dir, 0700);
        struct stat s;
        if (lstat(dir, &s) || !S_ISDIR(s.st_mode) || s.st_uid != geteuid() || (s.st_mode & 077))
            return 0;
        snprintf(path, sizeof path, "%s/web.sqlite3", dir);
        lockfd = open(path, O_CLOEXEC | O_RDWR | O_CREAT | O_NOFOLLOW, 0600);
        if (lockfd < 0 || fstat(lockfd, &s) || !S_ISREG(s.st_mode) || s.st_uid != geteuid() ||
            (s.st_mode & 077) || s.st_nlink != 1 || flock(lockfd, LOCK_EX | LOCK_NB))
            return 0;
    }
    if (sqlite3_open_v2(path, &db,
                        SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE |
                            SQLITE_OPEN_PRIVATECACHE,
                        NULL) != SQLITE_OK)
        return 0;
    sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 8388608);
    return d22_web_open(db) == 0;
}
static const char *getstr(json_t *j, const char *key) {
    return json_string_value(json_object_get(j, key));
}
static json_t *admit(json_t *arg) {
    const char *id = getstr(arg, "id"), *client = getstr(arg, "client");
    if (!id || !client || strlen(client) > 256)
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
static json_t *save(json_t *val) {
    if (!execute("BEGIN IMMEDIATE"))
        return NULL;
    if (!d22_web_save(db, val) && execute("COMMIT"))
        return json_object();
    execute("ROLLBACK");
    return NULL;
}
uint64_t term_web_store(uint64_t op, const uint8_t *data, size_t len, uint8_t *out, size_t cap) {
    if (op == 0)
        return store_open(len > 0);
    if (!db)
        return 0;
    json_t *v = NULL,
           *arg = len ? json_loadb((const char *)data, len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (op == 1)
        v = d22_web_list(db);
    if (op == 2 && getstr(arg, "id"))
        v = d22_web_read(db, getstr(arg, "id"));
    if (op == 3 && arg)
        v = admit(arg);
    if (op == 4 && arg)
        v = save(arg);
    json_decref(arg);
    if (!v)
        return 0;
    size_t n = json_dumpb(v, (char *)out, cap, JSON_COMPACT);
    json_decref(v);
    return n <= cap ? n : 0;
}
