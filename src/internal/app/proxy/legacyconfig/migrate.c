#include "internal/app/proxy/legacyconfig/migrate.h"
#include "internal/sqliteutil/store.h"

/* Go's EqualFold with an ASCII comparison target. The only non-ASCII
 * simple-fold peers for ASCII letters are Kelvin sign and long s. */
int migration_equal_fold(const char *value, const char *ascii) {
    const unsigned char *p = (const unsigned char *)value;
    for (; *ascii; ascii++) {
        unsigned char a = (unsigned char)*ascii, b = *p;
        if (!b) return 0;
        if (b == 0xe2 && p[1] == 0x84 && p[2] == 0xaa) {
            b = 'k'; p += 3;
        } else if (b == 0xc5 && p[1] == 0xbf) {
            b = 's'; p += 2;
        } else {
            p++;
        }
        if (a >= 'A' && a <= 'Z') a = (unsigned char)(a + 'a' - 'A');
        if (b >= 'A' && b <= 'Z') b = (unsigned char)(b + 'a' - 'A');
        if (a != b) return 0;
    }
    return !*p;
}

/* db_shape compares index keys and trigger names, not SQL bodies, which
 * matters for the request-path expression index and the caller uniqueness
 * predicate. Refuse unexpected code before any historical data writes. */
static int schema_code(sqlite3 *db, sqlite3 *reference) {
    if (db_num(db, "SELECT count(*) FROM pragma_table_list WHERE [schema]='main' "
                    "AND type IN ('view','virtual','shadow')") != 0)
        return SQLITE_SCHEMA;
    sqlite3_stmt *incoming = NULL, *expected = NULL;
    const char *query = "SELECT name,type,sql FROM main.sqlite_schema WHERE type='trigger' "
                        "OR (type='index' AND name IN ('requests_paths','callers_external_id'))";
    int rc = sqlite3_prepare_v2(db, query, -1, &incoming, NULL);
    if (!rc)
        rc = sqlite3_prepare_v2(reference, "SELECT sql FROM main.sqlite_schema WHERE name=?1 AND "
                                           "type=?2", -1, &expected, NULL);
    if (rc)
        goto done;
    while ((rc = sqlite3_step(incoming)) == SQLITE_ROW) {
        for (int i = 0; i < 2; ++i) {
            const unsigned char *value = sqlite3_column_text(incoming, i);
            if (!value) {
                rc = SQLITE_SCHEMA;
                goto done;
            }
            rc = sqlite3_bind_text(expected, i + 1, (const char *)value,
                                   sqlite3_column_bytes(incoming, i), SQLITE_TRANSIENT);
            if (rc)
                goto done;
        }
        if (sqlite3_step(expected) != SQLITE_ROW) {
            rc = SQLITE_SCHEMA;
            goto done;
        }
        const unsigned char *a = sqlite3_column_text(incoming, 2);
        const unsigned char *b = sqlite3_column_text(expected, 0);
        int n = sqlite3_column_bytes(incoming, 2);
        if (!a || !b || n != sqlite3_column_bytes(expected, 0) || memcmp(a, b, n)) {
            rc = SQLITE_SCHEMA;
            goto done;
        }
        if ((rc = sqlite3_reset(expected)))
            goto done;
    }
    if (rc == SQLITE_DONE)
        rc = SQLITE_OK;
done:
    sqlite3_finalize(incoming);
    sqlite3_finalize(expected);
    return rc;
}

static int transition(sqlite3 *db, int step) {
    if (step < 9)
        return proxy_migrate_accounts(db, step);
    if (step == 9)
        return proxy_migrate_config_v9(db);
    if (step == 11)
        return proxy_migrate_config_v11(db);
    return proxy_migrate_usage(db, step);
}

int proxy_migrate(sqlite3 *db) {
    sqlite3 *reference = NULL;
    int rc;
    if (!sqlite3_get_autocommit(db) || db_num(db, "PRAGMA trusted_schema") != 0)
        return SQLITE_MISUSE;
    if ((rc = sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL)))
        return rc;
    int version = db_num(db, "PRAGMA main.user_version");
    if (version < 1 || version > 17 || db_num(db, "PRAGMA main.application_id") != 0 ||
        db_table(db, "configuration") != 1) {
        rc = SQLITE_SCHEMA;
        goto done;
    }
    if ((rc = sqlite3_open(":memory:", &reference)) ||
        (rc = sqlite3_exec(reference, "PRAGMA trusted_schema=OFF", NULL, NULL, NULL)))
        goto done;
    if (db_fresh(reference, "proxy")) {
        rc = SQLITE_SCHEMA;
        goto done;
    }
    if ((rc = schema_code(db, reference)))
        goto done;
    /* SQLite affinity alone does not guarantee an integer revision. Never
     * promote a malformed marker, even when no transition needs to run. */
    if (db_num(db, "SELECT count(*)=1 AND min(id=1 AND typeof(revision)='integer' AND "
                    "revision>=0 AND typeof(data)='text') FROM main.configuration") != 1) {
        rc = SQLITE_SCHEMA;
        goto done;
    }
    for (int step = version + 1; step <= 17; ++step) {
        char sql[40];
        if ((rc = transition(db, step)))
            goto done;
        sqlite3_snprintf(sizeof sql, sql, "PRAGMA main.user_version=%d", step);
        if ((rc = sqlite3_exec(db, sql, NULL, NULL, NULL)))
            goto done;
    }
    if (version < 17 && (rc = schema_code(db, reference)))
        goto done;
    if (db_current(db, "proxy") || db_shape(db, "proxy") || db_integrity(db)) {
        rc = SQLITE_SCHEMA;
        goto done;
    }
    rc = sqlite3_exec(db, "COMMIT", NULL, NULL, NULL);
done:
    if (reference)
        sqlite3_close(reference);
    if (!sqlite3_get_autocommit(db))
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
    return rc;
}
