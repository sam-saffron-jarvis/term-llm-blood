#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/app/serve/jobs/runner/worker.h"
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

/* Keep all dup2 sources clear of the target range, even if an owner starts
 * serve with some standard descriptors closed. Both success and failure
 * consume fd when it needs to be moved. */
static int relocate(int fd) {
    if (fd < 0 || fd >= NAMED_JOB_FIRST_TEMP_FD)
        return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, NAMED_JOB_FIRST_TEMP_FD);
    close(fd);
    return moved;
}

int named_job_worker_pipe(int fds[2]) {
    if (pipe2(fds, O_CLOEXEC) < 0)
        return -1;
    fds[0] = relocate(fds[0]);
    fds[1] = relocate(fds[1]);
    /* Only the scheduler read end is nonblocking. The actor can never make
     * the scheduler wait for bytes; its own writes remain backpressured. */
    if (fds[0] >= 0 && fds[1] >= 0 && fcntl(fds[0], F_SETFL, O_NONBLOCK) == 0)
        return 0;
    if (fds[0] >= 0)
        close(fds[0]);
    if (fds[1] >= 0)
        close(fds[1]);
    fds[0] = fds[1] = -1;
    return -1;
}

int named_job_worker_input(json_t *config) {
    if (!json_is_object(config))
        return -1;
    size_t len = json_dumpb(config, NULL, 0, JSON_COMPACT);
    if (!len || len > NAMED_JOB_INPUT_LIMIT)
        return -1;
    char *bytes = malloc(len);
    if (!bytes)
        return -1;
    int fd = -1;
    if (json_dumpb(config, bytes, len, JSON_COMPACT) != len ||
        (fd = relocate(memfd_create("named-job-input", MFD_CLOEXEC | MFD_ALLOW_SEALING))) < 0)
        goto done;
    for (size_t off = 0; off < len;) {
        ssize_t n = write(fd, bytes + off, len - off);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            goto failed;
        off += (size_t)n;
    }
    if (lseek(fd, 0, SEEK_SET) == 0 &&
        fcntl(fd, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL) == 0)
        goto done;
failed:
    close(fd);
    fd = -1;
done:
    free(bytes);
    return fd;
}
