#include "internal/memory/memory.h"

/* A rowid argument is an ASCII decimal integer in SQLite's positive range. */
static long long positive_rowid(const char *arg) {
    long long id = 0;
    for (; *arg; ++arg) {
        if (*arg < '0' || *arg > '9')
            return 0;
        int digit = *arg - '0';
        if (id > (LLONG_MAX - digit) / 10)
            return 0;
        id = id * 10 + digit;
    }
    return id;
}

#define FRAGMENT_FIELDS                                                                            \
    "SELECT rowid, id, agent, path, content, source, "                                             \
    "db_timestamp(created_at) AS created_at, db_timestamp(updated_at) AS updated_at, "                     \
    "db_timestamp(accessed_at) AS accessed_at, access_count, decay_score, pinned "                     \
    "FROM memory_fragments "

json_t *mm_get(Mem *m) {
    long long id = positive_rowid(m->arg);
    json_t *rows;
    if (id) {
        /* Reject embedded NULs before passing a stored path to mm_safe. */
        rows = mm_rows(m,
                       FRAGMENT_FIELDS
                       "WHERE rowid = ?1 AND (?2 = '' OR agent = ?2) AND instr(path, char(0)) = 0",
                       "ls", id, m->agent);
    } else {
        if (!mm_safe(m->arg))
            return NULL;
        rows = mm_rows(m, FRAGMENT_FIELDS "WHERE path = ?1 AND (?2 = '' OR agent = ?2) LIMIT 2",
                       "ss", m->arg, m->agent);
    }
    if (!rows)
        return NULL;

    json_t *row = json_array_size(rows) == 1 ? json_array_get(rows, 0) : NULL;
    if (row && mm_safe(mm_s(row, "path")))
        json_incref(row);
    else
        row = NULL;
    json_decref(rows);
    return row;
}
