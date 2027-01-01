#include "internal/sqliteutil/store.h"
#include "internal/session/db.h"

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
    "AND d.sequence>=0 AND d.sequence<m.sequence AND " SESSION_START_ROW("d") ") " \
    "AS sequence FROM main.messages m WHERE NOT(m.sequence=0 AND m.role" binary "='system') " \
    "AND NOT " SESSION_START_ROW("m") filter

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

int db_session_rows(sqlite3 *db) {
    return db_exec(db, MESSAGE_VIEW("", "") ";" SESSION_ROWS("", "", "") ";") ||
           db_exec(db, materialize_sql) ? -1 : 0;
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
