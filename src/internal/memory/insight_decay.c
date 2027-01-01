#include "internal/memory/memory.h"

json_t *mm_idecay(Mem *m) {
    const double half = m->half <= 0 ? 30.0 : m->half;
    json_t *rows =
        mm_rows(m,
                "WITH stamps AS ("
                " SELECT id, confidence, db_timestamp(last_reinforced) AS stamp, db_timestamp(?2) AS now"
                " FROM memory_insights WHERE agent = ?1"
                ") SELECT id, confidence,"
                " (unixepoch(substr(now,1,19)) - unixepoch(substr(stamp,1,19)))"
                " + CAST(substr(now,20) AS REAL) - CAST(substr(stamp,20) AS REAL) AS age"
                " FROM stamps WHERE stamp <> '0001-01-01T00:00:00Z'",
                "ss", m->agent, m->now);
    if (!rows)
        return NULL;

    json_int_t count = 0;
    size_t index;
    json_t *row;
    json_array_foreach(rows, index, row) {
        json_t *value = json_object_get(row, "confidence");
        double age = json_number_value(json_object_get(row, "age"));
        if (!json_is_number(value) || age < 86400.0)
            continue;
        double confidence = json_number_value(value);
        // Go's time.Sub saturates at the maximum signed nanosecond duration.
        double days = fmin(age, (double)LLONG_MAX / 1e9) / 86400.0;
        double decayed = confidence * pow(2.0, -days / half);
        if (fabs(decayed - confidence) < 0.001)
            continue;
        long long id = (long long)json_integer_value(json_object_get(row, "id"));
        if (!m->dry &&
            mm_run(m, "UPDATE memory_insights SET confidence = ?1 WHERE id = ?2 AND agent = ?3",
                   "dls", decayed, id, m->agent) != 0) {
            json_decref(rows);
            return NULL;
        }
        ++count;
    }
    json_decref(rows);
    return json_pack("{s:I}", "count", count);
}
