#include "internal/sqliteutil/store.h"
#include <string.h>

/* Text of the latest reply, for the sidebar preview. Bound the physical tail
 * before filtering so a hover can't scan a whole transcript, and read only one
 * bounded payload. Go: QueryPreview in internal/session/promptnav/preview.go. */
json_t *db_web_preview(sqlite3 *db, const char *id) {
    static const char ack[] = "I've reviewed the context summary. I'll continue from where we left off.";
    static const char sql[] =
        "WITH recent AS (SELECT id FROM main.messages WHERE session_id=?1 ORDER BY sequence DESC,id DESC LIMIT 64),"
        "reply AS (SELECT id FROM main.messages WHERE id IN recent AND role='assistant' "
        "AND NOT COALESCE(compaction_tail,0) AND length(CAST(text_content AS BLOB))>0 AND text_content!=?2 "
        "ORDER BY sequence DESC,id DESC LIMIT 1) "
        "SELECT (SELECT CASE WHEN length(CAST(parts AS BLOB))<=262144 THEN parts END FROM main.messages WHERE id IN reply) "
        "FROM main.sessions WHERE id=?1";
    sqlite3_stmt *s = NULL;
    json_t *parts = NULL, *result = NULL, *text = json_array(), *part;
    size_t i;
    if (!text || sqlite3_prepare_v2(db, sql, -1, &s, NULL) != SQLITE_OK ||
        sqlite3_bind_text(s, 1, id, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_bind_text(s, 2, ack, -1, SQLITE_STATIC) != SQLITE_OK || sqlite3_step(s) != SQLITE_ROW)
        goto done;
    if (sqlite3_column_bytes(s, 0)) {
        parts = json_loadb((const char *)sqlite3_column_text(s, 0), (size_t)sqlite3_column_bytes(s, 0), 0, NULL);
        if (!json_is_array(parts))
            goto done;
        /* text_content can include file contents. Project only text parts,
         * never attachments, tools or reasoning. */
        json_array_foreach(parts, i, part) {
            const char *type = json_string_value(json_object_get(part, "Type"));
            json_t *value = json_object_get(part, "Text");
            if (type && !strcmp(type, "text") && json_is_string(value) && json_array_append(text, value))
                goto done;
        }
    }
    result = json_pack("{s:O}", "text", text);
done:
    sqlite3_finalize(s);
    json_decref(parts);
    json_decref(text);
    return result;
}
