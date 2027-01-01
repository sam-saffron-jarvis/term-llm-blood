#include "internal/memory/memory.h"

json_t *mm_iupdate(Mem *m) {
    if (!*m->agent)
        return NULL;

    // FTS5 external-content deletion must use the original indexed values.
    if (mm_run(m,
               "INSERT INTO "
               "memory_insights_fts(memory_insights_fts,rowid,agent,content,category,trigger_desc) "
               "SELECT 'delete',id,agent,content,category,trigger_desc FROM memory_insights "
               "WHERE id=?1 AND agent=?2",
               "ss", m->arg, m->agent) != 0)
        return NULL;

    // Match Go's strings.TrimSpace, including Unicode whitespace.
    if (mm_run(
            m,
            "WITH space(chars) AS (VALUES(char(9,10,11,12,13,32,133,160,5760,"
            "8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288))), "
            "incoming(content,compact) AS (SELECT trim(?3,chars),trim(?4,chars) FROM space) "
            "UPDATE memory_insights SET content=(SELECT content FROM incoming), "
            "compact_content=coalesce(nullif((SELECT compact FROM incoming),''),compact_content), "
            "last_reinforced=?5 WHERE id=?1 AND agent=?2 AND (SELECT content FROM incoming)<>''",
            "sssss", m->arg, m->agent, m->content, m->compact, m->now) != 0 ||
        sqlite3_changes(m->db) != 1)
        return NULL;

    if (mm_run(m,
               "INSERT INTO memory_insights_fts(rowid,agent,content,category,trigger_desc) "
               "SELECT id,agent,content,category,trigger_desc FROM memory_insights "
               "WHERE id=?1 AND agent=?2",
               "ss", m->arg, m->agent) != 0)
        return NULL;

    return json_pack("{s:b}", "ok", 1);
}
