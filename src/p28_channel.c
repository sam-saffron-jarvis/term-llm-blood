#include "p28.h"

#include <errno.h>
#include <stdint.h>
#include <sys/eventfd.h>
#include <unistd.h>

int p28_event(void) { return eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK); }

void p28_notify(int fd) {
    const uint64_t one = 1;
    int saved_errno = errno;

    /* EAGAIN means the counter is already readable. */
    while (write(fd, &one, sizeof(one)) < 0 && errno == EINTR) {
    }
    errno = saved_errno;
}

void p28_consume(int fd) {
    uint64_t count;
    int saved_errno = errno;

    /* One read clears the counter; EAGAIN means it was already empty. */
    while (read(fd, &count, sizeof(count)) < 0 && errno == EINTR) {
    }
    errno = saved_errno;
}
