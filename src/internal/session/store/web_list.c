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

static int ensure_store_instance_id(sqlite3 *db, char out[64]) {
    out[0] = '\0';
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, "SELECT value FROM main.metadata WHERE key='store_instance_id'", -1, &s, NULL) == SQLITE_OK) {
        if (sqlite3_step(s) == SQLITE_ROW) {
            const char *v = web_column_text(s, 0);
            if (*v && strlen(v) < 64) {
                strcpy(out, v);
                sqlite3_finalize(s);
                return 1;
            }
        }
        sqlite3_finalize(s);
    }
    unsigned char raw[16];
    sqlite3_randomness(16, raw);
    static const char hex[] = "0123456789abcdef";
    char cand[40];
    memcpy(cand, "store_", 6);
    for (int i = 0; i < 16; i++) {
        cand[6 + i * 2] = hex[raw[i] >> 4];
        cand[7 + i * 2] = hex[raw[i] & 0x0F];
    }
    cand[38] = '\0';
    s = NULL;
    if (sqlite3_prepare_v2(db, "INSERT INTO main.metadata(key,value) VALUES('store_instance_id',?1) ON CONFLICT(key) DO NOTHING", -1, &s, NULL) != SQLITE_OK)
        return 0;
    sqlite3_bind_text(s, 1, cand, -1, SQLITE_TRANSIENT);
    int rc = sqlite3_step(s);
    sqlite3_finalize(s);
    if (rc != SQLITE_DONE)
        return 0;
    s = NULL;
    if (sqlite3_prepare_v2(db, "SELECT value FROM main.metadata WHERE key='store_instance_id'", -1, &s, NULL) == SQLITE_OK) {
        if (sqlite3_step(s) == SQLITE_ROW) {
            const char *v = web_column_text(s, 0);
            if (*v && strlen(v) < 64) {
                strcpy(out, v);
                sqlite3_finalize(s);
                return 1;
            }
        }
        sqlite3_finalize(s);
    }
    return 0;
}

static size_t append_category_filter(char *sql, size_t cap, size_t pos, json_t *cats, const char **binds, int *nbind, int max_binds) {
    if (!json_is_array(cats) || json_array_size(cats) == 0)
        return pos;
    int any = 0;
    for (size_t i = 0; i < json_array_size(cats); i++) {
        const char *c = json_string_value(json_array_get(cats, i));
        if (!c || !strcmp(c, "all"))
            return pos;
    }
    pos += (size_t)snprintf(sql + pos, cap - pos, " AND (");
    for (size_t i = 0; i < json_array_size(cats) && *nbind < max_binds; i++) {
        const char *c = json_string_value(json_array_get(cats, i));
        if (!c)
            continue;
        const char *sep = any ? " OR " : "";
        if (!strcmp(c, "chat")) {
            pos += (size_t)snprintf(sql + pos, cap - pos,
                                    "%s(s.mode='chat' AND COALESCE(NULLIF(TRIM(s.origin),''),'tui')='tui')", sep);
            any = 1;
        } else if (!strcmp(c, "web")) {
            pos += (size_t)snprintf(sql + pos, cap - pos,
                                    "%s(COALESCE(NULLIF(TRIM(s.origin),''),'tui')='web')", sep);
            any = 1;
        } else if (!strcmp(c, "ask") || !strcmp(c, "plan") || !strcmp(c, "exec")) {
            pos += (size_t)snprintf(sql + pos, cap - pos, "%s(s.mode=?)", sep);
            binds[(*nbind)++] = c;
            any = 1;
        }
    }
    pos += (size_t)snprintf(sql + pos, cap - pos, "%s)", any ? "" : "1=0");
    return pos;
}

// `binding` names the agent, root and workspace a pinned server owns; NULL means
// an unpinned one. Ownership is part of the query so that LIMIT counts only
// rows the caller may see.
json_t *db_web_list_filtered(sqlite3 *db, json_t *arg, json_t *binding) {
    int archived = arg && json_is_true(json_object_get(arg, "archived"));
    int sidebar_vis = arg && json_is_true(json_object_get(arg, "sidebar_visible"));
    const char *project_id = arg ? json_string_value(json_object_get(arg, "project_id")) : NULL;
    const char *ids_json = arg ? json_string_value(json_object_get(arg, "ids_json")) : NULL;
    json_t *cats = arg ? json_object_get(arg, "categories") : NULL;
    int has_cursor = arg && json_is_true(json_object_get(arg, "cursor_active"));
    int cur_pinned = has_cursor && json_is_true(json_object_get(arg, "cursor_pinned"));
    sqlite3_int64 cur_rank = has_cursor ? (sqlite3_int64)json_integer_value(json_object_get(arg, "cursor_pin_rank")) : 0;
    const char *cur_act = has_cursor ? json_string_value(json_object_get(arg, "cursor_activity")) : NULL;
    sqlite3_int64 cur_num = has_cursor ? (sqlite3_int64)json_integer_value(json_object_get(arg, "cursor_number")) : 0;
    int lim = arg && json_is_integer(json_object_get(arg, "limit")) ? (int)json_integer_value(json_object_get(arg, "limit")) : 100;
    if (lim < 1)
        lim = 100;
    if (lim > 205)
        lim = 205;

    char sql[4096];
    const char *tbinds[16];
    int ntbind = 0;
    int has_ids = ids_json && *ids_json;
    int n = snprintf(sql, sizeof sql,
        "WITH recent AS ("
        " SELECT s.id,s.number,coalesce(nullif(s.provider_key,''),s.provider) AS provider,s.model,"
        " COALESCE(NULLIF(trim(s.name),''),NULLIF(trim(s.generated_short_title),''),NULLIF(trim(s.summary),''),'') AS title,"
        " COALESCE(NULLIF(trim(s.name),''),NULLIF(trim(s.generated_long_title),''),NULLIF(trim(s.generated_short_title),''),NULLIF(trim(s.summary),''),'') AS long_title,"
        " COALESCE(s.name,'') AS name,COALESCE(NULLIF(trim(s.mode),''),'chat') AS mode,"
        " COALESCE(NULLIF(trim(s.origin),''),'tui') AS origin,COALESCE(s.project_id,'') AS project_id,"
        " COALESCE(s.pinned,0) AS pinned,"
        " CASE WHEN COALESCE(s.pinned,0) AND COALESCE(s.pin_order,0)>0 THEN s.pin_order ELSE 0 END AS pin_order,"
        " COALESCE(s.archived,0) AS archived,"
        " CASE WHEN COALESCE(s.pinned,0) AND COALESCE(s.pin_order,0)>0 THEN s.pin_order"
        "      WHEN COALESCE(s.pinned,0) THEN 9223372036854775807 ELSE 0 END AS pin_rank,"
        " db_timestamp(s.created_at) AS created,"
        " db_timestamp(COALESCE(NULLIF(s.last_message_at,''),NULLIF(s.last_user_message_at,''),s.created_at)) AS activity,"
        " COALESCE(s.user_turns,0) AS user_turns,s.transcript_rev,COALESCE(s.agent,'') AS agent"
        " FROM main.sessions s WHERE 1=1");
    if (n < 0 || (size_t)n >= sizeof sql)
        return NULL;
    size_t pos = (size_t)n;
    if (has_ids) {
        pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND s.id IN (SELECT value FROM json_each(?))");
        tbinds[ntbind++] = ids_json;
    } else {
        pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND s.parent_id IS NULL");
        if (!archived)
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND COALESCE(s.archived,0)=0");
        if (project_id && *project_id) {
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos, " AND s.project_id=?");
            tbinds[ntbind++] = project_id;
        }
        pos = append_category_filter(sql, sizeof sql, pos, cats, tbinds, &ntbind, 10);
        if (sidebar_vis)
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
                                    " AND (COALESCE(NULLIF(TRIM(s.origin),''),'tui')<>'tui' OR COALESCE(s.mode,'') IN ('','chat'))");
        if (has_cursor && cur_act && *cur_act) {
            pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
                " AND (COALESCE(s.pinned,0) < %d OR (COALESCE(s.pinned,0) = %d AND ("
                "CASE WHEN COALESCE(s.pinned,0) AND COALESCE(s.pin_order,0)>0 THEN s.pin_order WHEN COALESCE(s.pinned,0) THEN 9223372036854775807 ELSE 0 END > %lld"
                " OR (CASE WHEN COALESCE(s.pinned,0) AND COALESCE(s.pin_order,0)>0 THEN s.pin_order WHEN COALESCE(s.pinned,0) THEN 9223372036854775807 ELSE 0 END = %lld AND ("
                "rtrim(db_timestamp(COALESCE(NULLIF(s.last_message_at,''),NULLIF(s.last_user_message_at,''),s.created_at)),'Z') < rtrim(db_timestamp(?),'Z')"
                " OR (rtrim(db_timestamp(COALESCE(NULLIF(s.last_message_at,''),NULLIF(s.last_user_message_at,''),s.created_at)),'Z') = rtrim(db_timestamp(?),'Z') AND s.number < %lld))))))",
                cur_pinned ? 1 : 0, cur_pinned ? 1 : 0, (long long)cur_rank, (long long)cur_rank, (long long)cur_num);
            tbinds[ntbind++] = cur_act;
            tbinds[ntbind++] = cur_act;
        }
    }
    pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
        " AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=?%s",
        binding ? " AND s.origin='web' AND s.agent=? AND s.cwd=?" : "");
    tbinds[ntbind++] = binding ? json_string_value(json_object_get(binding, "root")) : "";
    if (binding) {
        tbinds[ntbind++] = json_string_value(json_object_get(binding, "agent"));
        tbinds[ntbind++] = json_string_value(json_object_get(binding, "workspace"));
    }
    pos += (size_t)snprintf(sql + pos, sizeof sql - pos,
        " ORDER BY pinned DESC,pin_rank ASC,rtrim(activity,'Z') DESC,s.number DESC,s.id DESC LIMIT %d"
        ") SELECT r.id,r.number,r.provider,r.model,r.title," WEB_MS("r.created") "," WEB_MS("r.activity") ","
        " COALESCE(NULLIF(r.user_turns,0),"
        "  (SELECT count(*) FROM main.messages AS m WHERE m.session_id=r.id AND m.role='user' AND COALESCE(m.compaction_tail,0)=0)),"
        " (SELECT m.response_id FROM main.messages AS m WHERE m.session_id=r.id AND (m.role='assistant' OR (m.role='event' AND"
        "  CASE WHEN json_valid(m.text_content) THEN m.text_content->>'strategy' END='refusal'))"
        "  ORDER BY m.sequence DESC,m.id DESC LIMIT 1),r.transcript_rev,"
        " r.long_title,r.name,r.mode,r.origin,r.pinned,r.pin_order,r.archived,r.activity,r.project_id,r.agent,"
        " COALESCE(a.latest_attention_seq,0),COALESCE(a.response_id,''),COALESCE(a.final_rev,0),"
        " COALESCE(a.seen_through_seq,0),COALESCE(a.seen_rev,0),COALESCE(a.seen_source,''),"
        " COALESCE(a.outcome,''),COALESCE(a.terminal_at,0),"
        " EXISTS(SELECT 1 FROM main.serve_response_lifecycle l WHERE l.session_id=r.id AND l.state='running')"
        " FROM recent AS r LEFT JOIN main.session_attention a ON a.session_id=r.id"
        " ORDER BY r.pinned DESC,r.pin_rank ASC,rtrim(r.activity,'Z') DESC,r.number DESC,r.id DESC",
        lim);
    sqlite3_stmt *stmt = NULL;
    if (pos >= sizeof sql || sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return NULL;
    for (int i = 0; i < ntbind; i++)
        sqlite3_bind_text(stmt, i + 1, tbinds[i], -1, SQLITE_TRANSIENT);

    char store_id[64] = "";
    ensure_store_instance_id(db, store_id);

    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
            sqlite3_int64 att_seq = sqlite3_column_int64(stmt, 20);
            json_t *row =
                json_pack("{s:s,s:I,s:s,s:s,s:s,s:I,s:I,s:I,s:s,s:I,s:s,s:s,s:s,s:s,s:b,s:I,s:b,s:s,s:s,s:s,"
                          "s:s,s:I,s:s,s:I,s:I,s:I,s:s,s:s,s:I,s:b}",
                          "id", web_column_text(stmt, 0),
                          "number", (json_int_t)sqlite3_column_int64(stmt, 1), "provider",
                          web_column_text(stmt, 2), "model", web_column_text(stmt, 3), "title",
                          web_column_text(stmt, 4), "created", (json_int_t)sqlite3_column_int64(stmt, 5),
                          "updated", (json_int_t)sqlite3_column_int64(stmt, 6), "count",
                          (json_int_t)sqlite3_column_int64(stmt, 7), "last", web_column_text(stmt, 8),
                          "revision", (json_int_t)sqlite3_column_int64(stmt, 9),
                          "long_title", web_column_text(stmt, 10),
                          "name", web_column_text(stmt, 11),
                          "mode", web_column_text(stmt, 12),
                          "origin", web_column_text(stmt, 13),
                          "pinned", sqlite3_column_int(stmt, 14),
                          "pin_order", (json_int_t)sqlite3_column_int64(stmt, 15),
                          "archived", sqlite3_column_int(stmt, 16),
                          "activity_ts", web_column_text(stmt, 17),
                          "project_id", web_column_text(stmt, 18),
                          "agent", web_column_text(stmt, 19),
                          "attention_store_instance_id", att_seq > 0 ? store_id : "",
                          "attention_seq", (json_int_t)att_seq,
                          "attention_response_id", web_column_text(stmt, 21),
                          "attention_final_rev", (json_int_t)sqlite3_column_int64(stmt, 22),
                          "seen_through_seq", (json_int_t)sqlite3_column_int64(stmt, 23),
                          "seen_rev", (json_int_t)sqlite3_column_int64(stmt, 24),
                          "seen_source", web_column_text(stmt, 25),
                          "attention_outcome", web_column_text(stmt, 26),
                          "attention_terminal_at", (json_int_t)sqlite3_column_int64(stmt, 27),
                          "active_run", sqlite3_column_int(stmt, 28));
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
    pos = append_category_filter(sql, sizeof sql, pos, cats, binds, &nbind, 7);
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

static json_t *mutate_get_row(sqlite3 *db, const char *id, int by_number, sqlite3_int64 num) {
    static const char by_id_sql[] =
        "SELECT id,COALESCE(name,''),COALESCE(summary,''),COALESCE(generated_short_title,''),"
        "COALESCE(generated_long_title,''),COALESCE(title_source,''),COALESCE(title_generated_at,''),"
        "COALESCE(mode,''),COALESCE(NULLIF(TRIM(origin),''),'tui'),COALESCE(archived,0),"
        "COALESCE(pinned,0),COALESCE(pin_order,0)," WEB_MS("db_timestamp(created_at)")
        " FROM main.sessions WHERE id=?1";
    static const char by_num_sql[] =
        "SELECT id,COALESCE(name,''),COALESCE(summary,''),COALESCE(generated_short_title,''),"
        "COALESCE(generated_long_title,''),COALESCE(title_source,''),COALESCE(title_generated_at,''),"
        "COALESCE(mode,''),COALESCE(NULLIF(TRIM(origin),''),'tui'),COALESCE(archived,0),"
        "COALESCE(pinned,0),COALESCE(pin_order,0)," WEB_MS("db_timestamp(created_at)")
        " FROM main.sessions WHERE number=?1";
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, by_number ? by_num_sql : by_id_sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    if (by_number)
        sqlite3_bind_int64(s, 1, num);
    else
        sqlite3_bind_text(s, 1, id ? id : "", -1, SQLITE_TRANSIENT);
    int rc = sqlite3_step(s);
    json_t *out = NULL;
    if (rc == SQLITE_DONE) {
        out = json_pack("{s:b}", "not_found", 1);
    } else if (rc == SQLITE_ROW) {
        int pinned = sqlite3_column_int(s, 10);
        sqlite3_int64 po = sqlite3_column_int64(s, 11);
        out = json_pack("{s:b,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:b,s:b,s:I,s:I}",
                        "not_found", 0,
                        "id", web_column_text(s, 0),
                        "name", web_column_text(s, 1),
                        "summary", web_column_text(s, 2),
                        "generated_short_title", web_column_text(s, 3),
                        "generated_long_title", web_column_text(s, 4),
                        "title_source", web_column_text(s, 5),
                        "title_generated_at", web_column_text(s, 6),
                        "mode", web_column_text(s, 7),
                        "origin", web_column_text(s, 8),
                        "archived", sqlite3_column_int(s, 9),
                        "pinned", pinned,
                        "pin_order", (json_int_t)(pinned && po > 0 ? po : 0),
                        "created_at", (json_int_t)sqlite3_column_int64(s, 12));
    }
    sqlite3_finalize(s);
    return out;
}

static json_t *mutate_patch(sqlite3 *db, json_t *arg) {
    const char *id = json_string_value(json_object_get(arg, "id"));
    if (!id || !*id)
        return NULL;
    const char *name = json_string_value(json_object_get(arg, "name"));
    const char *short_t = json_string_value(json_object_get(arg, "generated_short_title"));
    const char *long_t = json_string_value(json_object_get(arg, "generated_long_title"));
    const char *source = json_string_value(json_object_get(arg, "title_source"));
    int touch_gen = json_is_true(json_object_get(arg, "touch_title_generated_at"));
    int archived = json_is_true(json_object_get(arg, "archived"));
    int set_pinned = json_is_true(json_object_get(arg, "set_pinned"));
    int pinned = json_is_true(json_object_get(arg, "pinned"));
    if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
        return NULL;
    int ok = 0;
    sqlite3_stmt *s = NULL;
    static const char upd_sql[] =
        "UPDATE main.sessions SET name=?2,generated_short_title=?3,generated_long_title=?4,"
        "title_source=?5,title_generated_at=CASE WHEN ?6 THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') ELSE title_generated_at END,"
        "archived=?7,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?1";
    if (sqlite3_prepare_v2(db, upd_sql, -1, &s, NULL) == SQLITE_OK &&
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
        sqlite3_bind_text(s, 2, name ? name : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
        sqlite3_bind_text(s, 3, short_t ? short_t : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
        sqlite3_bind_text(s, 4, long_t ? long_t : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
        sqlite3_bind_text(s, 5, source ? source : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
        sqlite3_bind_int(s, 6, touch_gen) == SQLITE_OK &&
        sqlite3_bind_int(s, 7, archived) == SQLITE_OK &&
        sqlite3_step(s) == SQLITE_DONE && sqlite3_changes(db) == 1) {
        ok = 1;
    }
    sqlite3_finalize(s);
    s = NULL;
    if (ok && set_pinned) {
        int cur_pin = 0;
        sqlite3_int64 cur_ord = 0;
        ok = 0;
        if (sqlite3_prepare_v2(db, "SELECT COALESCE(pinned,0),COALESCE(pin_order,0) FROM main.sessions WHERE id=?1", -1, &s, NULL) == SQLITE_OK &&
            sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
            sqlite3_step(s) == SQLITE_ROW) {
            cur_pin = sqlite3_column_int(s, 0);
            cur_ord = sqlite3_column_int64(s, 1);
            ok = 1;
        }
        sqlite3_finalize(s);
        s = NULL;
        if (ok && !(cur_pin == pinned && (!pinned || cur_ord > 0))) {
            static const char pin_sql[] =
                "UPDATE main.sessions SET pin_order=(SELECT COALESCE(MAX(pin_order),0)+1 FROM main.sessions WHERE COALESCE(pinned,0)),"
                "updated_at=CASE WHEN COALESCE(pinned,0) THEN updated_at ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END,"
                "pinned=1 WHERE id=?1";
            static const char unpin_sql[] =
                "UPDATE main.sessions SET pinned=0,pin_order=NULL,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?1";
            ok = sqlite3_prepare_v2(db, pinned ? pin_sql : unpin_sql, -1, &s, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_step(s) == SQLITE_DONE;
            sqlite3_finalize(s);
            s = NULL;
        }
    }
    if (!ok || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }
    return mutate_get_row(db, id, 0, 0);
}

static json_t *mutate_pinned_load(sqlite3 *db, json_t *arg) {
    static const char sql[] =
        "SELECT s.id,COALESCE(s.pin_order,0),COALESCE(s.agent,''),COALESCE(s.cwd,''),"
        "COALESCE(s.origin,''),"
        "COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'') "
        "FROM main.sessions s WHERE COALESCE(s.pinned,0) "
        "ORDER BY CASE WHEN COALESCE(s.pin_order,0)>0 THEN s.pin_order ELSE 9223372036854775807 END ASC,"
        "COALESCE(s.last_message_at,s.last_user_message_at,s.created_at) DESC,s.number DESC,s.id";
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    json_t *current = json_array();
    int rc = SQLITE_ERROR;
    if (current) {
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            sqlite3_int64 po = sqlite3_column_int64(s, 1);
            json_t *row = json_pack("{s:s,s:I,s:s,s:s,s:s,s:s}",
                                    "id", web_column_text(s, 0),
                                    "pin_order", (json_int_t)(po > 0 ? po : 0),
                                    "agent", web_column_text(s, 2),
                                    "cwd", web_column_text(s, 3),
                                    "origin", web_column_text(s, 4),
                                    "root", web_column_text(s, 5));
            if (!row || json_array_append_new(current, row)) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(s);
    if (rc != SQLITE_DONE) {
        json_decref(current);
        return NULL;
    }
    json_t *check = json_object_get(arg, "ids");
    json_t *checked = json_array();
    if (!checked) {
        json_decref(current);
        return NULL;
    }
    if (json_is_array(check)) {
        static const char chk_sql[] =
            "SELECT COALESCE(s.pinned,0),COALESCE(s.agent,''),COALESCE(s.cwd,''),"
            "COALESCE(s.origin,''),"
            "COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'') "
            "FROM main.sessions s WHERE s.id=?1";
        if (sqlite3_prepare_v2(db, chk_sql, -1, &s, NULL) == SQLITE_OK) {
            size_t i;
            json_t *item;
            json_array_foreach(check, i, item) {
                const char *cid = json_string_value(item);
                if (!cid)
                    continue;
                sqlite3_reset(s);
                sqlite3_bind_text(s, 1, cid, -1, SQLITE_TRANSIENT);
                json_t *entry = NULL;
                if (sqlite3_step(s) == SQLITE_ROW) {
                    entry = json_pack("{s:s,s:b,s:b,s:s,s:s,s:s,s:s}",
                                      "id", cid, "exists", 1,
                                      "pinned", sqlite3_column_int(s, 0),
                                      "agent", web_column_text(s, 1),
                                      "cwd", web_column_text(s, 2),
                                      "origin", web_column_text(s, 3),
                                      "root", web_column_text(s, 4));
                } else {
                    entry = json_pack("{s:s,s:b,s:b,s:s,s:s,s:s,s:s}",
                                      "id", cid, "exists", 0, "pinned", 0,
                                      "agent", "", "cwd", "", "origin", "", "root", "");
                }
                if (entry)
                    json_array_append_new(checked, entry);
            }
            sqlite3_finalize(s);
        }
    }
    return json_pack("{s:o,s:o}", "current", current, "checked", checked);
}

static json_t *mutate_pinned_write(sqlite3 *db, json_t *arg) {
    json_t *expected = json_object_get(arg, "expected");
    json_t *positions = json_object_get(arg, "positions");
    if (!json_is_array(expected) || !json_is_array(positions) ||
        json_array_size(expected) != json_array_size(positions))
        return NULL;
    if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
        return NULL;
    static const char snap_sql[] =
        "SELECT id,COALESCE(pin_order,0) FROM main.sessions WHERE COALESCE(pinned,0) "
        "ORDER BY CASE WHEN COALESCE(pin_order,0)>0 THEN pin_order ELSE 9223372036854775807 END ASC,"
        "COALESCE(last_message_at,last_user_message_at,created_at) DESC,number DESC,id";
    sqlite3_stmt *snap = NULL, *upd = NULL;
    int ok = sqlite3_prepare_v2(db, snap_sql, -1, &snap, NULL) == SQLITE_OK;
    int conflict = 0;
    size_t idx = 0, exp_n = json_array_size(expected);
    while (ok) {
        int rc = sqlite3_step(snap);
        if (rc == SQLITE_DONE) {
            if (idx != exp_n) {
                conflict = 1;
                ok = 0;
            }
            break;
        }
        if (rc != SQLITE_ROW) {
            ok = 0;
            break;
        }
        if (idx >= exp_n) {
            conflict = 1;
            ok = 0;
            break;
        }
        json_t *exp = json_array_get(expected, idx++);
        const char *eid = json_string_value(json_object_get(exp, "id"));
        sqlite3_int64 epo = (sqlite3_int64)json_integer_value(json_object_get(exp, "pin_order"));
        sqlite3_int64 live_po = sqlite3_column_int64(snap, 1);
        if (live_po < 0)
            live_po = 0;
        if (!eid || strcmp(web_column_text(snap, 0), eid) || live_po != epo) {
            conflict = 1;
            ok = 0;
            break;
        }
    }
    sqlite3_finalize(snap);
    if (ok) {
        ok = sqlite3_prepare_v2(db, "UPDATE main.sessions SET pin_order=?1 WHERE id=?2", -1, &upd, NULL) == SQLITE_OK;
        for (size_t i = 0; ok && i < exp_n; i++) {
            json_t *item = json_array_get(positions, i);
            const char *id = json_string_value(json_object_get(item, "id"));
            json_int_t rank = json_integer_value(json_object_get(item, "pin_order"));
            int changed = json_is_true(json_object_get(item, "changed"));
            if (!id || rank < 1) {
                ok = 0;
                break;
            }
            if (!changed)
                continue;
            sqlite3_reset(upd);
            sqlite3_bind_int64(upd, 1, (sqlite3_int64)rank);
            sqlite3_bind_text(upd, 2, id, -1, SQLITE_TRANSIENT);
            if (sqlite3_step(upd) != SQLITE_DONE)
                ok = 0;
        }
        sqlite3_finalize(upd);
    }
    if (!ok || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return conflict ? json_pack("{s:b}", "conflict", 1) : NULL;
    }
    return json_pack("{s:b}", "ok", 1);
}

json_t *db_web_mutate(sqlite3 *db, int op, json_t *arg) {
    if (op == 1)
        return mutate_get_row(db, json_string_value(json_object_get(arg, "id")),
                              json_is_true(json_object_get(arg, "is_number")),
                              (sqlite3_int64)json_integer_value(json_object_get(arg, "number")));
    if (op == 2)
        return mutate_patch(db, arg);
    if (op == 3)
        return mutate_pinned_load(db, arg);
    if (op == 4)
        return mutate_pinned_write(db, arg);
    return NULL;
}

static json_t *read_attention_state_row(sqlite3 *db, const char *session_id, const char *store_id) {
    static const char sql[] =
        "SELECT session_id,latest_attention_seq,response_id,run_epoch,outcome,"
        "started_rev,final_rev,COALESCE(terminal_at,0),seen_through_seq,COALESCE(seen_at,0),"
        "seen_rev,COALESCE(seen_source,'') FROM main.session_attention WHERE session_id=?1";
    sqlite3_stmt *s = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK)
        return NULL;
    sqlite3_bind_text(s, 1, session_id, -1, SQLITE_TRANSIENT);
    json_t *out = NULL;
    if (sqlite3_step(s) == SQLITE_ROW) {
        sqlite3_int64 latest = sqlite3_column_int64(s, 1);
        sqlite3_int64 seen = sqlite3_column_int64(s, 8);
        out = json_pack("{s:s,s:s,s:I,s:s,s:I,s:s,s:I,s:I,s:I,s:I,s:I,s:s,s:I,s:b}",
                        "store_instance_id", store_id,
                        "session_id", web_column_text(s, 0),
                        "latest_attention_seq", (json_int_t)latest,
                        "response_id", web_column_text(s, 2),
                        "run_epoch", (json_int_t)sqlite3_column_int64(s, 3),
                        "outcome", web_column_text(s, 4),
                        "started_rev", (json_int_t)sqlite3_column_int64(s, 5),
                        "final_rev", (json_int_t)sqlite3_column_int64(s, 6),
                        "terminal_at", (json_int_t)sqlite3_column_int64(s, 7),
                        "seen_through_seq", (json_int_t)seen,
                        "seen_rev", (json_int_t)sqlite3_column_int64(s, 10),
                        "seen_source", web_column_text(s, 11),
                        "seen_at", (json_int_t)sqlite3_column_int64(s, 9),
                        "attention_unseen", latest > seen);
    }
    sqlite3_finalize(s);
    return out;
}

json_t *db_web_attention_list(sqlite3 *db, json_t *arg, json_t *binding) {
    const char *kind = json_string_value(json_object_get(arg, "kind"));
    sqlite3_int64 req_ver = (sqlite3_int64)json_integer_value(json_object_get(arg, "snapshot_version"));
    sqlite3_int64 limit = (sqlite3_int64)json_integer_value(json_object_get(arg, "limit"));
    sqlite3_int64 c_seq = (sqlite3_int64)json_integer_value(json_object_get(arg, "cursor_seq"));
    sqlite3_int64 c_started = (sqlite3_int64)json_integer_value(json_object_get(arg, "cursor_started_at"));
    sqlite3_int64 c_req = (sqlite3_int64)json_integer_value(json_object_get(arg, "cursor_required_since"));
    const char *c_resp = json_string_value(json_object_get(arg, "cursor_response_id"));
    if (!kind || limit < 1 || limit > 500)
        return NULL;
    char store_id[64] = "";
    if (!ensure_store_instance_id(db, store_id))
        return NULL;
    if (sqlite3_exec(db, "BEGIN", NULL, NULL, NULL) != SQLITE_OK)
        return NULL;

    static const char ver_sql[] =
        "SELECT COALESCE(MAX(sequence),0) FROM main.session_change_log WHERE kind IN ("
        "'session.lifecycle_changed','session.attention_changed','session.created','session.deleted',"
        "'session.metadata_changed','project.membership_changed','project.created','project.updated','project.deleted')";
    sqlite3_stmt *vs = NULL;
    sqlite3_int64 version = 0;
    int vok = sqlite3_prepare_v2(db, ver_sql, -1, &vs, NULL) == SQLITE_OK && sqlite3_step(vs) == SQLITE_ROW;
    if (vok)
        version = sqlite3_column_int64(vs, 0);
    sqlite3_finalize(vs);
    if (!vok) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }
    if (req_ver > 0 && req_ver != version) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "conflict", 1);
    }

    const char *own_clause = binding
        ? " AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=? AND s.origin='web' AND s.agent=? AND s.cwd=?"
        : " AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=?";
    char sql[3072];
    int n = -1;
    if (!strcmp(kind, "unseen")) {
        n = snprintf(sql, sizeof sql,
            "SELECT a.session_id,COALESCE(s.number,0),a.response_id,COALESCE(l.state,a.outcome),a.latest_attention_seq,"
            "a.started_rev,a.final_rev,COALESCE(s.generated_short_title,s.name,''),COALESCE(s.generated_long_title,''),"
            "COALESCE(s.project_id,''),a.outcome,COALESCE(l.started_at,a.terminal_at,0),COALESCE(a.terminal_at,0),"
            "COALESCE(l.lease_expires_at,0),0,'',0,0,a.seen_through_seq,a.seen_rev,COALESCE(a.seen_source,'') "
            "FROM main.session_attention a JOIN main.sessions s ON s.id=a.session_id "
            "LEFT JOIN main.serve_response_lifecycle l ON l.response_id=a.response_id "
            "WHERE a.latest_attention_seq>a.seen_through_seq AND s.parent_id IS NULL%s "
            "AND (?=0 OR a.latest_attention_seq<?) "
            "ORDER BY a.latest_attention_seq DESC LIMIT ?", own_clause);
    } else if (!strcmp(kind, "running")) {
        n = snprintf(sql, sizeof sql,
            "SELECT l.session_id,COALESCE(s.number,0),l.response_id,l.state,0,l.started_rev,l.final_rev,"
            "COALESCE(s.generated_short_title,s.name,''),COALESCE(s.generated_long_title,''),"
            "COALESCE(s.project_id,''),'',l.started_at,0,COALESCE(l.lease_expires_at,0),0,'',0,0,"
            "COALESCE(a.seen_through_seq,0),COALESCE(a.seen_rev,0),COALESCE(a.seen_source,'') "
            "FROM main.serve_response_lifecycle l JOIN main.sessions s ON s.id=l.session_id "
            "LEFT JOIN main.session_attention a ON a.session_id=l.session_id "
            "WHERE l.state='running' AND s.parent_id IS NULL%s "
            "AND NOT EXISTS (SELECT 1 FROM main.serve_response_lifecycle newer "
            "  WHERE newer.session_id=l.session_id AND newer.state='running' "
            "    AND (newer.started_at>l.started_at OR (newer.started_at=l.started_at AND newer.response_id>l.response_id))) "
            "AND (?=0 OR l.started_at>? OR (l.started_at=? AND l.response_id>?)) "
            "ORDER BY l.started_at,l.response_id LIMIT ?", own_clause);
    } else if (!strcmp(kind, "input_required")) {
        n = snprintf(sql, sizeof sql,
            "SELECT l.session_id,COALESCE(s.number,0),l.response_id,l.state,0,l.started_rev,l.final_rev,"
            "COALESCE(s.generated_short_title,s.name,''),COALESCE(s.generated_long_title,''),"
            "COALESCE(s.project_id,''),'',l.started_at,0,COALESCE(l.lease_expires_at,0),"
            "l.interaction_required_count,COALESCE(l.interaction_required_kinds,''),COALESCE(l.interaction_required_since,0),"
            "l.interaction_state_rev,COALESCE(a.seen_through_seq,0),COALESCE(a.seen_rev,0),COALESCE(a.seen_source,'') "
            "FROM main.serve_response_lifecycle l JOIN main.sessions s ON s.id=l.session_id "
            "LEFT JOIN main.session_attention a ON a.session_id=l.session_id "
            "WHERE l.state='running' AND l.interaction_required_count>0 AND s.parent_id IS NULL%s "
            "AND NOT EXISTS (SELECT 1 FROM main.serve_response_lifecycle newer "
            "  WHERE newer.session_id=l.session_id AND newer.state='running' "
            "    AND (newer.started_at>l.started_at OR (newer.started_at=l.started_at AND newer.response_id>l.response_id))) "
            "AND (?=0 OR COALESCE(l.interaction_required_since,l.started_at)>? "
            "     OR (COALESCE(l.interaction_required_since,l.started_at)=? AND l.response_id>?)) "
            "ORDER BY COALESCE(l.interaction_required_since,l.started_at),l.response_id LIMIT ?", own_clause);
    }
    sqlite3_stmt *stmt = NULL;
    if (n < 0 || (size_t)n >= sizeof sql || sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }
    int bi = 1;
    sqlite3_bind_text(stmt, bi++, binding ? json_string_value(json_object_get(binding, "root")) : "", -1, SQLITE_TRANSIENT);
    if (binding) {
        sqlite3_bind_text(stmt, bi++, json_string_value(json_object_get(binding, "agent")), -1, SQLITE_TRANSIENT);
        sqlite3_bind_text(stmt, bi++, json_string_value(json_object_get(binding, "workspace")), -1, SQLITE_TRANSIENT);
    }
    if (!strcmp(kind, "unseen")) {
        sqlite3_bind_int64(stmt, bi++, c_seq);
        sqlite3_bind_int64(stmt, bi++, c_seq);
    } else if (!strcmp(kind, "running")) {
        sqlite3_bind_int64(stmt, bi++, c_started);
        sqlite3_bind_int64(stmt, bi++, c_started);
        sqlite3_bind_int64(stmt, bi++, c_started);
        sqlite3_bind_text(stmt, bi++, c_resp ? c_resp : "", -1, SQLITE_TRANSIENT);
    } else {
        sqlite3_bind_int64(stmt, bi++, c_req);
        sqlite3_bind_int64(stmt, bi++, c_req);
        sqlite3_bind_int64(stmt, bi++, c_req);
        sqlite3_bind_text(stmt, bi++, c_resp ? c_resp : "", -1, SQLITE_TRANSIENT);
    }
    sqlite3_bind_int64(stmt, bi++, limit + 1);

    json_t *rows = json_array();
    int rc = SQLITE_ERROR;
    if (rows) {
        while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
            json_t *row = json_pack(
                "{s:s,s:I,s:s,s:s,s:I,s:I,s:I,s:s,s:s,s:s,s:s,s:I,s:I,s:I,s:I,s:s,s:I,s:I,s:I,s:I,s:s}",
                "session_id", web_column_text(stmt, 0),
                "session_number", (json_int_t)sqlite3_column_int64(stmt, 1),
                "response_id", web_column_text(stmt, 2),
                "lifecycle_state", web_column_text(stmt, 3),
                "attention_seq", (json_int_t)sqlite3_column_int64(stmt, 4),
                "started_rev", (json_int_t)sqlite3_column_int64(stmt, 5),
                "final_rev", (json_int_t)sqlite3_column_int64(stmt, 6),
                "short_title", web_column_text(stmt, 7),
                "long_title", web_column_text(stmt, 8),
                "project_id", web_column_text(stmt, 9),
                "outcome", web_column_text(stmt, 10),
                "started_at", (json_int_t)sqlite3_column_int64(stmt, 11),
                "terminal_at", (json_int_t)sqlite3_column_int64(stmt, 12),
                "lease_expires_at", (json_int_t)sqlite3_column_int64(stmt, 13),
                "pending_interaction_count", (json_int_t)sqlite3_column_int64(stmt, 14),
                "pending_interaction_kinds_json", web_column_text(stmt, 15),
                "interaction_required_since", (json_int_t)sqlite3_column_int64(stmt, 16),
                "interaction_state_rev", (json_int_t)sqlite3_column_int64(stmt, 17),
                "seen_through_seq", (json_int_t)sqlite3_column_int64(stmt, 18),
                "seen_rev", (json_int_t)sqlite3_column_int64(stmt, 19),
                "seen_source", web_column_text(stmt, 20));
            if (!row || json_array_append_new(rows, row) != 0) {
                rc = SQLITE_ERROR;
                break;
            }
        }
    }
    sqlite3_finalize(stmt);
    sqlite3_exec(db, "COMMIT", NULL, NULL, NULL);
    if (rc != SQLITE_DONE) {
        json_decref(rows);
        return NULL;
    }
    return json_pack("{s:s,s:I,s:o}", "store_instance_id", store_id, "snapshot_version", (json_int_t)version, "rows", rows);
}

json_t *db_web_attention_write(sqlite3 *db, json_t *arg, json_t *binding) {
    const char *raw_id = json_string_value(json_object_get(arg, "session_id"));
    int is_num = json_is_true(json_object_get(arg, "is_number"));
    sqlite3_int64 num = (sqlite3_int64)json_integer_value(json_object_get(arg, "number"));
    const char *req_store_id = json_string_value(json_object_get(arg, "store_instance_id"));
    sqlite3_int64 through_seq = (sqlite3_int64)json_integer_value(json_object_get(arg, "through_seq"));
    int unseen = json_is_true(json_object_get(arg, "unseen"));
    const char *source = json_string_value(json_object_get(arg, "source"));
    sqlite3_int64 now_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "now_ms"));
    if (!raw_id || !req_store_id || through_seq <= 0)
        return json_pack("{s:b}", "conflict", 1);

    char store_id[64] = "";
    if (!ensure_store_instance_id(db, store_id))
        return NULL;
    if (!unseen && strcmp(req_store_id, store_id) != 0)
        return json_pack("{s:b}", "conflict", 1);

    if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
        return NULL;

    char sid[256] = "";
    const char *own_clause = binding
        ? " AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=?2 AND s.origin='web' AND s.agent=?3 AND s.cwd=?4"
        : " AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=?2";
    char find_sql[512];
    snprintf(find_sql, sizeof find_sql, "SELECT s.id FROM main.sessions s WHERE %s%s", is_num ? "s.number=?1" : "s.id=?1", own_clause);
    sqlite3_stmt *fs = NULL;
    int found = 0;
    if (sqlite3_prepare_v2(db, find_sql, -1, &fs, NULL) == SQLITE_OK) {
        if (is_num)
            sqlite3_bind_int64(fs, 1, num);
        else
            sqlite3_bind_text(fs, 1, raw_id, -1, SQLITE_TRANSIENT);
        sqlite3_bind_text(fs, 2, binding ? json_string_value(json_object_get(binding, "root")) : "", -1, SQLITE_TRANSIENT);
        if (binding) {
            sqlite3_bind_text(fs, 3, json_string_value(json_object_get(binding, "agent")), -1, SQLITE_TRANSIENT);
            sqlite3_bind_text(fs, 4, json_string_value(json_object_get(binding, "workspace")), -1, SQLITE_TRANSIENT);
        }
        if (sqlite3_step(fs) == SQLITE_ROW) {
            const char *v = web_column_text(fs, 0);
            if (*v && strlen(v) < sizeof sid) {
                strcpy(sid, v);
                found = 1;
            }
        }
        sqlite3_finalize(fs);
    }
    if (!found) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "not_found", 1);
    }

    json_t *cur = read_attention_state_row(db, sid, store_id);
    if (!cur) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "conflict", 1);
    }
    sqlite3_int64 latest = (sqlite3_int64)json_integer_value(json_object_get(cur, "latest_attention_seq"));
    sqlite3_int64 seen_through = (sqlite3_int64)json_integer_value(json_object_get(cur, "seen_through_seq"));
    sqlite3_int64 final_rev = (sqlite3_int64)json_integer_value(json_object_get(cur, "final_rev"));

    if (unseen) {
        if (strcmp(req_store_id, store_id) != 0 || through_seq != latest || seen_through < through_seq) {
            json_decref(cur);
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return json_pack("{s:b}", "conflict", 1);
        }
        sqlite3_stmt *us = NULL;
        static const char u_sql[] =
            "UPDATE main.session_attention SET seen_through_seq=("
            "SELECT COALESCE(MAX(attention_seq),0) FROM main.serve_response_lifecycle WHERE session_id=?1 AND attention_seq<?2),"
            "seen_rev=seen_rev+1,seen_source='manual',seen_at=NULL,updated_at=?3 WHERE session_id=?1";
        int ok = sqlite3_prepare_v2(db, u_sql, -1, &us, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(us, 1, sid, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(us, 2, through_seq) == SQLITE_OK &&
                 sqlite3_bind_int64(us, 3, now_ms) == SQLITE_OK &&
                 sqlite3_step(us) == SQLITE_DONE;
        sqlite3_finalize(us);
        sqlite3_stmt *cs = NULL;
        if (ok) {
            ok = sqlite3_prepare_v2(db, "INSERT INTO main.session_change_log(kind,session_id,transcript_rev) VALUES('session.attention_changed',?1,?2)", -1, &cs, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(cs, 1, sid, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(cs, 2, final_rev) == SQLITE_OK &&
                 sqlite3_step(cs) == SQLITE_DONE;
            sqlite3_finalize(cs);
        }
        json_decref(cur);
        if (!ok) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        cur = read_attention_state_row(db, sid, store_id);
        if (!cur || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
            json_decref(cur);
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        return json_pack("{s:o}", "state", cur);
    }

    if (through_seq > latest) {
        json_decref(cur);
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "conflict", 1);
    }
    if (through_seq > seen_through) {
        if (through_seq != latest) {
            sqlite3_stmt *ms = NULL;
            int exact = 0;
            if (sqlite3_prepare_v2(db, "SELECT 1 FROM main.serve_response_lifecycle WHERE session_id=?1 AND attention_seq=?2", -1, &ms, NULL) == SQLITE_OK) {
                sqlite3_bind_text(ms, 1, sid, -1, SQLITE_TRANSIENT);
                sqlite3_bind_int64(ms, 2, through_seq);
                exact = sqlite3_step(ms) == SQLITE_ROW;
                sqlite3_finalize(ms);
            }
            if (!exact) {
                json_decref(cur);
                sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
                return json_pack("{s:b}", "conflict", 1);
            }
        }
        sqlite3_stmt *us = NULL;
        static const char s_sql[] =
            "UPDATE main.session_attention SET seen_through_seq=MAX(seen_through_seq,?1),"
            "seen_rev=seen_rev+1,seen_source=?2,seen_at=?3,updated_at=?3 WHERE session_id=?4";
        int ok = sqlite3_prepare_v2(db, s_sql, -1, &us, NULL) == SQLITE_OK &&
                 sqlite3_bind_int64(us, 1, through_seq) == SQLITE_OK &&
                 sqlite3_bind_text(us, 2, source ? source : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(us, 3, now_ms) == SQLITE_OK &&
                 sqlite3_bind_text(us, 4, sid, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_step(us) == SQLITE_DONE;
        sqlite3_finalize(us);
        sqlite3_stmt *cs = NULL;
        if (ok) {
            ok = sqlite3_prepare_v2(db, "INSERT INTO main.session_change_log(kind,session_id,transcript_rev) VALUES('session.attention_changed',?1,?2)", -1, &cs, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(cs, 1, sid, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(cs, 2, final_rev) == SQLITE_OK &&
                 sqlite3_step(cs) == SQLITE_DONE;
            sqlite3_finalize(cs);
        }
        json_decref(cur);
        if (!ok) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        cur = read_attention_state_row(db, sid, store_id);
    }
    if (!cur || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
        json_decref(cur);
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }
    return json_pack("{s:o}", "state", cur);
}

static void random_hex_id(char out[33]) {
    unsigned char raw[16];
    sqlite3_randomness(16, raw);
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 16; i++) {
        out[i * 2] = hex[raw[i] >> 4];
        out[i * 2 + 1] = hex[raw[i] & 0x0F];
    }
    out[32] = '\0';
}

json_t *db_web_push_sub(sqlite3 *db, int op, json_t *arg) {
    if (op == 1) {
        const char *endpoint = json_string_value(json_object_get(arg, "endpoint"));
        const char *p256dh = json_string_value(json_object_get(arg, "p256dh"));
        const char *auth = json_string_value(json_object_get(arg, "auth"));
        const char *vapid = json_string_value(json_object_get(arg, "vapid_key_id"));
        const char *kind = json_string_value(json_object_get(arg, "client_kind"));
        if (!endpoint || !p256dh || !auth || !vapid || !kind)
            return NULL;
        char new_id[33];
        random_hex_id(new_id);
        static const char upsert_sql[] =
            "INSERT INTO main.push_subscriptions(id,endpoint,key_p256dh,key_auth,status,vapid_key_id,updated_at,last_used_at,client_kind) "
            "VALUES(?1,?2,?3,?4,'active',?5,datetime('now'),datetime('now'),?6) "
            "ON CONFLICT(endpoint) DO UPDATE SET key_p256dh=excluded.key_p256dh,key_auth=excluded.key_auth,"
            "status='active',vapid_key_id=excluded.vapid_key_id,client_kind=excluded.client_kind,"
            "updated_at=datetime('now'),last_used_at=datetime('now'),last_failure_code='',last_failure='',last_failure_at=NULL";
        sqlite3_stmt *s = NULL;
        int ok = sqlite3_prepare_v2(db, upsert_sql, -1, &s, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(s, 1, new_id, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 2, endpoint, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 3, p256dh, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 4, auth, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 5, vapid, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 6, kind, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_step(s) == SQLITE_DONE;
        sqlite3_finalize(s);
        if (!ok)
            return NULL;
        s = NULL;
        json_t *out = NULL;
        if (sqlite3_prepare_v2(db, "SELECT id,status,vapid_key_id FROM main.push_subscriptions WHERE endpoint=?1", -1, &s, NULL) == SQLITE_OK) {
            sqlite3_bind_text(s, 1, endpoint, -1, SQLITE_TRANSIENT);
            if (sqlite3_step(s) == SQLITE_ROW) {
                out = json_pack("{s:s,s:s,s:s}", "id", web_column_text(s, 0),
                                "state", web_column_text(s, 1), "vapid_key_id", web_column_text(s, 2));
            }
            sqlite3_finalize(s);
        }
        return out;
    }
    if (op == 2) {
        const char *id = json_string_value(json_object_get(arg, "id"));
        const char *endpoint = json_string_value(json_object_get(arg, "endpoint"));
        const char *sql = (id && *id) ? "DELETE FROM main.push_subscriptions WHERE id=?1"
                                      : "DELETE FROM main.push_subscriptions WHERE endpoint=?1";
        const char *val = (id && *id) ? id : endpoint;
        if (!val || !*val)
            return NULL;
        sqlite3_stmt *s = NULL;
        int ok = sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(s, 1, val, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_step(s) == SQLITE_DONE;
        sqlite3_finalize(s);
        return ok ? json_pack("{s:b}", "ok", 1) : NULL;
    }
    if (op == 3) {
        const char *id = json_string_value(json_object_get(arg, "id"));
        const char *expected_vapid = json_string_value(json_object_get(arg, "vapid_key_id"));
        if (!id || !*id || !expected_vapid)
            return json_pack("{s:b}", "valid", 0);
        sqlite3_stmt *s = NULL;
        int found = 0, active = 0, vapid_match = 0;
        if (sqlite3_prepare_v2(db, "SELECT status,vapid_key_id FROM main.push_subscriptions WHERE id=?1", -1, &s, NULL) == SQLITE_OK) {
            sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT);
            if (sqlite3_step(s) == SQLITE_ROW) {
                found = 1;
                active = !strcmp(web_column_text(s, 0), "active");
                vapid_match = !strcmp(web_column_text(s, 1), expected_vapid);
            }
            sqlite3_finalize(s);
        }
        if (!found || !active)
            return json_pack("{s:b}", "valid", 0);
        if (!vapid_match) {
            sqlite3_stmt *us = NULL;
            if (sqlite3_prepare_v2(db, "UPDATE main.push_subscriptions SET status='stale',last_failure_code='vapid_rotated',"
                                       "last_failure='server push key changed',last_failure_at=datetime('now'),updated_at=datetime('now') WHERE id=?1",
                                   -1, &us, NULL) == SQLITE_OK) {
                sqlite3_bind_text(us, 1, id, -1, SQLITE_TRANSIENT);
                sqlite3_step(us);
                sqlite3_finalize(us);
            }
            return json_pack("{s:b}", "valid", 0);
        }
        return json_pack("{s:b}", "valid", 1);
    }
    return NULL;
}

json_t *db_web_push_presence(sqlite3 *db, json_t *arg) {
    const char *win = json_string_value(json_object_get(arg, "window_id"));
    const char *doc = json_string_value(json_object_get(arg, "document_id"));
    const char *prev_doc = json_string_value(json_object_get(arg, "previous_document_id"));
    const char *sub = json_string_value(json_object_get(arg, "subscription_id"));
    const char *src = json_string_value(json_object_get(arg, "source"));
    sqlite3_int64 seq = (sqlite3_int64)json_integer_value(json_object_get(arg, "sequence"));
    int active = json_is_true(json_object_get(arg, "active"));
    sqlite3_int64 expires_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "expires_ms"));
    sqlite3_int64 now_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "now_ms"));
    if (!win || !doc || !sub || !src || seq <= 0)
        return json_pack("{s:b}", "conflict", 1);
    if (!prev_doc)
        prev_doc = "";

    if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
        return NULL;

    sqlite3_stmt *s = NULL;
    int sub_ok = sqlite3_prepare_v2(db, "UPDATE main.push_subscriptions SET updated_at=updated_at WHERE id=?1 AND status='active'", -1, &s, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(s, 1, sub, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_step(s) == SQLITE_DONE && sqlite3_changes(db) == 1;
    sqlite3_finalize(s);
    if (!sub_ok) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "not_found", 1);
    }

    s = NULL;
    int doc_exists = 0, doc_retired = 0;
    char doc_win[257] = "", doc_sub[257] = "";
    sqlite3_int64 doc_seq = 0;
    if (sqlite3_prepare_v2(db, "SELECT window_id,subscription_id,sequence,retired FROM main.notification_documents WHERE document_id=?1", -1, &s, NULL) == SQLITE_OK) {
        sqlite3_bind_text(s, 1, doc, -1, SQLITE_TRANSIENT);
        if (sqlite3_step(s) == SQLITE_ROW) {
            doc_exists = 1;
            snprintf(doc_win, sizeof doc_win, "%s", web_column_text(s, 0));
            snprintf(doc_sub, sizeof doc_sub, "%s", web_column_text(s, 1));
            doc_seq = sqlite3_column_int64(s, 2);
            doc_retired = sqlite3_column_int(s, 3);
        }
        sqlite3_finalize(s);
    }
    if (doc_exists && (doc_retired || strcmp(doc_win, win) != 0 || doc_seq >= seq)) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return json_pack("{s:b}", "conflict", 1);
    }
    if (doc_exists && strcmp(doc_sub, sub) != 0) {
        s = NULL;
        int other_live = 0;
        if (sqlite3_prepare_v2(db, "SELECT 1 FROM main.push_subscriptions WHERE id=?1 AND status='active'", -1, &s, NULL) == SQLITE_OK) {
            sqlite3_bind_text(s, 1, doc_sub, -1, SQLITE_TRANSIENT);
            other_live = sqlite3_step(s) == SQLITE_ROW;
            sqlite3_finalize(s);
        }
        if (other_live) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return json_pack("{s:b}", "conflict", 1);
        }
    }

    s = NULL;
    int win_exists = 0, win_active = 0;
    char cur_doc[257] = "";
    sqlite3_int64 win_exp = 0;
    if (sqlite3_prepare_v2(db, "SELECT document_id,active,expires_at FROM main.notification_presence WHERE window_id=?1", -1, &s, NULL) == SQLITE_OK) {
        sqlite3_bind_text(s, 1, win, -1, SQLITE_TRANSIENT);
        if (sqlite3_step(s) == SQLITE_ROW) {
            win_exists = 1;
            snprintf(cur_doc, sizeof cur_doc, "%s", web_column_text(s, 0));
            win_active = sqlite3_column_int(s, 1);
            win_exp = sqlite3_column_int64(s, 2);
        }
        sqlite3_finalize(s);
    }
    if (win_exists && strcmp(cur_doc, doc) != 0) {
        if (*prev_doc && strcmp(prev_doc, cur_doc) != 0) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return json_pack("{s:b}", "conflict", 1);
        }
        if (win_active && win_exp > now_ms && strcmp(prev_doc, cur_doc) != 0) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return json_pack("{s:b}", "conflict", 1);
        }
        s = NULL;
        int rok = sqlite3_prepare_v2(db, "UPDATE main.notification_documents SET retired=1 WHERE document_id=?1", -1, &s, NULL) == SQLITE_OK &&
                  sqlite3_bind_text(s, 1, cur_doc, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                  sqlite3_step(s) == SQLITE_DONE;
        sqlite3_finalize(s);
        if (!rok) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
    }

    s = NULL;
    int dok = sqlite3_prepare_v2(db,
                  "INSERT INTO main.notification_documents(document_id,window_id,subscription_id,sequence) VALUES(?1,?2,?3,?4) "
                  "ON CONFLICT(document_id) DO UPDATE SET sequence=excluded.sequence,subscription_id=excluded.subscription_id",
                  -1, &s, NULL) == SQLITE_OK &&
              sqlite3_bind_text(s, 1, doc, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_text(s, 2, win, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_text(s, 3, sub, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_int64(s, 4, seq) == SQLITE_OK &&
              sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    if (!dok) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }

    s = NULL;
    int pok = sqlite3_prepare_v2(db,
                  "INSERT INTO main.notification_presence(window_id,document_id,subscription_id,sequence,active,expires_at,source) VALUES(?1,?2,?3,?4,?5,?6,?7) "
                  "ON CONFLICT(window_id) DO UPDATE SET document_id=excluded.document_id,subscription_id=excluded.subscription_id,"
                  "sequence=excluded.sequence,active=excluded.active,expires_at=excluded.expires_at,source=excluded.source",
                  -1, &s, NULL) == SQLITE_OK &&
              sqlite3_bind_text(s, 1, win, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_text(s, 2, doc, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_text(s, 3, sub, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_bind_int64(s, 4, seq) == SQLITE_OK &&
              sqlite3_bind_int(s, 5, active ? 1 : 0) == SQLITE_OK &&
              sqlite3_bind_int64(s, 6, expires_ms) == SQLITE_OK &&
              sqlite3_bind_text(s, 7, src, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
              sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    if (!pok || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
        sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
        return NULL;
    }
    return json_pack("{s:b}", "ok", 1);
}

static int retire_invalid_push_candidates(sqlite3 *db, sqlite3_int64 now_ms) {
    static const char sql[] =
        "UPDATE main.completion_push_outbox SET status='dead',"
        "last_error='expired, read, superseded or opted out',claim_owner='',claim_token='' "
        "WHERE status='pending' AND turn_id!='' AND ("
        "expires_at<=?1 OR NOT EXISTS(SELECT 1 FROM main.metadata WHERE key='store_instance_id' AND value=completion_push_outbox.store_instance_id) "
        "OR NOT EXISTS(SELECT 1 FROM main.notification_turns t "
        "  JOIN main.push_subscriptions s ON s.id=t.subscription_id "
        "  JOIN main.session_attention a ON a.session_id=t.session_id "
        "  WHERE t.turn_id=completion_push_outbox.turn_id AND t.state='settled' AND s.status='active' "
        "    AND t.subscription_id=completion_push_outbox.subscription_id AND a.seen_through_seq<completion_push_outbox.attention_seq))";
    sqlite3_stmt *s = NULL;
    int ok = sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK &&
             sqlite3_bind_int64(s, 1, now_ms) == SQLITE_OK &&
             sqlite3_step(s) == SQLITE_DONE;
    sqlite3_finalize(s);
    return ok;
}

json_t *db_web_push_deliver(sqlite3 *db, int op, json_t *arg) {
    if (op == 1) {
        const char *owner = json_string_value(json_object_get(arg, "owner"));
        const char *now_sql = json_string_value(json_object_get(arg, "now_sql"));
        sqlite3_int64 now_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "now_ms"));
        sqlite3_int64 lease_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "lease_ms"));
        int limit = (int)json_integer_value(json_object_get(arg, "limit"));
        if (!owner || !*owner || !now_sql || limit < 1 || limit > 100)
            return NULL;
        if (lease_ms <= 0 || lease_ms > 60000)
            lease_ms = 30000;
        if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
            return NULL;
        if (!retire_invalid_push_candidates(db, now_ms)) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        static const char sel_sql[] =
            "SELECT id FROM main.completion_push_outbox o WHERE status='pending' AND turn_id!='' "
            "AND next_attempt_at<=?1 AND claim_expires_at<=?2 "
            "AND NOT EXISTS(SELECT 1 FROM main.notification_presence p "
            "  WHERE p.window_id=o.window_id AND p.subscription_id=o.subscription_id AND p.active=1 AND p.expires_at>?2) "
            "ORDER BY next_attempt_at,id LIMIT ?3";
        sqlite3_stmt *sel = NULL;
        sqlite3_int64 ids[100];
        int nids = 0;
        int ok = sqlite3_prepare_v2(db, sel_sql, -1, &sel, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(sel, 1, now_sql, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(sel, 2, now_ms) == SQLITE_OK &&
                 sqlite3_bind_int(sel, 3, limit) == SQLITE_OK;
        if (ok) {
            int rc;
            while ((rc = sqlite3_step(sel)) == SQLITE_ROW && nids < limit)
                ids[nids++] = sqlite3_column_int64(sel, 0);
            if (rc != SQLITE_DONE)
                ok = 0;
        }
        sqlite3_finalize(sel);
        if (!ok) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        json_t *items = json_array();
        static const char upd_sql[] =
            "UPDATE main.completion_push_outbox SET claim_owner=?1,claim_token=?2,claim_expires_at=?3 "
            "WHERE id=?4 AND status='pending' AND claim_expires_at<=?5";
        static const char read_sql[] =
            "SELECT o.id,o.event_id,o.turn_id,o.response_id,o.subscription_id,o.window_id,o.document_id,"
            "o.source,o.store_instance_id,o.session_id,o.attention_seq,o.run_epoch,o.outcome,"
            "o.created_at,o.expires_at,o.attempt_count,o.claim_owner,o.claim_token,"
            "COALESCE(p.endpoint,''),COALESCE(p.key_p256dh,''),COALESCE(p.key_auth,''),COALESCE(p.status,''),COALESCE(p.vapid_key_id,''),"
            "COALESCE(NULLIF(TRIM(s.generated_short_title),''),NULLIF(TRIM(s.name),''),NULLIF(TRIM(s.summary),''),'') "
            "FROM main.completion_push_outbox o "
            "LEFT JOIN main.push_subscriptions p ON p.id=o.subscription_id "
            "LEFT JOIN main.sessions s ON s.id=o.session_id WHERE o.id=?1";
        for (int i = 0; ok && i < nids; i++) {
            char tok[33];
            random_hex_id(tok);
            sqlite3_stmt *u = NULL;
            ok = sqlite3_prepare_v2(db, upd_sql, -1, &u, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(u, 1, owner, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(u, 2, tok, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(u, 3, now_ms + lease_ms) == SQLITE_OK &&
                 sqlite3_bind_int64(u, 4, ids[i]) == SQLITE_OK &&
                 sqlite3_bind_int64(u, 5, now_ms) == SQLITE_OK &&
                 sqlite3_step(u) == SQLITE_DONE;
            int ch = ok ? sqlite3_changes(db) : 0;
            sqlite3_finalize(u);
            if (!ok || ch != 1)
                continue;
            sqlite3_stmt *rs = NULL;
            if (sqlite3_prepare_v2(db, read_sql, -1, &rs, NULL) == SQLITE_OK &&
                sqlite3_bind_int64(rs, 1, ids[i]) == SQLITE_OK &&
                sqlite3_step(rs) == SQLITE_ROW) {
                json_t *row = json_pack(
                    "{s:I,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:I,s:I,s:s,s:s,s:I,s:I,s:s,s:s,"
                    "s:s,s:s,s:s,s:s,s:s,s:s}",
                    "id", (json_int_t)sqlite3_column_int64(rs, 0),
                    "event_id", web_column_text(rs, 1),
                    "turn_id", web_column_text(rs, 2),
                    "response_id", web_column_text(rs, 3),
                    "subscription_id", web_column_text(rs, 4),
                    "window_id", web_column_text(rs, 5),
                    "document_id", web_column_text(rs, 6),
                    "source", web_column_text(rs, 7),
                    "store_instance_id", web_column_text(rs, 8),
                    "session_id", web_column_text(rs, 9),
                    "attention_seq", (json_int_t)sqlite3_column_int64(rs, 10),
                    "run_epoch", (json_int_t)sqlite3_column_int64(rs, 11),
                    "outcome", web_column_text(rs, 12),
                    "created_at", web_column_text(rs, 13),
                    "expires_at", (json_int_t)sqlite3_column_int64(rs, 14),
                    "attempt_count", (json_int_t)sqlite3_column_int64(rs, 15),
                    "claim_owner", web_column_text(rs, 16),
                    "claim_token", web_column_text(rs, 17),
                    "endpoint", web_column_text(rs, 18),
                    "key_p256dh", web_column_text(rs, 19),
                    "key_auth", web_column_text(rs, 20),
                    "sub_status", web_column_text(rs, 21),
                    "vapid_key_id", web_column_text(rs, 22),
                    "chat_title", web_column_text(rs, 23));
                if (row)
                    json_array_append_new(items, row);
            }
            sqlite3_finalize(rs);
        }
        if (!ok || sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            json_decref(items);
            return NULL;
        }
        return items;
    }
    if (op == 2) {
        sqlite3_int64 id = (sqlite3_int64)json_integer_value(json_object_get(arg, "id"));
        const char *owner = json_string_value(json_object_get(arg, "owner"));
        const char *token = json_string_value(json_object_get(arg, "token"));
        sqlite3_int64 now_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "now_ms"));
        if (id <= 0 || !owner || !token || !*token)
            return json_pack("{s:b}", "ready", 0);
        if (sqlite3_exec(db, "BEGIN IMMEDIATE", NULL, NULL, NULL) != SQLITE_OK)
            return NULL;
        sqlite3_stmt *s = NULL;
        int valid = sqlite3_prepare_v2(db,
                        "UPDATE main.completion_push_outbox SET updated_at=updated_at "
                        "WHERE id=?1 AND claim_owner=?2 AND claim_token=?3 AND claim_token!='' AND status='pending' AND claim_expires_at>?4",
                        -1, &s, NULL) == SQLITE_OK &&
                    sqlite3_bind_int64(s, 1, id) == SQLITE_OK &&
                    sqlite3_bind_text(s, 2, owner, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                    sqlite3_bind_text(s, 3, token, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                    sqlite3_bind_int64(s, 4, now_ms) == SQLITE_OK &&
                    sqlite3_step(s) == SQLITE_DONE && sqlite3_changes(db) == 1;
        sqlite3_finalize(s);
        if (!valid || !retire_invalid_push_candidates(db, now_ms)) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return json_pack("{s:b}", "ready", 0);
        }
        int ready = 0;
        s = NULL;
        if (sqlite3_prepare_v2(db,
                "SELECT status='pending' AND NOT EXISTS(SELECT 1 FROM main.notification_presence p "
                "WHERE p.window_id=o.window_id AND p.subscription_id=o.subscription_id AND p.active=1 AND p.expires_at>?1) "
                "FROM main.completion_push_outbox o WHERE id=?2", -1, &s, NULL) == SQLITE_OK) {
            sqlite3_bind_int64(s, 1, now_ms);
            sqlite3_bind_int64(s, 2, id);
            if (sqlite3_step(s) == SQLITE_ROW)
                ready = sqlite3_column_int(s, 0);
            sqlite3_finalize(s);
        }
        if (!ready) {
            s = NULL;
            if (sqlite3_prepare_v2(db, "UPDATE main.completion_push_outbox SET claim_owner='',claim_token='',claim_expires_at=0 WHERE id=?1", -1, &s, NULL) == SQLITE_OK) {
                sqlite3_bind_int64(s, 1, id);
                sqlite3_step(s);
                sqlite3_finalize(s);
            }
        }
        if (sqlite3_exec(db, "COMMIT", NULL, NULL, NULL) != SQLITE_OK) {
            sqlite3_exec(db, "ROLLBACK", NULL, NULL, NULL);
            return NULL;
        }
        return json_pack("{s:b}", "ready", ready);
    }
    if (op == 3) {
        sqlite3_int64 id = (sqlite3_int64)json_integer_value(json_object_get(arg, "id"));
        const char *owner = json_string_value(json_object_get(arg, "owner"));
        const char *token = json_string_value(json_object_get(arg, "token"));
        const char *status = json_string_value(json_object_get(arg, "status"));
        const char *next_sql = json_string_value(json_object_get(arg, "next_sql"));
        const char *detail = json_string_value(json_object_get(arg, "detail"));
        const char *sub_id = json_string_value(json_object_get(arg, "subscription_id"));
        int mark_used = json_is_true(json_object_get(arg, "mark_used"));
        const char *stale_code = json_string_value(json_object_get(arg, "stale_code"));
        const char *stale_msg = json_string_value(json_object_get(arg, "stale_msg"));
        sqlite3_int64 now_ms = (sqlite3_int64)json_integer_value(json_object_get(arg, "now_ms"));
        if (id <= 0 || !owner || !token || !status || !next_sql)
            return NULL;
        const char *stored = (!strcmp(status, "retry") || !strcmp(status, "defer")) ? "pending" : status;
        int attempt = !strcmp(status, "defer") ? 0 : 1;
        sqlite3_stmt *s = NULL;
        int ok = sqlite3_prepare_v2(db,
                     "UPDATE main.completion_push_outbox SET status=?1,next_attempt_at=?2,attempt_count=attempt_count+?3,"
                     "last_error=?4,claim_owner='',claim_token='',claim_expires_at=0,updated_at=datetime('now') "
                     "WHERE id=?5 AND status='pending' AND claim_owner=?6 AND claim_token=?7 AND claim_token!='' AND claim_expires_at>?8",
                     -1, &s, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(s, 1, stored, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 2, next_sql, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int(s, 3, attempt) == SQLITE_OK &&
                 sqlite3_bind_text(s, 4, detail ? detail : "", -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(s, 5, id) == SQLITE_OK &&
                 sqlite3_bind_text(s, 6, owner, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_text(s, 7, token, -1, SQLITE_TRANSIENT) == SQLITE_OK &&
                 sqlite3_bind_int64(s, 8, now_ms) == SQLITE_OK &&
                 sqlite3_step(s) == SQLITE_DONE;
        sqlite3_finalize(s);
        if (ok && sub_id && *sub_id && mark_used) {
            s = NULL;
            if (sqlite3_prepare_v2(db, "UPDATE main.push_subscriptions SET last_used_at=datetime('now'),updated_at=datetime('now') WHERE id=?1", -1, &s, NULL) == SQLITE_OK) {
                sqlite3_bind_text(s, 1, sub_id, -1, SQLITE_TRANSIENT);
                sqlite3_step(s);
                sqlite3_finalize(s);
            }
        } else if (ok && sub_id && *sub_id && stale_code && *stale_code) {
            s = NULL;
            if (sqlite3_prepare_v2(db,
                    "UPDATE main.push_subscriptions SET status='stale',last_failure_code=?1,last_failure=?2,"
                    "last_failure_at=datetime('now'),updated_at=datetime('now') WHERE id=?3",
                    -1, &s, NULL) == SQLITE_OK) {
                sqlite3_bind_text(s, 1, stale_code, -1, SQLITE_TRANSIENT);
                sqlite3_bind_text(s, 2, stale_msg ? stale_msg : "", -1, SQLITE_TRANSIENT);
                sqlite3_bind_text(s, 3, sub_id, -1, SQLITE_TRANSIENT);
                sqlite3_step(s);
                sqlite3_finalize(s);
            }
        }
        return json_pack("{s:b}", "ok", ok);
    }
    if (op == 4) {
        const char *cutoff_sql = json_string_value(json_object_get(arg, "cutoff_sql"));
        if (!cutoff_sql)
            return NULL;
        sqlite3_stmt *s = NULL;
        if (sqlite3_prepare_v2(db, "DELETE FROM main.completion_push_outbox WHERE status IN ('delivered','dead') AND updated_at<?1", -1, &s, NULL) == SQLITE_OK) {
            sqlite3_bind_text(s, 1, cutoff_sql, -1, SQLITE_TRANSIENT);
            sqlite3_step(s);
            sqlite3_finalize(s);
        }
        return json_pack("{s:b}", "ok", 1);
    }
    return NULL;
}

json_t *db_web_session_workspace(sqlite3 *db, json_t *arg, json_t *binding) {
    const char *id = json_string_value(json_object_get(arg, "id"));
    if (!id || !*id)
        return NULL;
    sqlite3_stmt *s = NULL;
    const char *sql = binding
        ? "SELECT COALESCE(s.worktree_dir,''),COALESCE(s.cwd,'') FROM main.sessions s "
          "WHERE s.id=?1 AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')=?2 "
          "AND s.origin='web' AND s.agent=?3 AND s.cwd=?4 LIMIT 1"
        : "SELECT COALESCE(s.worktree_dir,''),COALESCE(s.cwd,'') FROM main.sessions s "
          "WHERE s.id=?1 AND COALESCE((SELECT value FROM main.metadata WHERE key='blood.web.root.'||s.id),'')='' LIMIT 1";
    if (sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK ||
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK) {
        sqlite3_finalize(s);
        return NULL;
    }
    if (binding) {
        const char *root = json_string_value(json_object_get(binding, "root"));
        const char *agent = json_string_value(json_object_get(binding, "agent"));
        const char *ws = json_string_value(json_object_get(binding, "workspace"));
        if (sqlite3_bind_text(s, 2, root ? root : "", -1, SQLITE_TRANSIENT) != SQLITE_OK ||
            sqlite3_bind_text(s, 3, agent ? agent : "", -1, SQLITE_TRANSIENT) != SQLITE_OK ||
            sqlite3_bind_text(s, 4, ws ? ws : "", -1, SQLITE_TRANSIENT) != SQLITE_OK) {
            sqlite3_finalize(s);
            return NULL;
        }
    }
    json_t *out = NULL;
    if (sqlite3_step(s) == SQLITE_ROW) {
        out = json_pack("{s:b,s:s,s:s}", "found", 1,
                        "worktree_dir", web_column_text(s, 0),
                        "cwd", web_column_text(s, 1));
    } else {
        out = json_pack("{s:b,s:s,s:s}", "found", 0, "worktree_dir", "", "cwd", "");
    }
    sqlite3_finalize(s);
    return out;
}
