#include "internal/memory/memory.h"

json_t *mm_status(Mem *m) {
    // Match Go's storage aggregates: select MAX on the stored value before parsing it.
    const char *sql =
        "WITH totals AS ("
        " SELECT agent, COUNT(*) AS fragment_count, NULL AS last_mined_at"
        " FROM memory_fragments WHERE (?1='' OR agent=?1) GROUP BY agent"
        " UNION ALL"
        " SELECT agent, 0, db_timestamp(MAX(mined_at))"
        " FROM memory_mining_state WHERE (?1='' OR agent=?1) GROUP BY agent"
        ") SELECT agent, SUM(fragment_count) AS fragment_count, MAX(last_mined_at) AS last_mined_at"
        " FROM totals GROUP BY agent ORDER BY agent";
    json_t *rows = mm_rows(m, sql, "s", m->agent);
    if (!rows)
        return NULL;

    size_t i;
    json_t *row;
    json_array_foreach(rows, i, row) {
        if (json_is_null(json_object_get(row, "last_mined_at")))
            json_object_del(row, "last_mined_at");
    }
    return rows;
}
