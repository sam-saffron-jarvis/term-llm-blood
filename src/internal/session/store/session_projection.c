#include "internal/sqliteutil/store.h"
#include "internal/session/db.h"
#include "internal/session/migrate/session_migrate.h"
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
    } else if (db_current(db, "sessions") != 0 &&
               db_num(db, "PRAGMA main.application_id") == 0 &&
               db_num(db, "PRAGMA main.user_version") == 0 &&
               db_table(db, "sessions") == 1 && db_table(db, "messages") == 1) {
        /* Upgrade any historical Go v0-v86 sessions.db natively to v87. */
        if (db_exec(db, "ROLLBACK") || session_migrate(db) != SQLITE_OK ||
            db_exec(db, "PRAGMA trusted_schema=OFF;PRAGMA foreign_keys=ON;BEGIN IMMEDIATE"))
            goto fail;
    }
    if (!db_current(db, "sessions") && !db_shape(db, "sessions") && !db_integrity(db) && !db_exec(db, "COMMIT"))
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

static int projection_snapshot(sqlite3 *db) {
    return db_exec(
        db, "CREATE TEMP TABLE db_session_snapshot AS SELECT s.*,n.name,(SELECT count(*) FROM blood_turns t "
            "WHERE t.session_number=s.number) AS turns FROM blood_sessions s LEFT JOIN "
            "blood_session_names n USING(number);CREATE INDEX temp.idx_session_snapshot_number ON db_session_snapshot(number);");
}

// These shadows exist only for the lifetime of a CLI operation. The durable
// store stays canonical. Only append pairs or update explicitly changed names.
int db_projection(sqlite3 *db) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db) ||
        db_session_rows(db))
        return -1;
    return projection_snapshot(db);
}

int db_projection_empty(sqlite3 *db) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db))
        return -1;
    return projection_snapshot(db);
}

int db_projection_for_id(sqlite3 *db, const char *id) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db))
        return -1;
    if (id && *id && db_session_rows_for_id(db, id))
        return -1;
    return projection_snapshot(db);
}

static sqlite3_int64 proj_positive_number(const char *selector) {
    if (*selector == '#') selector++;
    if (*selector == '+') selector++;
    if (!*selector) return 0;
    sqlite3_int64 value = 0;
    for (; *selector; selector++) {
        if (*selector < '0' || *selector > '9') return 0;
        int digit = *selector - '0';
        if (value > (INT64_MAX - digit) / 10) return 0;
        value = value * 10 + digit;
    }
    return value;
}

static int projected_matches(sqlite3 *db, const char *sid, bool recovery, const char *provider,
                             const char *mode) {
    const char *sql = recovery
        ? "SELECT 1 FROM temp.blood_sessions s WHERE s.id=?1 "
          "AND (?2='' OR s.provider=?2) AND (?3='' OR s.mode=?3) "
          "AND (EXISTS(SELECT 1 FROM temp.blood_turns WHERE session_number=s.number) "
          "OR (s.mode='chat' AND (blood_goal_present(s.id) OR blood_unsent_present(s.id) "
          "OR blood_continuity_present(s.id))))"
        : "SELECT 1 FROM temp.blood_sessions s WHERE s.id=?1 "
          "AND (?2='' OR s.provider=?2) AND (?3='' OR s.mode=?3) "
          "AND (EXISTS(SELECT 1 FROM temp.blood_turns WHERE session_number=s.number) "
          "OR (s.mode='chat' AND (blood_goal_present(s.id) OR blood_unsent_present(s.id))))";
    sqlite3_stmt *st = NULL;
    int result = -1;
    if (sqlite3_prepare_v2(db, sql, -1, &st, NULL) != SQLITE_OK ||
        sqlite3_bind_text(st, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_text(st, 2, provider ? provider : "", -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_text(st, 3, mode ? mode : "", -1, SQLITE_STATIC) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) result = 1;
    else if (rc == SQLITE_DONE) result = 0;
done:
    sqlite3_finalize(st);
    return result;
}

static int project_candidates(sqlite3 *db, const char *sql, const char *param, sqlite3_int64 num,
                              bool use_num, bool recovery, const char *provider, const char *mode,
                              int stop_after, int *matched_out) {
    sqlite3_stmt *st = NULL;
    int rc = -1;
    int matched = 0;
    if (sqlite3_prepare_v2(db, sql, -1, &st, NULL) != SQLITE_OK)
        goto done;
    if (use_num) {
        if (sqlite3_bind_int64(st, 1, num) != SQLITE_OK) goto done;
    } else if (param) {
        if (sqlite3_bind_text(st, 1, param, -1, SQLITE_STATIC) != SQLITE_OK) goto done;
    } else if (provider || mode) {
        if (sqlite3_bind_text(st, 1, provider ? provider : "", -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_text(st, 2, mode ? mode : "", -1, SQLITE_STATIC) != SQLITE_OK)
            goto done;
    }
    int step;
    while ((step = sqlite3_step(st)) == SQLITE_ROW) {
        const char *sid = (const char *)sqlite3_column_text(st, 0);
        if (!sid || !*sid) continue;
        if (db_session_rows_for_id(db, sid)) goto done;
        int m = projected_matches(db, sid, recovery, provider, mode);
        if (m < 0) goto done;
        if (m > 0) {
            matched++;
            if (stop_after > 0 && matched >= stop_after) {
                step = SQLITE_DONE;
                break;
            }
        }
    }
    if (step == SQLITE_DONE) {
        if (matched_out) *matched_out = matched;
        rc = 0;
    }
done:
    sqlite3_finalize(st);
    return rc;
}

int db_projection_for_show(sqlite3 *db, const char *selector, bool recovery) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db))
        return -1;
    if (!selector)
        return projection_snapshot(db);
    int matched = 0;
    if (!*selector) {
        if (recovery && project_candidates(
                db,
                "SELECT s.id FROM main.sessions s "
                "WHERE s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 "
                "AND db_timestamp(s.updated_at) IS NOT NULL "
                "ORDER BY db_timestamp(s.updated_at) DESC, s.number DESC",
                NULL, 0, false, true, NULL, NULL, 1, &matched))
            return -1;
        return projection_snapshot(db);
    }
    sqlite3_int64 number = proj_positive_number(selector);
    if (number > 0) {
        if (project_candidates(
                db,
                "SELECT s.id FROM main.sessions s WHERE s.number=?1 AND coalesce(s.archived,0)=0",
                NULL, number, true, recovery, "", "", 1, &matched))
            return -1;
        if (matched > 0)
            return projection_snapshot(db);
    }
    if (project_candidates(
            db,
            "SELECT s.id FROM main.sessions s WHERE s.id=?1 AND coalesce(s.archived,0)=0",
            selector, 0, false, recovery, "", "", 1, &matched))
        return -1;
    if (matched > 0)
        return projection_snapshot(db);
    if (project_candidates(
            db,
            "SELECT s.id FROM main.sessions s "
            "WHERE substr(s.id,1,length(?1))=?1 AND coalesce(s.archived,0)=0",
            selector, 0, false, recovery, "", "", 2, &matched))
        return -1;
    return projection_snapshot(db);
}

int db_projection_for_list(sqlite3 *db, json_t *in) {
    if (db_register_timestamp(db) || db_current(db, "sessions") || projection_tables(db))
        return -1;
    json_int_t limit = json_integer_value(json_object_get(in, "limit"));
    json_t *pv = json_object_get(in, "provider");
    json_t *mv = json_object_get(in, "mode");
    const char *provider = json_string_value(pv);
    const char *mode = json_string_value(mv);
    if (limit < 1 || limit > 100 || !provider || !mode)
        return projection_snapshot(db);
    if (project_candidates(
            db,
            "SELECT s.id FROM main.sessions s "
            "WHERE s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 "
            "AND db_timestamp(s.updated_at) IS NOT NULL "
            "AND (?1='' OR coalesce(nullif(s.provider_key,''),s.provider)=?1) "
            "AND (?2='' OR coalesce(s.mode,'chat')=?2 OR (?2='chat' AND s.mode NOT IN ('ask','chat','exec'))) "
            "ORDER BY db_timestamp(s.updated_at) DESC, s.number DESC",
            NULL, 0, false, false, provider, mode, (int)limit, NULL))
        return -1;
    return projection_snapshot(db);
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

/* Project marker position from the actual transcript, not the cached turn
 * index (which is not populated on all historical user/assistant rows). */
static int refusal_rows(sqlite3 *db, const char *id, sqlite3_stmt **stmt) {
    static const char sql[] =
        "SELECT turn,text_content FROM (SELECT m.role,m.text_content,m.sequence,"
        "count(CASE WHEN m.role='user' THEN 1 END) OVER (ORDER BY m.sequence) turn "
        "FROM main.messages m JOIN main.sessions s ON s.id=m.session_id "
        "WHERE m.session_id=?1 AND m.sequence>=coalesce(s.compaction_seq,0) "
        "AND coalesce(m.compaction_tail,0)=0) m WHERE " SESSION_REFUSAL_ROW("m")
        " AND length(CAST(m.text_content AS BLOB))<=65536 ORDER BY m.sequence";
    return sqlite3_prepare_v2(db, sql, -1, stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(*stmt, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK ? 0 : -1;
}

bool session_refusal_project(sqlite3 *db, const char *id, json_t *turns) {
    sqlite3_stmt *stmt = NULL;
    bool ok = id && json_is_array(turns) && refusal_rows(db, id, &stmt) == 0;
    int rc = SQLITE_ERROR;
    while (ok && (rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        sqlite3_int64 turn = sqlite3_column_int64(stmt, 0);
        if (turn <= 0 || (uint64_t)turn > json_array_size(turns)) continue;
        const char *text = (const char *)sqlite3_column_text(stmt, 1);
        ok = text && !json_object_set_new(json_array_get(turns, (size_t)turn - 1),
                                         "model_switch", json_string(text));
    }
    return sqlite3_finalize(stmt) == SQLITE_OK && ok && rc == SQLITE_DONE;
}

static int switch_write(sqlite3 *db, const char *id, const char *marker, sqlite3_int64 turn);

int db_flush(sqlite3 *db, const char *agent) {
    return db_flush_with_start(db, agent, NULL, NULL, false);
}

int db_flush_with_start(sqlite3 *db, const char *agent, json_t *in, json_t *reply, bool branch) {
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
    if (in && !session_start_write(db, in, reply, branch))
        return -1;
    if (db_exec(db,
                     "CREATE TEMP TABLE db_appended_turns AS SELECT t.*,s.id,s.updated_at FROM blood_turns t "
                     "JOIN blood_sessions s ON s.number=t.session_number LEFT JOIN db_session_snapshot b ON "
                     "b.number=s.number WHERE t.seq>coalesce(b.turns,0);"))
        return -1;
    if (flush_usage(db))
        return -1;
    sqlite3_stmt *s = NULL, *seq_q = NULL, *switches = NULL;
    const char *parent = branch ? json_string_value(json_object_get(in, "source_id")) : NULL;
    int marker_rc = SQLITE_DONE, rc;
    if (sqlite3_prepare_v2(
            db,
            "SELECT id,user_text,assistant_text,updated_at,seq FROM db_appended_turns "
            "ORDER BY session_number,seq",
            -1, &s, NULL) ||
        sqlite3_prepare_v2(
            db,
            "SELECT coalesce(max(sequence),-1)+1 FROM main.messages WHERE session_id=?1",
            -1, &seq_q, NULL) || (parent && refusal_rows(db, parent, &switches))) {
        sqlite3_finalize(switches);
        sqlite3_finalize(s);
        sqlite3_finalize(seq_q);
        return -1;
    }
    if (switches) marker_rc = sqlite3_step(switches);
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
#define COL(i) ((const char *)sqlite3_column_text(s, i))
        const char *sid = COL(0);
        int next_seq = -1;
        if (sqlite3_reset(seq_q) == SQLITE_OK &&
            sqlite3_bind_text(seq_q, 1, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
            sqlite3_step(seq_q) == SQLITE_ROW)
            next_seq = sqlite3_column_int(seq_q, 0);
        if (next_seq < 0 || db_pair(db, sid, next_seq, COL(1), COL(2), COL(3), "", ""))
            break;
        sqlite3_int64 turn = sqlite3_column_int64(s, 4);
        if (marker_rc == SQLITE_ROW && sqlite3_column_int64(switches, 0) == turn) {
            const char *marker = (const char *)sqlite3_column_text(switches, 1);
            if (!marker || switch_write(db, sid, marker, turn)) break;
            do { marker_rc = sqlite3_step(switches); }
            while (marker_rc == SQLITE_ROW && sqlite3_column_int64(switches, 0) <= turn);
        }
#undef COL
    }
    sqlite3_finalize(seq_q);
    int marker_err = sqlite3_finalize(switches);
    if (sqlite3_finalize(s) || marker_err || rc != SQLITE_DONE)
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

/* Go's PersistRefusalHandover: an event between the question and its answer, and
 * a session row that forgets what it measured on the provider that refused. */
int db_switch_write(sqlite3 *db, const char *id, const char *marker) {
    return switch_write(db, id, marker, 0);
}

static int switch_write(sqlite3 *db, const char *id, const char *marker, sqlite3_int64 turn) {
    static const char *const steps[] = {
        "UPDATE main.messages SET sequence=sequence+1 WHERE session_id=?1 AND role='assistant' "
        "AND sequence=(SELECT max(sequence) FROM main.messages WHERE session_id=?1) AND ?2!='' AND ?3>=0",
        "INSERT INTO main.messages(session_id,role,parts,text_content,duration_ms,turn_index,created_at,"
        "sequence,compaction_tail) SELECT s.id,'event',json_array(json_object('Type','text','Text',?2)),?2,0,"
        "CASE WHEN ?3>0 THEN ?3 ELSE coalesce(s.user_turns,0) END,m.created_at,m.sequence-1,0 "
        "FROM main.sessions s JOIN main.messages m "
        "ON m.session_id=s.id WHERE s.id=?1 ORDER BY m.sequence DESC LIMIT 1",
        "UPDATE main.sessions SET reasoning_effort='',reasoning_mode='',last_total_tokens=0,"
        "last_message_count=0,last_context_window=0,last_model_selection='',transcript_rev=transcript_rev+1 "
        "WHERE id=?1 AND ?2!='' AND ?3>=0",
    };
    for (size_t i = 0; i < sizeof steps / sizeof *steps; i++) {
        sqlite3_stmt *stmt = NULL;
        bool ok = sqlite3_prepare_v2(db, steps[i], -1, &stmt, NULL) == SQLITE_OK &&
                  sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
                  sqlite3_bind_text(stmt, 2, marker, -1, SQLITE_STATIC) == SQLITE_OK &&
                  sqlite3_bind_int64(stmt, 3, turn) == SQLITE_OK &&
                  sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 1;
        if (sqlite3_finalize(stmt) != SQLITE_OK || !ok) return -1;
    }
    return 0;
}

/* A host supplies the exact current ID. Rows and admission come from the same
 * read transaction; neither an anchor nor the provider can choose another ID. */
static bool recall_bind_id(sqlite3_stmt *st, const char *id) {
    return sqlite3_bind_text(st, 1, id, -1, SQLITE_STATIC) == SQLITE_OK;
}

static int recall_fuel(void *ctx) {
    int *fuel = ctx;
    return --*fuel <= 0;
}

#define RECALL_COLUMNS "m.id,m.sequence,m.role,CASE WHEN length(CAST(m.parts AS BLOB)) <= 120000 " \
    "THEN m.parts END,db_timestamp(m.created_at),COALESCE(m.client_message_id,'') "
#define RECALL_MESSAGES "FROM main.messages m INDEXED BY idx_messages_session_sequence " \
    "WHERE m.session_id=?1 AND COALESCE(m.compaction_tail,0)=0 AND " \
    "((?4=1 AND m.role IN ('assistant','user','tool')) OR (?4=0 AND m.role IN ('assistant','user'))) "

json_t *session_recall(sqlite3 *db, json_t *in, bool probe) {
    const char *id = json_string_value(json_object_get(in, "id"));
    if (!id || !*id || strlen(id) > 255 || strlen(id) != json_string_length(json_object_get(in, "id")))
        return NULL;
    if (db_register_timestamp(db)) return NULL;
    sqlite3_stmt *st = NULL;
    json_t *rows = NULL, *result = NULL;
    int fuel = 4000;
    sqlite3_progress_handler(db, 1000, recall_fuel, &fuel);
    if (sqlite3_prepare_v2(db,
            "SELECT s.compaction_seq FROM main.sessions s WHERE s.id=?1 AND s.origin<>'telegram' "
            "AND s.compaction_seq>=0 AND (s.compaction_seq>0 OR s.compaction_count>0) "
            "AND EXISTS (SELECT 1 FROM main.messages WHERE session_id=s.id AND sequence>=s.compaction_seq)",
            -1, &st, NULL) != SQLITE_OK || !recall_bind_id(st, id) || sqlite3_step(st) != SQLITE_ROW)
        goto done;
    sqlite3_int64 boundary = sqlite3_column_int64(st, 0);
    sqlite3_finalize(st); st = NULL;
    if (probe) {
        result = json_pack("{s:I}", "boundary", (json_int_t)boundary);
        goto done;
    }
    const char *edge = json_string_value(json_object_get(in,"edge"));
    if (!edge) goto done;
    const char *statement = NULL;
    if (!strcmp(edge,"start")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES " ORDER BY m.sequence LIMIT 257";
    if (!strcmp(edge,"latest")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES " ORDER BY m.sequence DESC LIMIT 257";
    if (!strcmp(edge,"boundary")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES "AND m.sequence < ?2 ORDER BY m.sequence DESC LIMIT 257";
    if (!strcmp(edge,"before")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES "AND m.sequence <= ?2 ORDER BY m.sequence DESC LIMIT 257";
    if (!strcmp(edge,"after")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES "AND m.sequence >= ?2 ORDER BY m.sequence LIMIT 257";
    if (!strcmp(edge,"anchor")) statement = "SELECT " RECALL_COLUMNS RECALL_MESSAGES "AND m.sequence BETWEEN "
        "max(0,(SELECT sequence FROM main.messages WHERE id=?3 AND session_id=?1)-127) AND "
        "min(9223372036854775552,(SELECT sequence FROM main.messages WHERE id=?3 AND session_id=?1))+127 "
        "ORDER BY m.sequence LIMIT 257";
    if (!statement || sqlite3_prepare_v2(db,statement,-1,&st,NULL)!=SQLITE_OK || !recall_bind_id(st,id)) goto done;
    sqlite3_int64 position = !strcmp(edge,"boundary") ? boundary : json_integer_value(json_object_get(in,"position"));
    if (sqlite3_bind_int64(st,2,position)!=SQLITE_OK ||
        sqlite3_bind_int64(st,3,json_integer_value(json_object_get(in,"anchor")))!=SQLITE_OK ||
        sqlite3_bind_int(st,4,json_is_true(json_object_get(in,"tools")))!=SQLITE_OK) goto done;
    rows = json_array();
    if (!rows) goto done;
    bool partial = false;
    unsigned bytes = 0;
    int rc;
    while ((rc=sqlite3_step(st))==SQLITE_ROW) {
        int n = sqlite3_column_bytes(st,3);
        if (!n || bytes+(unsigned)n > 2u*1024u*1024u || json_array_size(rows)>=256) {
            partial = true;
            break;
        }
        bytes += (unsigned)n;
        json_t *row = json_pack("{s:I,s:I,s:s,s:s#,s:s,s:s}",
            "id",(json_int_t)sqlite3_column_int64(st,0),"sequence",(json_int_t)sqlite3_column_int64(st,1),
            "role",sqlite3_column_text(st,2),"parts",sqlite3_column_text(st,3),(size_t)n,
            "time",sqlite3_column_text(st,4),"client",sqlite3_column_text(st,5));
        if (!row || json_array_append_new(rows,row)) goto done;
    }
    if (rc==SQLITE_DONE || partial || rc==SQLITE_INTERRUPT) {
        static const char hex[] = "0123456789abcdef";
        unsigned char entropy[16];
        char seed[33] = {0};
        sqlite3_randomness(sizeof(entropy), entropy);
        for (size_t i=0; i<sizeof(entropy); ++i) {
            seed[i*2] = hex[entropy[i] >> 4];
            seed[i*2+1] = hex[entropy[i] & 15];
        }
        result = json_pack("{s:I,s:O,s:b,s:s}","boundary",(json_int_t)boundary,"rows",rows,
                           "partial",partial || rc==SQLITE_INTERRUPT,"seed",seed);
    }
done:
    sqlite3_finalize(st);
    sqlite3_progress_handler(db,0,NULL,NULL);
    json_decref(rows);
    return result;
}
