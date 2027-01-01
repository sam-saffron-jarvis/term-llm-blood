#include "internal/memory/memory.h"

json_t *mm_add(Mem *m) {
    if (!mm_safe(m->arg))
        return NULL;
    const char *source = *m->source ? m->source : "manual";

    // A plain INSERT rejects duplicate (agent, path) keys before changing FTS or sources.
    if (mm_run(m,
               "INSERT INTO memory_fragments(id, agent, path, content, source, created_at, "
               "updated_at) "
               "VALUES(lower(hex(randomblob(16))), ?1, ?2, ?3, ?4, ?5, ?5)",
               "sssss", m->agent, m->arg, m->content, source, m->now) != 0)
        return NULL;
    if (mm_run(m,
               "INSERT INTO memory_fts(rowid, id, agent, path, content) "
               "SELECT rowid, id, agent, path, content FROM memory_fragments WHERE agent = ?1 AND "
               "path = ?2",
               "ss", m->agent, m->arg) != 0)
        return NULL;
    // Source rows for a newly created path belong to a previous fragment, if any.
    if (mm_run(m, "DELETE FROM memory_fragment_sources WHERE agent = ?1 AND path = ?2", "ss",
               m->agent, m->arg) != 0)
        return NULL;

    return json_pack("{s:b,s:s,s:s}", "ok", 1, "agent", m->agent, "path", m->arg);
}
