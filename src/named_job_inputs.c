#define _GNU_SOURCE
#include "macos/compat.h"
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <libproc.h>
#endif

// Not a general-purpose CLI input mode. Check the scheduler's self-exec
// contract before the actor touches the config, registry or network. The
// actor must still parse and authorize every field in the sealed payload.
uint64_t term_named_job_inputs(uint8_t *out, size_t capacity) {
    struct stat parent, self, config, progress;
#ifdef __APPLE__
    // The parent-death watchdog is a separate process and cannot be queried.
    char path[PROC_PIDPATHINFO_MAXSIZE];
    const char *own = term_mac_executable();
    if (proc_pidpath(getppid(), path, sizeof path) <= 0)
        return 0;
#else
    const char *own = "/proc/self/exe";
    int deathsig = 0;
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/exe", (long)getppid());
    if (prctl(PR_GET_PDEATHSIG, &deathsig) || deathsig != SIGKILL)
        return 0;
#endif
    if (getpgrp() != getpid() || stat(path, &parent) || stat(own, &self) || parent.st_dev != self.st_dev ||
        parent.st_ino != self.st_ino || fstat(4, &progress) || !S_ISFIFO(progress.st_mode) ||
        (fcntl(4, F_GETFL) & O_ACCMODE) != O_WRONLY || fcntl(4, F_SETFD, FD_CLOEXEC))
        return 0;
    const int required = F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL;
    int seals = fcntl(3, F_GET_SEALS);
    if (seals < 0 || (seals & required) != required || fstat(3, &config) || !S_ISREG(config.st_mode) ||
        config.st_size < 1 || config.st_size > 65536 || (size_t)config.st_size > capacity)
        return 0;
    ssize_t n = pread(3, out, (size_t)config.st_size, 0);
    close(3);
    return n == config.st_size ? (uint64_t)n : 0;
}
