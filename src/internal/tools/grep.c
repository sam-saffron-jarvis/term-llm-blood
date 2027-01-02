#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/code.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { GREP_CAPTURE = 8 * 1024 * 1024, GREP_DISPLAY = 50 * 1024,
       GREP_RUNE_LIMIT = 120, GREP_TEXT = GREP_RUNE_LIMIT * 6 + 4,
       GREP_RECORDS = 10000, GREP_FILE_LIMIT = 256 * 1024 };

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

static bool grep_int(json_t *args, const char *key, int high, int *value) {
    json_t *v = json_object_get(args, key);
    if (!v) return true;
    if (!json_is_integer(v)) return false;
    json_int_t n = json_integer_value(v);
    if (n > 0) *value = n > high ? high : (int)n;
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
static size_t grep_text(char *out, size_t cap, const char *value, size_t len, bool line) {
    const unsigned char *s = (const unsigned char *)value;
    size_t i = 0, used = 0, runes = 0;
    if (line && len && s[len - 1] == '\n') --len;
    while (line && len && (s[len - 1] == ' ' || s[len - 1] == '\t')) --len;
    while (i < len) {
        unsigned c = s[i], cp = c;
        size_t n = c < 0x80 ? 1 : c < 0xe0 ? 2 : c < 0xf0 ? 3 : 4;
        if (line && ++runes == GREP_RUNE_LIMIT && i + n < len) break;
        const char *text = value + i;
        size_t advance = n;
        char escaped[8];
        if (n > 1) {
            cp = c & (0x7f >> n);
            for (size_t j = 1; j < n; ++j) cp = (cp << 6) | (s[i + j] & 63);
        }
        if ((cp < 32 && !(line && (cp == '\n' || cp == '\t'))) ||
            (cp >= 127 && cp <= 159) || cp == 0x061c ||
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
        memcpy(out + used, "…", sizeof("…") - 1);
        used += sizeof("…") - 1;
    }
    out[used] = '\0';
    return used;
}

typedef struct {
    long number;
    bool match;
    char text[GREP_TEXT];
} GrepRow;

typedef struct { int start, end, highlight; } GrepBlock;

typedef struct {
    char *path, *absolute;
    time_t mtime;
    int order, first, count;
    bool relative;
} GrepFile;

typedef struct {
    GrepRow *rows;
    GrepBlock *blocks;
    GrepFile *files;
    int nr, nb, nf, matches;
    bool truncated;
} GrepResult;

static void grep_clear(GrepResult *r) {
    for (int i = 0; i < r->nf; ++i) {
        free(r->files[i].path);
        free(r->files[i].absolute);
    }
    free(r->files);
    free(r->blocks);
    free(r->rows);
    *r = (GrepResult){0};
}

static void grep_block(GrepResult *r, GrepFile *f, int start, int end) {
    GrepBlock *previous = r->blocks + r->nb;
    if (f->count && r->rows[start].number <= r->rows[(previous - 1)->end - 1].number + 1) {
        (previous - 1)->end = end;
        return;
    }
    *previous = (GrepBlock){start, end, -1};
    ++r->nb;
    ++f->count;
}

static GrepFile *grep_file(GrepResult *r, json_t *data, const char *base) {
    json_t *v = json_object_get(json_object_get(data, "path"), "text");
    const char *path = json_string_value(v), *ignored = NULL;
    if (!path || strlen(path) != json_string_length(v)) return NULL;
    char *checked = tool_path(path, false, false, &ignored);
    if (!checked) return NULL;
    struct stat st;
    if (lstat(checked, &st) || !S_ISREG(st.st_mode) || st.st_size > GREP_FILE_LIMIT) {
        free(checked);
        return NULL;
    }
    size_t len = base ? strlen(base) : 0;
    bool relative = len > 1 && !strncmp(checked, base, len) && checked[len] == '/';
    const char *display = relative ? checked + len + 1 : checked;
    char escaped[PATH_MAX + 4];
    grep_text(escaped, PATH_MAX, display, strlen(display), false);
    char *name = strdup(escaped);
    if (!name) { free(checked); return NULL; }
    int i = r->nf++;
    r->files[i] = (GrepFile){name, checked, st.st_mtime, i, r->nb, 0, relative};
    return r->files + i;
}

// Go's fallback builds an independent window for every matched line, even
// where those windows overlap. Use ripgrep's bounded line events as the source.
static void grep_fallback_blocks(GrepResult *r, GrepFile *file, int first, int context) {
    int start = first, end = first;
    for (int i = first; i < r->nr; ++i) {
        if (!r->rows[i].match) continue;
        long number = r->rows[i].number;
        while (start < i && r->rows[start].number < number - context) ++start;
        if (end <= i) end = i + 1;
        while (end < r->nr && r->rows[end].number <= number + context) ++end;
        r->blocks[r->nb++] = (GrepBlock){start, end, i};
        ++file->count;
    }
}

// ripgrep emits before-context before the match, and emits only one event per
// line. Keep the rolling before window and the pending after window separately.
static bool grep_parse(GrepResult *r, const char *raw, const char *base,
                       int context, int max, bool filenames, bool fallback) {
    bool names_only = filenames && !fallback;
    r->rows = names_only ? NULL : calloc(GREP_RECORDS, sizeof *r->rows);
    r->blocks = names_only ? NULL : calloc(max, sizeof *r->blocks);
    r->files = calloc(max, sizeof *r->files);
    if (!r->files || (!names_only && (!r->rows || !r->blocks))) return false;
    GrepFile *file = NULL;
    bool complete = false, rejected = false;
    int matches = 0, before = 0, start = 0, end = 0, after = 0, records = 0, first = 0;
    for (const char *p = raw, *nl; p && (nl = strchr(p, '\n')); p = nl + 1) {
        if (cm_local_stop()) return false;
        if (++records > GREP_RECORDS) break;
        json_t *record = json_loadb(p, (size_t)(nl - p), JSON_ALLOW_NUL, NULL);
        const char *kind = tool_str(record, "type");
        json_t *data = json_object_get(record, "data");
        if (!kind) { json_decref(record); continue; }
        if (!strcmp(kind, "summary")) complete = true;
        if (!strcmp(kind, "end")) {
            if (file && fallback) grep_fallback_blocks(r, file, first, context);
            else if (end > start) grep_block(r, file, start, end);
            first = r->nr;
            file = NULL;
            rejected = false;
            start = end = before = r->nr;
        }
        bool match = !strcmp(kind, "match");
        if (!rejected && (match || (!names_only && !strcmp(kind, "context")))) {
            if ((match || !file) && matches == max) { json_decref(record); break; }
            if (!file) {
                file = grep_file(r, data, base);
                rejected = !file;
            }
            if (file && names_only) {
                ++matches;
            } else if (file) {
                int row = r->nr++;
                json_t *value = json_object_get(json_object_get(data, "lines"), "text");
                const char *text = json_string_value(value);
                r->rows[row].number = tool_int(data, "line_number", 0);
                r->rows[row].match = match;
                grep_text(r->rows[row].text, GREP_TEXT - 4, text ? text : "",
                          text ? json_string_length(value) : 0, true);
                if (fallback) {
                    if (match) ++matches;
                } else if (match) {
                    if (end > start) grep_block(r, file, start, end);
                    start = before;
                    end = before = row + 1;
                    after = 0;
                    ++matches;
                } else if (end > start && after < context) {
                    ++after;
                    end = before = row + 1;
                } else if (row + 1 - before > context) {
                    before = row + 1 - context;
                }
            }
        }
        json_decref(record);
    }
    if (file && fallback) grep_fallback_blocks(r, file, first, context);
    else if (end > start) grep_block(r, file, start, end);
    // A final before-context record in a partial capture can introduce a
    // file without a match. Its incomplete group is not displayable.
    if (!names_only && r->nf && !r->files[r->nf - 1].count) {
        GrepFile *incomplete = &r->files[--r->nf];
        free(incomplete->path);
        free(incomplete->absolute);
    }
    r->matches = matches;
    r->truncated = !complete;
    return true;
}

// For a small non-multiline result, reopen only the already matched files
// through the checked workspace reader. Unlike a second regex pass, this
// keeps unselected occurrences as context even when max_results was reached.
static void grep_enrich(GrepResult *r, int radius) {
    int row_limit = GREP_RECORDS + 3 * 2 * radius;
    GrepResult rich = {0};
    rich.rows = calloc(row_limit, sizeof *rich.rows);
    rich.blocks = calloc(r->nb, sizeof *rich.blocks);
    long *centers = malloc((size_t)r->matches * sizeof *centers);
    int starts[3], counts[3];
    if (!rich.rows || !rich.blocks || !centers) goto done;
    for (int f = 0; f < r->nf; ++f) {
        GrepFile *file = &r->files[f];
        int n = 0;
        starts[f] = rich.nb;
        for (int i = file->first; i < file->first + file->count; ++i) {
            for (int j = r->blocks[i].start; j < r->blocks[i].end; ++j)
                if (r->rows[j].match) centers[n++] = r->rows[j].number;
        }
        const char *ignored = NULL;
        size_t len = 0;
        char *text = tool_load(file->absolute, GREP_FILE_LIMIT, &len, &ignored);
        if (!text) goto done;
        json_t *valid = json_stringn(text, len);
        if (!valid) { free(text); goto done; }
        json_decref(valid);
        int left = 0, next = 0;
        long line = 0, previous = 0;
        for (const char *p = text, *end = p + len; p < end && left < n;) {
            if (cm_local_stop()) { free(text); goto done; }
            const char *nl = memchr(p, '\n', (size_t)(end - p));
            const char *tail = nl ? nl + 1 : end;
            ++line;
            while (left < n && centers[left] + radius < line) ++left;
            if (left < n && centers[left] - radius <= line) {
                if (rich.nr == row_limit) { free(text); goto done; }
                if (!previous || previous + 1 != line) {
                    if (rich.nb == r->nb) { free(text); goto done; }
                    rich.blocks[rich.nb++] = (GrepBlock){rich.nr, rich.nr, -1};
                }
                while (next < n && centers[next] < line) ++next;
                GrepRow *row = &rich.rows[rich.nr++];
                row->number = line;
                row->match = next < n && centers[next] == line;
                grep_text(row->text, GREP_TEXT - 4, p, (size_t)(tail - p), true);
                rich.blocks[rich.nb - 1].end = rich.nr;
                previous = line;
            }
            p = tail;
        }
        free(text);
        counts[f] = rich.nb - starts[f];
        if (!counts[f]) goto done;
    }
    for (int i = 0; i < r->nf; ++i) {
        r->files[i].first = starts[i];
        r->files[i].count = counts[i];
    }
    free(r->rows);
    free(r->blocks);
    r->rows = rich.rows;
    r->blocks = rich.blocks;
    r->nr = rich.nr;
    r->nb = rich.nb;
    rich.rows = NULL;
    rich.blocks = NULL;
done:
    free(centers);
    grep_clear(&rich);
}

typedef struct { int max, matches, records; } GrepCapture;

static bool grep_stop_line(const char *line, size_t len, void *context) {
    GrepCapture *capture = context;
    if (++capture->records > GREP_RECORDS) return true;
    // Ripgrep serializes type first. Keep context and end records for the
    // last allowed match; discard only when the next match actually arrives.
    static const char prefix[] = "{\"type\":\"match\",";
    return len >= sizeof prefix - 1 && !memcmp(line, prefix, sizeof prefix - 1) &&
           ++capture->matches > capture->max;
}

static int grep_newest(const void *left, const void *right) {
    const GrepFile *a = left, *b = right;
    return a->mtime == b->mtime ? a->order - b->order : a->mtime > b->mtime ? -1 : 1;
}

static char *grep_format(GrepResult *r, const char *base, bool filenames) {
    if (!r->nf) return strdup("No matches found.");
    if (!filenames) qsort(r->files, r->nf, sizeof *r->files, grep_newest);
    char *out = malloc(GREP_DISPLAY + 128);
    if (!out) return NULL;
    size_t used = 0;
    for (int i = 0; i < r->nf; ++i) {
        if (!r->files[i].relative) continue;
        char escaped[PATH_MAX + 4];
        grep_text(escaped, PATH_MAX, base, strlen(base), false);
        used = (size_t)snprintf(out, GREP_DISPLAY, "[paths relative to: %s]\n", escaped);
        break;
    }
    if (!filenames)
        used += (size_t)sprintf(out + used, "%d %s in %d %s\n", r->nb,
                r->nb == 1 ? "match" : "matches", r->nf, r->nf == 1 ? "file" : "files");
    for (int i = 0; i < r->nf; ++i) {
        if (cm_local_stop()) { free(out); return NULL; }
        GrepFile *f = r->files + i;
        size_t file_start = used;
        size_t path_len = strlen(f->path);
        if (used + path_len + 64 > GREP_DISPLAY) goto capped;
        if (filenames) {
            used += (size_t)sprintf(out + used, "%s\n", f->path);
            continue;
        }
        used += (size_t)sprintf(out + used, "\n%s (%d %s):\n", f->path, f->count,
                               f->count == 1 ? "match" : "matches");
        for (int b = 0; b < f->count && b < 10; ++b) {
            GrepBlock block = r->blocks[f->first + b];
            if (b && used + 6 <= GREP_DISPLAY) used += (size_t)sprintf(out + used, "  …\n");
            for (int l = block.start; l < block.end; ++l) {
                GrepRow *line = r->rows + l;
                if (used + strlen(line->text) + 32 > GREP_DISPLAY) goto capped;
                bool highlight = block.highlight < 0 ? line->match : l == block.highlight;
                used += (size_t)sprintf(out + used, "%s%ld: %s\n", highlight ? "> " : "  ",
                                       line->number, line->text);
            }
        }
        if (f->count > 10) {
            if (used + 64 > GREP_DISPLAY) goto capped;
            used += (size_t)sprintf(out + used, "\n  [+%d more — narrow your search]\n", f->count - 10);
        }
        continue;
    capped:
        if (filenames) { r->truncated = true; break; }
        if (i) used = file_start;
        int remaining = r->nf - i;
        sprintf(out + used, "\n[output capped at 50KB — %d %s not shown; narrow your search]\n",
                remaining, remaining == 1 ? "file" : "files");
        return out;
    }
    if (filenames) {
        if (r->truncated) strcpy(out + used, "[Results truncated at limit]");
        else if (used) out[used - 1] = '\0';
    } else if (r->truncated) strcpy(out + used, "\n[Results truncated at limit]");
    return out;
}

// Tool errors are borrowed until the caller copies them into its result.
static const char *grep_regex_error(const char *pattern, const char *diagnostic) {
    static _Thread_local char error[GREP_TEXT + 128];
    static const struct { const char *rg, *go; } kinds[] = {
        {"unclosed character class", "missing closing ]"},
        {"unclosed group", "missing closing )"},
        {"unopened group", "unexpected )"},
        {"repetition operator missing expression", "missing argument to repetition operator"},
        {"invalid character class range", "invalid character class range"},
        {"backreferences are not supported", "invalid escape sequence"},
        {"look-around", "invalid or unsupported Perl syntax"},
    };
    const char *reason = strstr(diagnostic, "\nerror: ");
    if (!reason) return "Grep failed; check the pattern, type, or path.";
    reason += strlen("\nerror: ");
    const char *description = "invalid regular expression";
    for (size_t i = 0; i < sizeof kinds / sizeof *kinds; ++i) {
        size_t len = strlen(kinds[i].rg);
        if (!strncmp(reason, kinds[i].rg, len)) { description = kinds[i].go; break; }
    }
    char escaped[GREP_TEXT];
    grep_text(escaped, GREP_TEXT - 4, pattern, strlen(pattern), false);
    snprintf(error, sizeof error, "Error [INVALID_PARAMS]: invalid regex pattern: error parsing regexp: %s: `%s`",
             description, escaped);
    return error;
}

TOOL_HANDLER(grep) {
    const char *pattern = NULL, *path = ".", *include = "", *exclude = "", *type = "";
    int requested_context = 0, max = 100;
    bool filenames = false, multiline = false;
    if (!json_is_object(args) ||
        !grep_string(args, "pattern", 4096, &pattern) || !pattern ||
        !grep_string(args, "path", PATH_MAX - 1, &path) ||
        !grep_string(args, "include", 512, &include) || *include == '!' ||
        !grep_string(args, "exclude", 512, &exclude) || *exclude == '!' ||
        !grep_string(args, "type", 64, &type) ||
        !grep_int(args, "context_lines", 10000, &requested_context) ||
        !grep_int(args, "max_results", GREP_RECORDS, &max) ||
        !grep_bool(args, "files_with_matches", &filenames) ||
        !grep_bool(args, "multiline", &multiline)) {
        *err = "Invalid grep arguments.";
        return NULL;
    }
    if (!*pattern) {
        *err = "Error [INVALID_PARAMS]: pattern is required";
        return NULL;
    }
    int context = requested_context ? requested_context : 2;
    GrepResult result = {0};
    char *root = NULL, *raw = NULL, *out = NULL;
    if (cm_local_stop()) goto stopped;
    root = tool_path(*path ? path : ".", false, false, err);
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
    char *rg = "/usr/bin/rg";
#ifdef __APPLE__
    if (access(rg, X_OK) && !access("/opt/homebrew/bin/rg", X_OK)) rg = "/opt/homebrew/bin/rg";
    if (access(rg, X_OK) && !access("/usr/local/bin/rg", X_OK)) rg = "/usr/local/bin/rg";
#endif
    char *argv[36] = {rg, "--no-config", "--no-follow", "--hidden",
                      "--no-mmap", "--color=never", "--json", "--threads=1",
                      "--max-filesize=256K", "--regex-size-limit=4M", "--dfa-size-limit=2M"};
    size_t n = 11;
    snprintf(ctx_opt, sizeof(ctx_opt), "--context=%d", filenames ? 0 : context);
    snprintf(count_opt, sizeof(count_opt), "--max-count=%d", filenames ? 1 : max);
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
    size_t type_arg = n;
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
    argv[n++] = tool_workspace_chat_bound() ? GREP_EXCLUDE "=!**/{.git,.ssh,.gnupg,.aws,.config/term-llm,.local/state/term-llm}" : GREP_EXCLUDE "=!**/" GREP_PROTECTED;
    argv[n++] = tool_workspace_chat_bound() ? GREP_EXCLUDE "=!**/{.git,.ssh,.gnupg,.aws,.config/term-llm,.local/state/term-llm}/**" : GREP_EXCLUDE "=!**/" GREP_PROTECTED "/**";
#undef GREP_PROTECTED
#undef GREP_EXCLUDE
    size_t options_end = n;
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

    char cwd[PATH_MAX], workdir[PATH_MAX];
    const char *dir = root;
    if (S_ISREG(st.st_mode)) {
        strcpy(workdir, root);
        char *slash = strrchr(workdir, '/');
        slash[slash == workdir ? 1 : 0] = '\0';
        dir = workdir;
    }
    const char *base = tool_workspace_chat_bound() ? dir : getcwd(cwd, sizeof cwd);
    bool fallback = false;
    struct timespec begin;
    bool timed = clock_gettime(CLOCK_MONOTONIC, &begin) == 0;
    for (int pass = 0; pass < 2; ++pass) {
        if (cm_local_stop()) goto stopped;
        char *errors = NULL;
        int status = 0;
        struct timespec now;
        int seconds = 60;
        if (timed && clock_gettime(CLOCK_MONOTONIC, &now) == 0) {
            time_t elapsed = now.tv_sec - begin.tv_sec;
            seconds = elapsed > 60 ? 0 : 60 - (int)elapsed;
        }
        if (seconds <= 0) {
            if (pass) break;
            *err = "grep timed out after 1 minute; try a more specific pattern or path";
            goto done;
        }
        GrepCapture capture = {.max = max};
        int rc = tool_exec_lines(argv, dir, seconds, GREP_CAPTURE, grep_stop_line, &capture,
                                 &raw, &errors, &status, err);
        if (rc || (status != 0 && status != 1)) {
            if (!rc && !pass && !fallback && *type && errors && strstr(errors, "unrecognized file type:")) {
                // Go ignores file types once ripgrep rejects them and searches
                // newest-first, one line at a time (without enrichment).
                fallback = true;
                argv[type_arg] = "--no-ignore";
                n = options_end;
                argv[n++] = "--sortr=modified";
                argv[n++] = "--glob=!**/.*/**";
                argv[n++] = "-e";
                argv[n++] = (char *)pattern;
                argv[n++] = "--";
                argv[n++] = root;
                argv[n] = NULL;
                snprintf(ctx_opt, sizeof(ctx_opt), "--context=%d", context);
                snprintf(count_opt, sizeof(count_opt), "--max-count=%d", max);
                free(errors);
                free(raw);
                raw = NULL;
                --pass;
                continue;
            }
            if (!rc && (!multiline || fallback) && errors && strstr(errors, "the literal \"\\n\" is not allowed in a regex")) {
                // Go's line-by-line fallback cannot match a literal newline.
                free(errors);
                out = strdup("No matches found.");
                goto done;
            }
            if (!pass && !rc)
                *err = status == 124 ? "grep timed out after 1 minute; try a more specific pattern or path"
                                     : grep_regex_error(pattern, errors ? errors : "");
            free(errors);
            if (cm_local_stop()) goto stopped;
            if (pass) break; // enrichment is best-effort
            goto done;
        }
        free(errors);
        if (cm_local_stop()) goto stopped;
        GrepResult found = {0};
        if (!grep_parse(&found, raw, base, context, max, filenames, fallback)) {
            grep_clear(&found);
            if (cm_local_stop()) goto stopped;
            *err = "Out of memory.";
            goto done;
        }
        free(raw);
        raw = NULL;
        if (!pass || (found.nf && found.matches == result.matches)) {
            grep_clear(&result);
            result = found;
        } else grep_clear(&found);
        if (fallback || filenames || requested_context || !result.nb || result.nb > 3) break;
        context = result.nb == 1 ? 30 : 10;
        if (!multiline) {
            grep_enrich(&result, context);
            break;
        }
        snprintf(ctx_opt, sizeof(ctx_opt), "--context=%d", context);
    }
    if ((!filenames || fallback) && result.nb >= max) result.truncated = true;
    out = grep_format(&result, base, filenames);
    if (cm_local_stop()) goto stopped;
    if (!out) *err = "Out of memory.";
    goto done;

stopped:
    free(out);
    out = NULL;
    *err = "Grep stopped.";
done:
    grep_clear(&result);
    free(root);
    free(raw);
    return out;
}
