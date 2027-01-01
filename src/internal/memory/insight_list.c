#include "internal/memory/memory.h"
#include <stdlib.h>
#include <string.h>

#define INSIGHT_COLUMNS                                                                            \
    "i.id, i.agent, i.content, i.compact_content, i.category, i.trigger_desc, "                    \
    "i.confidence, i.reinforcement_count, db_timestamp(i.created_at) AS created_at, "                  \
    "db_timestamp(i.last_reinforced) AS last_reinforced "

static json_t *list_insights(Mem *m, int limit) {
    return mm_rows(m,
                   "SELECT " INSIGHT_COLUMNS "FROM memory_insights i "
                   "WHERE (?1 = '' OR i.agent = ?1) "
                   "ORDER BY i.confidence DESC, i.last_reinforced DESC LIMIT ?2",
                   "si", m->agent, limit);
}

json_t *mm_ilist(Mem *m) {
    int limit = m->limit > 0 ? m->limit : -1;
    if (!strcmp(m->op, "insights list"))
        return list_insights(m, limit);
    if (strcmp(m->op, "insights search"))
        return NULL;

    char *query = mm_query(m->arg);
    if (!query || !*query) {
        free(query);
        return list_insights(m, limit);
    }
    json_t *rows = mm_rows(m,
                           "SELECT " INSIGHT_COLUMNS "FROM memory_insights_fts f "
                           "JOIN memory_insights i ON i.id = f.rowid "
                           "WHERE memory_insights_fts MATCH ?1 AND (?2 = '' OR i.agent = ?2) "
                           "ORDER BY f.rank * (1.0 / MAX(i.confidence, 0.1)) LIMIT ?3",
                           "ssi", query, m->agent, limit);
    free(query);
    return rows;
}
