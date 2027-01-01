#define _GNU_SOURCE
#include "internal/memory/memory.h"
#include "internal/memory/schema.inc"
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
static json_t *del(Mem *m) {
    json_t *o = mm_get(m);
    if (!o)
        return NULL;
    int rc = mm_drop(m, o);
    json_decref(o);
    return rc ? NULL : json_true();
}
typedef struct {
    const char *op;
    json_t *(*call)(Mem *);
    int positional, write, limit;
    const char *flags;
} Handler;
static const Handler handlers[] = {
    {"fragments add", mm_add, 1, 1, 0, " content source "},
    {"fragments update", mm_update, 1, 1, 0, " content "},
    {"fragments delete", del, 1, 1, 0, ""},
    {"fragments show", mm_get, 1, 0, 0, " no-path "},
    {"fragments sources", mm_sources, 1, 0, 0, ""},
    {"fragments list", mm_list, 0, 0, 0, " limit since filter-path "},
    {"fragments gc", mm_gc, 0, 0, 0, " preview-decay half-life delete "},
    {"search", mm_search, 1, 0, 6,
     " limit touch decay freshness recency bm25-only freshness-half-life no-decay "},
    {"status", mm_status, 0, 0, 0, ""},
    {"insights add", mm_iadd, 0, 1, 0, " content compact category trigger confidence "},
    {"insights update", mm_iupdate, 1, 1, 0, " content compact "},
    {"insights delete", mm_idelete, 1, 1, 0, ""},
    {"insights reinforce", mm_ireinforce, 1, 1, 0, ""},
    {"insights list", mm_ilist, 0, 0, 20, " limit "},
    {"insights search", mm_ilist, 1, 0, 5, " limit "},
    {"insights expand", mm_iexpand, 1, 0, 0, " max-tokens "},
    {"insights decay", mm_idecay, 0, 1, 0, " half-life "},
    {"insights gc", mm_igc, 0, 1, 0, " min-confidence "}};
static int blank(const char *s) { return !s || !s[strspn(s, " \t\r\n\f\v")]; }
static int decimal(const char *s, double *v) {
    char *end;
    errno = 0;
    *v = strtod(s, &end);
    return errno || *end || s == end || !isfinite(*v) || *v < 0;
}
static int count(const char *s, int *v) {
    if (!*s || s[strspn(s, "0123456789")] || strlen(s) > 7 || atoi(s) > 1000000)
        return -1;
    *v = atoi(s);
    return 0;
}
static const Handler *parse(Mem *m, json_t *args, json_t *opts, const char **dbpath) {
    const char *pos[3];
    size_t n = 0;
    int literal = 0;
    size_t i;
    json_t *item;
    json_array_foreach(args, i, item) {
        const char *s = json_string_value(item);
        if (!s)
            return NULL;
        if (!literal && !strcmp(s, "--")) {
            literal = 1;
            continue;
        }
        if (literal || strncmp(s, "--", 2)) {
            if (n == 3 || blank(s))
                return NULL;
            pos[n++] = s;
            continue;
        }
        s += 2;
        size_t len = strcspn(s, "=");
        if (len == 0 || len > 32 || len != strspn(s, "abcdefghijklmnopqrstuvwxyz0123456789-"))
            return NULL;
        char key[33], token[36];
        memcpy(key, s, len);
        key[len] = 0;
        snprintf(token, sizeof(token), " %s ", key);
        if (json_object_get(opts, key))
            return NULL;
        const char *v = "1";
        if (strstr(" json dry-run preview-decay delete touch decay freshness recency no-path "
                   "no-decay bm25-only ",
                   token)) {
            if (s[len])
                return NULL;
        } else if (s[len])
            v = s + len + 1;
        else {
            v = json_string_value(json_array_get(args, ++i));
            if (!v || !strncmp(v, "--", 2))
                return NULL;
        }
        if (json_object_set_new(opts, key, json_string(v)))
            return NULL;
    }
    if (!n)
        return NULL;
    int group = !strcmp(pos[0], "fragments") || !strcmp(pos[0], "insights");
    if (group && n < 2)
        return NULL;
    char name[64];
    if (snprintf(name, sizeof(name), "%s%s%s", pos[0], group ? " " : "", group ? pos[1] : "") >=
        (int)sizeof(name))
        return NULL;
    const Handler *h = NULL;
    for (i = 0; i < sizeof(handlers) / sizeof(*h); i++)
        if (!strcmp(name, handlers[i].op))
            h = &handlers[i];
    if (!h || n != (size_t)(1 + group + h->positional))
        return NULL;
    m->op = h->op;
    m->arg = h->positional ? pos[n - 1] : "";
    m->limit = h->limit;
    m->tokens = 500;
    m->half = 30;
    m->confidence = .5;
    m->min_conf = .1;
    const char *key;
    json_object_foreach(opts, key, item) {
        char flag[36];
        snprintf(flag, sizeof(flag), " %s ", key);
        if (!strstr(" db agent json dry-run ", flag) && !strstr(h->flags, flag))
            return NULL;
    }
#define HAS(x) (json_object_get(opts, x) != NULL)
#define VAL(x) mm_s(opts, x)
    *dbpath = VAL("db");
    m->agent = VAL("agent");
    m->content = VAL("content");
    m->source = HAS("source") ? VAL("source") : "manual";
    m->filter = VAL("filter-path");
    m->category = VAL("category");
    m->trigger = VAL("trigger");
    m->compact = VAL("compact");
    m->remove = HAS("delete");
    m->preview = HAS("preview-decay");
    m->as_json = HAS("json");
    m->no_path = HAS("no-path");
    m->touch = HAS("touch");
    m->dry = HAS("dry-run");
    m->decay = HAS("decay");
    m->freshness = HAS("freshness") || HAS("recency");
    if ((m->remove && m->preview) || (m->as_json && m->no_path) || blank(m->source))
        return NULL;
    if ((HAS("agent") || h->write || m->remove || m->touch || h->call == mm_iexpand) &&
        blank(m->agent))
        return NULL;
    if (h->write && h->positional && !strncmp(name, "insights ", 9)) {
        errno = 0;
        if (m->arg[strspn(m->arg, "0123456789")] || strtoll(m->arg, NULL, 10) <= 0 || errno)
            return NULL;
    }
    if (HAS("limit") && count(VAL("limit"), &m->limit))
        return NULL;
    if (HAS("max-tokens") && count(VAL("max-tokens"), &m->tokens))
        return NULL;
    if (HAS("confidence") && decimal(VAL("confidence"), &m->confidence))
        return NULL;
    if (HAS("min-confidence") && decimal(VAL("min-confidence"), &m->min_conf))
        return NULL;
    if (HAS("half-life") && decimal(VAL("half-life"), &m->half))
        return NULL;
    if (HAS("freshness-half-life") && decimal(VAL("freshness-half-life"), &m->half))
        return NULL;
    if (m->half <= 0 || m->confidence > 1 || m->min_conf > 1 || m->tokens <= 0)
        return NULL;
    if (HAS("since")) {
        long long sec;
        if (mm_duration(VAL("since"), &sec))
            return NULL;
        m->since = sec ? time(NULL) - sec : 0;
    }
    if (strstr(h->flags, " content ")) {
        if (!HAS("content")) {
            if (isatty(0))
                return NULL;
            char *buf = malloc(1048577);
            if (!buf)
                return NULL;
            size_t z = fread(buf, 1, 1048577, stdin);
            json_t *v =
                (ferror(stdin) || z > 1048576 || memchr(buf, 0, z)) ? NULL : json_stringn(buf, z);
            free(buf);
            if (!v || json_object_set_new(opts, "content", v))
                return NULL;
            m->content = VAL("content");
        }
        if (blank(m->content))
            return NULL;
    }
    return h;
}
static int open_store(Mem *m, const char *path, int create, int write) {
    if (*path != '/' || strstr(path, "/../") || strstr(path, "/./"))
        return -1;
    struct stat st;
    int absent = lstat(path, &st) != 0;
    if (absent) {
        if (errno != ENOENT || (!create && write))
            return -1;
        if (m->dry || !write)
            path = ":memory:";
        else {
            int fd = open(path, O_RDWR | O_EXCL | O_CREAT | O_CLOEXEC, 0600);
            if (fd < 0)
                return -1;
            close(fd);
        }
    } else if (!S_ISREG(st.st_mode) || st.st_uid != geteuid() || st.st_nlink != 1)
        return -1;
    int mode = write ? SQLITE_OPEN_READWRITE : SQLITE_OPEN_READONLY;
    if (absent && (m->dry || !write))
        mode = SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE;
    if (sqlite3_open_v2(path, &m->db, mode | SQLITE_OPEN_NOFOLLOW, NULL))
        return -1;
    sqlite3 *db = m->db;
    sqlite3_busy_timeout(db, 4000);
    if (db_register_timestamp(db) ||
        db_exec(db, "PRAGMA foreign_keys=ON;PRAGMA trusted_schema=OFF;") ||
        db_exec(db, write ? "BEGIN IMMEDIATE" : "BEGIN"))
        return -1;
    if ((create || absent) && db_num(db, "SELECT count(*) FROM sqlite_schema") == 0) {
        if (db_exec(db, memory_schema) ||
            db_exec(
                db,
                "INSERT INTO memory_meta VALUES('schema_version','12'),('fts_initialized','1')"))
            return -1;
    }
    if (db_num(db, "SELECT count(*) FROM memory_meta WHERE (key='schema_version' AND value='12') "
                    "OR (key='fts_initialized' AND value='1')") != 2 ||
        db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='trigger'") != 0)
        return -1;
    return 0;
}
uint64_t term_memory_command(const uint8_t *input, size_t len) {
    json_t *args = json_loadb((const char *)input, len, 0, NULL), *opts = json_object(),
           *result = NULL;
    int rc = 1;
    Mem m = {0};
    char stamp[48];
    struct timespec t;
    struct tm tm;
    clock_gettime(CLOCK_REALTIME, &t);
    gmtime_r(&t.tv_sec, &tm);
    strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M:%S", &tm);
    snprintf(stamp + 19, sizeof(stamp) - 19, ".%09ldZ", t.tv_nsec);
    m.now = stamp;
    const char *path = NULL;
    if (!json_is_array(args) || !opts)
        goto out;
    const Handler *h = parse(&m, args, opts, &path);
    if (!h)
        goto out;
    if (open_store(&m, path, h->call == mm_add || h->call == mm_iadd,
                   h->write || m.touch || m.remove))
        goto out;
    result = h->call(&m);
    if (!result || db_exec(m.db, m.dry ? "ROLLBACK" : "COMMIT"))
        goto out;
    if (m.as_json) {
        if (!json_dumpf(result, stdout, JSON_COMPACT | JSON_ENCODE_ANY) && putchar('\n') != EOF)
            rc = 0;
    } else if (!mm_render(&m, result))
        rc = 0;
out:
    if (m.db)
        sqlite3_close(m.db);
    json_decref(result);
    json_decref(args);
    json_decref(opts);
    return rc;
}
