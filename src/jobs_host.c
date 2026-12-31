#define _GNU_SOURCE
#include <curl/curl.h>
#include <jansson.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <string.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <errno.h>
extern size_t term_profile_yaml(const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *, size_t);
struct buf {
    uint8_t *p;
    size_t n, cap;
};
static size_t receive(char *ptr, size_t size, size_t count, void *data) {
    struct buf *b = data;
    if (!size || count > (b->cap - b->n) / size)
        return 0;
    memcpy(b->p + b->n, ptr, count * size);
    b->n += count * size;
    return size * count;
}
static void sanitize(json_t *obj, size_t depth) {
    if (depth > 64)
        return;
    json_t *item;
    size_t i;
    const char *key;
    json_array_foreach(obj, i, item) sanitize(item, depth + 1);
    if (json_is_object(obj)) {
        json_object_del(obj, "env");
        json_object_del(obj, "environment");
        json_object_foreach(obj, key, item) sanitize(item, depth + 1);
    }
}
static size_t payload(const char *file, const char *raw, uint8_t *out, size_t cap) {
    char *temp = NULL;
    if (!*raw) {
        int fd = *file ? open(file, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK) : 0;
        struct stat st;
        if (fd < 0)
            return 0;
        size_t used = 0;
        ssize_t n = 0;
        if (!fstat(fd, &st) && (*file ? S_ISREG(st.st_mode) : !isatty(fd)) && (temp = malloc(65538))) {
            while (used <= 65536 && (n = read(fd, temp + used, 65537 - used)) > 0)
                used += (size_t)n;
        }
        if (*file)
            close(fd);
        if (!used || used > 65536 || n < 0 || memchr(temp, 0, used)) {
            free(temp);
            return 0;
        }
        temp[used] = 0;
        raw = temp;
    }
    size_t len = strlen(raw), result = 0;
    if (len <= 65536) {
        json_t *j = json_loadb(raw, len, JSON_REJECT_DUPLICATES, NULL);
        if (json_is_object(j))
            result = json_dumpb(j, (char *)out, cap, JSON_COMPACT);
        else if (!j && raw[strspn(raw, " \t\r\n")] != '{') {
            result = term_profile_yaml((const uint8_t *)"agent", 5, (const uint8_t *)raw, len, out, cap);
            if (result && out[0] == '+') {
                result--;
                memmove(out, out + 1, result);
            } else
                result = 0;
        }
        json_decref(j);
    }
    free(temp);
    return result <= cap ? result : 0;
}
static int allowed(const char *base) {
    CURLU *u = curl_url();
    char *host = NULL, *scheme = NULL, *extra = NULL;
    int ok = 0;
    if (!u || curl_url_set(u, CURLUPART_URL, base, CURLU_DISALLOW_USER) ||
        curl_url_get(u, CURLUPART_HOST, &host, 0) || curl_url_get(u, CURLUPART_SCHEME, &scheme, 0))
        goto done;
    if (!curl_url_get(u, CURLUPART_QUERY, &extra, 0) || !curl_url_get(u, CURLUPART_FRAGMENT, &extra, 0))
        goto done;
    ok = !strcmp(scheme, "https") ||
         (!strcmp(scheme, "http") &&
          (!strcmp(host, "127.0.0.1") || !strcmp(host, "localhost") || !strcmp(host, "[::1]")));
done:
    curl_free(extra);
    curl_free(scheme);
    curl_free(host);
    curl_url_cleanup(u);
    return ok;
}
static const char *field(json_t *j, const char *k) { return json_string_value(json_object_get(j, k)); }
// Returns a byte count, 10,000,000 + an HTTP status, or zero on transport failure.
// For a bounded local definition validation reply, return 20,000,000 + byte count.
uint64_t term_jobs_io(uint64_t op, const uint8_t *wire, size_t len, uint8_t *out, size_t cap) {
    json_t *j = json_loadb((const char *)wire, len, JSON_REJECT_DUPLICATES, NULL);
    if (!j)
        return 0;
    uint64_t result = 0;
    const char *body = field(j, "body"), *file = field(j, "file");
    if (op == 0) {
        if (body && file)
            result = payload(file, body, out, cap);
        json_decref(j);
        return result;
    }
    const char *server = field(j, "server"), *token = field(j, "token"), *method = field(j, "method"),
               *path = field(j, "path");
    long ms = json_integer_value(json_object_get(j, "timeout"));
    char *url = NULL, *auth = NULL;
    CURL *curl = NULL;
    struct curl_slist *headers = NULL;
    struct buf buf = {out, 0, cap};
    if (!body || !server || !token || !method || !path || strncmp(path, "/v2/", 4) || !allowed(server) ||
        strpbrk(token, "\r\n") || ms < 1)
        goto done;
    if (asprintf(&url, "%s%s", server, path) < 0)
        goto done;
    if (!(curl = curl_easy_init()))
        goto done;
    if (*token) {
        if (asprintf(&auth, "Authorization: Bearer %s", token) < 0 ||
            !(headers = curl_slist_append(headers, auth)))
            goto done;
    }
    if (*body) {
        struct curl_slist *added = curl_slist_append(headers, "Content-Type: application/json");
        if (!added)
            goto done;
        headers = added;
        curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body);
    }
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_PROTOCOLS_STR, "http,https");
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_CUSTOMREQUEST, method);
    curl_easy_setopt(curl, CURLOPT_PROXY, "");
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, ms);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, receive);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &buf);
    if (curl_easy_perform(curl) != CURLE_OK)
        goto done;
    long status = 0;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    if (status < 200 || status > 299) {
        result = 10000000 + status;
        // Only accept detailed validation failures for local definition mutations.
        // A remote jobs endpoint must not be able to write its error to the terminal.
        const char local[] = "http://127.0.0.1";
        char *peer = NULL;
        if (status == 400 && *body && (!strcmp(method, "POST") || !strcmp(method, "PATCH")) &&
            !strncmp(server, local, sizeof(local) - 1) &&
            strchr(":/", server[sizeof(local) - 1]) && buf.n && buf.n <= 1024 &&
            curl_easy_getinfo(curl, CURLINFO_PRIMARY_IP, &peer) == CURLE_OK && peer &&
            !strcmp(peer, "127.0.0.1"))
            result = 20000000 + buf.n;
        goto done;
    }
    json_t *reply = json_loadb((const char *)out, buf.n, JSON_REJECT_DUPLICATES, NULL);
    if (json_is_object(reply)) {
        sanitize(reply, 0);
        size_t n = json_dumpb(reply, (char *)out, cap, JSON_COMPACT);
        if (n <= cap)
            result = n;
    }
    json_decref(reply);
done:
    curl_easy_cleanup(curl);
    curl_slist_free_all(headers);
    free(auth);
    free(url);
    json_decref(j);
    return result;
}
