#define _GNU_SOURCE
#include "internal/sqliteutil/store.h"
#include "internal/app/proxy/listener/native.h"
#include "internal/app/proxy/proxy.h"
#include <errno.h>
#include <fcntl.h>
#include <openssl/rand.h>
#include <openssl/sha.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
extern size_t term_profile_yaml(const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *,
                                size_t);
static void hex(unsigned char data[32], char out[65]) {
    for (int i = 0; i < 32; i++)
        sprintf(out + 2 * i, "%02x", data[i]);
}
int proxy_digest(const char *s, char out[65]) {
    unsigned char buf[32];
    if (!SHA256((const unsigned char *)s, strlen(s), buf))
        return 0;
    hex(buf, out);
    return 1;
}
static char *load(const char *path, int secret) {
    struct stat st;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0)
        return NULL;
    char *s = NULL;
    ssize_t n;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == geteuid() &&
        !(st.st_mode & (secret ? 077 : 022)) && st.st_size > 0 &&
        st.st_size <= (secret ? 4096 : 65536)) {
        s = malloc(st.st_size + 1);
        if (s) {
            n = read(fd, s, st.st_size + 1);
            if (n != st.st_size || memchr(s, 0, n)) {
                free(s);
                s = NULL;
            } else {
                s[n] = 0;
                if (secret) {
                    while (n > 0 && (s[n - 1] == '\r' || s[n - 1] == '\n'))
                        s[--n] = 0;
                    for (ssize_t i = 0; i < n; i++)
                        if ((unsigned char)s[i] <= 32 || (unsigned char)s[i] >= 127) {
                            n = 0;
                            break;
                        }
                    if (!n) {
                        free(s);
                        s = NULL;
                    }
                }
            }
        }
    }
    close(fd);
    return s;
}
static int storage(Proxy *p, const char *dir, const char *hash) {
    char path[4096];
    struct stat st;
    int lock;
    if (!*dir || snprintf(path, sizeof path, "%s/blood-proxy.sqlite3", dir) >= (int)sizeof path)
        return 0;
    if (mkdir(dir, 0700) && errno != EEXIST)
        return 0;
    lock = open(dir, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC | O_RDONLY);
    // The process holds the directory lock for the lifetime of this listener.
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB) || fstat(lock, &st) || st.st_uid != geteuid() ||
        (st.st_mode & 077))
        return 0;
    if (!lstat(path, &st) && (!S_ISREG(st.st_mode) || st.st_uid != geteuid() || (st.st_mode & 077)))
        return 0;
    if (sqlite3_open_v2(path, &p->db,
                        SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_NOFOLLOW,
                        NULL) != SQLITE_OK)
        return 0;
    return !db_proxy(p->db, p->cfg, hash, &p->rev);
}
int proxy_init(Proxy *p, json_t *opts) {
    char *admin = load(js_text(opts, "admin"), 1);
    if (!admin || strlen(admin) < 32 || !proxy_digest(admin, p->admin))
        return 0;
    char *yaml = load(js_text(opts, "config"), 0);
    uint8_t out[262144];
    if (!yaml)
        return 0;
    size_t n = term_profile_yaml((const uint8_t *)"agent", 5, (uint8_t *)yaml, strlen(yaml), out,
                                 sizeof out);
    free(yaml);
    if (n < 2 || out[0] != '+')
        return 0;
    p->cfg = json_loadb((char *)out + 1, n - 1, JSON_REJECT_DUPLICATES, NULL);
    if (!p->cfg || !proxy_config(p->cfg))
        return 0;
    // The old opt-in doubles as a strict local-only operator mode.
    if (getenv("TERM_PROXY_NATIVE")) {
        size_t i;
        json_t *route;
        json_array_foreach(json_object_get(p->cfg, "routes"), i, route) {
            if (json_is_true(json_object_get(route, "enabled")) &&
                strncmp(js_text(route, "upstream"), "http://127.0.0.1:", 17)) {
                fputs("TERM_PROXY_NATIVE=1 requires loopback HTTP routes; unset it for native "
                      "HTTPS.\n",
                      stderr);
                return 0;
            }
        }
    }
    p->keys = json_object();
    const char *name;
    json_t *ref;
    json_object_foreach(json_object_get(p->cfg, "secrets"), name, ref) {
        char *value = load(js_text(ref, "file"), 1);
        if (!value || !strcmp(value, admin) ||
            json_object_set_new(p->keys, name, json_string(value)))
            return 0;
        free(value);
    }
    free(admin);
    char hash[65];
    char *canon = json_dumps(p->cfg, JSON_COMPACT | JSON_SORT_KEYS);
    if (!canon || !proxy_digest(canon, hash))
        return 0;
    free(canon);
    return storage(p, js_text(opts, "state"), hash);
}
json_t *proxy_issue(Proxy *p, json_t *body, int *code) {
    *code = 400;
    const char *name = js_text(body, "name");
    if (!proxy_keys(body, "name revision providers grants") || !*name || strlen(name) > 80 ||
        strlen(name) != json_string_length(json_object_get(body, "name")) ||
        !json_is_integer(json_object_get(body, "revision")))
        return NULL;
    if (json_integer_value(json_object_get(body, "revision")) != p->rev) {
        *code = 409;
        return NULL;
    }
    json_t *routes = json_object_get(body, "grants"),
           *providers = json_object_get(body, "providers");
    if (!!routes == !!providers)
        return NULL;
    json_t *g = routes ? proxy_explicit_grants(p->cfg, routes) : proxy_grants(p->cfg, providers);
    if (!g)
        return NULL;
    *code = 500;
    unsigned char data[32];
    char token[72] = "sk-tlp-", digest[65], id[40];
    sqlite3_stmt *s = NULL;
    json_t *response = NULL;
    char *raw = json_dumps(g, JSON_COMPACT);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    int64_t now = ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
    if (!raw || RAND_bytes(data, sizeof data) != 1 || js_id("c_", id))
        goto done;
    hex(data, token + 7);
    if (!proxy_digest(token, digest) || !strcmp(p->admin, digest))
        goto done;
    if (db_exec(p->db, "BEGIN IMMEDIATE"))
        goto done;
    if (sqlite3_prepare_v2(p->db, "INSERT INTO callers(id,name,hash,created) VALUES(?,?,?,?)", -1,
                           &s, NULL))
        goto done;
    sqlite3_bind_text(s, 1, id, -1, SQLITE_STATIC);
    sqlite3_bind_text(s, 2, name, -1, SQLITE_STATIC);
    sqlite3_bind_text(s, 3, digest, -1, SQLITE_STATIC);
    sqlite3_bind_int64(s, 4, now);
    if (sqlite3_step(s) == SQLITE_DONE && !db_grant_insert(p->db, id, g)) {
        response = json_pack("{s:{s:s,s:s,s:O,s:I,s:b},s:s}", "caller", "id", id, "name", name,
                             "grants", g, "created", (json_int_t)now, "revoked", 0, "token", token);
        if (response && !db_exec(p->db, "COMMIT"))
            *code = 201;
        else {
            json_decref(response);
            response = NULL;
        }
    }
done:
    sqlite3_finalize(s);
    if (!sqlite3_get_autocommit(p->db))
        db_exec(p->db, "ROLLBACK");
    free(raw);
    json_decref(g);
    return response;
}
int proxy_revoke(Proxy *p, const char *id) {
    sqlite3_stmt *s = NULL;
    if (!*id)
        return 400;
    if (sqlite3_prepare_v2(p->db, "UPDATE callers SET revoked=1 WHERE id=?", -1, &s, NULL))
        return 500;
    sqlite3_bind_text(s, 1, id, -1, SQLITE_STATIC);
    int code = sqlite3_step(s) != SQLITE_DONE ? 500 : sqlite3_changes(p->db) ? 200 : 404;
    sqlite3_finalize(s);
    return code;
}
