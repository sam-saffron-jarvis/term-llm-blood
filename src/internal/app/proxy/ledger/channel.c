#include "macos/compat.h"
#include "internal/app/proxy/ledger/writer.h"

#include <errno.h>
#include <stdint.h>
#include <unistd.h>
#ifndef __APPLE__
#include <sys/eventfd.h>
#endif

#ifdef __APPLE__
int proxy_writer_event(void) { return term_mac_event(); }
void proxy_writer_notify(int fd) { term_mac_event_notify(fd); }
void proxy_writer_consume(int fd) { term_mac_event_consume(fd); }
#else
int proxy_writer_event(void) { return eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK); }

void proxy_writer_notify(int fd) {
    const uint64_t one = 1;
    int saved_errno = errno;

    /* EAGAIN means the counter is already readable. */
    while (write(fd, &one, sizeof(one)) < 0 && errno == EINTR) {
    }
    errno = saved_errno;
}

void proxy_writer_consume(int fd) {
    uint64_t count;
    int saved_errno = errno;

    /* One read clears the counter; EAGAIN means it was already empty. */
    while (read(fd, &count, sizeof(count)) < 0 && errno == EINTR) {
    }
    errno = saved_errno;
}
#endif
