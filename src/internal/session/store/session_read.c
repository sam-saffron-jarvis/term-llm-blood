#include "internal/sqliteutil/store.h"
#include "internal/session/db.h"
#include <stdlib.h>
#include <string.h>

/* Reject the entire transcript if any row cannot be represented as plain text.
 * Guard JSON traversal so one malformed row cannot hide other sessions. */
#define BAD_PARTS(extra)                                                           \
    "CASE WHEN json_valid(m.parts)=0 THEN 1 "                                      \
    "WHEN json_type(m.parts)<>'array' OR json_array_length(m.parts)=0 THEN 1 "    \
    "ELSE EXISTS (SELECT 1 FROM json_each(m.parts) p WHERE CASE "                 \
    "WHEN p.type<>'object' THEN 1 "                                               \
    "ELSE json_extract(p.value,'$.Type') IS NOT 'text' "                          \
    "OR json_type(p.value,'$.Text') IS NOT 'text'" extra " END) END"

/* Inspection uses the visible reader for excerpts; the legacy materializer
 * below reads raw Text. Display overrides already fail the text-only check. */
#define INSPECT_EXCERPT " OR (m.role COLLATE BINARY='user' AND " \
    "json_type(p.value,'$.PromptExcerpt') IS NOT NULL)"

#define MESSAGE_TEXT(column)                                                      \
    "(SELECT coalesce(group_concat(nullif(json_extract(p.value,'$.Text'),''),"    \
    "char(10) ORDER BY p.key),'') FROM json_each(" column ") p)"

/* Keep Go's leading system prompt physically intact and out of user turns. */
#define MESSAGE_VIEW(binary, filter)                                              \
    "CREATE TEMP VIEW db_projected_messages AS SELECT m.session_id,m.role,m.parts,m.compaction_tail," \
    "m.sequence - EXISTS(SELECT 1 FROM main.messages h WHERE h.session_id" binary "=m.session_id AND " \
    "h.sequence=0 AND h.role" binary "='system') " \
    "- (SELECT count(*) FROM main.messages d WHERE d.session_id" binary "=m.session_id " \
    "AND d.sequence>=0 AND d.sequence<m.sequence AND (" SESSION_START_ROW("d") \
    " OR " SESSION_REFUSAL_ROW("d") ")) " \
    "AS sequence FROM main.messages m WHERE NOT(m.sequence=0 AND m.role" binary "='system') " \
    "AND NOT " SESSION_START_ROW("m") " AND NOT coalesce(" SESSION_REFUSAL_ROW("m") ",0)" filter

/* A dense even-length sequence plus the role check guarantees complete pairs. */
#define SESSION_ROWS(binary, filter, extra)                                       \
    "INSERT INTO temp.blood_sessions(number,id,mode,provider,model,created_at,updated_at) " \
    "SELECT "                                                                    \
    "s.number,s.id,coalesce(s.mode,'chat'),coalesce(nullif(s.provider_key,''),s.provider),s.model," \
    "db_timestamp(s.created_at),db_timestamp(s.updated_at) FROM main.sessions s "         \
    "WHERE s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 " \
    "AND coalesce(s.mode,'chat') IN ('ask','chat','exec') "                        \
    "AND db_timestamp(s.created_at) IS NOT NULL AND db_timestamp(s.updated_at) IS NOT NULL " \
    filter                                                                       \
    "AND ((s.mode='chat' AND s.origin='tui' AND s.provider_key=s.provider "      \
    "AND s.user_turns=0 AND s.transcript_rev=0 AND NOT EXISTS "                   \
    "(SELECT 1 FROM main.messages m WHERE m.session_id" binary "=s.id AND NOT " SESSION_START_ROW("m") ")) "       \
    "OR EXISTS (SELECT count(*) FROM db_projected_messages m WHERE m.session_id" binary "=s.id " \
    "HAVING count(*)>0 AND count(*)%2=0 AND min(m.sequence)=0 "                    \
    "AND max(m.sequence)=count(*)-1 AND sum(CASE "                                \
    "WHEN typeof(m.sequence)<>'integer' OR coalesce(m.compaction_tail,0)<>0 "      \
    "OR m.role" binary " IS NOT (CASE WHEN m.sequence%2=0 THEN 'user' ELSE 'assistant' END) " \
    "THEN 1 ELSE " BAD_PARTS(extra) " END)=0))"

#define MATERIALIZE_TURNS(binary, receipt)                                        \
    "INSERT INTO temp.blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) " \
    "SELECT s.number,u.sequence/2+1,s.model," MESSAGE_TEXT("u.parts") "," MESSAGE_TEXT("a.parts") \
    "," receipt " FROM temp.blood_sessions s JOIN db_projected_messages u ON u.session_id" binary "=s.id AND u.sequence%2=0 " \
    "JOIN db_projected_messages a ON a.session_id" binary "=s.id AND a.sequence=u.sequence+1 " \
    "LEFT JOIN main.metadata md ON md.key" binary "='blood.tools.'||s.id||'.'||(u.sequence/2+1);"

static const char materialize_sql[] =
    "INSERT INTO temp.blood_session_names(number,name) "
    "SELECT t.number,s.name FROM temp.blood_sessions t JOIN main.sessions s ON s.id=t.id "
    "WHERE s.name<>'';" MATERIALIZE_TURNS("", "coalesce(md.value,'[]')");

static size_t utf8_clamp(const char *s, size_t len, size_t cap) {
    if (len <= cap)
        return len;
    size_t end = cap;
    while (end > 0 && ((unsigned char)s[end] & 0xc0) == 0x80)
        --end;
    return end;
}

static bool append_text_buf(char **buf, size_t *len, size_t *cap, const char *piece, size_t n,
                            size_t hard_cap) {
    if (!piece || !n)
        return true;
    if (*len >= hard_cap)
        return true;
    size_t sep = (*len > 0) ? 1 : 0;
    size_t avail = hard_cap - *len;
    if (avail <= sep)
        return true;
    size_t take = utf8_clamp(piece, n, avail - sep);
    if (!take)
        return true;
    size_t need = *len + sep + take + 1;
    if (need > *cap) {
        size_t next = *cap ? *cap * 2 : 256;
        while (next < need)
            next *= 2;
        char *grown = realloc(*buf, next);
        if (!grown)
            return false;
        *buf = grown;
        *cap = next;
    }
    if (sep)
        (*buf)[(*len)++] = '\n';
    memcpy(*buf + *len, piece, take);
    *len += take;
    (*buf)[*len] = '\0';
    return true;
}

static bool valid_tool_ident(const char *name, size_t n) {
    if (!name || !n || n > 64)
        return false;
    for (size_t i = 0; i < n; ++i) {
        char c = name[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
              c == '_' || c == '-' || c == '.'))
            return false;
    }
    return true;
}

/* Project settled Go v87 sessions that include tool calls + tool results,
 * reasoning parts, compaction, or web origin so CLI resume/continue works
 * interchangeably across Go and Blood while still refusing pending tool calls.
 * When only_id is non-NULL, only that single session is considered. */
static int project_rich_go_sessions(sqlite3 *db, const char *only_id) {
    static const char sess_all_sql[] =
        "SELECT s.number,s.id,"
        "CASE WHEN s.mode COLLATE BINARY IN ('ask','chat','exec') THEN s.mode ELSE 'chat' END,"
        "coalesce(nullif(s.provider_key COLLATE BINARY,''),s.provider),"
        "s.model,db_timestamp(s.created_at),db_timestamp(s.updated_at),"
        "coalesce(s.name,''),coalesce(s.compaction_seq,0) "
        "FROM main.sessions s "
        "WHERE s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 "
        "AND s.parent_id IS NULL AND typeof(s.id)='text' AND length(CAST(s.id AS BLOB))=32 "
        "AND db_timestamp(s.created_at) IS NOT NULL AND db_timestamp(s.updated_at) IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM temp.blood_sessions b WHERE b.number=s.number)";
    static const char sess_one_sql[] =
        "SELECT s.number,s.id,"
        "CASE WHEN s.mode COLLATE BINARY IN ('ask','chat','exec') THEN s.mode ELSE 'chat' END,"
        "coalesce(nullif(s.provider_key COLLATE BINARY,''),s.provider),"
        "s.model,db_timestamp(s.created_at),db_timestamp(s.updated_at),"
        "coalesce(s.name,''),coalesce(s.compaction_seq,0) "
        "FROM main.sessions s "
        "WHERE s.id=?1 AND s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 "
        "AND s.parent_id IS NULL AND typeof(s.id)='text' AND length(CAST(s.id AS BLOB))=32 "
        "AND db_timestamp(s.created_at) IS NOT NULL AND db_timestamp(s.updated_at) IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM temp.blood_sessions b WHERE b.number=s.number)";
    static const char msg_sql[] =
        "SELECT m.role,m.parts FROM main.messages m "
        "WHERE m.session_id=?1 AND m.sequence>=?2 AND coalesce(m.compaction_tail,0)=0 "
        "AND NOT(m.sequence=0 AND m.role COLLATE BINARY='system') "
        "AND NOT " SESSION_START_ROW("m") " ORDER BY m.sequence,m.id";
    static const char ins_sess[] =
        "INSERT OR IGNORE INTO temp.blood_sessions(number,id,mode,provider,model,created_at,updated_at) "
        "VALUES(?1,?2,?3,?4,?5,?6,?7)";
    static const char ins_name[] =
        "INSERT OR IGNORE INTO temp.blood_session_names(number,name) VALUES(?1,?2)";
    static const char ins_turn[] =
        "INSERT INTO temp.blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) "
        "VALUES(?1,?2,?3,?4,?5,?6)";

    sqlite3_stmt *sq = NULL, *mq = NULL, *is = NULL, *in = NULL, *it = NULL;
    int rc = -1;
    if (sqlite3_prepare_v2(db, only_id ? sess_one_sql : sess_all_sql, -1, &sq, NULL) != SQLITE_OK ||
        (only_id && sqlite3_bind_text(sq, 1, only_id, -1, SQLITE_STATIC) != SQLITE_OK) ||
        sqlite3_prepare_v2(db, msg_sql, -1, &mq, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(db, ins_sess, -1, &is, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(db, ins_name, -1, &in, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(db, ins_turn, -1, &it, NULL) != SQLITE_OK)
        goto done;

    int sstep;
    while ((sstep = sqlite3_step(sq)) == SQLITE_ROW) {
        sqlite3_int64 number = sqlite3_column_int64(sq, 0);
        const char *sid = (const char *)sqlite3_column_text(sq, 1);
        const char *mode = (const char *)sqlite3_column_text(sq, 2);
        const char *provider = (const char *)sqlite3_column_text(sq, 3);
        const char *model = (const char *)sqlite3_column_text(sq, 4);
        const char *created = (const char *)sqlite3_column_text(sq, 5);
        const char *updated = (const char *)sqlite3_column_text(sq, 6);
        const char *name = (const char *)sqlite3_column_text(sq, 7);
        sqlite3_int64 comp_seq = sqlite3_column_int64(sq, 8);
        if (!sid || !mode || !provider || !model || !created || !updated)
            continue;

        sqlite3_reset(mq);
        if (sqlite3_bind_text(mq, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_int64(mq, 2, comp_seq) != SQLITE_OK)
            goto done;

        json_t *turns = json_array();
        char *u_buf = NULL, *a_buf = NULL;
        size_t u_len = 0, u_cap = 0, a_len = 0, a_cap = 0;
        json_t *tools = json_array();
        bool has_user = false, has_assistant = false, pending_tool = false, invalid = false;
        int mstep;
        while (turns && tools && (mstep = sqlite3_step(mq)) == SQLITE_ROW) {
            const char *role = (const char *)sqlite3_column_text(mq, 0);
            const char *parts_raw = (const char *)sqlite3_column_text(mq, 1);
            int parts_len = sqlite3_column_bytes(mq, 1);
            if (!role) { invalid = true; break; }
            if (!strcmp(role, "system") || !strcmp(role, "developer") || !strcmp(role, "event"))
                continue;
            if (!parts_raw || parts_len <= 0) { invalid = true; break; }
            json_t *parts = json_loadb(parts_raw, (size_t)parts_len, 0, NULL);
            if (!json_is_array(parts)) {
                json_decref(parts);
                invalid = true;
                break;
            }
            if (!strcmp(role, "user")) {
                if (has_user) {
                    if (!has_assistant || pending_tool || a_len == 0) {
                        json_decref(parts);
                        invalid = true;
                        break;
                    }
                    char *t_wire = json_dumps(tools, JSON_COMPACT);
                    json_t *turn = t_wire ? json_pack("{s:s#,s:s#,s:s}", "u", u_buf ? u_buf : "", u_len,
                                                      "a", a_buf ? a_buf : "", a_len, "t", t_wire)
                                          : NULL;
                    free(t_wire);
                    if (!turn || json_array_append_new(turns, turn) != 0) {
                        json_decref(turn);
                        json_decref(parts);
                        invalid = true;
                        break;
                    }
                    u_len = 0;
                    a_len = 0;
                    json_array_clear(tools);
                    has_assistant = false;
                    pending_tool = false;
                }
                has_user = true;
                size_t idx;
                json_t *p;
                json_array_foreach(parts, idx, p) {
                    const char *ptype = json_string_value(json_object_get(p, "Type"));
                    if (ptype && !strcmp(ptype, "text")) {
                        json_t *tv = json_object_get(p, "Text");
                        const char *ts = json_string_value(tv);
                        if (ts && !append_text_buf(&u_buf, &u_len, &u_cap, ts,
                                                   json_string_length(tv), 16384)) {
                            invalid = true;
                            break;
                        }
                    }
                }
            } else if (!strcmp(role, "assistant")) {
                if (!has_user) {
                    json_decref(parts);
                    invalid = true;
                    break;
                }
                bool saw_tool_call = false;
                bool saw_text = false;
                size_t idx;
                json_t *p;
                json_array_foreach(parts, idx, p) {
                    const char *ptype = json_string_value(json_object_get(p, "Type"));
                    if (!ptype) continue;
                    if (!strcmp(ptype, "text")) {
                        json_t *tv = json_object_get(p, "Text");
                        const char *ts = json_string_value(tv);
                        if (ts && json_string_length(tv) > 0) {
                            saw_text = true;
                            if (!append_text_buf(&a_buf, &a_len, &a_cap, ts,
                                                 json_string_length(tv), 16384)) {
                                invalid = true;
                                break;
                            }
                        }
                    } else if (!strcmp(ptype, "tool_call")) {
                        saw_tool_call = true;
                        json_t *tc = json_object_get(p, "ToolCall");
                        json_t *tn = tc ? json_object_get(tc, "Name") : NULL;
                        const char *tname = json_string_value(tn);
                        if (tname && json_array_size(tools) < 64 &&
                            valid_tool_ident(tname, json_string_length(tn))) {
                            json_array_append_new(tools, json_stringn(tname, json_string_length(tn)));
                        }
                    }
                }
                if (saw_tool_call)
                    pending_tool = true;
                else if (saw_text) {
                    has_assistant = true;
                    pending_tool = false;
                }
            } else if (!strcmp(role, "tool")) {
                if (!has_user) {
                    json_decref(parts);
                    invalid = true;
                    break;
                }
                pending_tool = false;
            }
            json_decref(parts);
            if (invalid) break;
        }
        if (!invalid && mstep == SQLITE_DONE && has_user && has_assistant && !pending_tool && a_len > 0) {
            char *t_wire = json_dumps(tools, JSON_COMPACT);
            json_t *turn = t_wire ? json_pack("{s:s#,s:s#,s:s}", "u", u_buf ? u_buf : "", u_len,
                                              "a", a_buf ? a_buf : "", a_len, "t", t_wire)
                                  : NULL;
            free(t_wire);
            if (!turn || json_array_append_new(turns, turn) != 0) {
                json_decref(turn);
                invalid = true;
            }
        } else if (has_user || mstep != SQLITE_DONE) {
            invalid = true;
        }

        if (!invalid && turns && json_array_size(turns) > 0) {
            sqlite3_reset(is);
            bool ok = sqlite3_bind_int64(is, 1, number) == SQLITE_OK &&
                      sqlite3_bind_text(is, 2, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_bind_text(is, 3, mode, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_bind_text(is, 4, provider, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_bind_text(is, 5, model, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_bind_text(is, 6, created, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_bind_text(is, 7, updated, -1, SQLITE_STATIC) == SQLITE_OK &&
                      sqlite3_step(is) == SQLITE_DONE;
            if (ok && name && *name) {
                sqlite3_reset(in);
                ok = sqlite3_bind_int64(in, 1, number) == SQLITE_OK &&
                     sqlite3_bind_text(in, 2, name, -1, SQLITE_STATIC) == SQLITE_OK &&
                     sqlite3_step(in) == SQLITE_DONE;
            }
            size_t ti;
            json_t *item;
            json_array_foreach(turns, ti, item) {
                if (!ok) break;
                sqlite3_reset(it);
                json_t *uv = json_object_get(item, "u");
                json_t *av = json_object_get(item, "a");
                json_t *tv = json_object_get(item, "t");
                ok = sqlite3_bind_int64(it, 1, number) == SQLITE_OK &&
                     sqlite3_bind_int64(it, 2, (sqlite3_int64)(ti + 1)) == SQLITE_OK &&
                     sqlite3_bind_text(it, 3, model, -1, SQLITE_STATIC) == SQLITE_OK &&
                     sqlite3_bind_text(it, 4, json_string_value(uv), (int)json_string_length(uv),
                                       SQLITE_STATIC) == SQLITE_OK &&
                     sqlite3_bind_text(it, 5, json_string_value(av), (int)json_string_length(av),
                                       SQLITE_STATIC) == SQLITE_OK &&
                     sqlite3_bind_text(it, 6, json_string_value(tv), (int)json_string_length(tv),
                                       SQLITE_STATIC) == SQLITE_OK &&
                     sqlite3_step(it) == SQLITE_DONE;
            }
            if (!ok) {
                free(u_buf);
                free(a_buf);
                json_decref(tools);
                json_decref(turns);
                goto done;
            }
        }
        free(u_buf);
        free(a_buf);
        json_decref(tools);
        json_decref(turns);
    }
    if (sstep == SQLITE_DONE)
        rc = 0;
done:
    sqlite3_finalize(it);
    sqlite3_finalize(in);
    sqlite3_finalize(is);
    sqlite3_finalize(mq);
    sqlite3_finalize(sq);
    return rc;
}

static int populate_one_projected(sqlite3 *db, const char *sid, bool binary, bool *non_int) {
    *non_int = false;
    if (db_exec(db, "CREATE TEMP TABLE IF NOT EXISTS db_one_proj("
                    "session_id TEXT,role TEXT,parts TEXT,compaction_tail INTEGER,sequence INTEGER);"
                    "CREATE INDEX IF NOT EXISTS temp.idx_one_proj ON db_one_proj(session_id,sequence);"
                    "DELETE FROM temp.db_one_proj;"))
        return -1;

    const char *sys_sql = binary
        ? "SELECT EXISTS(SELECT 1 FROM main.messages WHERE session_id COLLATE BINARY=?1 "
          "AND sequence=0 AND role COLLATE BINARY='system')"
        : "SELECT EXISTS(SELECT 1 FROM main.messages WHERE session_id=?1 "
          "AND sequence=0 AND role='system')";
    const char *msg_sql = binary
        ? "SELECT m.role,m.parts,m.compaction_tail,m.sequence,"
          "(m.sequence=0 AND m.role COLLATE BINARY='system')," SESSION_START_ROW("m") " OR " SESSION_REFUSAL_ROW("m") " "
          "FROM main.messages m WHERE m.session_id COLLATE BINARY=?1 ORDER BY m.sequence"
        : "SELECT m.role,m.parts,m.compaction_tail,m.sequence,"
          "(m.sequence=0 AND m.role='system')," SESSION_START_ROW("m") " OR " SESSION_REFUSAL_ROW("m") " "
          "FROM main.messages m WHERE m.session_id=?1 ORDER BY m.sequence";
    static const char ins_sql[] =
        "INSERT INTO temp.db_one_proj(session_id,role,parts,compaction_tail,sequence) "
        "VALUES(?1,?2,?3,?4,?5)";

    sqlite3_stmt *sq = NULL, *mq = NULL, *iq = NULL;
    int rc = -1;
    sqlite3_int64 has_sys = 0;
    if (sqlite3_prepare_v2(db, sys_sql, -1, &sq, NULL) != SQLITE_OK ||
        sqlite3_bind_text(sq, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_step(sq) != SQLITE_ROW)
        goto done;
    has_sys = sqlite3_column_int64(sq, 0) ? 1 : 0;
    sqlite3_finalize(sq);
    sq = NULL;

    if (sqlite3_prepare_v2(db, msg_sql, -1, &mq, NULL) != SQLITE_OK ||
        sqlite3_bind_text(mq, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_prepare_v2(db, ins_sql, -1, &iq, NULL) != SQLITE_OK)
        goto done;

    bool have_prev = false;
    sqlite3_int64 prev_seq = 0, starts_before = 0, starts_at = 0;
    int step;
    while ((step = sqlite3_step(mq)) == SQLITE_ROW) {
        if (sqlite3_column_type(mq, 3) != SQLITE_INTEGER) {
            *non_int = true;
            rc = 0;
            goto done;
        }
        sqlite3_int64 seq = sqlite3_column_int64(mq, 3);
        int is_sys = sqlite3_column_int(mq, 4);
        int is_start = sqlite3_column_int(mq, 5);
        if (!have_prev || seq != prev_seq) {
            starts_before += starts_at;
            starts_at = 0;
            prev_seq = seq;
            have_prev = true;
        }
        if (is_start) {
            if (seq >= 0)
                starts_at++;
            continue;
        }
        if (is_sys)
            continue;
        sqlite3_reset(iq);
        if (sqlite3_bind_text(iq, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK ||
            sqlite3_bind_value(iq, 2, sqlite3_column_value(mq, 0)) != SQLITE_OK ||
            sqlite3_bind_value(iq, 3, sqlite3_column_value(mq, 1)) != SQLITE_OK ||
            sqlite3_bind_value(iq, 4, sqlite3_column_value(mq, 2)) != SQLITE_OK ||
            sqlite3_bind_int64(iq, 5, seq - has_sys - starts_before) != SQLITE_OK ||
            sqlite3_step(iq) != SQLITE_DONE)
            goto done;
    }
    if (step == SQLITE_DONE)
        rc = 0;
done:
    sqlite3_finalize(iq);
    sqlite3_finalize(mq);
    sqlite3_finalize(sq);
    return rc;
}

int db_session_rows_for_id(sqlite3 *db, const char *sid) {
    if (!sid || !*sid)
        return 0;
    sqlite3_stmt *chk = NULL;
    if (sqlite3_prepare_v2(db, "SELECT 1 FROM temp.blood_sessions WHERE id=?1", -1, &chk, NULL) != SQLITE_OK ||
        sqlite3_bind_text(chk, 1, sid, -1, SQLITE_STATIC) != SQLITE_OK) {
        sqlite3_finalize(chk);
        return -1;
    }
    int already = sqlite3_step(chk);
    sqlite3_finalize(chk);
    if (already == SQLITE_ROW)
        return 0;
    if (already != SQLITE_DONE)
        return -1;

    bool non_int = false;
    if (populate_one_projected(db, sid, false, &non_int))
        return -1;

    int inserted = 0;
    if (!non_int) {
        static const char one_sess_sql[] =
            "INSERT OR IGNORE INTO temp.blood_sessions(number,id,mode,provider,model,created_at,updated_at) "
            "SELECT "
            "s.number,s.id,coalesce(s.mode,'chat'),coalesce(nullif(s.provider_key,''),s.provider),s.model,"
            "db_timestamp(s.created_at),db_timestamp(s.updated_at) FROM main.sessions s "
            "WHERE s.id=?1 AND s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 "
            "AND coalesce(s.mode,'chat') IN ('ask','chat','exec') "
            "AND db_timestamp(s.created_at) IS NOT NULL AND db_timestamp(s.updated_at) IS NOT NULL "
            "AND ((s.mode='chat' AND s.origin='tui' AND s.provider_key=s.provider "
            "AND s.user_turns=0 AND s.transcript_rev=0 AND NOT EXISTS "
            "(SELECT 1 FROM main.messages m WHERE m.session_id=s.id AND NOT " SESSION_START_ROW("m") ")) "
            "OR EXISTS (SELECT count(*) FROM temp.db_one_proj m WHERE m.session_id=s.id "
            "HAVING count(*)>0 AND count(*)%2=0 AND min(m.sequence)=0 "
            "AND max(m.sequence)=count(*)-1 AND sum(CASE "
            "WHEN typeof(m.sequence)<>'integer' OR coalesce(m.compaction_tail,0)<>0 "
            "OR m.role IS NOT (CASE WHEN m.sequence%2=0 THEN 'user' ELSE 'assistant' END) "
            "THEN 1 ELSE " BAD_PARTS("") " END)=0))";
        static const char one_name_sql[] =
            "INSERT OR IGNORE INTO temp.blood_session_names(number,name) "
            "SELECT t.number,s.name FROM temp.blood_sessions t JOIN main.sessions s ON s.id=t.id "
            "WHERE t.id=?1 AND s.name<>''";
        static const char one_turns_sql[] =
            "INSERT INTO temp.blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) "
            "SELECT s.number,u.sequence/2+1,s.model," MESSAGE_TEXT("u.parts") "," MESSAGE_TEXT("a.parts") ","
            "coalesce(md.value,'[]') FROM temp.blood_sessions s "
            "JOIN temp.db_one_proj u ON u.session_id=s.id AND u.sequence%2=0 "
            "JOIN temp.db_one_proj a ON a.session_id=s.id AND a.sequence=u.sequence+1 "
            "LEFT JOIN main.metadata md ON md.key='blood.tools.'||s.id||'.'||(u.sequence/2+1) "
            "WHERE s.id=?1";

        sqlite3_stmt *st = NULL;
        bool ok = sqlite3_prepare_v2(db, one_sess_sql, -1, &st, NULL) == SQLITE_OK &&
                  sqlite3_bind_text(st, 1, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
                  sqlite3_step(st) == SQLITE_DONE;
        if (sqlite3_finalize(st) != SQLITE_OK || !ok)
            return -1;
        inserted = sqlite3_changes(db);
        if (inserted > 0) {
            st = NULL;
            ok = sqlite3_prepare_v2(db, one_name_sql, -1, &st, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(st, 1, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
                 sqlite3_step(st) == SQLITE_DONE;
            if (sqlite3_finalize(st) != SQLITE_OK || !ok)
                return -1;
            st = NULL;
            ok = sqlite3_prepare_v2(db, one_turns_sql, -1, &st, NULL) == SQLITE_OK &&
                 sqlite3_bind_text(st, 1, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
                 sqlite3_step(st) == SQLITE_DONE;
            if (sqlite3_finalize(st) != SQLITE_OK || !ok)
                return -1;
            return 0;
        }
    }
    return project_rich_go_sessions(db, sid);
}

int db_session_rows(sqlite3 *db) {
    if (db_exec(db, MESSAGE_VIEW("", "") ";" SESSION_ROWS("", "", "") ";") ||
        db_exec(db, materialize_sql))
        return -1;
    return project_rich_go_sessions(db, NULL);
}

static int select_session(sqlite3 *db, sqlite3_int64 number) {
    sqlite3_stmt *stmt = NULL;
    int ok = sqlite3_prepare_v2(db,
        "INSERT INTO temp.db_selected_session(id) SELECT id FROM main.sessions WHERE number=?1",
        -1, &stmt, NULL) == SQLITE_OK && sqlite3_bind_int64(stmt, 1, number) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok ? 0 : -1;
}

int db_session_rows_selected(sqlite3 *db, sqlite3_int64 number) {
    if (db_exec(db, "CREATE TEMP TABLE db_selected_session(id TEXT PRIMARY KEY NOT NULL);") ||
        select_session(db, number))
        return -1;
    // Bound the physical rows before walking JSON, including hidden system and tail rows.
    int count = db_num(db,
        "SELECT count(*) FROM (SELECT 1 FROM main.messages "
        "WHERE session_id COLLATE BINARY=(SELECT id FROM temp.db_selected_session) LIMIT 4097)");
    if (count < 0 || count > 4096 ||
        db_exec(db, MESSAGE_VIEW(" COLLATE BINARY", " AND m.session_id COLLATE BINARY=(SELECT id FROM temp.db_selected_session)") ";"
                  SESSION_ROWS(" COLLATE BINARY", "AND s.id COLLATE BINARY=(SELECT id FROM temp.db_selected_session) ",
                               INSPECT_EXCERPT) ";"))
        return -1;

    /* Only eligible pairs reach this check, so every part is a text object. Bound
     * the output before group_concat, charging one extra byte for the first part. */
    if (db_num(db,
        "SELECT EXISTS (SELECT 1 FROM temp.blood_sessions s JOIN db_projected_messages m ON m.session_id=s.id "
        "WHERE (SELECT sum(length(CAST(json_extract(p.value,'$.Text') AS BLOB))+1) "
        "FROM json_each(m.parts) p WHERE json_extract(p.value,'$.Text')<>'')>16385)") != 0)
        return -1;
    /* Do not copy oversized or non-text receipt values into the temp store.
     * NULL is rejected by the inspection reader, while an absent receipt is []. */
    return db_exec(db, MATERIALIZE_TURNS(" COLLATE BINARY",
        "CASE WHEN md.value IS NULL THEN '[]' WHEN typeof(md.value)='text' "
        "AND length(CAST(md.value AS BLOB))<=8192 THEN md.value END"));
}
