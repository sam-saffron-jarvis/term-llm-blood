#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/codemode/code.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#ifdef __linux__
#include <sys/stat.h>

#if defined(F_SEAL_FUTURE_WRITE) && defined(MADV_DONTFORK)
#define CM_REPLY_SEALS (F_SEAL_FUTURE_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL)
#endif

int cm_reply_open(struct cm_reply **rw, int *reply_fd)
{
    *rw = NULL;
    *reply_fd = -1;
#ifdef CM_REPLY_SEALS
    struct cm_reply *writable = MAP_FAILED;
    const size_t size = sizeof(*writable);
    int fd = memfd_create("term-code-reply", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0)
        return -1;
    if (ftruncate(fd, size) != 0)
        goto fail;
    writable = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (writable == MAP_FAILED || madvise(writable, size, MADV_DONTFORK) != 0)
        goto fail;
    if (sizeof(writable->slots[0].len) != sizeof(uint32_t) ||
        !__atomic_always_lock_free(sizeof(writable->slots[0].len), 0) ||
        !atomic_is_lock_free(&writable->slots[0].len)) {
        errno = ENOTSUP;
        goto fail;
    }
    for (size_t i = 0; i < CM_MAX_BRIDGE_CALLS; ++i)
        atomic_init(&writable->slots[i].len, 0);
    atomic_init(&writable->module_id, 0);
    if (fcntl(fd, F_ADD_SEALS, CM_REPLY_SEALS) != 0)
        goto fail;
    // Keep the source distinct from the fixed worker descriptors 0–4.
    int handoff = fcntl(fd, F_DUPFD_CLOEXEC, 5);
    if (handoff < 0)
        goto fail;
    close(fd);
    *rw = writable;
    *reply_fd = handoff;
    return 0;

fail: {
        int saved = errno;
        if (writable != MAP_FAILED)
            munmap(writable, size);
        close(fd);
        errno = saved;
        return -1;
    }
#else
    errno = ENOTSUP;
    return -1;
#endif
}

const struct cm_reply *cm_reply_map(int fd)
{
#ifdef CM_REPLY_SEALS
    const size_t size = sizeof(struct cm_reply);
    int seals = fcntl(fd, F_GET_SEALS);
    struct stat st;
    if (seals < 0 || (seals & CM_REPLY_SEALS) != CM_REPLY_SEALS ||
        fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size != (off_t)size)
        return NULL;
    struct cm_reply *readonly = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
    if (readonly == MAP_FAILED)
        return NULL;
    // The syscall filter permits non-executable mprotect. Verify that the
    // kernel seal removed VM_MAYWRITE from this view before admitting guest JS.
    if (mprotect(readonly, size, PROT_READ | PROT_WRITE) != 0 && errno == EACCES)
        return readonly;
    munmap(readonly, size);
#else
    (void)fd;
#endif
    return NULL;
}
#endif

int cm_reply_publish(struct cm_reply *rw, uint32_t id, const char *wire, size_t len)
{
    if (!rw || !id || id > CM_MAX_BRIDGE_CALLS || !wire || !len ||
        len > CM_MAX_REPLY || len > sizeof(rw->data) - rw->used)
        return -1;
    struct cm_reply_slot *slot = &rw->slots[id - 1];
    if (atomic_load_explicit(&slot->len, memory_order_relaxed))
        return -1;
    slot->offset = rw->used;
    memcpy(rw->data + rw->used, wire, len);
    rw->used += (uint32_t)len;
    atomic_store_explicit(&slot->len, (uint32_t)len, memory_order_release);
    return 0;
}

/* Invoke exactly one parent native operation at a time on the calling thread.
 * This scope is not authority: it only adds a stop condition to native calls. */
static _Thread_local uint64_t local_deadline;
static _Thread_local const _Atomic bool *local_cancel;

void cm_local_begin(uint64_t monotonic_deadline_ms)
{
    /* Reserve zero for inactive; a missing deadline fails closed. */
    local_deadline = monotonic_deadline_ms ? monotonic_deadline_ms : 1;
}

void cm_local_bind_cancel(const _Atomic bool *cancel)
{
    local_cancel = cancel;
}

void cm_local_end(void)
{
    local_deadline = 0;
    local_cancel = NULL;
}

uint64_t cm_local_deadline_ms(void)
{
    return local_deadline;
}

bool cm_local_stop(void)
{
    if (local_cancel && atomic_load_explicit(local_cancel, memory_order_acquire))
        return true;
    if (!local_deadline)
        return false;
    struct timespec now;
    if (local_deadline == 1 || clock_gettime(CLOCK_MONOTONIC, &now) != 0 ||
        (uint64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000 >= local_deadline)
        return true;
    /* Inspect (do not consume) the existing ask/chat watcher's signals. */
    sigset_t pending;
    return sigpending(&pending) != 0 || sigismember(&pending, SIGINT) != 0 ||
           sigismember(&pending, SIGTERM) != 0 || sigismember(&pending, SIGHUP) != 0 ||
           sigismember(&pending, SIGQUIT) != 0;
}
