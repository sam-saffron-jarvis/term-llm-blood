#define _GNU_SOURCE
#include "internal/sqliteutil/store.h"
#include "internal/app/proxy/proxy.h"
#include <ctype.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
// Static inference subset of grantscope.Scope.Destination. No relay,
// subscription, exchange, redirect, template, SRV or composite routes.
static int route_authority(json_t *r, char out[65]) {
    const char *url = js_text(r, "upstream"), *sep = strstr(url, "://");
    if (!sep)
        return -1;
    const char *start = sep + 3, *slash = strchr(start, '/');
    size_t n = slash ? (size_t)(slash - start) : strlen(start);
    if (n > 276)
        return -1;
    char host[277], origin[330], base[1030];
    for (size_t i = 0; i < n; i++)
        host[i] = (char)tolower((unsigned char)start[i]);
    host[n] = 0;
    char *port = strchr(host, ':');
    int num = !strncmp(url, "https:", 6) ? 443 : 80;
    if (port) {
        *port++ = 0;
        num = atoi(port);
    }
    snprintf(origin, sizeof origin, "%.*s://%s:%d", (int)(sep - url), url, host, num);
    snprintf(base, sizeof base, "%s/", slash ? slash : "");
    const char *ref =
        js_text(json_object_get(json_object_get(r, "set_headers"), "Authorization"), "secret");
    json_t *doc = json_pack("{s:s,s:s,s:[{s:s,s:s,s:s,s:n}],s:O}", "Origin", origin, "Base", base,
                            "Rules", "Header", "authorization", "Secret", ref, "Prefix", "Bearer ",
                            "Value", "Allow", json_object_get(r, "allow"));
    if (!doc)
        return -1;
    char *text = json_dumps(doc, JSON_COMPACT | JSON_PRESERVE_ORDER);
    json_decref(doc);
    int ok = text && proxy_digest(text, out);
    free(text);
    return ok ? 0 : -1;
}
int db_current_routes(sqlite3 *db, json_t *cfg) {
    if (db_exec(db, "CREATE TEMP TABLE current_routes(name TEXT PRIMARY KEY,authority TEXT NOT NULL)"))
        return -1;
    json_t *r;
    size_t i;
    json_array_foreach(json_object_get(cfg, "routes"), i, r) {
        if (!json_is_true(json_object_get(r, "enabled")))
            continue;
        char authority[65];
        if (route_authority(r, authority))
            return -1;
        char *sql = sqlite3_mprintf("INSERT INTO temp.current_routes VALUES(%Q,%Q)", js_text(r, "name"),
                                    authority);
        int rc = sql ? db_exec(db, sql) : -1;
        sqlite3_free(sql);
        if (rc)
            return -1;
    }
    return 0;
}
// Operator-file fingerprint is local policy, not part of Go's configuration
// payload. Go's file-mode configuration row retains its original JSON.
static int stamp(sqlite3 *db, const char *hash, int save) {
    const char *path = sqlite3_db_filename(db, "main");
    char file[4200], tmp[4240], old[65];
    if (!path)
        return -1;
    snprintf(file, sizeof file, "%s.operator", path);
    if (!save) {
        int fd = open(file, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
        if (fd < 0)
            return errno == ENOENT ? 0 : -1;
        struct stat st;
        int good = !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == geteuid() &&
                   !(st.st_mode & 077) && read(fd, old, 65) == 64;
        close(fd);
        return good ? memcmp(old, hash, 64) != 0 : -1;
    }
    snprintf(tmp, sizeof tmp, "%s.XXXXXX", file);
    int fd = mkstemp(tmp);
    if (fd < 0)
        return -1;
    int ok = write(fd, hash, 64) == 64 && !fsync(fd);
    if (close(fd) || !ok || rename(tmp, file)) {
        unlink(tmp);
        return -1;
    }
    return 0;
}
int db_proxy(sqlite3 *db, json_t *cfg, const char *hash, int64_t *rev) {
    if (db_exec(db, "PRAGMA trusted_schema=OFF;PRAGMA foreign_keys=ON;BEGIN IMMEDIATE") ||
        db_current_routes(db, cfg))
        goto fail;
    int v = db_num(db, "PRAGMA user_version"), changed = stamp(db, hash, 0);
    if (changed < 0)
        goto fail;
    int count = db_num(
        db, "SELECT count(*) FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'");
    if (v == 0 && count == 0) {
        if (db_fresh(db, "proxy"))
            goto fail;
    } else if (v == 0 && count == 2 && db_table(db, "authority") == 1 &&
               db_table(db, "callers") == 1) {
        int prior = db_num(db, "SELECT rev FROM authority WHERE id=1");
        if (prior < 1)
            goto fail;
        char *sql = sqlite3_mprintf("SELECT hash<>%Q FROM authority WHERE id=1", hash);
        if (!sql)
            goto fail;
        changed = db_num(db, sql);
        sqlite3_free(sql);
        if (changed < 0 || db_exec(db, "ALTER TABLE callers RENAME TO old_callers") ||
            db_fresh(db, "proxy"))
            goto fail;
        if (changed && db_exec(db, "UPDATE old_callers SET revoked=1"))
            goto fail;
        if (db_proxy_old(db, prior) ||
            db_exec(db, "UPDATE configuration SET revision=(SELECT rev FROM authority);DROP TABLE "
                         "authority;DROP TABLE old_callers"))
            goto fail;
    } else if (v == 16) {
        if (db_exec(db,
                     "CREATE TABLE spend_rollup (slot INTEGER NOT NULL, owner TEXT NOT NULL, revision "
                     "INTEGER NOT NULL, caller TEXT NOT NULL, micros INTEGER NOT NULL, unpriced INTEGER "
                     "NOT NULL, unavailable INTEGER NOT NULL, PRIMARY KEY(slot, owner, revision, "
                     "caller)) WITHOUT ROWID;INSERT OR IGNORE INTO money_rollup_dirty(slot,revision) "
                     "SELECT slot,randomblob(16) FROM money_rollup WHERE projection=1 AND slot >= "
                     "unixepoch('now','-33 days')/900 GROUP BY slot; PRAGMA user_version=17"))
            goto fail;
    } else if (v != 17)
        goto fail;
    if (db_current(db, "proxy") || db_integrity(db))
        goto fail;
    // Keep Go custody and managed account state out of the static-only server.
    if (db_num(db,
                "SELECT count(*) FROM configuration WHERE id=1 AND json_extract(data,'$.routes')='[]' "
                "AND json_extract(data,'$.providers')='{}' AND NOT EXISTS(SELECT 1 FROM json_each(data) "
                "WHERE key NOT IN ('routes','providers') AND type!='null')") != 1 ||
        db_num(db, "SELECT (SELECT count(*) FROM accounts)+(SELECT count(*) FROM mcp_servers)+(SELECT "
                    "count(*) FROM secrets)") != 0)
        goto fail;
    if (changed && db_exec(db, "DELETE FROM grants WHERE caller IN (SELECT id FROM callers WHERE "
                                "created_by='') AND route IN (SELECT name FROM temp.current_routes)"))
        goto fail;
    if (db_exec(db, "UPDATE configuration SET revision=revision+1 WHERE revision=0") ||
        (changed && db_exec(db, "UPDATE configuration SET revision=revision+1")))
        goto fail;
    *rev = db_num(db, "SELECT revision FROM configuration WHERE id=1");
    if (*rev <= 0 || db_exec(db, "COMMIT"))
        goto fail;
    return stamp(db, hash, 1);
fail:
    db_exec(db, "ROLLBACK");
    return -1;
}
