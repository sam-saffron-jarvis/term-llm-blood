#include "internal/app/proxy/legacyconfig/migrate.h"
#include "internal/session/migrate/session_migrate.h"

/* The SQL below is frozen at the matching proxy migration in Go 721c9686. */
/* SQLite secondary indexes already carry the rowid (seq) as a tie-breaker. */
static const char request_indexes_v10[] =
    "CREATE INDEX requests_method ON requests(method);\n"
    "CREATE INDEX requests_outcome ON requests(outcome);\n"
    "CREATE INDEX requests_paths ON requests(\n"
    " (CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END),\n"
    " (COALESCE(CASE WHEN json_valid(data) THEN json_extract(data,'$.local_prefix') END,'')||ltrim(path,'/'))\n"
    ");\n";

/* Known zero and absent evidence are distinct in the timeline. */
static const char rollup_ask_input[] =
    "CREATE TABLE money_rollup (\n"
    " slot INTEGER NOT NULL, client TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, currency TEXT NOT NULL,\n"
    " first_ms INTEGER NOT NULL, first_id TEXT NOT NULL, label TEXT NOT NULL,\n"
    " cost INTEGER NOT NULL, cost_count INTEGER NOT NULL, estimated INTEGER NOT NULL,\n"
    " plan_cost INTEGER NOT NULL, plan_count INTEGER NOT NULL, plan_known INTEGER NOT NULL,\n"
    " tokens INTEGER NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL, cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,\n"
    " token_known INTEGER NOT NULL, unknown_cost INTEGER NOT NULL, unknown_tokens INTEGER NOT NULL, plan INTEGER NOT NULL,\n"
    " projection INTEGER NOT NULL, -- 0: joint identity, 1: unscoped total\n"
    " PRIMARY KEY(projection, slot, client, provider, model, currency)\n"
    ") WITHOUT ROWID;\n"
    "CREATE TABLE money_rollup_dirty(slot INTEGER PRIMARY KEY, revision BLOB NOT NULL) WITHOUT ROWID;\n"
    "CREATE TRIGGER money_rollup_insert AFTER INSERT ON money_history BEGIN\n"
    " INSERT INTO money_rollup_dirty VALUES (NEW.started/900000,randomblob(16))\n"
    " ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;\n"
    "END;\n"
    "CREATE TRIGGER money_rollup_update AFTER UPDATE ON money_history BEGIN\n"
    " INSERT INTO money_rollup_dirty VALUES (OLD.started/900000,randomblob(16))\n"
    " ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;\n"
    " INSERT INTO money_rollup_dirty SELECT NEW.started/900000,randomblob(16) WHERE OLD.started/900000 != NEW.started/900000\n"
    " ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;\n"
    "END;\n"
    "CREATE TRIGGER money_rollup_delete AFTER DELETE ON money_history BEGIN\n"
    " INSERT INTO money_rollup_dirty VALUES (OLD.started/900000,randomblob(16))\n"
    " ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;\n"
    "END;\n";

/* Jump by slot through the covering started index. SQLite divides integers
 * toward zero, so (-900000, 900000) is a single slot. */
static const char seed_rollup_ask_input[] =
    "WITH RECURSIVE slots(slot) AS (\n"
    " SELECT min(started)/900000 FROM money_history\n"
    " UNION ALL\n"
    " SELECT (SELECT started/900000 FROM money_history WHERE started >=\n"
    "   CASE WHEN slots.slot<0 THEN slots.slot*900000+1 ELSE (slots.slot+1)*900000 END\n"
    "   ORDER BY started LIMIT 1) FROM slots WHERE slot IS NOT NULL\n"
    ")\n"
    "INSERT INTO money_rollup_dirty SELECT slot,randomblob(16) FROM slots WHERE slot IS NOT NULL;\n";

static int migrate_rollup_ask_input(sqlite3 *db) {
    /* A malformed TEXT/BLOB or out-of-range REAL can make the recursive
     * seek return the same slot indefinitely. Reject unsafe endpoints by two
     * index seeks; valid Go int64 timestamps need no scan. */
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(
        db, "SELECT typeof((SELECT min(started) FROM money_history)) IN ('integer','null') AND "
            "typeof((SELECT max(started) FROM money_history)) IN ('integer','null')",
        -1, &q, NULL);
    if (rc == SQLITE_OK) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_ROW)
            rc = sqlite3_column_int(q, 0) == 1 ? SQLITE_OK : SQLITE_MISMATCH;
    }
    int finish = sqlite3_finalize(q);
    if (rc != SQLITE_OK || finish != SQLITE_OK)
        return rc != SQLITE_OK ? rc : finish;
    rc = migration_exec(db, rollup_ask_input);
    return rc != SQLITE_OK ? rc : migration_exec(db, seed_rollup_ask_input);
}

/* Retain the legacy text secrets table unchanged. */
static const char structured_secrets_v14[] =
    "CREATE TABLE structured_secrets (name TEXT PRIMARY KEY, format TEXT NOT NULL CHECK(format IN ('json','pem')), ciphertext BLOB NOT NULL CHECK(length(ciphertext) > 0));\n";

/* MCP approvals are separate from route grants. Revoke even on connections
 * that do not enable foreign keys. */
static const char mcp_v15[] =
    "CREATE TABLE mcp_servers (\n"
    " id TEXT PRIMARY KEY, registration TEXT UNIQUE NOT NULL, version INTEGER NOT NULL,\n"
    " data TEXT NOT NULL, secret BLOB, token BLOB\n"
    ");\n"
    "CREATE TABLE mcp_approvals (\n"
    " registration TEXT NOT NULL REFERENCES mcp_servers(registration),\n"
    " caller TEXT NOT NULL REFERENCES callers(id), epoch TEXT NOT NULL,\n"
    " authority TEXT NOT NULL, approval TEXT UNIQUE NOT NULL, PRIMARY KEY(registration,caller)\n"
    ");\n"
    "CREATE TRIGGER mcp_revoke AFTER UPDATE OF revoked ON callers WHEN NEW.revoked != 0 BEGIN\n"
    " UPDATE mcp_servers SET version=version+1 WHERE registration IN\n"
    " (SELECT registration FROM mcp_approvals WHERE caller=NEW.id);\n"
    " DELETE FROM mcp_approvals WHERE caller=NEW.id;\n"
    "END;\n";

/* Record future renames without rewriting frozen spend history. */
static const char spend_v16[] =
    "CREATE TABLE spend_renames (\n"
    " previous TEXT NOT NULL, through_revision INTEGER NOT NULL, provider TEXT NOT NULL,\n"
    " PRIMARY KEY(previous, through_revision)\n"
    ");\n";

/* The runtime rebuilds spend totals from recent dirty slots. Keep existing
 * dirty revisions intact and use only the unscoped timeline projection. */
static const char spend_v17[] =
    "CREATE TABLE spend_rollup (\n"
    " slot INTEGER NOT NULL, owner TEXT NOT NULL, revision INTEGER NOT NULL, caller TEXT NOT NULL,\n"
    " micros INTEGER NOT NULL, unpriced INTEGER NOT NULL, unavailable INTEGER NOT NULL,\n"
    " PRIMARY KEY(slot, owner, revision, caller)\n"
    ") WITHOUT ROWID;\n"
    "INSERT OR IGNORE INTO money_rollup_dirty(slot, revision)\n"
    " SELECT slot, randomblob(16) FROM money_rollup\n"
    " WHERE projection=1 AND slot >= unixepoch('now','-33 days')/900\n"
    " GROUP BY slot;\n";

int proxy_migrate_usage(sqlite3 *db, int step) {
    switch (step) {
    case 10:
        return migration_exec(db, request_indexes_v10);
    case 12:
        return migrate_rollup_ask_input(db);
    case 13:
        return migration_add_column(db, "grants", "client_values", "TEXT NOT NULL DEFAULT '{}'");
    case 14:
        return migration_exec(db, structured_secrets_v14);
    case 15:
        return migration_exec(db, mcp_v15);
    case 16:
        return migration_exec(db, spend_v16);
    case 17:
        return migration_exec(db, spend_v17);
    default:
        return SQLITE_MISUSE;
    }
}
