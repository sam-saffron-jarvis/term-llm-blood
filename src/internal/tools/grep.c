#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { GREP_CAPTURE = 1024 * 1024, GREP_DISPLAY = 48 * 1024,
       GREP_RECORD = 2048, GREP_FILE_LIMIT = 256 * 1024 };

static bool grep_string(json_t *args, const char *key, size_t limit,
                        const char **value) {
    json_t *v = json_object_get(args, key);
    if (!v) return true;
    const char *s = json_string_value(v);
    if (!s || json_string_length(v) > limit || strlen(s) != json_string_length(v))
        return false;
    *value = s;
    return true;
}

static bool grep_int(json_t *args, const char *key, int low, int high, int *value) {
    json_t *v = json_object_get(args, key);
    if (!v) return true;
    if (!json_is_integer(v) || json_integer_value(v) < low || json_integer_value(v) > high)
        return false;
    *value = (int)json_integer_value(v);
    return true;
}

static bool grep_bool(json_t *args, const char *key, bool *value) {
    json_t *v = json_object_get(args, key);
    if (!v) return true;
    if (!json_is_boolean(v)) return false;
    *value = json_is_true(v);
    return true;
}

// Jansson has already verified UTF-8. Keep complete code points and make
// control characters, newlines in paths, and Unicode direction marks visible.
static size_t grep_text(char *out, size_t cap, json_t *value, bool line) {
    const unsigned char *s = (const unsigned char *)json_string_value(value);
    if (!s) {
        const char *placeholder = line ? "[non-UTF-8 text]" : "[non-UTF-8 path]";
        size_t n = strlen(placeholder);
        memcpy(out, placeholder, n);
        return n;
    }
    size_t len = json_string_length(value), i = 0, used = 0;
    if (line && len && s[len - 1] == '\n') {
        --len;
        if (len && s[len - 1] == '\r') --len;
    }
    while (i < len) {
        unsigned c = s[i], cp = c;
        size_t n = c < 0x80 ? 1 : c < 0xe0 ? 2 : c < 0xf0 ? 3 : 4;
        const char *text = (const char *)s + i;
        size_t advance = n;
        char escaped[8];
        if (n > 1) {
            cp = c & (0x7f >> n);
            for (size_t j = 1; j < n; ++j) cp = (cp << 6) | (s[i + j] & 63);
        }
        if (cp < 32 || (cp >= 127 && cp <= 159) || cp == 0x061c ||
            cp == 0x200e || cp == 0x200f || (cp >= 0x2028 && cp <= 0x202e) ||
            (cp >= 0x2066 && cp <= 0x2069)) {
            snprintf(escaped, sizeof(escaped), "\\u%04x", cp);
            text = escaped;
            n = 6;
        }
        if (n > cap - used) break;
        memcpy(out + used, text, n);
        used += n;
        i += advance;
    }
    if (i < len) {
        memcpy(out + used, "...", 3); // caller reserves three extra bytes
        used += 3;
    }
    return used;
}

LT_TOOL(grep) {
    const char *pattern = NULL, *path = ".", *include = "", *exclude = "", *type = "";
    int context = 2, max = 100;
    bool filenames = false, multiline = false;
    if (!json_is_object(args) ||
        !grep_string(args, "pattern", 4096, &pattern) || !pattern ||
        !grep_string(args, "path", PATH_MAX - 1, &path) ||
        !grep_string(args, "include", 512, &include) || *include == '!' ||
        !grep_string(args, "exclude", 512, &exclude) || *exclude == '!' ||
        !grep_string(args, "type", 64, &type) ||
        !grep_int(args, "context_lines", 0, 20, &context) ||
        !grep_int(args, "max_results", 1, 1000, &max) ||
        !grep_bool(args, "files_with_matches", &filenames) ||
        !grep_bool(args, "multiline", &multiline)) {
        *err = "Invalid grep arguments or limits (context_lines: 0–20; max_results: 1–1000).";
        return NULL;
    }
    char *root = NULL, *raw = NULL, *out = NULL;
    if (cm_local_stop()) goto stopped;
    root = lt_path(*path ? path : ".", false, false, err);
    if (!root) return NULL;
    if (cm_local_stop()) goto stopped;
    struct stat st;
    if (lstat(root, &st) || (!S_ISDIR(st.st_mode) && !S_ISREG(st.st_mode))) {
        free(root);
        *err = "Grep path must be a regular file or directory.";
        return NULL;
    }
    if (S_ISREG(st.st_mode) && st.st_size > GREP_FILE_LIMIT) {
        free(root);
        *err = "Grep file exceeds the 256 KiB search limit.";
        return NULL;
    }

    char inc_opt[sizeof("--glob=") + 512], exc_opt[sizeof("--glob=!") + 512];
    char type_opt[sizeof("--type=") + 64], ctx_opt[32], count_opt[32];
    char *argv[32] = {"/usr/bin/rg", "--no-config", "--no-follow", "--no-ignore",
                      "--no-mmap", "--color=never", "--json", "--threads=1",
                      "--max-filesize=256K", "--regex-size-limit=4M", "--dfa-size-limit=2M"};
    size_t n = 11;
    snprintf(ctx_opt, sizeof(ctx_opt), "--context=%d", filenames ? 0 : context);
    snprintf(count_opt, sizeof(count_opt), "--max-count=%d", filenames ? 1 : max + 1);
    argv[n++] = ctx_opt;
    argv[n++] = count_opt;
    if (*include) {
        snprintf(inc_opt, sizeof(inc_opt), "--glob=%s", include);
        argv[n++] = inc_opt;
    }
    if (*exclude) {
        snprintf(exc_opt, sizeof(exc_opt), "--glob=!%s", exclude);
        argv[n++] = exc_opt;
    }
    if (*type) {
        snprintf(type_opt, sizeof(type_opt), "--type=%s", type);
        argv[n++] = type_opt;
    }
    // These hard exclusions come last so an include cannot override them.
    // Match both directory entries and children (including when the search
    // root is a subdirectory such as .config).
#define GREP_PROTECTED "{.git,.ssh,.gnupg,.aws,.config/term-llm,.local/share/term-llm,.local/state/term-llm}"
#ifdef __APPLE__
#define GREP_EXCLUDE "--iglob" // the default filesystem ignores case
#else
#define GREP_EXCLUDE "--glob"
#endif
    argv[n++] = GREP_EXCLUDE "=!**/" GREP_PROTECTED;
    argv[n++] = GREP_EXCLUDE "=!**/" GREP_PROTECTED "/**";
#undef GREP_PROTECTED
#undef GREP_EXCLUDE
    if (multiline) {
        argv[n++] = "--multiline";
        argv[n++] = "--multiline-dotall";
    }
    argv[n++] = "-e";
    argv[n++] = (char *)pattern;
    // Use absolute paths so matching can validate the scope of each result.
    argv[n++] = "--";
    argv[n++] = root;
    argv[n] = NULL;

    if (cm_local_stop()) goto stopped;
    char *errors = NULL;
    int status = 0;
    int rc = lt_exec(argv, NULL, NULL, NULL, 8, GREP_CAPTURE, &raw, &errors, &status, err);
    free(root);
    root = NULL;
    free(errors);
    if (rc || (status != 0 && status != 1)) {
        free(raw);
        if (!rc) *err = status == 124 ? "Grep timed out." : "Grep failed; check the pattern, type, or path.";
        return NULL;
    }

    if (cm_local_stop()) goto stopped;
    out = malloc(GREP_DISPLAY + 64);
    if (!out) {
        free(raw);
        *err = "Out of memory.";
        return NULL;
    }
    size_t used = 0;
    int matches = 0;
    bool complete = false;
    for (const char *p = raw, *end; p; p = end + 1) {
        if (cm_local_stop()) goto stopped;
        end = strchr(p, '\n');
        if (!end) break;
        json_t *record = json_loadb(p, (size_t)(end - p), JSON_ALLOW_NUL, NULL);
        if (!record) break;
        const char *kind = lt_str(record, "type");
        bool match = kind && !strcmp(kind, "match");
        bool surrounding = kind && !strcmp(kind, "context");
        if (kind && !strcmp(kind, "summary")) complete = true;
        if (match && matches == max) {
            json_decref(record);
            break;
        }
        if (match || (surrounding && !filenames)) {
            if (cm_local_stop()) {
                json_decref(record);
                goto stopped;
            }
            json_t *data = json_object_get(record, "data");
            json_t *path_value = json_object_get(json_object_get(data, "path"), "text");
            const char *found = json_string_value(path_value);
            const char *ignored = NULL;
            char *checked = found && strlen(found) == json_string_length(path_value) ?
                            lt_path(found, false, false, &ignored) : NULL;
            if (!checked) {
                json_decref(record);
                continue;
            }
            free(checked);
            char row[GREP_RECORD + PATH_MAX + 64];
            size_t size = grep_text(row, PATH_MAX, path_value, false);
            if (!filenames) {
                char sep = match ? ':' : '-';
                size += (size_t)snprintf(row + size, sizeof(row) - size, "%c%ld%c", sep,
                                        lt_int(data, "line_number", 0), sep);
                size += grep_text(row + size, GREP_RECORD,
                                  json_object_get(json_object_get(data, "lines"), "text"), true);
            }
            if (used + size + 1 > GREP_DISPLAY) {
                json_decref(record);
                break;
            }
            memcpy(out + used, row, size);
            used += size;
            out[used++] = '\n';
            if (match) ++matches;
        }
        json_decref(record);
    }
    if (!used && (status == 1 || complete)) {
        strcpy(out, "No matches found.");
    } else {
        out[used] = '\0';
        if (!complete) strcpy(out + used, "[Grep results truncated.]\n");
    }
    // A scoped stop must not return any matches accumulated before it.
    if (cm_local_stop()) goto stopped;
    free(raw);
    return out;

stopped:
    free(root);
    free(raw);
    free(out);
    *err = "Grep stopped.";
    return NULL;
}
