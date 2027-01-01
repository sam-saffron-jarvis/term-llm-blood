#define _GNU_SOURCE
#include "internal/search/search.h"
#include "internal/config/scalar.h"
#include "internal/codemode/code.h"
#include "internal/mcp/mcp.h"
#include <ctype.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <sys/stat.h>

static char *search_snapshot;
static size_t search_snapshot_len;

static char *config_file(const char *path) {
    if (path && *path) return strdup(path);
    const char *dir = getenv("XDG_CONFIG_HOME"), *suffix = "";
    if (!dir || !*dir) { dir = getenv("HOME"); suffix = "/.config"; }
    if (!dir || !*dir) return strdup("");
    char *file;
    if (asprintf(&file,"%s%s/term-llm/config.yaml",dir,suffix) < 0) return NULL;
    struct stat info;
    if (stat(file,&info) != 0 && errno == ENOENT) {
        free(file);
        if (asprintf(&file,"%s%s/term-llm/config.yml",dir,suffix) < 0) return NULL;
    }
    return file;
}

static char *config_snapshot(const char *path, size_t *n) {
    char *file = config_file(path);
    if (!file) return NULL;
    struct stat info;
    if (!*file || (stat(file,&info) != 0 && errno == ENOENT)) { free(file); *n = 0; return strdup(""); }
    const char *data;
    config_scalar_file *source = config_scalar_begin(file,false,&data,n);
    free(file);
    if (!source) return NULL;
    char *result = strndup(data,*n);
    config_scalar_end(source);
    return result;
}

bool search_open(const char *path) {
    search_close();
    search_snapshot = config_snapshot(path,&search_snapshot_len);
    return search_snapshot != NULL;
}

void search_close(void) {
    if (search_snapshot) {
        volatile char *p = search_snapshot;
        for (size_t i = 0; i < search_snapshot_len; ++i) p[i] = 0;
        free(search_snapshot);
    }
    search_snapshot = NULL;
    search_snapshot_len = 0;
}

static char *scalar(const char *data, size_t len, const char *root, const char *group, const char *key) {
    config_scalar_key field = {.part={root, group ? group : key, group ? key : NULL}, .count=group ? 3 : 2};
    config_scalar_site site = {0};
    bool ok = config_scalar_scan(data, len, &field, &site);
    return ok ? strdup(site.depth == field.count ? site.value : "") : NULL;
}

char *search_setting(const char *path, const char *group, const char *key) {
    (void)path;
    return search_snapshot ? scalar(search_snapshot,search_snapshot_len,"search",group,key) : NULL;
}

char *search_options(const char *path, const char *provider, const char **err) {
    size_t len = 0;
    char *snapshot = config_snapshot(path,&len);
    if (!snapshot) return search_error(err,"Invalid search configuration");
    char *fetch = scalar(snapshot,len,"search",NULL,"fetch_provider");
    char *force = scalar(snapshot,len,"search",NULL,"force_external");
    char *native = scalar(snapshot,len,"providers",provider,"use_native_search");
    volatile char *p = snapshot;
    for (size_t i = 0; i < len; ++i) p[i] = 0;
    free(snapshot);
    bool external = (force && !strcasecmp(force,"true")) || (native && !strcasecmp(native,"false"));
    char *reply = strdup(external ? (fetch && !strcmp(fetch,"none") ? "external-no-fetch" : "external") :
                        (fetch && !strcmp(fetch,"none") ? "no-fetch" : "default"));
    free(fetch); free(force); free(native);
    return reply;
}

char *search_trim(char *value) {
    size_t start = 0, end = strlen(value);
    while (start < end && isspace((unsigned char)value[start])) ++start;
    while (start < end && isspace((unsigned char)value[end - 1])) --end;
    memmove(value, value + start, end - start);
    value[end - start] = 0;
    return value;
}

char *search_error(const char **err, const char *format, ...) {
    static _Thread_local char message[8704];
    va_list ap;
    va_start(ap, format);
    vsnprintf(message, sizeof(message), format, ap);
    va_end(ap);
    *err = message;
    return NULL;
}

const char *search_text(json_t *obj, const char *key) {
    json_t *value = json_object_get(obj, key);
    const char *text = json_string_value(value);
    return text && strlen(text) == json_string_length(value) ? text : "";
}

char *search_root(const char *raw, const char *fallback, const char **err) {
    if (!raw) return search_error(err, "Invalid search configuration");
    char *value = mp_expand(raw, err);
    if (!value) return NULL;
    search_trim(value);
    if (!*value && !*raw) { free(value); value = strdup(fallback); }
    if (!value) return search_error(err, "out of memory");
    if (!*value) { free(value); return search_error(err, "resolved to an empty endpoint"); }
    CURLU *url = curl_url();
    char *host = NULL;
    bool ok = url && (!strncmp(value, "http://", 7) || !strncmp(value, "https://", 8)) &&
        !strpbrk(value, "?#\r\n\t ") && !curl_url_set(url, CURLUPART_URL, value, CURLU_DISALLOW_USER) &&
        !curl_url_get(url, CURLUPART_HOST, &host, 0) && *host;
    curl_free(host);
    curl_url_cleanup(url);
    if (!ok) { free(value); return search_error(err, "must be an HTTP(S) API root without credentials, query or fragment"); }
    size_t n = strlen(value);
    while (value[n-1] == '/') value[--n] = 0;
    return value;
}

struct transfer {
    struct search_response *out;
    CURL *curl;
    size_t capacity, cap, error_cap;
};

static size_t write_body(char *bytes, size_t width, size_t count, void *arg) {
    struct transfer *t = arg;
    struct search_response *out = t->out;
    long status = 0;
    curl_easy_getinfo(t->curl, CURLINFO_RESPONSE_CODE, &status);
    size_t cap = status == 200 ? t->cap : t->error_cap;
    size_t n = width * count;
    size_t remaining = out->size < cap ? cap - out->size : 0;
    size_t keep = n < remaining ? n : remaining;
    if (out->size + keep + 1 > t->capacity) {
        size_t capacity = t->capacity ? t->capacity * 2 : 512;
        if (capacity < out->size + keep + 1) capacity = out->size + keep + 1;
        char *next = realloc(out->body, capacity);
        if (!next) return 0;
        out->body = next;
        t->capacity = capacity;
    }
    memcpy(out->body + out->size, bytes, keep);
    out->size += keep;
    out->body[out->size] = 0;
    if (keep != n) out->stopped = true;
    return keep == n ? n : 0;
}

static int cancelled(void *data, curl_off_t dltotal, curl_off_t dlnow, curl_off_t ultotal, curl_off_t ulnow) {
    (void)data; (void)dltotal; (void)dlnow; (void)ultotal; (void)ulnow;
    return cm_local_stop() || mp_cancelled();
}

CURLcode search_http(CURL *curl, const char *url, const char *payload,
                     struct curl_slist *headers, unsigned seconds,
                     bool redirects, size_t cap, size_t error_cap, struct search_response *out) {
    struct transfer transfer = {.curl=curl, .out=out, .cap=cap, .error_cap=error_cap};
    if (!curl) return CURLE_FAILED_INIT;
#define SET(opt, val) do { CURLcode rc = curl_easy_setopt(curl, CURLOPT_##opt, val); if (rc) return rc; } while (0)
    SET(URL, url);
    SET(PROTOCOLS_STR, "http,https");
    SET(REDIR_PROTOCOLS_STR, "http,https");
    SET(FOLLOWLOCATION, redirects ? 1L : 0L);
    SET(MAXREDIRS, 10L);
    SET(NOSIGNAL, 1L);
    SET(NOPROGRESS, 0L);
    SET(XFERINFOFUNCTION, cancelled);
    SET(TIMEOUT, (long)seconds);
    SET(ACCEPT_ENCODING, "");
    SET(USERAGENT, "Go-http-client/1.1");
    SET(HTTPHEADER, headers);
    SET(WRITEFUNCTION, write_body);
    SET(WRITEDATA, &transfer);
    if (payload) SET(POSTFIELDS, payload);
#undef SET
    if (cm_local_stop() || mp_cancelled()) return CURLE_ABORTED_BY_CALLBACK;
    CURLcode result = curl_easy_perform(curl);
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &out->status);
    return result;
}

// Match Go's bufio.ReadRune: replace malformed UTF-8 one byte at a time.
char *search_reader_text(const char *body, size_t size, bool stopped) {
    static const char suffix[] = "\n\n[Content truncated at 50,000 characters]";
    char *result = malloc(4 * SEARCH_READER_LIMIT + sizeof(suffix));
    if (!result) return NULL;
    size_t i = 0, n = 0;
    for (unsigned chars = 0; chars < SEARCH_READER_LIMIT && i < size; ++chars) {
        const unsigned char *p = (const unsigned char *)body + i;
        size_t w = p[0] < 0x80 ? 1 : p[0] >= 0xc2 && p[0] <= 0xdf ? 2 : p[0] >= 0xe0 && p[0] <= 0xef ? 3 : p[0] >= 0xf0 && p[0] <= 0xf4 ? 4 : 0;
        if (w > size - i) w = 0;
        for (size_t k = 1; k < w; ++k) if ((p[k] & 0xc0) != 0x80) w = 0;
        if (w >= 3 && ((p[0] == 0xe0 && p[1] < 0xa0) || (p[0] == 0xed && p[1] >= 0xa0) ||
                       (p[0] == 0xf0 && p[1] < 0x90) || (p[0] == 0xf4 && p[1] >= 0x90))) w = 0;
        if (w && *p) { memcpy(result+n, p, w); n += w; i += w; }
        else { memcpy(result+n, "\xef\xbf\xbd", 3); n += 3; ++i; }
    }
    if (i < size || stopped) memcpy(result+n, suffix, sizeof(suffix));
    else result[n] = 0;
    return result;
}
