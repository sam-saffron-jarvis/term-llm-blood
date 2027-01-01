#include "internal/memory/memory.h"

json_t *mm_list(Mem *m) {
    // Match Go's literal, case-insensitive LIKE filter and raw creation-time ordering.
    static const char sql[] =
        "SELECT rowid,id,agent,path,source,db_timestamp(created_at) AS created_at,"
        "db_timestamp(updated_at) AS updated_at,db_timestamp(accessed_at) AS accessed_at,"
        "access_count,decay_score,pinned FROM memory_fragments "
        "WHERE (?1='' OR agent=?1) "
        "AND (?2=0 OR CAST(strftime('%s',substr(db_timestamp(created_at),1,19)) AS INTEGER)>=?2) "
        "AND path LIKE '%' || replace(replace(replace(?3,'\\','\\\\'),'%','\\%'),'_','\\_') || '%' "
        "ESCAPE '\\' ORDER BY memory_fragments.created_at DESC";
    json_t *rows = mm_rows(m, sql, "sls", m->agent, m->since, m->filter);
    if (!rows)
        return NULL;

    // Apply the limit after excluding protected paths so they do not consume slots.
    json_t *out = json_array();
    if (out) {
        size_t i;
        json_t *row;
        json_array_foreach(rows, i, row) {
            if (!mm_safe(mm_s(row, "path")))
                continue;
            if (json_array_append(out, row) < 0) {
                json_decref(out);
                out = NULL;
                break;
            }
            if (m->limit > 0 && json_array_size(out) >= (size_t)m->limit)
                break;
        }
    }
    json_decref(rows);
    return out;
}
