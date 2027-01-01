#include "internal/memory/memory.h"

json_t *mm_sources(Mem *m) {
    json_t *fragment = mm_get(m);
    if (!fragment)
        return NULL;

    const char *path = mm_s(fragment, "path");
    json_t *sources = NULL;
    if (mm_safe(path)) {
        sources = mm_rows(m,
                          "SELECT id, agent, path, session_id, turn_start, turn_end, "
                          "db_timestamp(created_at) AS created_at "
                          "FROM memory_fragment_sources AS s WHERE agent = ?1 AND path = ?2 "
                          "ORDER BY s.created_at ASC, s.id ASC",
                          "ss", mm_s(fragment, "agent"), path);
    }
    json_decref(fragment);
    return sources;
}
