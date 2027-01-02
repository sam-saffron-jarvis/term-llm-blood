#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/swarm/native.h"

#include <errno.h>
#include <fcntl.h>
#include <jansson.h>
#include <stdbool.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <sys/mman.h>
#include <unistd.h>

enum {
    BOARD_CAP = 1024,
    BOARD_PAGE = 40,
    BOARD_MAX_AUTHOR = 128,
    BOARD_PARENT = BOARD_MAX_AUTHOR + 1,
    BOARD_MASK = BOARD_MAX_AUTHOR / 8,
    BOARD_BATCH = 20,
    BOARD_DELIVERIES = 50,
    BOARD_MAX_CHARS = 1000,
    BOARD_MAX_BYTES = 4000,
};

struct board_record {
    uint16_t author, len;
    int64_t created_at;
    uint8_t recipients[BOARD_MASK];
    char to[BOARD_MAX_AUTHOR * 33 + 1]; // NUL-separated names, empty for worker posts.
    uint8_t data[BOARD_MAX_BYTES];
};

/* The header is a unary count: each published record has a one-byte marker.
 * A writer killed during a short record write leaves the count unchanged. A
 * later writer overwrites that entire slot before publishing it in turn. */
struct board_inbox {
    uint16_t through, deliveries;
    bool open, finished;
    uint8_t read[BOARD_CAP / 8];
};

struct board_roster {
    uint16_t count;
    bool posting;
    char names[BOARD_MAX_AUTHOR][33];
};

static off_t inbox_offset(size_t member)
{
    return (off_t)(BOARD_CAP + sizeof(struct board_roster) + member * sizeof(struct board_inbox));
}

static off_t board_offset(size_t index)
{
    return inbox_offset(BOARD_MAX_AUTHOR) + (off_t)(index * sizeof(struct board_record));
}

// Custom tools use the same anonymous descriptor, but distinct byte ranges.
// Source bindings are written once before launch. State is double-buffered;
// even if a worker dies mid-write, the published slot is never torn.
enum { JS_BINDINGS_CAP = 240 * 1024, JS_STATE_CAP = 64 * 1024 };
static off_t js_base(void) { return board_offset(BOARD_CAP); }
static off_t js_state(void) { return js_base() + sizeof(uint32_t) + JS_BINDINGS_CAP; }
static off_t js_slot(uint8_t slot) { return js_state() + 1 + slot * (sizeof(uint32_t) + JS_STATE_CAP); }

int sw_board_create(void)
{
    int fd = memfd_create("term-swarm-board", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0) return -1;
    if (ftruncate(fd, js_slot(2)) < 0 ||
        fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static bool board_lock(int fd, short type)
{
    struct flock lock = {.l_type = type, .l_whence = SEEK_SET, .l_len = js_base()};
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

/* POSIX record locks only serialize different processes. Also serialize
 * threads in the host, since independent child lifecycles may share a board. */
static pthread_mutex_t board_mutex = PTHREAD_MUTEX_INITIALIZER;

static bool board_begin(int fd, short type)
{
    if (pthread_mutex_lock(&board_mutex) != 0) return false;
    if (board_lock(fd, type)) return true;
    pthread_mutex_unlock(&board_mutex);
    return false;
}

static bool board_end(int fd)
{
    bool ok = board_lock(fd, F_UNLCK);
    pthread_mutex_unlock(&board_mutex);
    return ok;
}

static bool board_count(int fd, size_t *count, size_t *workers)
{
    uint8_t markers[BOARD_CAP];
    if (!board_read_bytes(fd, markers, sizeof(markers), 0)) return false;
    const uint8_t *end = memchr(markers, 0, sizeof(markers));
    *count = end ? (size_t)(end - markers) : BOARD_CAP;
    if (workers) {
        *workers = 0;
        for (size_t i = 0; i < *count; i++) *workers += markers[i] > 1 && markers[i] != BOARD_PARENT + 1;
    }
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
    if (!p || !len || len > BOARD_MAX_BYTES) return false;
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

static bool bit_has(const uint8_t *bits, size_t i) { return (bits[i / 8] & (1u << (i % 8))) != 0; }
static void bit_add(uint8_t *bits, size_t i) { bits[i / 8] |= 1u << (i % 8); }

static size_t reply_json(json_t *value, uint8_t *out, size_t cap);

static int64_t board_now(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_REALTIME, &now) != 0) return 0;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static bool get_roster(int fd, struct board_roster *roster)
{
    return board_read_bytes(fd, roster, sizeof(*roster), BOARD_CAP) && roster->count <= BOARD_MAX_AUTHOR;
}

static const char *member_name(const struct board_roster *roster, unsigned author, char fallback[8])
{
    if (author == 0) return "system";
    if (author == BOARD_PARENT) return "parent";
    if (author <= roster->count) return roster->names[author - 1];
    snprintf(fallback, 8, "w%02u", author);
    return fallback;
}

static size_t board_roster(int fd, const uint8_t *data, size_t len, bool posting, uint8_t *out, size_t cap)
{
    struct board_roster roster = {.posting = posting};
    if (len) {
        json_t *names = json_loadb((const char *)data, len, 0, NULL);
        roster.count = (uint16_t)json_array_size(names);
        bool ok = json_is_array(names) && json_array_size(names) <= BOARD_MAX_AUTHOR;
        for (size_t i = 0; ok && i < roster.count; i++) {
            const char *name = json_string_value(json_array_get(names, i));
            if (!name || !*name || strlen(name) >= sizeof(roster.names[i])) ok = false;
            else strcpy(roster.names[i], name);
        }
        json_decref(names);
        if (!ok || !board_write_bytes(fd, &roster, sizeof(roster), BOARD_CAP))
            return sw_error("invalid swarm board roster", out, cap);
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (!get_roster(fd, &roster)) return sw_error("cannot read swarm board roster", out, cap);
    json_t *names = json_array();
    for (size_t i = 0; names && i < roster.count; i++) json_array_append_new(names, json_string(roster.names[i]));
    return reply_json(names, out, cap);
}

static size_t board_append(int fd, uint64_t author, const uint8_t *message, size_t len,
                           json_t *targets, json_t *to, uint8_t *out, size_t cap)
{
    if (fd < 0) return sw_error("board unavailable", out, cap);
    if (author > BOARD_PARENT) return sw_error("invalid board author", out, cap);
    if (!board_valid_message(message, len)) return sw_error("invalid board message", out, cap);
    struct board_record record = {.author = (uint16_t)author, .len = (uint16_t)len};
    memcpy(record.data, message, len);
    record.created_at = board_now();
    size_t pos = 0;
    for (size_t i = 0; i < json_array_size(to); i++) {
        const char *name = json_string_value(json_array_get(to, i));
        if (!name || strlen(name) + 1 >= sizeof(record.to) - pos)
            return sw_error("invalid swarm board recipients", out, cap);
        strcpy(record.to + pos, name);
        pos += strlen(name) + 1;
    }

    if (!board_begin(fd, F_WRLCK)) return sw_error("board lock failed", out, cap);
    const char *error = NULL;
    size_t count;
    struct board_roster roster;
    json_t *delivery = json_object();
    if (!delivery || !board_count(fd, &count, NULL) || !get_roster(fd, &roster)) error = "board read failed";
    else if (count == BOARD_CAP) error = "board is full";
    for (size_t i = 0; !error && roster.posting && i < json_array_size(targets); i++) {
        json_int_t member = json_integer_value(json_array_get(targets, i));
        if (member < 1 || member > roster.count) { error = "invalid swarm board recipient"; break; }
        if ((uint64_t)member == author) continue;
        struct board_inbox inbox;
        if (!board_read_bytes(fd, &inbox, sizeof(inbox), inbox_offset((size_t)member - 1))) {
            error = "board read failed"; break;
        }
        const char *state = "queued";
        if (inbox.finished) state = "finished";
        else if (author != BOARD_PARENT && inbox.deliveries >= BOARD_DELIVERIES) state = "limit_reached";
        else bit_add(record.recipients, (size_t)member - 1);
        if (json_object_set_new(delivery, roster.names[member - 1], json_string(state)) != 0)
            error = "board reply failed";
    }
    json_t *result = NULL;
    if (!error) {
        const uint8_t marker = (uint8_t)(author + 1);
        result = json_pack("{s:I}", "id", (json_int_t)(count + 1));
        if (!result || ((author == BOARD_PARENT || json_object_size(delivery)) && json_object_set(result, "delivery", delivery) != 0))
            error = "board reply failed";
        else if (!board_write_bytes(fd, &record, sizeof(record), board_offset(count)) ||
                 !board_write_bytes(fd, &marker, sizeof(marker), (off_t)count)) error = "board write failed";
    }
    json_decref(delivery);
    if (!board_end(fd)) error = "board unlock failed";
    if (!error) return reply_json(result, out, cap);
    json_decref(result);
    return sw_error(error, out, cap);
}

size_t sw_board_post(int fd, uint64_t author, const uint8_t *message, size_t len,
                     uint8_t *out, size_t cap)
{
    if (author > BOARD_MAX_AUTHOR) return sw_error("invalid board author", out, cap);
    return board_append(fd, author, message, len, NULL, NULL, out, cap);
}

static size_t board_addressed(int fd, uint64_t author, const uint8_t *data, size_t len, uint8_t *out, size_t cap)
{
    json_t *input = json_loadb((const char *)data, len, JSON_ALLOW_NUL, NULL);
    json_t *text = json_object_get(input, "message");
    size_t n = board_append(fd, author, (const uint8_t *)json_string_value(text), json_string_length(text),
                            json_object_get(input, "targets"), json_object_get(input, "to"), out, cap);
    json_decref(input);
    return n;
}

static json_t *board_post_json(const struct board_roster *roster, const struct board_record *record,
                               size_t index, bool activity)
{
    if (record->author > BOARD_PARENT || record->len == 0 || record->len > BOARD_MAX_BYTES) return NULL;
    char fallback[8];
    json_t *text = json_stringn((const char *)record->data, record->len);
    if (!text) return NULL;
    json_t *post = json_pack("{s:I,s:s,s:o}", "id", (json_int_t)(index + 1),
                             "from", member_name(roster, record->author, fallback), "message", text);
    if (post && activity) json_object_set_new(post, "created_at", json_integer(record->created_at));
    if (post && record->author == BOARD_PARENT) {
        json_t *to = json_array();
        for (const char *name = record->to; *name; name += strlen(name) + 1)
            json_array_append_new(to, json_string(name));
        json_object_set_new(post, "to", to);
    }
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

static size_t reply_json(json_t *value, uint8_t *out, size_t cap)
{
    if (!value) return sw_error("board reply failed", out, cap);
    struct board_reply reply = {.out = out, .len = 1, .cap = cap};
    int rc = json_dump_callback(value, board_reply_append, &reply, JSON_COMPACT | JSON_ENCODE_ANY);
    json_decref(value);
    if (rc != 0) return sw_error("board reply too large", out, cap);
    out[0] = '+';
    return reply.len;
}

static size_t board_page(int fd, uint64_t after, size_t member, bool activity, uint8_t *out, size_t cap)
{
    if (fd < 0 || member > BOARD_MAX_AUTHOR) return sw_error("board unavailable", out, cap);
    if (!board_begin(fd, member ? F_WRLCK : F_RDLCK)) return sw_error("board lock failed", out, cap);
    size_t count = 0;
    struct board_roster roster;
    struct board_inbox inbox;
    off_t offset = member ? inbox_offset(member - 1) : 0;
    bool ok = board_count(fd, &count, NULL) && get_roster(fd, &roster);
    if (ok && member) ok = board_read_bytes(fd, &inbox, sizeof(inbox), offset);
    size_t start = after < count ? (size_t)after : count;
    size_t i = start;
    json_t *posts = json_array();
    for (; ok && i < count && json_array_size(posts) < BOARD_PAGE; i++) {
        struct board_record record;
        if (!board_read_bytes(fd, &record, sizeof(record), board_offset(i))) { ok = false; break; }
        if (activity && !record.author) continue;
        json_t *post = board_post_json(&roster, &record, i, activity);
        ok = post && json_array_append_new(posts, post) == 0;
        if (member && record.author != BOARD_PARENT) bit_add(inbox.read, i);
    }
    bool more = i < count;
    if (ok && activity && more) {
        more = false;
        for (; i < count; i++) {
            uint8_t marker;
            if (!(ok = board_read_bytes(fd, &marker, 1, (off_t)i))) break;
            if (marker != 1) { more = true; break; }
        }
    }
    if (ok && member && start < count) ok = board_write_bytes(fd, &inbox, sizeof(inbox), offset);
    if (!board_end(fd)) ok = false;
    if (!ok) { json_decref(posts); return sw_error("board read failed", out, cap); }
    return reply_json(json_pack("{s:o,s:b}", "posts", posts, "more", more), out, cap);
}

// Claim pending posts at a request boundary. Parent messages have their own
// slots and cannot consume the peer limit. Reads and claims share the board lock.
static size_t board_take(int fd, size_t member, char mode, uint8_t *out, size_t cap)
{
    if (!member || member > BOARD_MAX_AUTHOR) return sw_error("invalid swarm board author", out, cap);
    if (!board_begin(fd, F_WRLCK)) return sw_error("board lock failed", out, cap);
    struct board_roster roster;
    struct board_inbox inbox;
    off_t offset = inbox_offset(member - 1);
    size_t count = 0, peers = 0, first = 0;
    bool ok = get_roster(fd, &roster) && board_read_bytes(fd, &inbox, sizeof(inbox), offset);
    json_t *posts = json_array();
    if (ok && roster.posting && member <= roster.count && !inbox.finished) {
        if (mode == 'F') inbox.finished = true;
        else if ((ok = board_count(fd, &count, NULL))) {
            size_t peer_ids[BOARD_BATCH], n = 0;
            size_t parent_ids[BOARD_CAP], parents = 0;
            for (size_t i = inbox.through; ok && i < count; i++) {
                struct board_record record;
                ok = board_read_bytes(fd, &record, sizeof(record), board_offset(i));
                if (!ok || !bit_has(record.recipients, member - 1)) continue;
                if (record.author == BOARD_PARENT) parent_ids[parents++] = i;
                else if (!bit_has(inbox.read, i)) {
                    if (!peers++) first = i;
                    peer_ids[n++ % BOARD_BATCH] = i;
                }
            }
            // Queue order uses the first peer post; a member just attaching
            // receives all waiting parent instructions ahead of the peer batch.
            size_t j = 0;
            bool batch = peers == 0;
            while (ok && (!batch || j < parents)) {
                bool peer_next = !batch && (j == parents || (inbox.open && first < parent_ids[j]));
                if (peer_next) {
                    for (size_t k = peers > BOARD_BATCH ? peers - BOARD_BATCH : 0; ok && k < peers; k++) {
                        struct board_record record;
                        size_t i = peer_ids[k % BOARD_BATCH];
                        ok = board_read_bytes(fd, &record, sizeof(record), board_offset(i));
                        json_t *post = ok ? board_post_json(&roster, &record, i, false) : NULL;
                        ok = post && json_array_append_new(posts, post) == 0;
                    }
                    batch = true;
                } else {
                    struct board_record record;
                    size_t i = parent_ids[j++];
                    ok = board_read_bytes(fd, &record, sizeof(record), board_offset(i));
                    json_t *post = ok ? board_post_json(&roster, &record, i, false) : NULL;
                    ok = post && json_array_append_new(posts, post) == 0;
                }
            }
            if (peers) inbox.deliveries++;
            inbox.through = (uint16_t)count;
            if (mode == 'T' && !json_array_size(posts)) inbox.finished = true;
            inbox.open = true;
        }
        if (ok) ok = board_write_bytes(fd, &inbox, sizeof(inbox), offset);
    }
    if (!board_end(fd)) ok = false;
    if (!ok) { json_decref(posts); return sw_error("board inbox failed", out, cap); }
    return reply_json(json_pack("{s:o,s:I,s:I}", "posts", posts, "first", (json_int_t)first,
                                "skipped", (json_int_t)(peers > BOARD_BATCH ? peers - BOARD_BATCH : 0)), out, cap);
}

static size_t js_read(int fd, off_t offset, size_t limit, uint8_t *out, size_t cap) {
    uint32_t len;
    if (!board_read_bytes(fd, &len, sizeof len, offset) || len > limit || len >= cap)
        return sw_error("invalid swarm JavaScript data", out, cap);
    if (!board_read_bytes(fd, out + 1, len, offset + sizeof len))
        return sw_error("cannot read swarm JavaScript data", out, cap);
    out[0] = '+';
    return len + 1;
}

static bool js_write(int fd, off_t offset, const uint8_t *payload, size_t len) {
    uint32_t count = (uint32_t)len;
    return board_write_bytes(fd, payload, len, offset + sizeof count) &&
           board_write_bytes(fd, &count, sizeof count, offset);
}

static size_t js_lock(int fd, bool release, uint8_t *out, size_t cap) {
    struct flock lock = { .l_type = release ? F_UNLCK : F_WRLCK, .l_whence = SEEK_SET,
                          .l_start = js_state(), .l_len = 1 };
    // Each member is a separate process and calls tools serially. F_SETLK
    // avoids holding a thread indefinitely when a waiting member is cancelled.
    if (fcntl(fd, F_SETLK, &lock) == 0) return sw_packet(true, "ready", 5, out, cap);
    if (!release && (errno == EAGAIN || errno == EACCES || errno == EINTR))
        return sw_packet(true, "busy", 4, out, cap);
    return sw_error("swarm JavaScript state lock failed", out, cap);
}

/* Trusted host binding. The FD and author come from launch context, not the
 * tool call. The command's private worker still uses its stricter native gate. */
uint64_t term_swarm_board(const uint8_t *op, size_t op_len, int32_t fd,
                          const uint8_t *payload, size_t len, uint64_t value,
                          uint8_t *out, size_t cap)
{
    bool empty = len == 0 && value == 0;
    if (!out || cap == 0) return 0;
    if (op_len == 1 && *op == 'o' && empty && fd == -1) {
        int fresh = sw_board_create();
        if (fresh < 0) return sw_error("cannot create swarm board", out, cap);
        char number[32];
        int n = snprintf(number, sizeof(number), "%d", fresh);
        size_t written = n > 0 && n < (int)sizeof(number) ? sw_packet(true, number, (size_t)n, out, cap) : 0;
        if (!written) close(fresh);
        return written;
    }
    if (fd < 0 || op_len != 1) return sw_error("board unavailable", out, cap);
    switch (*op) {
        case 'I':
            if (value || len == 0 || len > JS_BINDINGS_CAP) break;
            if (!js_write(fd, js_base(), payload, len)) return sw_error("cannot publish swarm source bindings", out, cap);
            return sw_packet(true, NULL, 0, out, cap);
        case 'i':
            if (!empty) break;
            return js_read(fd, js_base(), JS_BINDINGS_CAP, out, cap);
        case 'L':
        case 'U':
            if (!empty) break;
            return js_lock(fd, *op == 'U', out, cap);
        case 'S':
        case 'W': {
            if (value || (*op == 'S' ? len != 0 : len == 0 || len > JS_STATE_CAP)) break;
            uint8_t slot;
            if (!board_read_bytes(fd, &slot, sizeof slot, js_state()) || slot > 1)
                return sw_error("invalid swarm JavaScript state slot", out, cap);
            if (*op == 'S') return js_read(fd, js_slot(slot), JS_STATE_CAP, out, cap);
            slot = 1 - slot;
            if (!js_write(fd, js_slot(slot), payload, len) ||
                !board_write_bytes(fd, &slot, sizeof slot, js_state()))
                return sw_error("cannot commit swarm JavaScript state", out, cap);
            return sw_packet(true, NULL, 0, out, cap);
        }
        case 'c':
            if (!empty) break;
            if (close(fd) != 0) return sw_error("cannot close swarm board", out, cap);
            return sw_packet(true, NULL, 0, out, cap);
        case 'D': if (empty) return reply_json(json_integer(board_now()), out, cap); break;
        case 'p':
            return sw_board_post(fd, value, payload, len, out, cap);
        case 'y': return board_roster(fd, payload, len, value != 0, out, cap);
        case 'P': return board_addressed(fd, value, payload, len, out, cap);
        case 'r': {
            size_t member = 0;
            if (len > 3) break;
            for (size_t i = 0; i < len; i++) {
                if (payload[i] < '0' || payload[i] > '9') return sw_error("invalid board reader", out, cap);
                member = member * 10 + (size_t)(payload[i] - '0');
            }
            return board_page(fd, value, member, false, out, cap);
        }
        case 'a': if (!len) return board_page(fd, value, 0, true, out, cap); break;
        case 't': case 'T': case 'F':
            if (!len) return board_take(fd, value, *op, out, cap);
            break;
        case 'A': case 'n': {
            if (!empty) break;
            if (!board_begin(fd, F_RDLCK)) return sw_error("board lock failed", out, cap);
            size_t count, workers;
            bool counted = board_count(fd, &count, &workers);
            if (counted && *op == 'A') {
                uint8_t markers[BOARD_CAP];
                counted = board_read_bytes(fd, markers, count, 0);
                workers = 0;
                for (size_t i = 0; counted && i < count; i++) workers += markers[i] != 1;
            }
            if (!board_end(fd)) return sw_error("board unlock failed", out, cap);
            if (!counted) return sw_error("board read failed", out, cap);
            char number[32];
            int n = snprintf(number, sizeof(number), "%zu", workers);
            if (n < 0 || n >= (int)sizeof(number)) return sw_error("board reply failed", out, cap);
            return sw_packet(true, number, (size_t)n, out, cap);
        }
    }
    return sw_error("invalid swarm board operation", out, cap);
}
