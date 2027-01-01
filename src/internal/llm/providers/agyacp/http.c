#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "macos/compat.h"
#include "internal/llm/factory/provider.h"

#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <sys/socket.h>
#include <time.h>

#define HTTP_HEADER_LIMIT (16u * 1024u)
#define HTTP_IO_MS 1000

int acp_http(int fd, const char *token, char **body, size_t *len);
int acp_reply(int fd, const char *json);

static int64_t http_now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0)
        return -1;
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* One absolute I/O budget per operation, not a new timeout per fragment. */
static ssize_t http_io(int fd, char *read_buf, const char *write_buf, size_t n, int64_t deadline) {
    for (;;) {
        int64_t now = http_now();
        if (now < 0 || now >= deadline)
            return -1;
        ssize_t used = read_buf ? recv(fd, read_buf, n, MSG_DONTWAIT)
                                : send(fd, write_buf, n, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (used >= 0)
            return used;
        if (errno == EINTR)
            continue;
        if (errno != EAGAIN && errno != EWOULDBLOCK)
            return -1;
        now = http_now();
        if (now < 0 || now >= deadline)
            return -1;
        struct pollfd p = {.fd = fd, .events = read_buf ? POLLIN : POLLOUT};
        int ready = poll(&p, 1, (int)(deadline - now));
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready <= 0 || !(p.revents & (p.events | POLLHUP)))
            return -1;
    }
}

static bool field_is(const char *field, size_t n, const char *lower) {
    if (n != strlen(lower))
        return false;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = field[i];
        if (c >= 'A' && c <= 'Z')
            c += 'a' - 'A';
        if (c != (unsigned char)lower[i])
            return false;
    }
    return true;
}

static bool field_char(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
           (c && strchr("!#$%&'*+-.^_`|~", c));
}

static bool bearer_matches(const char *value, size_t n, const char *token) {
    static const char prefix[] = "Bearer ";
    const size_t prefix_len = sizeof prefix - 1;
    if (n < prefix_len || n - prefix_len != strlen(token) || memcmp(value, prefix, prefix_len))
        return false;
    unsigned diff = 0;
    for (size_t i = prefix_len; i < n; i++)
        diff |= (unsigned char)value[i] ^ (unsigned char)token[i - prefix_len];
    return diff == 0;
}

static bool http_headers(const char *start, const char *end, const char *token, size_t *length) {
    static const char request[] = "POST /mcp HTTP/1.1\r\n";
    if ((size_t)(end - start) < sizeof request - 1 || memcmp(start, request, sizeof request - 1))
        return false;
    const char *p = start + sizeof request - 1;
    bool authorized = false, have_length = false, have_host = false;
    while (p < end) {
        const char *line_end = memchr(p, '\r', (size_t)(end - p));
        if (!line_end || end - line_end < 2 || line_end[1] != '\n')
            return false;
        if (p == line_end)
            return line_end + 2 == end && authorized && have_length && have_host;

        const char *colon = p;
        while (colon < line_end && field_char(*colon))
            colon++;
        if (colon == p || colon == line_end || *colon != ':')
            return false;
        const char *value = colon + 1, *value_end = line_end;
        for (const char *q = value; q < value_end; q++) {
            unsigned char c = *q;
            if ((c < 0x20 && c != '\t') || c == 0x7f)
                return false;
        }
        while (value < value_end && (*value == ' ' || *value == '\t'))
            value++;
        while (value_end > value && (value_end[-1] == ' ' || value_end[-1] == '\t'))
            value_end--;
        size_t key_len = (size_t)(colon - p), value_len = (size_t)(value_end - value);
        if (field_is(p, key_len, "authorization")) {
            if (authorized || !bearer_matches(value, value_len, token))
                return false;
            authorized = true;
        } else if (field_is(p, key_len, "content-length")) {
            if (have_length || !value_len)
                return false;
            size_t count = 0;
            for (const char *q = value; q < value_end; q++) {
                if (*q < '0' || *q > '9')
                    return false;
                unsigned digit = (unsigned)(*q - '0');
                if (count > (GPT_LIMIT - digit) / 10)
                    return false;
                count = count * 10 + digit;
            }
            if (!count)
                return false;
            *length = count;
            have_length = true;
        } else if (field_is(p, key_len, "host")) {
            if (have_host || !value_len)
                return false;
            have_host = true;
        } else if (field_is(p, key_len, "transfer-encoding") || field_is(p, key_len, "expect")) {
            return false;
        }
        p = line_end + 2;
    }
    return false;
}

/* The caller owns the loopback listener and closes the accepted socket on all paths. */
int acp_http(int fd, const char *token, char **body, size_t *len) {
    if (body)
        *body = NULL;
    if (len)
        *len = 0;
    if (!body || !len || !token || !*token)
        return 0;
    int64_t now = http_now();
    if (now < 0)
        return 0;
    int64_t deadline = now + HTTP_IO_MS;
    char header[HTTP_HEADER_LIMIT];
    size_t used = 0, mark = 0, header_size = 0, length = 0;
    while (!header_size && used < sizeof header) {
        ssize_t got = http_io(fd, header + used, NULL, sizeof header - used, deadline);
        if (got <= 0)
            return 0;
        used += (size_t)got;
        for (; mark + 4 <= used; mark++) {
            if (!memcmp(header + mark, "\r\n\r\n", 4)) {
                header_size = mark + 4;
                break;
            }
        }
    }
    // Streamable MCP clients may probe for a separate GET event stream.
    // This request/response bridge has none. No data leaves via this path.
    if (header_size >= 19 && !memcmp(header, "GET /mcp HTTP/1.1\r\n", 19)) {
        static const char denied[] = "HTTP/1.1 405 Method Not Allowed\r\nAllow: "
                                     "POST\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)send(fd, denied, sizeof denied - 1, MSG_NOSIGNAL);
        return 2;
    }
    if (!header_size || !http_headers(header, header + header_size, token, &length))
        return 0;
    char *payload = malloc(length + 1);
    if (!payload)
        return 0;
    /* Do not interpret bytes after the first framed request as a second request. */
    size_t have = used - header_size;
    if (have > length)
        have = length;
    memcpy(payload, header + header_size, have);
    while (have < length) {
        ssize_t got = http_io(fd, payload + have, NULL, length - have, deadline);
        if (got <= 0)
            goto fail;
        have += (size_t)got;
    }
    payload[length] = '\0';
    if (memchr(payload, '\0', length))
        goto fail;
    json_t *parsed = json_loadb(payload, length, JSON_DECODE_ANY | JSON_REJECT_DUPLICATES, NULL);
    if (!parsed)
        goto fail;
    json_decref(parsed);
    *body = payload;
    *len = length;
    return 1;
fail:
    free(payload);
    return 0;
}

static bool http_write(int fd, const char *data, size_t length, int64_t deadline) {
    while (length) {
        ssize_t sent = http_io(fd, NULL, data, length, deadline);
        if (sent <= 0)
            return false;
        data += (size_t)sent;
        length -= (size_t)sent;
    }
    return true;
}

/* A tool call may wait for an approval. Commit its event stream now, as Go
 * does, so the client does not time out waiting for response headers. */
int acp_hold(int fd) {
    static const char start[] = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                                "Cache-Control: no-cache\r\nConnection: close\r\n\r\n"
                                ": tool execution started\n\n";
    int64_t now = http_now();
    return now >= 0 && http_write(fd, start, sizeof start - 1, now + HTTP_IO_MS);
}

/* The single result of a held call. JSON has no raw newline to escape. */
int acp_event(int fd, const char *json) {
    static const char head[] = "event: message\ndata: ";
    int64_t now = http_now();
    if (now < 0 || strchr(json, '\n'))
        return 0;
    int64_t deadline = now + HTTP_IO_MS;
    return http_write(fd, head, sizeof head - 1, deadline) && http_write(fd, json, strlen(json), deadline) &&
           http_write(fd, "\n\n", 2, deadline);
}

int acp_reply(int fd, const char *json) {
    size_t length = json ? strnlen(json, GPT_LIMIT + 1) : 0;
    if (length > GPT_LIMIT)
        return 0;
    int64_t now = http_now();
    if (now < 0)
        return 0;
    int64_t deadline = now + HTTP_IO_MS;
    char header[128];
    int n = snprintf(header, sizeof header,
                     "HTTP/1.1 %s\r\nContent-Type: application/json\r\n"
                     "Content-Length: %zu\r\nConnection: close\r\n\r\n",
                     length ? "200 OK" : "202 Accepted", length);
    return n > 0 && (size_t)n < sizeof header && http_write(fd, header, (size_t)n, deadline) &&
           http_write(fd, json, length, deadline);
}
