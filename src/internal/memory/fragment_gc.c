#include "internal/memory/memory.h"

json_t *mm_gc(Mem *m) {
    const double threshold = 0.05;
    if (m->remove && !*m->agent)
        return NULL;
    if (m->preview && (!isfinite(m->half) || m->half <= 0))
        return NULL;

    const int deleting = m->remove && !m->dry && !m->preview;
    json_t *rows;
    if (m->preview) {
        rows = mm_rows(m,
                       "SELECT path, julianday(?2) - nullif(max("
                       "coalesce(julianday(db_timestamp(updated_at)), 0.0),"
                       "coalesce(julianday(db_timestamp(accessed_at)), 0.0)), 0.0) AS age "
                       "FROM memory_fragments WHERE pinned = 0 AND (?1 = '' OR agent = ?1)",
                       "ss", m->agent, m->now);
    } else {
        rows =
            mm_rows(m,
                    deleting ? "SELECT rowid, id, agent, path, content FROM memory_fragments "
                               "WHERE pinned = 0 AND decay_score < ?2 AND agent = ?1"
                             : "SELECT path FROM memory_fragments "
                               "WHERE pinned = 0 AND decay_score < ?2 AND (?1 = '' OR agent = ?1)",
                    "sd", m->agent, threshold);
    }
    if (!rows)
        return NULL;

    json_int_t count = 0;
    size_t i;
    json_t *row;
    json_array_foreach(rows, i, row) {
        if (!mm_safe(mm_s(row, "path")))
            continue;
        if (m->preview) {
            const double age = json_number_value(json_object_get(row, "age"));
            const double score = fmax(0.04, pow(0.5, fmax(0.0, age) / m->half));
            if (score >= threshold)
                continue;
        }
        if (deleting && mm_drop(m, row) != 0) {
            json_decref(rows);
            return NULL;
        }
        ++count;
    }
    json_decref(rows);
    return json_pack("{s:I,s:I,s:f,s:b,s:b}", "count", count, "removed",
                     deleting ? count : (json_int_t)0, "threshold", threshold, "preview_decay",
                     m->preview, "dry_run", m->dry);
}
