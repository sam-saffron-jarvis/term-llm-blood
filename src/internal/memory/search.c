#include "internal/memory/memory.h"
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    json_t *result;
    double score, updated;
    size_t order;
} SearchHit;

static int search_hit_cmp(const void *a, const void *b) {
    const SearchHit *x = a, *y = b;
    if (x->score != y->score)
        return x->score > y->score ? -1 : 1;
    if (x->updated != y->updated)
        return x->updated > y->updated ? -1 : 1;
    return (x->order > y->order) - (x->order < y->order);
}

json_t *mm_search(Mem *m) {
    static const char sql[] =
        "SELECT mf.id, mf.agent, mf.path, snippet(memory_fts,3,'[',']','...',24),"
        " -bm25(memory_fts), mf.decay_score,"
        " CASE WHEN ?3 THEN COALESCE(julianday(mf.updated_at),julianday(db_timestamp(mf.updated_at))) "
        "END,"
        " CASE WHEN ?4 AND mf.accessed_at IS NOT NULL THEN"
        " COALESCE(julianday(mf.accessed_at),julianday(db_timestamp(mf.accessed_at))) END, "
        "julianday(?5)"
        " FROM memory_fts JOIN memory_fragments mf ON mf.rowid=memory_fts.rowid"
        " WHERE memory_fts MATCH ?1 AND (?2='' OR mf.agent=?2)"
        " ORDER BY bm25(memory_fts), mf.rowid";
    const int rerank = m->decay || m->freshness;
    const double half = m->half > 0.0 ? m->half : 30.0;
    const size_t limit = m->limit > 0 ? (size_t)m->limit : SIZE_MAX;
    sqlite3_stmt *stmt = NULL;
    SearchHit *hits = NULL;
    size_t count = 0, cap = 0;
    json_t *out = json_array();
    if (!out)
        return NULL;
    char *query = mm_query(m->arg);
    if (!query || !*query) {
        free(query);
        return out;
    }
    if (sqlite3_prepare_v2(m->db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, query, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 2, m->agent, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 3, rerank) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 4, m->freshness) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 5, m->now, -1, SQLITE_STATIC) != SQLITE_OK)
        goto fail;

    while (rerank || json_array_size(out) < limit) {
        int rc = sqlite3_step(stmt);
        if (rc == SQLITE_DONE)
            break;
        if (rc != SQLITE_ROW)
            goto fail;
        const char *path = (const char *)sqlite3_column_text(stmt, 2);
        if (!path)
            goto fail;
        if (!mm_safe(path))
            continue;

        double score = sqlite3_column_double(stmt, 4);
        double decay = sqlite3_column_double(stmt, 5);
        double updated = sqlite3_column_double(stmt, 6);
        if (m->decay && decay > 0.0)
            score *= decay;
        if (m->freshness) {
            double last = fmax(updated, sqlite3_column_double(stmt, 7));
            double age = sqlite3_column_double(stmt, 8) - last;
            if (last > 0.0 && age > 0.0)
                score *= fmax(0.04, exp2(-age / half));
        }

        json_t *result =
            json_pack("{s:s,s:s,s:s,s:s,s:f}", "id", (const char *)sqlite3_column_text(stmt, 0),
                      "agent", (const char *)sqlite3_column_text(stmt, 1), "path", path, "snippet",
                      (const char *)sqlite3_column_text(stmt, 3), "score", score);
        if (!result)
            goto fail;
        if (!rerank) {
            if (json_array_append_new(out, result))
                goto fail;
            continue;
        }
        if (count == cap) {
            SearchHit *next = NULL;
            if (cap <= SIZE_MAX / sizeof(*hits) / 2) {
                cap = cap ? cap * 2 : 16;
                next = realloc(hits, cap * sizeof(*hits));
            }
            if (!next) {
                json_decref(result);
                goto fail;
            }
            hits = next;
        }
        hits[count] = (SearchHit){result, score, updated, count};
        count++;
    }
    sqlite3_finalize(stmt);
    stmt = NULL;

    if (count > 1)
        qsort(hits, count, sizeof(*hits), search_hit_cmp);
    for (size_t i = 0; i < count && i < limit; i++)
        if (json_array_append(out, hits[i].result))
            goto fail;
    if (m->touch) {
        for (size_t i = 0; i < json_array_size(out); i++)
            if (mm_touch(m, mm_s(json_array_get(out, i), "id")))
                goto fail;
    }
    for (size_t i = 0; i < count; i++)
        json_decref(hits[i].result);
    free(hits);
    free(query);
    return out;

fail:
    sqlite3_finalize(stmt);
    for (size_t i = 0; i < count; i++)
        json_decref(hits[i].result);
    free(hits);
    free(query);
    json_decref(out);
    return NULL;
}
