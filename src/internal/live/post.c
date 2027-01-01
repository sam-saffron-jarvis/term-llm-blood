#define _GNU_SOURCE
#include "internal/live/voice.h"
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
extern size_t term_profile_yaml(const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *,
                                size_t);
json_t *lv_cfg;
int lv_page_enabled(void) { return lv_cfg != NULL; }
void lv_load(const char *path) {
    if (!path || !*path || lv_cfg)
        return;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        return;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_uid != geteuid() || (st.st_mode & 022) ||
        st.st_size < 1 || st.st_size > 1048576) {
        close(fd);
        return;
    }
    uint8_t *raw = malloc(st.st_size), *out = malloc(2097152);
    ssize_t n = raw ? read(fd, raw, st.st_size) : -1;
    close(fd);
    if (out && n == st.st_size) {
        size_t z = term_profile_yaml((const uint8_t *)"agent", 5, raw, n, out, 2097152);
        if (z > 1 && z <= 2097152 && out[0] == '+') {
            json_t *cfg = json_loadb((char *)out + 1, z - 1, JSON_REJECT_DUPLICATES, NULL);
            if (json_is_object(cfg) && !json_object_get(cfg, "proxy"))
                lv_cfg = lv_settings(json_object_get(cfg, "live"));
            json_decref(cfg);
        }
    }
    free(raw);
    free(out);
}
struct answer {
    size_t n;
    char data[262145];
};
static size_t store(char *p, size_t u, size_t n, void *a) {
    struct answer *b = a;
    if (!u || n > (262144 - b->n) / u)
        return 0;
    size_t len = u * n;
    if (memchr(p, 0, len))
        return 0;
    memcpy(b->data + b->n, p, len);
    b->n += len;
    b->data[b->n] = 0;
    return len;
}
char *lv_post(json_t *cfg, const char *sdp) {
    CURL *c = curl_easy_init();
    curl_mime *mime = NULL;
    struct curl_slist *headers = NULL, *tmp = NULL;
    char *body = NULL, *answer = NULL, *auth = NULL, *url = NULL;
    struct answer *data = calloc(1, sizeof(*data));
    int rt = json_is_true(json_object_get(cfg, "realtime"));
    long status = 0;
    if (!data || !c ||
        asprintf(&url, "%s/%s", js_text(cfg, "base_url"), rt ? "realtime/calls" : "live/sessions") <
            0 ||
        asprintf(&auth, "Authorization: Bearer %s", js_text(cfg, "api_key")) < 0)
        goto out;
#define OPT(k, v)                                                                                  \
    if (curl_easy_setopt(c, CURLOPT_##k, v) != CURLE_OK)                                           \
    goto out
#define HDR(v)                                                                                     \
    do {                                                                                           \
        tmp = curl_slist_append(headers, v);                                                       \
        if (!tmp)                                                                                  \
            goto out;                                                                              \
        headers = tmp;                                                                             \
    } while (0)
    HDR(auth);
    HDR("Expect:");
    OPT(URL, url);
    OPT(PROXY, "");
    OPT(FOLLOWLOCATION, 0L);
    OPT(PROTOCOLS_STR, "http,https");
    OPT(NOSIGNAL, 1L);
    OPT(CONNECTTIMEOUT, 5L);
    OPT(TIMEOUT, 18L);
    OPT(WRITEFUNCTION, store);
    OPT(WRITEDATA, data);
    if (rt) {
        if (!lv_mime(c, &mime, cfg, sdp))
            goto out;
        OPT(MIMEPOST, mime);
    } else {
        json_t *request = lv_payload(cfg, sdp);
        body = request ? json_dumps(request, JSON_COMPACT) : NULL;
        json_decref(request);
        if (!body)
            goto out;
        HDR("Content-Type: application/json");
        OPT(POSTFIELDS, body);
    }
    OPT(HTTPHEADER, headers);
    if (curl_easy_perform(c) != CURLE_OK ||
        curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK || status < 200 ||
        status >= 300)
        goto out;
    if (rt) {
        if (lv_sdp(data->data))
            answer = strdup(data->data);
    } else {
        json_t *resp = json_loadb(data->data, data->n, JSON_REJECT_DUPLICATES, NULL);
        if (resp)
            answer = lv_answer(resp);
        json_decref(resp);
    }
out:
    curl_easy_cleanup(c);
    curl_mime_free(mime);
    curl_slist_free_all(headers);
    free(data);
    free(body);
    free(auth);
    free(url);
    return answer;
}
