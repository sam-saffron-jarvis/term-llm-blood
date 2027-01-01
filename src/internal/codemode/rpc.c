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

int cm_reply_open(struct cm_reply **rw, const struct cm_reply **ro)
{
    *rw = NULL;
    *ro = NULL;
#if defined(__linux__) && defined(F_SEAL_FUTURE_WRITE) && defined(MADV_DONTFORK)
    struct cm_reply *writable = MAP_FAILED;
    struct cm_reply *readonly = MAP_FAILED;
    const size_t size = sizeof(*writable);
    const int seals = F_SEAL_FUTURE_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL;
    int fd = memfd_create("term-code-reply", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0)
        return -1;
    if (ftruncate(fd, size) != 0)
        goto fail;
    writable = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (writable == MAP_FAILED || madvise(writable, size, MADV_DONTFORK) != 0)
        goto fail;
    if (sizeof(writable->id) != sizeof(uint32_t) ||
        !__atomic_always_lock_free(sizeof(writable->id), 0) ||
        !atomic_is_lock_free(&writable->id)) {
        errno = ENOTSUP;
        goto fail;
    }
    /* The fresh memfd is zero-filled; initialize the atomic before any fork. */
    atomic_init(&writable->id, 0);
    if (fcntl(fd, F_ADD_SEALS, seals) != 0)
        goto fail;
    readonly = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
    if (readonly == MAP_FAILED)
        goto fail;
    /* F_SEAL_FUTURE_WRITE removes VM_MAYWRITE on the new shared view; the
     * existing RW view remains writable. Verify the RO view cannot upgrade:
     * the cell's unchanged syscall filter permits non-executable mprotect. */
    if (mprotect(readonly, size, PROT_READ | PROT_WRITE) == 0) {
        errno = ENOTSUP;
        goto fail;
    }
    if (errno != EACCES)
        goto fail;

    /* Close before the caller forks (Linux releases the fd even on error).
     * MADV_DONTFORK excludes this and all other parent RW reply views from
     * every child. Only this cell's RO view crosses its fork; the caller
     * must drop the parent RO view immediately so no later fork inherits it.
     * No mailbox fd crosses any cell fork; the existing packet fd is separate. */
    int rc = close(fd);
    fd = -1;
    if (rc != 0)
        goto fail;
    *rw = writable;
    *ro = readonly;
    return 0;

fail: {
        int saved = errno;
        if (readonly != MAP_FAILED)
            munmap(readonly, size);
        if (writable != MAP_FAILED)
            munmap(writable, size);
        if (fd >= 0)
            close(fd);
        errno = saved;
        return -1;
    }
#else
    errno = ENOTSUP;
    return -1;
#endif
}

void cm_reply_publish(struct cm_reply *rw, uint32_t id, const char *wire, size_t len)
{
    if (!rw || !id || !wire || !len || len > sizeof(rw->data))
        return;
    /* The next request cannot arrive from the evaluator until it has
     * acquired this id and copied len bytes into its private buffer. */
    memcpy(rw->data, wire, len);
    rw->len = (uint32_t)len;
    atomic_store_explicit(&rw->id, id, memory_order_release);
}

/* Invoke exactly one parent native operation at a time on the calling thread.
 * This scope is not authority: it only adds a stop condition to native calls. */
static _Thread_local uint64_t local_deadline;

void cm_local_begin(uint64_t monotonic_deadline_ms)
{
    /* Reserve zero for inactive; a missing deadline fails closed. */
    local_deadline = monotonic_deadline_ms ? monotonic_deadline_ms : 1;
}

void cm_local_end(void)
{
    local_deadline = 0;
}

uint64_t cm_local_deadline_ms(void)
{
    return local_deadline;
}

bool cm_local_stop(void)
{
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
