#include "internal/memory/memory.h"

json_t *mm_igc(Mem *m) {
    double min_conf = m->min_conf <= 0 ? 0.1 : m->min_conf;
    json_t *rows = mm_rows(
        m, "SELECT id FROM memory_insights WHERE agent = ?1 AND confidence < ?2 ORDER BY id", "sd",
        m->agent, min_conf);
    if (!rows)
        return NULL;

    size_t index;
    json_t *row;
    json_array_foreach(rows, index, row) {
        json_t *id = json_object_get(row, "id");
        if (!json_is_integer(id) || mm_idrop(m, (long long)json_integer_value(id)) != 0) {
            json_decref(rows);
            return NULL;
        }
    }

    json_int_t count = (json_int_t)json_array_size(rows);
    json_decref(rows);
    return json_pack("{s:I}", "count", count);
}
