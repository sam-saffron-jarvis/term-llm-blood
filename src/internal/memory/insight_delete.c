#include "internal/memory/memory.h"
#include <errno.h>
#include <stdlib.h>

int mm_idrop(Mem *m, long long id) {
    /* External-content FTS needs the original column values for deletion. */
    if (mm_run(m,
               "INSERT INTO memory_insights_fts"
               "(memory_insights_fts,rowid,agent,content,category,trigger_desc) "
               "SELECT 'delete',id,agent,content,category,trigger_desc "
               "FROM memory_insights WHERE id=?1 AND agent=?2",
               "ls", id, m->agent) != 0)
        return -1;

    if (mm_run(m, "DELETE FROM memory_insights WHERE id=?1 AND agent=?2", "ls", id, m->agent) != 0)
        return -1;
    return sqlite3_changes(m->db) == 1 ? 0 : -1;
}

json_t *mm_idelete(Mem *m) {
    const char *digits = m->arg;
    if (*digits == '+' || *digits == '-')
        ++digits;
    if (*digits == '\0')
        return NULL;
    for (; *digits; ++digits) {
        if (*digits < '0' || *digits > '9')
            return NULL;
    }

    errno = 0;
    long long id = strtoll(m->arg, NULL, 10);
    if (errno == ERANGE || mm_idrop(m, id) != 0)
        return NULL;
    return json_pack("{s:b,s:I}", "ok", 1, "id", (json_int_t)id);
}
