#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/codemode/code.h"

#include <errno.h>

#ifdef __linux__
#include <seccomp.h>
#include <linux/futex.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <time.h>

/* Do not relax a tighter limit inherited from the host. */
static int cm_limit(int resource, rlim_t cap)
{
    struct rlimit limit;
    if (getrlimit(resource, &limit) != 0)
        return -1;
    if (limit.rlim_cur < cap)
        cap = limit.rlim_cur;
    limit.rlim_cur = cap;
    limit.rlim_max = cap;
    return setrlimit(resource, &limit);
}

int cm_isolate(int outfd)
{
    if (outfd < 0 ||
        prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) != 0 ||
        prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0 ||
        cm_limit(RLIMIT_CORE, 0) != 0 ||
        cm_limit(RLIMIT_CPU, 2) != 0 ||
        /* AS includes inherited mappings, not just the 32 MiB JS heap. */
        cm_limit(RLIMIT_AS, 512UL * 1024 * 1024) != 0)
        return -1;

    /* Return EPERM for all unlisted syscalls, including libc fallbacks such
     * as timezone file lookups. Never permit the lookup itself. */
    scmp_filter_ctx filter = seccomp_init(SCMP_ACT_ERRNO(EPERM));
    if (!filter)
        return -1;

    int result = -1;
    static const int syscalls[] = {
        SCMP_SYS(brk), SCMP_SYS(munmap), SCMP_SYS(getrandom),
        SCMP_SYS(gettimeofday), SCMP_SYS(nanosleep),
        SCMP_SYS(exit), SCMP_SYS(exit_group), SCMP_SYS(rt_sigreturn),
    };
    for (size_t i = 0; i < sizeof(syscalls) / sizeof(syscalls[0]); i++) {
        if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, syscalls[i], 0) != 0)
            goto done;
    }

    /* QuickJS initializes static tables with pthread_once. Only the
     * private wake, never a shared futex or a blocking wait, is needed. */
    if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(futex), 1,
                         SCMP_A1(SCMP_CMP_EQ, FUTEX_WAKE_PRIVATE)) != 0)
        goto done;

    const uint64_t invalid_prot = ~(uint64_t)(PROT_READ | PROT_WRITE);
    if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(write), 1,
                         SCMP_A0(SCMP_CMP_EQ, (uint64_t)outfd)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mmap), 2,
                         SCMP_A2(SCMP_CMP_MASKED_EQ, invalid_prot, 0),
                         SCMP_A3(SCMP_CMP_EQ, MAP_PRIVATE | MAP_ANONYMOUS)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mprotect), 1,
                         SCMP_A2(SCMP_CMP_MASKED_EQ, invalid_prot, 0)) != 0 ||
        seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(mremap), 1,
                         SCMP_A3(SCMP_CMP_MASKED_EQ, ~(uint64_t)MREMAP_MAYMOVE, 0)) != 0)
        goto done;

    /* glibc implements nanosleep via a relative CLOCK_REALTIME sleep. */
    static const int clocks[] = { CLOCK_MONOTONIC, CLOCK_REALTIME };
    for (size_t i = 0; i < sizeof(clocks) / sizeof(clocks[0]); i++) {
        if (seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(clock_gettime), 1,
                             SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i])) != 0 ||
            seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(clock_nanosleep), 2,
                             SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i]),
                             SCMP_A1(SCMP_CMP_EQ, 0)) != 0)
            goto done;
    }

    if (seccomp_load(filter) == 0)
        result = 0;
done:
    seccomp_release(filter);
    return result;
}
#else
/* There is no equivalent sandbox on this platform: never run the cell. */
int cm_isolate(int outfd)
{
    (void)outfd;
    errno = ENOTSUP;
    return -1;
}
#endif
