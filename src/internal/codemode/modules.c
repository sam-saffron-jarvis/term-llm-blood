#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/codemode/modules.h"
#include "internal/mcp/mcp.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#define CM_MODULE_FILES 32
#define CM_MODULE_TYPES (64 * 1024)

// Existing owner-checked, no-follow walk to the installed bundle. All leaves
// are subsequently opened relative to this descriptor, not via ambient paths.
int term_profile_open_skill_bundle(const char *root, const char *name);

static uint64_t module_epoch;
static json_t *admissions, *prior, *live_roster;
static bool scoped, project_ok, did_preload;

void cm_modules_reset(void) {
    json_decref(admissions); admissions = NULL;
    json_decref(prior); prior = NULL;
    json_decref(live_roster); live_roster = NULL;
    project_ok = scoped = did_preload = false;
    module_epoch = 0;
}

json_t *cm_modules_capture(uint64_t epoch) {
    return module_epoch == epoch && admissions ? json_copy(admissions) : NULL;
}

static const char *cstring(json_t *value) {
    const char *text = json_string_value(value);
    return text && strlen(text) == json_string_length(value) ? text : NULL;
}

static const char *field(json_t *obj, const char *key) {
    return cstring(json_object_get(obj, key));
}

static json_t *roster_entry(json_t *roster, const char *name) {
    size_t i;
    json_t *tool;
    json_array_foreach(roster, i, tool) {
        const char *n = field(tool, "name");
        if (n && !strcmp(n, name)) return tool;
    }
    return NULL;
}

// This only checks an exact bound route against the parent's live MCP policy.
// It never invokes a tool, and no guest path or capability reaches MCP.
static bool dependency_live(json_t *entry, const char *name) {
    if (!entry) return false;
    if (!json_is_true(json_object_get(entry, "mcp_binding"))) return true;
    static const uint8_t op[] = "script_check";
    json_t *request = json_pack("{s:s}", "name", name);
    char wire[1024];
    size_t len = request ? json_dumpb(request, wire, sizeof wire, JSON_COMPACT) : 0;
    json_decref(request);
    uint8_t reply[4];
    return len && len <= sizeof wire &&
           term_mcp(op, sizeof op - 1, (const uint8_t *)wire, len, reply, sizeof reply, -1) == sizeof reply &&
           !memcmp(reply, "+yes", sizeof reply);
}

static bool canonical_path(const char *path, bool types) {
    if (!path || !*path || strlen(path) >= PATH_MAX || path[0] == '/' ||
        !strncmp(path, "..", 2) || strpbrk(path, "\\:")) return false;
    const char *part = path;
    for (;;) {
        size_t n = strcspn(part, "/");
        if (!n || (n == 1 && part[0] == '.') || (n == 2 && !memcmp(part, "..", 2))) return false;
        if (!part[n]) break;
        part += n + 1;
    }
    const char *ext = strrchr(part, '.');
    if (types) {
        size_t n = strlen(part);
        return n >= 5 && !strcasecmp(part + n - 5, ".d.ts");
    }
    return ext && (!strcasecmp(ext, ".js") || !strcasecmp(ext, ".mjs"));
}

static int source_fd(int root, const char *path) {
    char subpath[PATH_MAX];
    strcpy(subpath, path); // checked by canonical_path
    int dir = root;
    char *leaf = subpath, *next;
    while ((next = strchr(leaf, '/'))) {
        *next = '\0';
        int child = openat(dir, leaf, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        if (dir != root) close(dir);
        if (child < 0) return -1;
        dir = child;
        leaf = next + 1;
    }
    struct stat st;
    int fd = -1;
    if (fstatat(dir, leaf, &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISREG(st.st_mode))
        fd = openat(dir, leaf, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
    if (dir != root) close(dir);
    return fd;
}

static bool read_source(int root, const char *path, size_t limit, json_t **value, size_t *used,
                        const char **reason) {
    int fd = source_fd(root, path);
    if (fd < 0) { *reason = "not a readable regular file"; return false; }
    struct stat st, after;
    char *buffer = NULL;
    bool ok = false;
    *reason = "not a readable regular file";
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 0) goto done;
    if ((uintmax_t)st.st_size > limit) { *reason = "file exceeds size limit"; goto done; }
    size_t n = 0, size = (size_t)st.st_size;
    buffer = malloc(size + 1);
    if (!buffer) goto done;
    while (n <= size) {
        ssize_t got = read(fd, buffer + n, size + 1 - n);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) goto done;
        if (!got) break;
        n += (size_t)got;
    }
    if (n != size || fstat(fd, &after) || st.st_size != after.st_size ||
        st.st_mtim.tv_sec != after.st_mtim.tv_sec || st.st_mtim.tv_nsec != after.st_mtim.tv_nsec ||
        st.st_ctim.tv_sec != after.st_ctim.tv_sec || st.st_ctim.tv_nsec != after.st_ctim.tv_nsec) {
        *reason = "file changed while snapshotting";
        goto done;
    }
    if (value && !(*value = json_stringn(buffer, size))) { *reason = "invalid source encoding"; goto done; }
    if (used) *used = size;
    ok = true;
done:
    free(buffer);
    close(fd);
    return ok;
}

static bool recall_tool(const char *name) {
    return !strcmp(name, "session_search") || !strcmp(name, "session_read");
}

static void admit(json_t *request, char *error, size_t cap) {
    const char *name = field(request, "name"), *root = field(request, "root"), *entry = field(request, "entry");
    const char *types = field(request, "types");
    json_t *files = json_object_get(request, "files"), *deps = json_object_get(request, "tools");
    bool installed = json_is_true(json_object_get(request, "installed"));
    if (!name || !*name || strlen(name) > 64 || strpbrk(name, "/\\:") || !root ||
        !canonical_path(entry, false) || !types || (*types && !canonical_path(types, true)) ||
        !json_is_array(files) || !json_array_size(files) || json_array_size(files) > CM_MODULE_FILES ||
        !json_is_array(deps) || !json_is_array(live_roster)) {
        snprintf(error, cap, "invalid skill module manifest or host policy");
        return;
    }
    if (!installed && !project_ok) {
        snprintf(error, cap, "skill %s: project/unclassified code modules require skills.allow_project_code_modules or current yolo", name);
        return;
    }
    int dir = term_profile_open_skill_bundle(root, name);
    if (dir < 0) {
        snprintf(error, cap, "snapshot skill %s modules: open skill root: unsafe or inaccessible bundle", name);
        return;
    }
    json_t *sources = json_object(), *record = NULL;
    size_t i, total = 0;
    json_t *item;
    if (!sources) goto failed;
    json_array_foreach(files, i, item) {
        const char *path = cstring(item), *reason = "invalid or duplicate path";
        size_t used;
        json_t *source = NULL;
        if (!canonical_path(path, false) || json_object_get(sources, path) ||
            !read_source(dir, path, CM_MODULE_BYTES, &source, &used, &reason)) {
            snprintf(error, cap, "snapshot skill %s modules: snapshot \"%s\": read \"%s\": %s", name, name, path ? path : "", reason);
            goto done;
        }
        if (used > CM_MODULE_BYTES - total) {
            json_decref(source);
            snprintf(error, cap, "snapshot skill %s modules: snapshot \"%s\": total source size exceeds %d bytes", name, name, CM_MODULE_BYTES);
            goto done;
        }
        total += used;
        if (json_object_set_new(sources, path, source)) goto failed;
    }
    if (!json_object_get(sources, entry)) goto failed;
    const char *reason;
    if (*types && !read_source(dir, types, CM_MODULE_TYPES, NULL, NULL, &reason)) {
        snprintf(error, cap, "snapshot skill %s modules: snapshot \"%s\": read types \"%s\": %s", name, name, types, reason);
        goto done;
    }
    json_array_foreach(deps, i, item) {
        const char *dep = cstring(item);
        if (!dep) goto failed;
        if (recall_tool(dep)) {
            snprintf(error, cap, "skill %s requires run-scoped tool %s", name, dep);
            goto done;
        }
        if (!strcmp(dep, "swarm.run") || !dependency_live(roster_entry(live_roster, dep), dep)) {
            snprintf(error, cap, "skill %s requires unavailable tool %s", name, dep);
            goto done;
        }
    }
    record = json_pack("{s:s,s:O,s:O,s:b}", "entry", entry, "sources", sources, "tools", deps, "installed", installed);
    if (!admissions) admissions = json_object();
    if (record && admissions && !json_object_set(admissions, name, record)) goto done;
failed:
    snprintf(error, cap, "could not snapshot skill %s modules", name);
done:
    json_decref(record);
    json_decref(sources);
    close(dir);
}

uint64_t term_code_modules(uint64_t op, uint64_t epoch, const uint8_t *input, size_t len,
                           uint8_t *out, size_t cap) {
    if (!epoch || epoch < module_epoch || !out || cap < 2) return 0;
    if (epoch != module_epoch) { cm_modules_reset(); module_epoch = epoch; }
    char error[4096] = {0};
    if (op <= 1) {
        json_t *request = len <= 262144 && input ? json_loadb((const char *)input, len, JSON_REJECT_DUPLICATES, NULL) : NULL;
        if (op == 0) {
            json_t *roster = json_object_get(request, "roster");
            json_decref(live_roster);
            live_roster = json_is_array(roster) ? json_incref(roster) : NULL;
            project_ok = live_roster && json_is_true(json_object_get(request, "project"));
            if (!live_roster) snprintf(error, sizeof error, "invalid skill module policy");
        } else {
            admit(request, error, sizeof error);
        }
        json_decref(request);
    } else if (op == 2 && !scoped) {
        prior = admissions ? json_copy(admissions) : json_object();
        if (prior) scoped = true;
        else snprintf(error, sizeof error, "cannot scope skill modules");
    } else if (op == 3 && scoped) {
        json_decref(admissions);
        admissions = prior; prior = NULL; scoped = false;
    } else if (op == 4 && !did_preload) {
        did_preload = true;
    } else {
        snprintf(error, sizeof error, "invalid skill module operation");
    }
    size_t n = strlen(error);
    if (n >= cap) return 0;
    out[0] = n ? '-' : '+';
    memcpy(out + 1, error, n);
    return n + 1;
}

static bool owner_name(const char *base, char name[65]) {
    if (!strncmp(base, "skill:", 6)) base += 6;
    size_t n = strcspn(base, "/");
    if (!n || n > 64) return false;
    memcpy(name, base, n);
    name[n] = '\0';
    return true;
}

static int module_error(char *out, const char *message, const char *specifier) {
    int n = snprintf(out, CM_MODULE_CHUNK, "-%s%s", message, specifier ? specifier : "");
    return n < 0 ? 0 : n >= CM_MODULE_CHUNK ? CM_MODULE_CHUNK - 1 : n;
}

static size_t quoted_error(char *out, const char *prefix, const char *specifier, const char *suffix) {
    json_t *value = json_string(specifier);
    char *quoted = value ? json_dumps(value, JSON_COMPACT | JSON_ENCODE_ANY) : NULL;
    json_decref(value);
    int n = snprintf(out, CM_MODULE_CHUNK, "-%s%s%s", prefix, quoted ? quoted : specifier, suffix);
    free(quoted);
    return n < 0 ? 0 : n >= CM_MODULE_CHUNK ? CM_MODULE_CHUNK - 1 : (size_t)n;
}

static json_t *authorized(uint64_t epoch, json_t *captured, json_t *cell_roster,
                          const char *owner, const char *display, char *out, size_t *n) {
    json_t *record = json_object_get(captured, owner);
    json_t *current = module_epoch == epoch ? json_object_get(admissions, owner) : NULL;
    if (record != current) {
        *n = (size_t)module_error(out, "module admission revoked: ", display);
        return NULL;
    }
    if (!record || !live_roster || (!json_is_true(json_object_get(record, "installed")) && !project_ok)) {
        *n = (size_t)module_error(out, "module not admitted or trust revoked: ", display);
        return NULL;
    }
    size_t i;
    json_t *dep;
    json_array_foreach(json_object_get(record, "tools"), i, dep) {
        const char *name = json_string_value(dep);
        json_t *initial = roster_entry(cell_roster, name), *live = roster_entry(live_roster, name);
        if (!initial || !live || !json_equal(initial, live) || !dependency_live(live, name)) {
            *n = (size_t)module_error(out, "module dependency: tool not admitted or revoked: ", name);
            return NULL;
        }
    }
    return record;
}

static size_t normalize(uint64_t epoch, json_t *captured, json_t *roster,
                        const char *base, const char *spec, char *out) {
    char owner[65], base_owner[65], path[PATH_MAX];
    bool entry = !strncmp(spec, "skill:", 6);
    const char *who = entry ? spec : base;
    if (!owner_name(who, owner)) owner[0] = '\0';
    if (entry && owner_name(base, base_owner) && json_object_get(captured, base_owner) &&
        strcmp(base_owner, spec + 6))
        return module_error(out, "cross-skill module dependencies are not supported", NULL);
    size_t n;
    json_t *record = authorized(epoch, captured, roster, owner, who, out, &n);
    if (!record) return n;
    const char *file = NULL;
    if (entry) {
        if (strcmp(owner, spec + 6)) return quoted_error(out, "cross-skill import not supported: ", spec, "");
        file = field(record, "entry");
    } else {
        if (!strncmp(spec, "node:", 5) || !strncmp(spec, "http:", 5) || !strncmp(spec, "https:", 6) ||
            !strncmp(spec, "file:", 5) || !strncmp(spec, "data:", 5))
            return quoted_error(out, "import scheme not allowed: ", spec, "");
        if (spec[0] == '/' || (spec[0] && spec[1] == ':' && (spec[2] == '/' || spec[2] == '\\')))
            return quoted_error(out, "absolute import path not allowed: ", spec, "");
        if (!strncmp(spec, "../", 3)) return quoted_error(out, "parent-directory import not allowed: ", spec, "");
        if (strncmp(spec, "./", 2)) return quoted_error(out, "undeclared or bare import not allowed: ", spec, "");
        if (strpbrk(spec, "\\:")) return quoted_error(out, "invalid relative specifier: ", spec, "");
        const char *slash = strchr(base, '/'), *last = strrchr(base, '/');
        size_t used = slash && slash < last ? (size_t)(last - slash) : 0;
        if (used >= sizeof path) return quoted_error(out, "import path too long: ", spec, "");
        if (used) memcpy(path, slash + 1, used);
        const char *part = spec + 2;
        for (;;) {
            size_t width = strcspn(part, "/");
            if (width == 2 && !memcmp(part, "..", 2)) return quoted_error(out, "parent traversal not allowed: ", spec, "");
            if (width && !(width == 1 && *part == '.')) {
                if (used + width + 1 >= sizeof path) return quoted_error(out, "import path too long: ", spec, "");
                memcpy(path + used, part, width);
                used += width;
                path[used++] = '/';
            }
            if (!part[width]) break;
            part += width + 1;
        }
        path[used ? used - 1 : 0] = '\0';
        if (!json_object_get(json_object_get(record, "sources"), path))
            return quoted_error(out, "import ", spec, " not in admitted snapshot");
        file = path;
    }
    int len = snprintf(out, CM_MODULE_CHUNK, "+%s/%s", owner, file);
    return len > 0 && len < CM_MODULE_CHUNK ? (size_t)len : (size_t)module_error(out, "module name too long", NULL);
}

size_t cm_modules_lookup(uint64_t epoch, json_t *captured, json_t *roster,
                         const char *wire, size_t len, char out[CM_MODULE_CHUNK]) {
    json_t *doc = len > 1 && len <= CM_MODULE_REQUEST && wire[0] == 'M'
        ? json_loadb(wire + 1, len - 1, JSON_REJECT_DUPLICATES, NULL) : NULL;
    const char *name = field(doc, "name"), *base = field(doc, "base");
    json_t *offset = json_object_get(doc, "offset");
    size_t n;
    if (json_object_size(doc) != 2 || !name || (!base && !json_is_integer(offset))) {
        n = module_error(out, "invalid module request", NULL);
    } else if (base) {
        n = normalize(epoch, captured, roster, base, name, out);
    } else {
        char owner[65];
        if (!owner_name(name, owner)) owner[0] = '\0';
        json_t *record = authorized(epoch, captured, roster, owner, name, out, &n);
        if (record) {
            const char *path = strchr(name, '/');
            json_t *source = path ? json_object_get(json_object_get(record, "sources"), path + 1) : NULL;
            json_int_t at = json_integer_value(offset);
            size_t bytes = json_string_length(source);
            if (!source || at < 0 || (uintmax_t)at > bytes) {
                n = quoted_error(out, "module ", name, " not in admitted snapshot");
            } else {
                n = bytes - (size_t)at;
                out[0] = n > CM_MODULE_CHUNK - 1 ? '~' : '=';
                if (n > CM_MODULE_CHUNK - 1) n = CM_MODULE_CHUNK - 1;
                memcpy(out + 1, json_string_value(source) + at, n);
                n++;
            }
        }
    }
    json_decref(doc);
    return n;
}
