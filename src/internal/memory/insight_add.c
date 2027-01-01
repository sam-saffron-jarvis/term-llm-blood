#include "internal/memory/memory.h"

json_t *mm_iadd(Mem *m) {
    double confidence = m->confidence == 0.0 ? 0.5 : m->confidence;
    if (mm_run(m,
               "INSERT INTO memory_insights "
               "(agent, content, compact_content, category, trigger_desc, confidence, "
               "reinforcement_count, created_at, last_reinforced) "
               "VALUES (?1, trim(?2, char(9,10,11,12,13,32)), "
               "trim(?3, char(9,10,11,12,13,32)), trim(?4, char(9,10,11,12,13,32)), "
               "trim(?5, char(9,10,11,12,13,32)), ?6, 1, ?7, ?7)",
               "sssssds", m->agent, m->content, m->compact, m->category, m->trigger, confidence,
               m->now) != 0)
        return NULL;

    long long id = sqlite3_last_insert_rowid(m->db);
    if (mm_run(
            m,
            "INSERT INTO memory_insights_fts (rowid, agent, content, category, trigger_desc) "
            "SELECT id, agent, content, category, trigger_desc FROM memory_insights WHERE id = ?1",
            "l", id) != 0)
        return NULL;

    json_t *rows = mm_rows(
        m,
        "SELECT id, agent, content, compact_content, category, trigger_desc, confidence, "
        "reinforcement_count, created_at, last_reinforced FROM memory_insights WHERE id = ?1",
        "l", id);
    if (!rows)
        return NULL;
    json_t *result = json_array_get(rows, 0);
    if (result)
        json_incref(result);
    json_decref(rows);
    return result;
}
