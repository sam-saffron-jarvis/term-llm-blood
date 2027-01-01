#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <unistd.h>

// Not a general-purpose CLI input mode. Check the scheduler's self-exec
// contract before the actor touches the config, registry or network. The
// actor must still parse and authorize every field in the sealed payload.
uint64_t term_named_job_inputs(uint8_t *out, size_t capacity) {
    int deathsig = 0;
    struct stat parent, self, config, progress;
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/exe", (long)getppid());
    if (getpgrp() != getpid() || prctl(PR_GET_PDEATHSIG, &deathsig) || deathsig != SIGKILL ||
        stat(path, &parent) || stat("/proc/self/exe", &self) || parent.st_dev != self.st_dev ||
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
