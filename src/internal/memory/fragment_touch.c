#include "internal/memory/memory.h"

int mm_touch(Mem *m, const char *id) {
    if (!id || !*id)
        return -1;

    json_t *rows = mm_rows(m,
                           "SELECT path FROM memory_fragments "
                           "WHERE id=?1 AND (?2='' OR agent=?2)",
                           "ss", id, m->agent);
    if (!rows)
        return -1;

    int result = -1;
    if (json_array_size(rows) == 1) {
        const char *path = json_string_value(json_object_get(json_array_get(rows, 0), "path"));
        if (path && mm_safe(path) &&
            mm_run(m,
                   "UPDATE memory_fragments "
                   "SET accessed_at=?1, access_count=access_count+1 "
                   "WHERE id=?2 AND (?3='' OR agent=?3) AND path=?4",
                   "ssss", m->now, id, m->agent, path) == 0 &&
            sqlite3_changes(m->db) == 1)
            result = 0;
    }
    json_decref(rows);
    return result;
}
