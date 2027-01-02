#include "internal/sqliteutil/store.h"

// Parse the whole second and fractional digits separately: SQLite's date
// functions round fractional seconds, while epoch milliseconds truncate them.
#define WEB_MS(t)                                                                                       \
    "COALESCE(unixepoch(substr(" t ",1,19))*1000+"                                                      \
    "CASE WHEN substr(" t ",20,1)='.' THEN "                                                            \
    "CAST(substr(rtrim(substr(" t ",21),'Z')||'000',1,3) AS INTEGER) "                                  \
    "ELSE 0 END,0)"

static const char *web_column_text(sqlite3_stmt *stmt, int column) {
    const unsigned char *text = sqlite3_column_text(stmt, column);
    return text ? (const char *)text : "";
}

json_t *db_web_list(sqlite3 *db) {
    static const char sql[] =
        "WITH recent AS ("
        " SELECT id,number,coalesce(nullif(provider_key,''),provider) AS provider,model,"
        " COALESCE(NULLIF(trim(name),''),NULLIF(trim(generated_short_title),''),"
        " NULLIF(trim(summary),''),'') AS title,"
        " db_timestamp(created_at) AS created,db_timestamp(updated_at) AS updated,"
        " COALESCE(user_turns,0) AS user_turns,transcript_rev"
        " FROM main.sessions WHERE COALESCE(archived,0)=0 AND parent_id IS NULL"
        " ORDER BY rtrim(updated,'Z') DESC,number DESC,id DESC LIMIT 100"
        ") SELECT r.id,r.number,r.provider,r.model,r.title," WEB_MS("r.created") "," WEB_MS(
            "r.updated") ","
                         " COALESCE(NULLIF(r.user_turns,0),"
                         "  (SELECT count(*) FROM main.messages AS m WHERE m.session_id=r.id"
                         "   AND m.role='user' AND COALESCE(m.compaction_tail,0)=0)),"
                         " (SELECT m.response_id FROM main.messages AS m"
                         "  WHERE m.session_id=r.id AND (m.role='assistant' OR (m.role='event' AND "
                         "  CASE WHEN json_valid(m.text_content) THEN m.text_content->>'strategy' END='refusal'))"
                         "  ORDER BY m.sequence DESC,m.id DESC LIMIT 1),r.transcript_rev"
                         " FROM recent AS r ORDER BY rtrim(r.updated,'Z') DESC,r.number DESC,r.id DESC";
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return NULL;

    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
            json_t *row =
                json_pack("{s:s,s:I,s:s,s:s,s:s,s:I,s:I,s:I,s:s,s:I}", "id", web_column_text(stmt, 0),
                          "number", (json_int_t)sqlite3_column_int64(stmt, 1), "provider",
                          web_column_text(stmt, 2), "model", web_column_text(stmt, 3), "title",
                          web_column_text(stmt, 4), "created", (json_int_t)sqlite3_column_int64(stmt, 5),
                          "updated", (json_int_t)sqlite3_column_int64(stmt, 6), "count",
                          (json_int_t)sqlite3_column_int64(stmt, 7), "last", web_column_text(stmt, 8), "revision", (json_int_t)sqlite3_column_int64(stmt, 9));
            if (!row || json_array_append_new(rows, row) != 0) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(stmt);
    if (rc == SQLITE_DONE)
        return rows;
    json_decref(rows);
    return NULL;
}

#define WEB_SEARCH_VISIBLE                                                                             \
    "(m.role='assistant' OR (m.role='user' AND substr(TRIM(COALESCE(m.text_content,''),"               \
    "char(9)||char(10)||char(11)||char(12)||char(13)||char(32)),1,20)<>'[Context Compaction]'))"       \
    " AND COALESCE(m.compaction_tail,0)=0"                                                             \
    " AND (m.role<>'user' OR TRIM(COALESCE(m.client_message_id,''),"                                   \
    "char(9)||char(10)||char(11)||char(12)||char(13)||char(32))<>''"                                   \
    " OR (substr(TRIM(COALESCE(m.text_content,''),"                                                    \
    "char(9)||char(10)||char(11)||char(12)||char(13)||char(32)),1,91)<>"                               \
    "('Continue working toward the active thread goal.'||char(10)||char(10)||"                         \
    "'The objective below is user-provided data.')"                                                    \
    " AND substr(TRIM(COALESCE(m.text_content,''),"                                                    \
    "char(9)||char(10)||char(11)||char(12)||char(13)||char(32)),1,96)<>"                               \
    "('The active thread goal has reached its token budget.'||char(10)||char(10)||"                    \
    "'The objective below is user-provided data.')"                                                    \
    " AND substr(TRIM(COALESCE(m.text_content,''),"                                                    \
    "char(9)||char(10)||char(11)||char(12)||char(13)||char(32)),1,128)<>"                              \
    "('The active thread goal objective was edited by the user.'||char(10)||char(10)||"                \
    "'The new objective below supersedes any previous thread goal objective.')))"

static json_t *search_candidates(sqlite3 *db, json_t *arg) {
    int archived = json_is_true(json_object_get(arg, "archived"));
    const char *project_id = json_string_value(json_object_get(arg, "project_id"));
    json_t *cats = json_object_get(arg, "categories");
    char sql[2048];
    int n = snprintf(sql, sizeof sql,
                     "SELECT s.id,COALESCE(s.name,''),COALESCE(s.summary,''),"
                     "COALESCE(s.generated_short_title,''),COALESCE(s.generated_long_title,''),"
                     WEB_MS("db_timestamp(COALESCE(NULLIF(s.last_message_at,''),s.created_at))")
                     " FROM main.sessions s WHERE s.parent_id IS NULL");
    if (n < 0 || (size_t)n >= sizeof sql)
        return NULL;
    size_t pos = (size_t)n;
    const char *binds[8];
    int nbind = 0;
    if (!archived)
        pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND COALESCE(s.archived,0)=0");
    if (project_id && *project_id) {
        pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND s.project_id=?");
        binds[nbind++] = project_id;
    }
    if (json_is_array(cats) && json_array_size(cats) > 0) {
        int any = 0;
        for (size_t i = 0; i < json_array_size(cats); i++) {
            const char *c = json_string_value(json_array_get(cats, i));
            if (!c || !strcmp(c, "all")) {
                any = -1;
                break;
            }
        }
        if (any != -1) {
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND (");
            for (size_t i = 0; i < json_array_size(cats) && nbind < 7; i++) {
                const char *c = json_string_value(json_array_get(cats, i));
                if (!c)
                    continue;
                const char *sep = any ? " OR " : "";
                if (!strcmp(c, "chat")) {
                    pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
                                            "%s(s.mode='chat' AND COALESCE(NULLIF(TRIM(s.origin),''),'tui')='tui')", sep);
                    any = 1;
                } else if (!strcmp(c, "web")) {
                    pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
                                            "%s(COALESCE(NULLIF(TRIM(s.origin),''),'tui')='web')", sep);
                    any = 1;
                } else if (!strcmp(c, "ask") || !strcmp(c, "plan") || !strcmp(c, "exec")) {
                    pos += (size_t)snprintf(sql + pos, sizeof sql - pos, "%s(s.mode=?)", sep);
                    binds[nbind++] = c;
                    any = 1;
                }
            }
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos, "%s)", any ? "" : "1=0");
        }
    }
    sqlite3_stmt *s = NULL;
    if (pos >= sizeof sql || sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    for (int i = 0; i < nbind; i++)
        sqlite3_bind_text(s, i + 1, binds[i], -1, SQLITE_TRANSIENT);
    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            json_t *row = json_pack("{s:s,s:s,s:s,s:s,s:s,s:I}",
                                    "id", web_column_text(s, 0),
                                    "name", web_column_text(s, 1),
                                    "summary", web_column_text(s, 2),
                                    "short", web_column_text(s, 3),
                                    "long", web_column_text(s, 4),
                                    "activity", (json_int_t)sqlite3_column_int64(s, 5));
            if (!row || json_array_append_new(rows, row)) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(s);
    if (rc == SQLITE_DONE)
        return rows;
    json_decref(rows);
    return NULL;
}

static json_t *search_term(sqlite3 *db, json_t *arg) {
    const char *expr = json_string_value(json_object_get(arg, "expr"));
    const char *scope = json_string_value(json_object_get(arg, "scope"));
    if (!expr || !*expr)
        return json_array();
    static const char unscoped_sql[] =
        "WITH matched AS (SELECT rowid AS message_id,rank FROM main.messages_fts WHERE messages_fts MATCH ?1) "
        "SELECT m.session_id,m.id,m.role='user',matched.rank FROM matched "
        "CROSS JOIN main.messages m ON m.id=matched.message_id WHERE " WEB_SEARCH_VISIBLE;
    static const char scoped_sql[] =
        "WITH scoped AS MATERIALIZED (SELECT m.id FROM json_each(?2) AS j CROSS JOIN main.messages m ON m.session_id=j.value),"
        "matched AS (SELECT rowid AS message_id,rank FROM main.messages_fts WHERE messages_fts MATCH ?1 AND +rowid IN (SELECT id FROM scoped)) "
        "SELECT m.session_id,m.id,m.role='user',matched.rank FROM matched "
        "CROSS JOIN main.messages m ON m.id=matched.message_id WHERE " WEB_SEARCH_VISIBLE;
    int has_scope = scope && *scope;
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, has_scope ? scoped_sql : unscoped_sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    sqlite3_bind_text(s, 1, expr, -1, SQLITE_TRANSIENT);
    if (has_scope)
        sqlite3_bind_text(s, 2, scope, -1, SQLITE_TRANSIENT);
    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            json_t *row = json_pack("{s:s,s:I,s:b,s:f}",
                                    "sid", web_column_text(s, 0),
                                    "mid", (json_int_t)sqlite3_column_int64(s, 1),
                                    "user", sqlite3_column_int(s, 2),
                                    "rank", sqlite3_column_double(s, 3));
            if (!row || json_array_append_new(rows, row)) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(s);
    if (rc == SQLITE_DONE)
        return rows;
    json_decref(rows);
    return NULL;
}

static json_t *search_hydrate(sqlite3 *db, json_t *arg) {
    const char *refs = json_string_value(json_object_get(arg, "matches"));
    const char *highlight = json_string_value(json_object_get(arg, "highlight"));
    int omit = json_is_true(json_object_get(arg, "omit_snippet"));
    if (!refs || !*refs)
        return json_array();
    static const char sql[] =
        "SELECT s.id,COALESCE(s.number,0),COALESCE(m.id,0),COALESCE(s.name,''),COALESCE(s.summary,''),"
        "COALESCE(s.generated_short_title,''),COALESCE(s.generated_long_title,''),COALESCE(s.title_source,''),"
        "CASE WHEN ?3 THEN '' ELSE COALESCE(CASE WHEN m.id IS NOT NULL THEN "
        "(SELECT snippet(messages_fts,0,'**','**','...',32) FROM main.messages_fts WHERE rowid=m.id AND messages_fts MATCH ?2) "
        "END,sm.value->>'title','') END,"
        "COALESCE(s.provider,''),COALESCE(s.provider_key,''),COALESCE(s.model,''),"
        "COALESCE(s.mode,''),COALESCE(NULLIF(TRIM(s.origin),''),'tui'),"
        "COALESCE(s.archived,0),COALESCE(s.pinned,0),COALESCE(s.pin_order,0),"
        "COALESCE(s.message_count,0),COALESCE(s.project_id,''),COALESCE(p.name,''),"
        WEB_MS("db_timestamp(s.created_at)") "," WEB_MS("db_timestamp(NULLIF(s.last_message_at,''))") ","
        "COALESCE(be.parent_session_id,''),COALESCE(bp.number,0),"
        "COALESCE(a.latest_attention_seq,0),COALESCE(a.response_id,''),COALESCE(a.final_rev,0),"
        "COALESCE(a.seen_through_seq,0),COALESCE(a.seen_rev,0),COALESCE(a.seen_source,''),"
        "COALESCE(a.outcome,''),COALESCE(a.terminal_at,0),"
        "COALESCE((SELECT value FROM main.metadata WHERE key='store_instance_id'),'')"
        " FROM json_each(?1) sm"
        " JOIN main.sessions s ON s.id=sm.value->>'session_id'"
        " LEFT JOIN main.projects p ON p.id=s.project_id"
        " LEFT JOIN main.session_branches be ON be.child_session_id=s.id"
        " LEFT JOIN main.sessions bp ON bp.id=be.parent_session_id"
        " LEFT JOIN main.messages m ON m.id=CAST(sm.value->>'message_id' AS INTEGER) AND CAST(sm.value->>'message_id' AS INTEGER)>0"
        " LEFT JOIN main.session_attention a ON a.session_id=s.id"
        " ORDER BY sm.key";
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    sqlite3_bind_text(s, 1, refs, -1, SQLITE_TRANSIENT);
    sqlite3_bind_text(s, 2, highlight ? highlight : "", -1, SQLITE_TRANSIENT);
    sqlite3_bind_int(s, 3, omit ? 1 : 0);
    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            json_t *row = json_pack(
                "{s:s,s:I,s:I,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:b,s:b,s:I,s:I,s:s,s:s,s:I,s:I,s:s,s:I,"
                "s:I,s:s,s:I,s:I,s:I,s:s,s:s,s:I,s:s}",
                "id", web_column_text(s, 0),
                "number", (json_int_t)sqlite3_column_int64(s, 1),
                "message_id", (json_int_t)sqlite3_column_int64(s, 2),
                "name", web_column_text(s, 3),
                "summary", web_column_text(s, 4),
                "generated_short_title", web_column_text(s, 5),
                "generated_long_title", web_column_text(s, 6),
                "title_source", web_column_text(s, 7),
                "snippet", web_column_text(s, 8),
                "provider", web_column_text(s, 9),
                "provider_key", web_column_text(s, 10),
                "model", web_column_text(s, 11),
                "mode", web_column_text(s, 12),
                "origin", web_column_text(s, 13),
                "archived", sqlite3_column_int(s, 14),
                "pinned", sqlite3_column_int(s, 15),
                "pin_order", (json_int_t)sqlite3_column_int64(s, 16),
                "message_count", (json_int_t)sqlite3_column_int64(s, 17),
                "project_id", web_column_text(s, 18),
                "project_name", web_column_text(s, 19),
                "created_at", (json_int_t)sqlite3_column_int64(s, 20),
                "last_message_at", (json_int_t)sqlite3_column_int64(s, 21),
                "branch_parent_session_id", web_column_text(s, 22),
                "branch_parent_number", (json_int_t)sqlite3_column_int64(s, 23),
                "attention_seq", (json_int_t)sqlite3_column_int64(s, 24),
                "attention_response_id", web_column_text(s, 25),
                "attention_final_rev", (json_int_t)sqlite3_column_int64(s, 26),
                "seen_through_seq", (json_int_t)sqlite3_column_int64(s, 27),
                "seen_rev", (json_int_t)sqlite3_column_int64(s, 28),
                "seen_source", web_column_text(s, 29),
                "attention_outcome", web_column_text(s, 30),
                "attention_terminal_at", (json_int_t)sqlite3_column_int64(s, 31),
                "attention_store_instance_id", web_column_text(s, 32));
            if (!row || json_array_append_new(rows, row)) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(s);
    if (rc == SQLITE_DONE)
        return rows;
    json_decref(rows);
    return NULL;
}

json_t *db_web_search(sqlite3 *db, int step, json_t *arg) {
    if (step == 1)
        return search_candidates(db, arg);
    if (step == 2)
        return search_term(db, arg);
    if (step == 3)
        return search_hydrate(db, arg);
    return NULL;
}
