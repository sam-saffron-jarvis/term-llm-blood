#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/live/voice.h"
#include <string.h>
#include <time.h>

enum { LV_SLOTS = 8, LV_TTL_SECONDS = 3600 };

/* Owned by the event loop; keep only the local ID and its creation time. */
static struct {
    char id[40];
    struct timespec created;
} slots[LV_SLOTS];

static int lv_sweep(struct timespec *now) {
    if (clock_gettime(CLOCK_MONOTONIC, now) != 0)
        return 0;
    for (int i = 0; i < LV_SLOTS; i++) {
        if (!slots[i].id[0])
            continue;
        time_t elapsed = now->tv_sec - slots[i].created.tv_sec;
        if (elapsed > LV_TTL_SECONDS ||
            (elapsed == LV_TTL_SECONDS && now->tv_nsec >= slots[i].created.tv_nsec))
            memset(&slots[i], 0, sizeof slots[i]);
    }
    return 1;
}

static int impl_acquire(const char *session_id, char id[40]) {
    (void)session_id;
    struct timespec now;
    if (!id || !lv_sweep(&now))
        return 0;
    int free_slot = -1;
    for (int i = 0; i < LV_SLOTS; i++) {
        if (!slots[i].id[0]) {
            free_slot = i;
            break;
        }
    }
    if (free_slot < 0)
        return 0;

    char candidate[40];
    if (js_id("live_", candidate) != 0)
        return 0;
    for (int i = 0; i < LV_SLOTS; i++) {
        if (strcmp(slots[i].id, candidate) == 0)
            return 0;
    }

    strcpy(slots[free_slot].id, candidate);
    slots[free_slot].created = now;
    strcpy(id, candidate);
    return 1;
}

static int impl_release(const char *id) {
    struct timespec now;
    if (!id || !*id || !lv_sweep(&now))
        return 0;
    for (int i = 0; i < LV_SLOTS; i++) {
        if (strcmp(slots[i].id, id) == 0) {
            memset(&slots[i], 0, sizeof slots[i]);
            return 1;
        }
    }
    return 0;
}

static int impl_count(void) {
    struct timespec now;
    if (!lv_sweep(&now))
        return 0;
    int count = 0;
    for (int i = 0; i < LV_SLOTS; i++)
        count += slots[i].id[0] != '\0';
    return count;
}

#include <pthread.h>
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
int lv_acquire(const char *session_id, char id[40]) {
    pthread_mutex_lock(&lock);
    int rc = impl_acquire(session_id, id);
    pthread_mutex_unlock(&lock);
    return rc;
}
int lv_release(const char *id) {
    pthread_mutex_lock(&lock);
    int rc = impl_release(id);
    pthread_mutex_unlock(&lock);
    return rc;
}
int lv_count(void) {
    pthread_mutex_lock(&lock);
    int rc = impl_count();
    pthread_mutex_unlock(&lock);
    return rc;
}
