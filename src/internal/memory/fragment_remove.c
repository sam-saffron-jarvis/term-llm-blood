#include "internal/memory/memory.h"
#include <string.h>

int mm_drop(Mem *m, json_t *row) {
    const char *agent = mm_s(row, "agent");
    const char *path = mm_s(row, "path");
    const char *id = mm_s(row, "id");
    json_t *key = json_object_get(row, "rowid");
    if (!*agent || strcmp(agent, m->agent) || !*path || !mm_safe(path) || !*id ||
        !json_is_integer(key))
        return -1;
    long long rowid = json_integer_value(key);

    // Use the stored content so the FTS delete removes the exact indexed terms.
    if (mm_run(m,
               "INSERT INTO memory_fts(memory_fts, rowid, id, agent, path, content) "
               "SELECT 'delete', rowid, id, agent, path, content FROM memory_fragments "
               "WHERE rowid = ?1 AND id = ?2 AND agent = ?3 AND path = ?4",
               "lsss", rowid, id, agent, path) != 0)
        return -1;

    // With foreign keys enabled, deleting the fragment also deletes its embeddings.
    if (mm_run(m,
               "DELETE FROM memory_fragments WHERE rowid = ?1 AND id = ?2 AND agent = ?3 AND path "
               "= ?4",
               "lsss", rowid, id, agent, path) != 0 ||
        sqlite3_changes(m->db) != 1)
        return -1;

    return mm_run(m, "DELETE FROM memory_fragment_sources WHERE agent = ?1 AND path = ?2", "ss",
                  agent, path);
}
