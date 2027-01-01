#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/swarm/native.h"

#include <fcntl.h>
#include <jansson.h>
#include <limits.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define STEER_NAME "term-b3-steer"
#define STEER_MAGIC UINT64_C(0x544c4c4d42335331)
enum { STEER_SEALS = F_SEAL_SEAL | F_SEAL_GROW | F_SEAL_SHRINK };
/* The low two bits encode the phase, the remaining bits the last enqueued
 * sequence. A single release-CAS publishes text and arbitrates the race with
 * a worker reaching its final safe point. No lock can be stranded by exit. */
enum { OPEN, PENDING, SEALED, UNAPPLIED, PHASE_MASK = 3, PHASE_SHIFT = 2 };
_Static_assert(ATOMIC_LLONG_LOCK_FREE == 2 && sizeof(unsigned long long) == sizeof(uint64_t),
               "steering requires a lock-free shared sequence word");
struct background_steer {
    uint64_t magic;
    atomic_ullong state;
    size_t len;
    uint8_t text[BACKGROUND_STEER_LIMIT];
};

static background_steer *child;
/* A borrowed instruction stays pending until the next wire body is built. */
static unsigned long long borrowed;

background_steer *background_steer_create(int *fd) {
    if (!fd) return NULL;
    *fd = -1;
    int pin = memfd_create(STEER_NAME, MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (pin < 0) return NULL;
    if (ftruncate(pin, sizeof(background_steer)) < 0 || fcntl(pin, F_ADD_SEALS, STEER_SEALS) < 0) {
        close(pin);
        return NULL;
    }
    background_steer *mail = mmap(NULL, sizeof(*mail), PROT_READ | PROT_WRITE, MAP_SHARED, pin, 0);
    if (mail == MAP_FAILED) {
        close(pin);
        return NULL;
    }
    mail->magic = STEER_MAGIC;
    atomic_init(&mail->state, OPEN);
    *fd = pin;
    return mail;
}

int background_steer_submit(background_steer *mail, const uint8_t *text, size_t len, uint64_t *sequence) {
    if (sequence) *sequence = 0;
    if (!mail) return -1;
    if (!text || !len || len > BACKGROUND_STEER_LIMIT || memchr(text, 0, len)) return -2;
    json_t *valid = json_stringn((const char *)text, len);
    if (!valid) return -2;
    json_decref(valid);
    unsigned long long cur = atomic_load_explicit(&mail->state, memory_order_acquire);
    switch (cur & PHASE_MASK) {
    case PENDING: return 0;
    case OPEN: break;
    default: return -1;
    }
    unsigned long long next = (cur >> PHASE_SHIFT) + 1;
    if (next > (ULLONG_MAX >> PHASE_SHIFT)) return -1;
    /* Only an OPEN-to-SEALED transition can race with this write. Neither
     * child nor parent protocol reads the payload unless PENDING is visible. */
    memcpy(mail->text, text, len);
    mail->len = len;
    if (!atomic_compare_exchange_strong_explicit(&mail->state, &cur, (next << PHASE_SHIFT) | PENDING,
                                                 memory_order_release, memory_order_relaxed))
        return -1;
    if (sequence) *sequence = next;
    return 1;
}

bool background_steer_state(background_steer *mail, uint64_t *queued, uint64_t *ack) {
    unsigned long long cur = mail ? atomic_load_explicit(&mail->state, memory_order_acquire) : SEALED;
    unsigned phase = cur & PHASE_MASK;
    uint64_t seq = cur >> PHASE_SHIFT;
    if (queued) *queued = seq;
    if (ack) *ack = seq - (phase == PENDING || phase == UNAPPLIED);
    return phase == SEALED || phase == UNAPPLIED;
}

void background_steer_seal(background_steer *mail) {
    if (!mail) return;
    unsigned long long cur = atomic_load_explicit(&mail->state, memory_order_relaxed);
    for (;;) {
        unsigned phase = cur & PHASE_MASK;
        if (phase == SEALED || phase == UNAPPLIED) return;
        unsigned long long terminal = (cur & ~(unsigned long long)PHASE_MASK) |
                                      (phase == PENDING ? UNAPPLIED : SEALED);
        if (atomic_compare_exchange_strong_explicit(&mail->state, &cur, terminal,
                                                     memory_order_release, memory_order_relaxed)) return;
    }
}

void background_steer_destroy(background_steer *mail) {
    if (!mail) return;
    background_steer_seal(mail);
    munmap(mail, sizeof(*mail));
}

bool background_steer_child_attach(void) {
    const char *marker = getenv(BACKGROUND_STEER_ENV);
    if (!marker) return true;
    if (child || strcmp(marker, "1")) return false;
    const int fd = BACKGROUND_STEER_FD;
    struct stat st;
    int flags = fcntl(fd, F_GETFL), seals = fcntl(fd, F_GET_SEALS);
#ifdef __APPLE__
    bool named = term_mac_memfd_named(fd, STEER_NAME);
#else
    char target[80];
    static const char expected[] = "/memfd:" STEER_NAME " (deleted)";
    ssize_t n = readlink("/proc/self/fd/6", target, sizeof target);
    bool named = n == (ssize_t)(sizeof expected - 1) && !memcmp(target, expected, sizeof expected - 1);
#endif
    if (flags < 0 || (flags & (O_ACCMODE | O_PATH | O_NONBLOCK)) != O_RDWR ||
        seals != STEER_SEALS || !named ||
        fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size != (off_t)sizeof(background_steer) ||
        fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) return false;
    background_steer *mail = mmap(NULL, sizeof(*mail), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (mail == MAP_FAILED) return false;
    if (mail->magic != STEER_MAGIC) {
        munmap(mail, sizeof(*mail));
        return false;
    }
    child = mail;
    return true;
}

bool background_steer_attached(void) { return child != NULL; }

static uint64_t take(bool final, uint8_t *out, size_t cap) {
    if (borrowed) return sw_error("steering instruction already pending application", out, cap);
    unsigned long long cur = atomic_load_explicit(&child->state, memory_order_acquire);
    if (final && (cur & PHASE_MASK) == OPEN) {
        unsigned long long terminal = cur | SEALED;
        if (atomic_compare_exchange_strong_explicit(&child->state, &cur, terminal,
                                                     memory_order_acq_rel, memory_order_acquire))
            return sw_packet(true, NULL, 0, out, cap);
        /* The failed CAS loaded a simultaneous enqueue or parent seal. */
    }
    if ((cur & PHASE_MASK) != PENDING) return sw_packet(true, NULL, 0, out, cap);
    size_t len = child->len;
    if (!len || len > BACKGROUND_STEER_LIMIT || memchr(child->text, 0, len))
        return sw_error("invalid steering instruction", out, cap);
    uint64_t n = sw_packet(true, child->text, len, out, cap);
    if (n) borrowed = cur;
    return n;
}

/* Internal worker FFI: probe, take, take-or-seal (natural final), acknowledge,
 * or seal (failure, exhausted round budget, cancellation/cleanup). */
uint64_t term_background_steer_child(uint64_t op, uint8_t *out, size_t cap) {
    if (op == 0) return background_steer_attached();
    if (!child) return sw_error("steering channel unavailable", out, cap);
    if (op == 1 || op == 2) return take(op == 2, out, cap);
    if (op == 3) {
        unsigned long long cur = borrowed;
        if (!cur || !atomic_compare_exchange_strong_explicit(&child->state, &cur,
                        borrowed & ~(unsigned long long)PHASE_MASK, memory_order_release, memory_order_relaxed))
            return sw_error("steering interrupted", out, cap);
        borrowed = 0;
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (op == 4) {
        background_steer_seal(child);
        return sw_packet(true, NULL, 0, out, cap);
    }
    return sw_error("invalid steering operation", out, cap);
}
