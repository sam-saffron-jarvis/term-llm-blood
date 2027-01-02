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
