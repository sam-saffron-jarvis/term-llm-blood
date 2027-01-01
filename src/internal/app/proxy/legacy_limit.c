#include "internal/app/proxy/requesthistory/record.h"
#include <string.h>

enum { PR_CALLER_ID_MAX = 191, PR_CALLER_MAX = 4, PR_GLOBAL_MAX = 8 };

/* Owned by the single event loop; only active callers occupy slots. */
static struct {
    char id[PR_CALLER_ID_MAX + 1];
    int count;
} callers[PR_GLOBAL_MAX];
static int total;

int pr_active(const char *id, int change) {
    if (!id || !*id || change < -1 || change > 1)
        return 0;
    size_t len = 0;
    while (len <= PR_CALLER_ID_MAX && id[len])
        len++;
    if (len > PR_CALLER_ID_MAX)
        return 0;

    int vacant = -1;
    for (int i = 0; i < PR_GLOBAL_MAX; i++) {
        if (!callers[i].count) {
            if (vacant < 0)
                vacant = i;
            continue;
        }
        if (strcmp(callers[i].id, id) != 0)
            continue;
        if (change == 0)
            return callers[i].count;
        if (change == -1) {
            total--;
            if (--callers[i].count == 0)
                memset(callers[i].id, 0, sizeof callers[i].id);
            return 1;
        }
        if (total >= PR_GLOBAL_MAX || callers[i].count >= PR_CALLER_MAX)
            return 0;
        total++;
        callers[i].count++;
        return 1;
    }
    if (change != 1 || total >= PR_GLOBAL_MAX || vacant < 0)
        return 0;
    memcpy(callers[vacant].id, id, len + 1);
    callers[vacant].count = 1;
    total++;
    return 1;
}
