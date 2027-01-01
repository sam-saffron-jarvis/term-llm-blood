#include "internal/app/proxy/relay.h"
#include <string.h>

enum { PROXY_CALLER_ID_MAX = 191, PROXY_GLOBAL_MAX = 1024 };

/* Shared by event loops under lock; only active callers occupy slots. */
static struct {
    char id[PROXY_CALLER_ID_MAX + 1];
    int count;
} callers[PROXY_GLOBAL_MAX];
static int total;

static int adjust(const char *id, int change, int limit) {
    if (!id || !*id || change < -1 || change > 1)
        return 0;
    /* Lookup and release do not depend on the admission limit. */
    if (change == 1 && (limit < 1 || limit > PROXY_GLOBAL_MAX || total >= limit))
        return 0;

    size_t len = 0;
    while (len <= PROXY_CALLER_ID_MAX && id[len])
        len++;
    if (len > PROXY_CALLER_ID_MAX)
        return 0;

    int vacant = -1;
    for (int i = 0; i < PROXY_GLOBAL_MAX; i++) {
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
        total++;
        callers[i].count++;
        return 1;
    }
    if (change != 1 || vacant < 0)
        return 0;
    memcpy(callers[vacant].id, id, len + 1);
    callers[vacant].count = 1;
    total++;
    return 1;
}

#include <pthread.h>
int proxy_forward_limit(const char *id, int change, int limit) {
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&lock);
    int rc = adjust(id, change, limit);
    pthread_mutex_unlock(&lock);
    return rc;
}
