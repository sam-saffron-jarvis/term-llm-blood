#include "internal/sqliteutil/store.h"
#include "internal/session/db.h"
int db_web_open(sqlite3 *db) {
    if (db_register_timestamp(db) ||
        db_exec(db, "PRAGMA trusted_schema=OFF;PRAGMA foreign_keys=ON;BEGIN IMMEDIATE"))
        return -1;
    int n = db_num(
        db, "SELECT count(*) FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'");
    if (n == 0) {
        if (db_fresh(db, "sessions"))
            goto fail;
    } else if (n == 2 && db_table(db, "admitted") == 1 && db_table(db, "chats") == 1 &&
               db_num(db, "PRAGMA user_version") == 0) {
        if (db_fresh(db, "sessions") || db_web_old(db))
            goto fail;
    }
    if (!db_current(db, "sessions") && !db_integrity(db) && !db_exec(db, "COMMIT"))
        return 0;
fail:
    db_exec(db, "ROLLBACK");
    return -1;
}
static int projection_tables(sqlite3 *db) {
    return db_exec(db,
                    "CREATE TEMP TABLE blood_sessions(number INTEGER PRIMARY KEY,id TEXT UNIQUE NOT "
                    "NULL,mode TEXT,provider TEXT,model TEXT,created_at TEXT,updated_at TEXT);"
                    "CREATE TEMP TABLE blood_session_names(number INTEGER PRIMARY KEY,name TEXT NOT NULL);"
                    "CREATE TEMP TABLE blood_turns(session_number INTEGER,seq INTEGER,model TEXT,user_text "
                    "TEXT,assistant_text TEXT,tools_json TEXT,"
                    "input_tokens INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(typeof(input_tokens)='integer' AND input_tokens>=0),"
                    "output_tokens INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(typeof(output_tokens)='integer' AND output_tokens>=0),"
                    "usage_measured INTEGER NOT NULL DEFAULT 0 CHECK(usage_measured IN (0,1)),"
                    "PRIMARY KEY(session_number,seq));");
}

// These shadows exist only for the lifetime of a CLI operation. The durable
// store stays canonical. Only append pairs or update explicitly changed names.
int db_projection(sqlite3 *db) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db) ||
        db_session_rows(db))
        return -1;
    return db_exec(
        db, "CREATE TEMP TABLE db_session_snapshot AS SELECT s.*,n.name,(SELECT count(*) FROM blood_turns t "
            "WHERE t.session_number=s.number) AS turns FROM blood_sessions s LEFT JOIN "
            "blood_session_names n USING(number);CREATE INDEX temp.idx_session_snapshot_number ON db_session_snapshot(number);");
}

int db_projection_selected(sqlite3 *db, sqlite3_int64 number) {
    if (number <= 0 || projection_tables(db))
        return -1;
    return db_session_rows_selected(db, number);
}

static int flush_usage(sqlite3 *db) {
    // The legacy copy path also calls db_flush, but its main.blood_turns has no usage.
    int projected = db_num(db, "SELECT EXISTS(SELECT 1 FROM temp.sqlite_schema "
                                "WHERE type='table' AND name='blood_turns')");
    if (projected <= 0)
        return projected;
    // Include observed zero, but never normalize totals when no counts were reported.
    // The TEMP column checks keep SUM on integers, where overflow fails the statement.
    if (db_exec(db, "CREATE TEMP TABLE db_usage_delta AS SELECT id,SUM(input_tokens) AS input_delta,"
                     "SUM(output_tokens) AS output_delta FROM temp.db_appended_turns "
                     "WHERE usage_measured=1 GROUP BY id;") ||
        db_num(db, "SELECT EXISTS(SELECT 1 FROM temp.db_usage_delta u JOIN main.sessions s USING(id) WHERE "
                    "typeof(coalesce(s.input_tokens,0))!='integer' OR "
                    "typeof(coalesce(s.output_tokens,0))!='integer' OR "
                    "coalesce(s.input_tokens,0) NOT BETWEEN 0 AND 9223372036854775807-u.input_delta OR "
                    "coalesce(s.output_tokens,0) NOT BETWEEN 0 AND 9223372036854775807-u.output_delta)") != 0)
        return -1;
    // Both operands and their sum are now in range, under the same write transaction.
    return db_exec(db, "UPDATE main.sessions AS s SET "
                        "input_tokens=coalesce(s.input_tokens,0)+u.input_delta,"
                        "output_tokens=coalesce(s.output_tokens,0)+u.output_delta "
                        "FROM temp.db_usage_delta u WHERE s.id=u.id;");
}

int db_flush(sqlite3 *db, const char *agent) {
    // The broker sets agent only on a single new installed chat. Bind at
    // creation; appends and renames must never change a prior row's owner.
    static const char insert[] =
        "INSERT INTO main.sessions(number,id,mode,provider,provider_key,model,created_at,updated_at,"
        "origin,name,agent,summary) SELECT "
        "number,id,mode,provider,provider,model,created_at,updated_at,'tui','',?1,coalesce(("
        "SELECT substr(user_text,1,120) FROM blood_turns t WHERE t.session_number=s.number "
        "AND t.seq=1),'') FROM blood_sessions s WHERE NOT EXISTS(SELECT 1 FROM db_session_snapshot "
        "b WHERE b.number=s.number)";
    sqlite3_stmt *create = NULL;
    int ok = sqlite3_prepare_v2(db, insert, -1, &create, NULL) == SQLITE_OK &&
             sqlite3_bind_text(create, 1, agent, -1, SQLITE_STATIC) == SQLITE_OK &&
             sqlite3_step(create) == SQLITE_DONE && (!agent || sqlite3_changes(db) == 1);
    if (sqlite3_finalize(create) != SQLITE_OK || !ok)
        return -1;
    if (db_exec(db,
                     "CREATE TEMP TABLE db_appended_turns AS SELECT t.*,s.id,s.updated_at FROM blood_turns t "
                     "JOIN blood_sessions s ON s.number=t.session_number LEFT JOIN db_session_snapshot b ON "
                     "b.number=s.number WHERE t.seq>coalesce(b.turns,0);"))
        return -1;
    if (flush_usage(db))
        return -1;
    sqlite3_stmt *s = NULL;
    int rc;
    if (sqlite3_prepare_v2(
            db,
            "SELECT id,(seq-1)*2+EXISTS(SELECT 1 FROM main.messages m WHERE m.session_id=db_appended_turns.id "
            "AND sequence=0 AND role='system'),user_text,assistant_text,updated_at FROM db_appended_turns "
            "ORDER BY session_number,seq",
            -1, &s, NULL))
        return -1;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
#define COL(i) ((const char *)sqlite3_column_text(s, i))
        if (db_pair(db, COL(0), sqlite3_column_int(s, 1), COL(2), COL(3), COL(4), "", ""))
            break;
#undef COL
    }
    if (sqlite3_finalize(s) || rc != SQLITE_DONE)
        return -1;
    return db_exec(
        db, "INSERT INTO main.metadata(key,value) SELECT 'blood.tools.'||id||'.'||seq,tools_json FROM "
            "db_appended_turns WHERE tools_json!='[]';"
            "UPDATE main.sessions AS actual SET name=n.name,updated_at=s.updated_at FROM blood_sessions "
            "s JOIN blood_session_names n USING(number) LEFT JOIN db_session_snapshot b USING(number) WHERE "
            "actual.id=s.id AND n.name IS NOT b.name;"
            "UPDATE main.sessions AS actual SET "
            "provider=CASE WHEN s.provider IS NOT coalesce(nullif(actual.provider_key,''),actual.provider) "
            "THEN s.provider ELSE actual.provider END,"
            "provider_key=CASE WHEN s.provider IS NOT coalesce(nullif(actual.provider_key,''),actual.provider) "
            "THEN s.provider ELSE actual.provider_key END,"
            "updated_at=s.updated_at,model=s.model,last_user_message_at=s.updated_at,last_message_at=s."
            "updated_at,transcript_rev=transcript_rev+2*a.n,user_turns=coalesce(user_turns,0)+a.n,llm_"
            "turns=coalesce(llm_turns,0)+a.n FROM blood_sessions s JOIN (SELECT id,count(*) n FROM "
            "db_appended_turns GROUP BY id) a ON a.id=s.id WHERE actual.id=s.id;");
}
