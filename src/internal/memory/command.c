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
static int mkdir_p(const char *dir) {
    char buf[PATH_MAX];
    size_t len = strlen(dir);
    if (!len || len >= sizeof buf || dir[0] != '/')
        return -1;
    memcpy(buf, dir, len + 1);
    for (char *p = buf + 1; *p; p++) {
        if (*p == '/') {
            *p = 0;
            if (mkdir(buf, 0700) && errno != EEXIST)
                return -1;
            *p = '/';
        }
    }
    if (mkdir(buf, 0700) && errno != EEXIST)
        return -1;
    return 0;
}
static int resolve_db_path(const char *raw, char out[PATH_MAX]) {
    if (!raw || !*raw) {
        const char *xdg = getenv("XDG_DATA_HOME");
        const char *home = getenv("HOME");
        int n;
        if (xdg && *xdg == '/')
            n = snprintf(out, PATH_MAX, "%s/term-llm/memory.db", xdg);
        else if (home && *home == '/')
            n = snprintf(out, PATH_MAX, "%s/.local/share/term-llm/memory.db", home);
        else
            return -1;
        return (n > 0 && n < PATH_MAX) ? 0 : -1;
    }
    if (!strcmp(raw, ":memory:"))
        return -1;
    if (raw[0] == '~' && (raw[1] == '/' || raw[1] == '\0')) {
        const char *home = getenv("HOME");
        if (!home || *home != '/')
            return -1;
        int n = snprintf(out, PATH_MAX, "%s%s", home, raw + 1);
        if (n <= 0 || n >= PATH_MAX)
            return -1;
    } else if (raw[0] == '/') {
        if (strlen(raw) >= PATH_MAX)
            return -1;
        strcpy(out, raw);
    } else {
        char cwd[PATH_MAX];
        if (!getcwd(cwd, sizeof cwd))
            return -1;
        int n = snprintf(out, PATH_MAX, "%s/%s", cwd, raw);
        if (n <= 0 || n >= PATH_MAX)
            return -1;
    }
    if (strstr(out, "/../") || strstr(out, "/./"))
        return -1;
    size_t len = strlen(out);
    if ((len >= 3 && !strcmp(out + len - 3, "/..")) ||
        (len >= 2 && !strcmp(out + len - 2, "/.")))
        return -1;
    return 0;
}
static int mem_col_exists(sqlite3 *db, const char *table, const char *col) {
    char *sql = sqlite3_mprintf(
        "SELECT count(*) FROM pragma_table_info(%Q) WHERE name=%Q", table, col);
    if (!sql)
        return -1;
    int n = db_num(db, sql);
    sqlite3_free(sql);
    return n;
}
static int mem_add_col(sqlite3 *db, const char *table, const char *col, const char *def) {
    int exists = mem_col_exists(db, table, col);
    if (exists < 0)
        return -1;
    if (exists > 0)
        return 0;
    char *sql = sqlite3_mprintf("ALTER TABLE \"%w\" ADD COLUMN \"%w\" %s", table, col, def);
    if (!sql)
        return -1;
    int rc = db_exec(db, sql);
    sqlite3_free(sql);
    return rc;
}
static int mem_schema_version(sqlite3 *db, int *present, int *version) {
    *present = 0;
    *version = 0;
    if (db_table(db, "memory_meta") != 1)
        return 0;
    sqlite3_stmt *q = NULL;
    if (sqlite3_prepare_v2(db, "SELECT value FROM memory_meta WHERE key='schema_version'", -1, &q,
                           NULL) != SQLITE_OK)
        return -1;
    int rc = sqlite3_step(q);
    int ok = 0;
    if (rc == SQLITE_DONE) {
        ok = 1;
    } else if (rc == SQLITE_ROW && sqlite3_column_type(q, 0) == SQLITE_TEXT) {
        const char *s = (const char *)sqlite3_column_text(q, 0);
        if (s && *s && !s[strspn(s, "0123456789")] && strlen(s) <= 7) {
            *present = 1;
            *version = atoi(s);
            ok = sqlite3_step(q) == SQLITE_DONE;
        }
    }
    return (sqlite3_finalize(q) == SQLITE_OK && ok) ? 0 : -1;
}
static int mem_migrate_to_v12(sqlite3 *db, int current) {
    static const char *const cols[] = {
        "compact_content",    "search_prefix_0", "search_prefix_1", "search_prefix_2",
        "search_prefix_3",    "search_prefix_4", "search_prefix_5", "search_prefix_6",
        "search_prefix_7",    "search_tail_norm", "search_vector_norm",
    };
    static const char *const defs[] = {
        "TEXT NOT NULL DEFAULT ''", "REAL NOT NULL DEFAULT 0", "REAL NOT NULL DEFAULT 0",
        "REAL NOT NULL DEFAULT 0",  "REAL NOT NULL DEFAULT 0", "REAL NOT NULL DEFAULT 0",
        "REAL NOT NULL DEFAULT 0",  "REAL NOT NULL DEFAULT 0", "REAL NOT NULL DEFAULT 0",
        "REAL NOT NULL DEFAULT -1", "REAL NOT NULL DEFAULT -1",
    };
    if (current < 0 || current >= 12)
        return -1;
    for (int step = current + 1; step <= 11; step++) {
        const char *tbl = step == 1 ? "memory_insights" : "memory_embeddings";
        if (db_table(db, tbl) == 1 && mem_add_col(db, tbl, cols[step - 1], defs[step - 1]))
            return -1;
    }
    if (db_exec(db, memory_schema))
        return -1;
    static const char canon_v12[] =
        "DROP INDEX IF EXISTS idx_memory_embeddings_provider_model_dimensions;"
        "DROP INDEX IF EXISTS idx_memory_embeddings_vector_search_cover;"
        "ALTER TABLE memory_embeddings RENAME TO memory_embeddings_old;"
        "CREATE TABLE memory_embeddings ("
        "    fragment_id         TEXT NOT NULL REFERENCES memory_fragments(id) ON DELETE CASCADE,"
        "    provider            TEXT NOT NULL,"
        "    model               TEXT NOT NULL,"
        "    dimensions          INTEGER NOT NULL,"
        "    vector              BLOB NOT NULL,"
        "    search_prefix_0     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_1     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_2     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_3     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_4     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_5     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_6     REAL NOT NULL DEFAULT 0,"
        "    search_prefix_7     REAL NOT NULL DEFAULT 0,"
        "    search_tail_norm    REAL NOT NULL DEFAULT -1,"
        "    search_vector_norm  REAL NOT NULL DEFAULT -1,"
        "    embedded_at         DATETIME NOT NULL,"
        "    PRIMARY KEY (fragment_id, provider, model)"
        ");"
        "INSERT INTO memory_embeddings(fragment_id,provider,model,dimensions,vector,"
        "search_prefix_0,search_prefix_1,search_prefix_2,search_prefix_3,"
        "search_prefix_4,search_prefix_5,search_prefix_6,search_prefix_7,"
        "search_tail_norm,search_vector_norm,embedded_at) "
        "SELECT fragment_id,provider,model,dimensions,vector,"
        "search_prefix_0,search_prefix_1,search_prefix_2,search_prefix_3,"
        "search_prefix_4,search_prefix_5,search_prefix_6,search_prefix_7,"
        "search_tail_norm,search_vector_norm,embedded_at FROM memory_embeddings_old;"
        "DROP TABLE memory_embeddings_old;"
        "CREATE INDEX idx_memory_embeddings_provider_model_dimensions ON "
        "memory_embeddings(provider, model, dimensions);"
        "CREATE INDEX IF NOT EXISTS idx_memory_embeddings_vector_search_cover ON memory_embeddings("
        "    provider, model, dimensions, fragment_id, search_vector_norm, search_tail_norm,"
        "    search_prefix_0, search_prefix_1, search_prefix_2, search_prefix_3,"
        "    search_prefix_4, search_prefix_5, search_prefix_6, search_prefix_7"
        ");"
        "DROP INDEX IF EXISTS idx_insights_agent;"
        "ALTER TABLE memory_insights RENAME TO memory_insights_old;"
        "CREATE TABLE memory_insights ("
        "    id                  INTEGER PRIMARY KEY AUTOINCREMENT,"
        "    agent               TEXT NOT NULL,"
        "    content             TEXT NOT NULL,"
        "    compact_content     TEXT NOT NULL DEFAULT '',"
        "    category            TEXT NOT NULL DEFAULT '',"
        "    trigger_desc        TEXT NOT NULL DEFAULT '',"
        "    confidence          REAL NOT NULL DEFAULT 0.5,"
        "    reinforcement_count INTEGER NOT NULL DEFAULT 1,"
        "    created_at          DATETIME NOT NULL DEFAULT (datetime('now')),"
        "    last_reinforced     DATETIME NOT NULL DEFAULT (datetime('now'))"
        ");"
        "INSERT INTO memory_insights(id,agent,content,compact_content,category,trigger_desc,"
        "confidence,reinforcement_count,created_at,last_reinforced) "
        "SELECT id,agent,content,compact_content,category,trigger_desc,"
        "confidence,reinforcement_count,created_at,last_reinforced FROM memory_insights_old;"
        "DROP TABLE memory_insights_old;"
        "CREATE INDEX idx_insights_agent ON memory_insights(agent);"
        "INSERT OR REPLACE INTO memory_meta(key,value) VALUES('schema_version','12');";
    if (db_exec(db, canon_v12))
        return -1;
    if (db_num(db, "SELECT count(*) FROM memory_meta WHERE key='fts_initialized' AND value='1'") !=
        1) {
        if (db_exec(db, "INSERT INTO memory_fts(memory_fts) VALUES('rebuild');"
                        "INSERT INTO generated_images_fts(generated_images_fts) VALUES('rebuild');"
                        "INSERT INTO memory_insights_fts(memory_insights_fts) VALUES('rebuild');"
                        "INSERT OR REPLACE INTO memory_meta(key,value) VALUES('fts_initialized','1');"))
            return -1;
    }
    return 0;
}
static int open_store(Mem *m, const char *raw_path, int create, int write, int *needs_wal) {
    *needs_wal = 0;
    char resolved[PATH_MAX];
    if (resolve_db_path(raw_path, resolved))
        return -1;
    const char *path = resolved;
    struct stat st;
    int absent = lstat(path, &st) != 0;
    int in_memory = 0;
    if (absent) {
        if (errno != ENOENT || (!create && write))
            return -1;
        if (m->dry || !write) {
            path = ":memory:";
            in_memory = 1;
        } else {
            char dir[PATH_MAX];
            strcpy(dir, path);
            char *slash = strrchr(dir, '/');
            if (!slash || slash == dir)
                return -1;
            *slash = 0;
            if (mkdir_p(dir))
                return -1;
            int fd = open(path, O_RDWR | O_EXCL | O_CREAT | O_CLOEXEC, 0600);
            if (fd < 0 && errno != EEXIST)
                return -1;
            if (fd >= 0)
                close(fd);
            else
                absent = 0;
        }
    }
    if (!in_memory && !absent) {
        if (lstat(path, &st) || !S_ISREG(st.st_mode) || st.st_uid != geteuid() || st.st_nlink != 1)
            return -1;
    }
    /* Open READWRITE even for reads so SQLite can read Go-created WAL databases
     * when -shm is absent, then enforce PRAGMA query_only=ON for read ops. */
    int open_flags = (in_memory ? (SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE)
                                : SQLITE_OPEN_READWRITE) |
                     SQLITE_OPEN_NOFOLLOW;
    int ro_fallback = 0;
    if (sqlite3_open_v2(path, &m->db, open_flags, NULL) != SQLITE_OK) {
        if (m->db) {
            sqlite3_close(m->db);
            m->db = NULL;
        }
        if (write || in_memory ||
            sqlite3_open_v2(path, &m->db, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOFOLLOW, NULL) !=
                SQLITE_OK)
            return -1;
        ro_fallback = 1;
    }
    sqlite3 *db = m->db;
    if (!in_memory && !ro_fallback) {
        int persist_wal = 0;
        sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist_wal);
    }
    sqlite3_busy_timeout(db, 5000);
    if (db_register_timestamp(db) ||
        db_exec(db, "PRAGMA foreign_keys=ON;PRAGMA trusted_schema=OFF;"))
        return -1;
    if (!write && !in_memory && db_exec(db, "PRAGMA query_only=ON;"))
        return -1;
    if (db_exec(db, (write || in_memory) ? "BEGIN IMMEDIATE" : "BEGIN"))
        return -1;
    if ((create || absent) && db_num(db, "SELECT count(*) FROM sqlite_schema") == 0) {
        if (db_exec(db, memory_schema) ||
            db_exec(db, "INSERT INTO memory_meta VALUES('schema_version','12'),('fts_initialized','1')"))
            return -1;
        *needs_wal = !in_memory && !m->dry;
    } else {
        if (db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='trigger'") != 0)
            return -1;
        int present = 0, version = 0;
        if (mem_schema_version(db, &present, &version))
            return -1;
        if (!present) {
            /* Legacy unversioned Go memory DB must contain memory_embeddings. */
            if (db_table(db, "memory_embeddings") != 1 || m->dry || ro_fallback)
                return -1;
            if (!write && db_exec(db, "ROLLBACK;PRAGMA query_only=OFF;BEGIN IMMEDIATE"))
                return -1;
            if (mem_migrate_to_v12(db, 0))
                return -1;
            if (!write) {
                if (db_exec(db, "COMMIT;PRAGMA query_only=ON;BEGIN"))
                    return -1;
            } else {
                *needs_wal = !in_memory;
            }
        } else if (version > 12) {
            return -1;
        } else if (version < 12) {
            if (m->dry || ro_fallback)
                return -1;
            if (!write && db_exec(db, "ROLLBACK;PRAGMA query_only=OFF;BEGIN IMMEDIATE"))
                return -1;
            if (mem_migrate_to_v12(db, version))
                return -1;
            if (!write) {
                if (db_exec(db, "COMMIT;PRAGMA query_only=ON;BEGIN"))
                    return -1;
            } else {
                *needs_wal = !in_memory;
            }
        } else {
            *needs_wal = write && !in_memory && !m->dry;
        }
    }
    if (db_num(db, "SELECT count(*) FROM memory_meta WHERE (key='schema_version' AND value='12') "
                    "OR (key='fts_initialized' AND value='1')") != 2 ||
        db_num(db, "SELECT count(*) FROM sqlite_schema WHERE type='trigger'") != 0)
        return -1;
    return 0;
}
static void ensure_wal(sqlite3 *db) {
    int persist = 0;
    sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist);
    sqlite3_stmt *q = NULL;
    int is_wal = 0;
    if (sqlite3_prepare_v2(db, "PRAGMA main.journal_mode", -1, &q, NULL) == SQLITE_OK &&
        sqlite3_step(q) == SQLITE_ROW) {
        const char *mode = (const char *)sqlite3_column_text(q, 0);
        is_wal = mode && sqlite3_stricmp(mode, "wal") == 0;
    }
    sqlite3_finalize(q);
    if (!is_wal)
        db_exec(db, "PRAGMA journal_mode=WAL;");
    db_exec(db, "PRAGMA synchronous=NORMAL;");
}
uint64_t term_memory_command(const uint8_t *input, size_t len) {
    json_t *args = json_loadb((const char *)input, len, 0, NULL), *opts = json_object(),
           *result = NULL;
    int rc = 1, needs_wal = 0;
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
                   h->write || m.touch || m.remove, &needs_wal))
        goto out;
    result = h->call(&m);
    if (!result || db_exec(m.db, m.dry ? "ROLLBACK" : "COMMIT"))
        goto out;
    if (needs_wal)
        ensure_wal(m.db);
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
