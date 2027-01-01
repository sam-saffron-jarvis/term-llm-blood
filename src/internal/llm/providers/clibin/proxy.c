#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/llm/providers/clibin/claude.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <openssl/evp.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

extern int native_proxy_meta(json_t *, const char *, const char *const *, int);

enum { SETTINGS_MAX = 1 << 20 };

static const char *val(const json_t *doc, const char *name) {
    json_t *v = json_object_get(doc, name);
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : "";
}

void claude_proxy_free(struct claude_proxy *p) {
    char *secrets[] = {p->connect, p->placeholder};
    for (int i = 0; i < 2; i++)
        if (secrets[i])
            explicit_bzero(secrets[i], strlen(secrets[i]));
    free(p->connect);
    free(p->placeholder);
    free(p->ca);
    free(p->state);
    free(p->scopes);
    memset(p, 0, sizeof *p);
}

static int token_valid(const char *s) {
    if (strlen(s) < 16 || !strncmp(s, "sk-ant-", 7) || !strncmp(s, "admin_", 6) || !strncmp(s, "sk-tlpadm-", 10))
        return 0;
    for (; *s; ++s)
        if (*s <= ' ' || *s > '~' || *s == ':')
            return 0;
    return 1;
}

static int placeholder_valid(const char *s) {
    static const char prefix[] = "sk-ant-oat01-tlv2-";
    size_t n = sizeof prefix - 1, len = strlen(s);
    return len > n && len <= 512 && !strncmp(s, prefix, n) &&
           strspn(s + n, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == len - n;
}

static int scopes_valid(const char *s) {
    for (size_t i = 0; s[i]; i++)
        if (s[i] == ' ' ? !i || !s[i + 1] || s[i + 1] == ' '
                        : s[i] < '!' || s[i] > '~' || s[i] == '"' || s[i] == '\\')
            return 0;
    return 1;
}

static int make_dirs(char *path) {
    for (char *p = path + 1;; ++p) {
        if (*p && *p != '/')
            continue;
        char end = *p;
        *p = 0;
        int failed = mkdir(path, 0700) && errno != EEXIST;
        *p = end;
        if (failed)
            return 0;
        if (!end)
            break;
    }
    struct stat st;
    return !lstat(path, &st) && S_ISDIR(st.st_mode) && st.st_uid == geteuid() && !(st.st_mode & 077);
}

/* 1 with *data (possibly empty) for a private regular file, 0 if absent, -1 otherwise. */
static int read_private(const char *path, char **data, size_t *len) {
    *data = NULL;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0)
        return errno == ENOENT ? 0 : -1;
    struct stat st;
    int ok = -1;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == geteuid() && st.st_size <= SETTINGS_MAX &&
        (*data = malloc((size_t)st.st_size + 1))) {
        ssize_t n = read(fd, *data, (size_t)st.st_size);
        if (n == st.st_size) {
            (*data)[n] = 0;
            *len = (size_t)n;
            ok = fchmod(fd, 0600) ? -1 : 1;
        }
    }
    close(fd);
    if (ok < 0) {
        free(*data);
        *data = NULL;
    }
    return ok;
}

static int replace_private(const char *path, const char *data, size_t len) {
    char temp[PATH_MAX];
    if (snprintf(temp, sizeof temp, "%s.XXXXXX", path) >= (int)sizeof temp)
        return 0;
    int fd = mkostemp(temp, O_CLOEXEC);
    if (fd < 0)
        return 0;
    int ok = !fchmod(fd, 0600);
    while (ok && len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR)
            continue;
        ok = n > 0;
        if (ok) {
            data += n;
            len -= (size_t)n;
        }
    }
    ok = !close(fd) && ok && !rename(temp, path);
    if (!ok)
        unlink(temp);
    return ok;
}

/* Claude stores the separate Console sign-in outside its configuration
 * directory, so this isolated profile must only ever use claude.ai. */
static const char *login_settings(const char *path) {
    char *data = NULL;
    size_t len = 0;
    int found = read_private(path, &data, &len);
    if (found < 0)
        return "could not read the private Claude proxy settings";
    size_t blank = data ? strspn(data, " \t\r\n") : 0;
    json_t *doc = !found || blank == len ? json_object() : json_loadb(data, len, JSON_REJECT_DUPLICATES, NULL);
    free(data);
    const char *error = NULL;
    json_t *method = json_object_get(doc, "forceLoginMethod");
    if (!json_is_object(doc))
        error = "the private Claude proxy settings are not one JSON object; refusing to overwrite them";
    else if (method && strcmp(val(doc, "forceLoginMethod"), "claudeai"))
        error = "the private Claude proxy settings select another login method; refusing to overwrite them";
    else if (!method) {
        char *out = json_object_set_new(doc, "forceLoginMethod", json_string("claudeai"))
                        ? NULL
                        : json_dumps(doc, JSON_INDENT(2));
        if (!out || !replace_private(path, out, strlen(out)))
            error = "could not write the private Claude proxy settings";
        free(out);
    }
    json_decref(doc);
    return error;
}

/* Same directory as Go: it keeps the sessions that --resume needs. Only a hash
 * of the token reaches the disk. */
static char *state_dir(const char *root, const char *token) {
    const char *base = getenv("XDG_CACHE_HOME"), *suffix = "";
    if (!base || !*base) {
        base = getenv("HOME");
#ifdef __APPLE__
        suffix = "/Library/Caches";
#else
        suffix = "/.cache";
#endif
    }
    if (!base || *base != '/')
        return NULL;
    /* A caller tag is appended after a full proxy token, separated by a dot. */
    enum { SECRET_LEN = 7 + 64 };
    size_t secret = strlen(token);
    if (!strncmp(token, "sk-tlp-", 7) && secret > SECRET_LEN && token[SECRET_LEN] == '.')
        secret = SECRET_LEN;
    unsigned char sum[EVP_MAX_MD_SIZE];
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = ctx && EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) && EVP_DigestUpdate(ctx, root, strlen(root) + 1) &&
             EVP_DigestUpdate(ctx, token, secret) && EVP_DigestFinal_ex(ctx, sum, NULL);
    EVP_MD_CTX_free(ctx);
    if (!ok)
        return NULL;
    char hex[33];
    for (int i = 0; i < 16; i++)
        snprintf(hex + 2 * i, 3, "%02x", sum[i]);
    char *path = NULL;
    return asprintf(&path, "%s%s/term-llm/claude-proxy-v2/%s", base, suffix, hex) < 0 ? NULL : path;
}

const char *claude_proxy_prepare(json_t *doc, const char *root, const char *token, struct claude_proxy *out) {
    static const char *const hosts[] = {"api.anthropic.com", "platform.claude.com"};
    const char *sep = strstr(root, "://");
    if (!sep || !token_valid(token))
        return "the proxy token is not a scoped term-llm token";
    const char *host = sep + 3, *end = strchrnul(host, '/');
    char *origin = strndup(root, (size_t)(end - root));
    int valid = origin && native_proxy_meta(doc, origin, hosts, 2);
    free(origin);
    if (!valid)
        return "the proxy returned invalid Claude worker metadata";
    const char *placeholder = val(doc, "access_placeholder");
    if (!json_object_get(doc, "access_placeholder"))
        return "the proxy has no shared Claude login; ask its operator to sign in";
    if (!placeholder_valid(placeholder) || (json_object_get(doc, "scopes") && !json_is_string(json_object_get(doc, "scopes"))) ||
        !scopes_valid(val(doc, "scopes")))
        return "the proxy returned invalid Claude access metadata";

    const char *memory = "could not prepare the Claude proxy environment";
    out->placeholder = strdup(placeholder);
    out->scopes = strdup(val(doc, "scopes"));
    out->state = state_dir(root, token);
    char *escaped = curl_easy_escape(NULL, token, 0);
    if (!out->placeholder || !out->scopes || !out->state || !escaped ||
        asprintf(&out->connect, "%.*s%s:%s@%.*s", (int)(host - root), root, val(doc, "route"), escaped,
                 (int)(end - host), host) < 0)
        out->connect = NULL;
    if (escaped) {
        explicit_bzero(escaped, strlen(escaped));
        curl_free(escaped);
    }
    if (!out->connect)
        return memory;
    char settings[PATH_MAX];
    if (asprintf(&out->ca, "%s/claude-proxy-ca-v2.pem", out->state) < 0) {
        out->ca = NULL;
        return memory;
    }
    if (snprintf(settings, sizeof settings, "%s/settings.json", out->state) >= (int)sizeof settings ||
        !make_dirs(out->state))
        return "could not create the private Claude proxy state directory";
    const char *pem = val(doc, "certificate_pem");
    char *current = NULL;
    size_t len = 0;
    int found = read_private(out->ca, &current, &len);
    int same = found > 0 && len == strlen(pem) && !memcmp(current, pem, len);
    free(current);
    if (found < 0 || (!same && !replace_private(out->ca, pem, strlen(pem))))
        return "could not write the public Claude proxy certificate";
    return login_settings(settings);
}
