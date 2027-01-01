#include "internal/memory/memory.h"
#include <errno.h>
#include <stdlib.h>

json_t *mm_ireinforce(Mem *m) {
    if (!*m->agent)
        return NULL;

    const char *digits = m->arg;
    if (*digits == '+')
        ++digits;
    if (!*digits)
        return NULL;
    for (const char *p = digits; *p; ++p)
        if (*p < '0' || *p > '9')
            return NULL;

    errno = 0;
    long long id = strtoll(digits, NULL, 10);
    if (errno == ERANGE || id <= 0 || id > INT64_MAX)
        return NULL;

    json_t *rows = mm_rows(m,
                           "UPDATE memory_insights "
                           "SET reinforcement_count = reinforcement_count + 1, "
                           "confidence = MIN(1.0, confidence + (1.0 - confidence) * 0.2), "
                           "last_reinforced = ?1 WHERE id = ?2 AND agent = ?3 "
                           "RETURNING id, confidence, reinforcement_count",
                           "sls", m->now, id, m->agent);
    if (!rows)
        return NULL;
    json_t *result = json_incref(json_array_get(rows, 0));
    json_decref(rows);
    return result;
}
