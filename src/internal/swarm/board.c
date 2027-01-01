#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/swarm/native.h"

#include <errno.h>
#include <fcntl.h>
#include <jansson.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

enum {
    BOARD_CAP = 1024,
    BOARD_PAGE = 40,
    BOARD_MAX_AUTHOR = 128,
    BOARD_MAX_CHARS = 1000,
    BOARD_MAX_BYTES = 4000,
};

struct board_record {
    uint16_t author, len;
    uint8_t data[BOARD_MAX_BYTES];
};

/* The header is a unary count: each published record has a one-byte marker.
 * A writer killed during a short record write leaves the count unchanged. A
 * later writer overwrites that entire slot before publishing it in turn. */
static off_t board_offset(size_t index)
{
    return (off_t)(BOARD_CAP + index * sizeof(struct board_record));
}

int sw_board_create(void)
{
    int fd = memfd_create("term-swarm-board", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0) return -1;
    if (ftruncate(fd, board_offset(BOARD_CAP)) < 0 ||
        fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static bool board_lock(int fd, short type)
{
    struct flock lock = {.l_type = type, .l_whence = SEEK_SET};
    int rc;
    /* Traditional POSIX locks are per-process, unlike OFD locks or flock
     * on the open file description that all swarm workers inherit. */
    do { rc = fcntl(fd, type == F_UNLCK ? F_SETLK : F_SETLKW, &lock); }
    while (rc < 0 && errno == EINTR);
    return rc == 0;
}

static bool board_read_bytes(int fd, void *dest, size_t len, off_t off)
{
    uint8_t *p = dest;
    while (len != 0) {
        ssize_t n = pread(fd, p, len, off);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        off += n;
        p += n;
        len -= (size_t)n;
    }
    return true;
}

static bool board_write_bytes(int fd, const void *src, size_t len, off_t off)
{
    const uint8_t *p = src;
    while (len != 0) {
        ssize_t n = pwrite(fd, p, len, off);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        off += n;
        p += n;
        len -= (size_t)n;
    }
    return true;
}

static bool board_count(int fd, size_t *count)
{
    uint8_t markers[BOARD_CAP];
    if (!board_read_bytes(fd, markers, sizeof(markers), 0)) return false;
    const uint8_t *end = memchr(markers, 0, sizeof(markers));
    *count = end ? (size_t)(end - markers) : BOARD_CAP;
    return true;
}

static bool board_whitespace(uint32_t cp)
{
    return (cp >= 0x09 && cp <= 0x0d) || cp == 0x20 || cp == 0x85 ||
           cp == 0xa0 || cp == 0x1680 || (cp >= 0x2000 && cp <= 0x200a) ||
           cp == 0x2028 || cp == 0x2029 || cp == 0x202f || cp == 0x205f || cp == 0x3000;
}

static bool board_valid_message(const uint8_t *p, size_t len)
{
    if (!p || !len || len > BOARD_MAX_BYTES || memchr(p, 0, len)) return false;
    json_t *text = json_stringn((const char *)p, len);
    if (!text) return false;
    json_decref(text);
    /* Jansson has already validated UTF-8. Count scalars and apply the same
     * Unicode White_Space rule as Go's TrimSpace without a locale dependency. */
    size_t chars = 0;
    bool nonblank = false;
    for (size_t i = 0; i < len;) {
        if (++chars > BOARD_MAX_CHARS) return false;
        uint32_t cp = p[i++];
        if (cp >= 0x80) {
            cp &= cp < 0xe0 ? 0x1f : cp < 0xf0 ? 0x0f : 0x07;
            while (i < len && (p[i] & 0xc0) == 0x80) cp = (cp << 6) | (p[i++] & 0x3f);
        }
        if (!board_whitespace(cp)) nonblank = true;
    }
    return nonblank;
}

size_t sw_board_post(int fd, uint64_t author, const uint8_t *message, size_t len,
                     uint8_t *out, size_t cap)
{
    if (fd < 0) return sw_error("board unavailable", out, cap);
    if (author > BOARD_MAX_AUTHOR) return sw_error("invalid board author", out, cap);
    if (!board_valid_message(message, len)) return sw_error("invalid board message", out, cap);
    struct board_record record = {.author = (uint16_t)author, .len = (uint16_t)len};
    memcpy(record.data, message, len);

    if (!board_lock(fd, F_WRLCK)) return sw_error("board lock failed", out, cap);
    const char *error = NULL;
    size_t count;
    char reply[32];
    int n = -1;
    if (!board_count(fd, &count)) {
        error = "board read failed";
    } else if (count == BOARD_CAP) {
        error = "board is full";
    } else {
        const uint8_t marker = 1;
        n = snprintf(reply, sizeof(reply), "{\"id\":%zu}", count + 1);
        if (n < 0 || (size_t)n >= sizeof(reply) || (size_t)n >= cap) {
            error = "board reply too large";
        } else if (!board_write_bytes(fd, &record, sizeof(record), board_offset(count)) ||
                   !board_write_bytes(fd, &marker, sizeof(marker), (off_t)count)) {
            error = "board write failed";
        }
    }
    if (!board_lock(fd, F_UNLCK)) return sw_error("board unlock failed", out, cap);
    if (error) return sw_error(error, out, cap);
    return sw_packet(true, reply, (size_t)n, out, cap);
}

static json_t *board_post_json(int fd, size_t index)
{
    struct board_record record;
    if (!board_read_bytes(fd, &record, sizeof(record), board_offset(index)) ||
        record.author > BOARD_MAX_AUTHOR || record.len == 0 || record.len > BOARD_MAX_BYTES)
        return NULL;

    char member[8] = "system";
    if (record.author != 0) snprintf(member, sizeof(member), "w%02u", (unsigned)record.author);
    json_t *text = json_stringn((const char *)record.data, record.len);
    if (!text) return NULL;
    json_t *post = json_pack("{s:I,s:s,s:O}", "id", (json_int_t)(index + 1),
                             "from", member, "message", text);
    json_decref(text);
    return post;
}

struct board_reply {
    uint8_t *out;
    size_t len, cap;
};

static int board_reply_append(const char *s, size_t len, void *arg)
{
    struct board_reply *reply = arg;
    if (len > reply->cap - reply->len) return -1;
    memcpy(reply->out + reply->len, s, len);
    reply->len += len;
    return 0;
}

size_t sw_board_read(int fd, uint64_t after, uint8_t *out, size_t cap)
{
    if (fd < 0) return sw_error("board unavailable", out, cap);
    if (cap == 0) return 0;
    if (!board_lock(fd, F_RDLCK)) return sw_error("board lock failed", out, cap);
    size_t count;
    bool counted = board_count(fd, &count);
    if (!board_lock(fd, F_UNLCK)) return sw_error("board unlock failed", out, cap);
    if (!counted) return sw_error("board read failed", out, cap);

    /* Once published, records never change. Snapshot only the count under
     * lock; neither JSON encoding nor the caller's long poll holds it. */
    size_t start = after < count ? (size_t)after : count;
    size_t end = count - start > BOARD_PAGE ? start + BOARD_PAGE : count;
    json_t *posts = json_array();
    if (!posts) return sw_error("board reply failed", out, cap);
    for (size_t i = start; i < end; i++) {
        json_t *post = board_post_json(fd, i);
        if (!post || json_array_append_new(posts, post) != 0) {
            json_decref(posts);
            return sw_error("board read failed", out, cap);
        }
    }
    json_t *page = json_pack("{s:O,s:b}", "posts", posts, "more", end < count);
    json_decref(posts);
    if (!page) return sw_error("board reply failed", out, cap);
    struct board_reply reply = {.out = out, .len = 1, .cap = cap};
    int rc = json_dump_callback(page, board_reply_append, &reply, JSON_COMPACT);
    json_decref(page);
    if (rc != 0) return sw_error("board reply too large", out, cap);
    out[0] = '+';
    return reply.len;
}
