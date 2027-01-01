#include "internal/sqliteutil/store.h"

int db_pair(sqlite3 *db, const char *sid, int seq, const char *user, const char *answer,
             const char *stamp, const char *client, const char *response) {
    /* Go assigns sequences after the physical tail, including hidden rows.
       Keep both inserts in one statement so neither can succeed alone. */
    static const char sql[] =
        "WITH pair(role,body,offset,client_id,ordinal) AS ("
        "VALUES ('user',?3,0,?6,-1),('assistant',?4,1,'',0)) "
        "INSERT INTO main.messages(session_id,role,parts,text_content,duration_ms,"
        "created_at,sequence,compaction_tail,client_message_id,response_id,"
        "assistant_segment_ordinal) "
        "SELECT s.id,p.role,json_array(json_object('Type','text','Text',p.body)),"
        "p.body,0,?5,?2+p.offset,0,p.client_id,?7,p.ordinal "
        "FROM main.sessions s CROSS JOIN pair p WHERE s.id=?1 AND ?2=("
        "SELECT coalesce(max(sequence),-1)+1 FROM main.messages WHERE session_id=?1) "
        "ORDER BY p.offset";
    sqlite3_stmt *stmt = NULL;
    int ok;

    if (!db || !sid || !*sid || seq < 0 || !user || !answer || !stamp || !*stamp)
        return -1;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK)
        return -1;
    ok = sqlite3_bind_text(stmt, 1, sid, -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_bind_int(stmt, 2, seq) == SQLITE_OK &&
         sqlite3_bind_text(stmt, 3, user, -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_bind_text(stmt, 4, answer, -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_bind_text(stmt, 5, stamp, -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_bind_text(stmt, 6, client ? client : "", -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_bind_text(stmt, 7, response ? response : "", -1, SQLITE_STATIC) == SQLITE_OK &&
         sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 2;
    if (sqlite3_finalize(stmt) != SQLITE_OK)
        return -1;
    return ok ? 0 : -1;
}
