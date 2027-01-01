#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/builder/team.h"
#include "internal/tools/agentrun/builder/patch.h"
#include "internal/tools/agentrun/builder/runner_tests.h"
#include "internal/tools/agentrun/builder/tools.h"
#include "internal/tools/local_tools.h"
#include "internal/swarm/native.h"

#include <fcntl.h>
#include <jansson.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define EVIDENCE_NAME "term-swarm-build-evidence"
#define EVIDENCE_SEALS (F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE)
/* The raw arguments are a JSON string inside the dispatch envelope. Even a
 * six-byte Unicode escape can grow to seven bytes. Budget 7 * (two 16 KiB
 * text fields + 4 KiB path) plus 4 KiB framing. Decoded limits stay separate. */
enum { EVIDENCE_LIMIT = 16 * 1024, TOOL_REQUEST_LIMIT = 256 * 1024, TEST_LIMIT = 256, MUTATION_LIMIT = 32 };

static char child_test[TEST_LIMIT + 1], child_tools[96];
static int child_evidence = -1;
static bool child_test_used, child_board_read, child_board_post;
static unsigned mutation_attempts;

bool build_team_test_valid(const char *test) {
    return test && strnlen(test, sizeof child_test) < sizeof child_test &&
        (!*test || build_test_command_valid(test));
}

int build_team_evidence_create(void) {
    return memfd_create(EVIDENCE_NAME, MFD_ALLOW_SEALING | MFD_CLOEXEC);
}

static const char *json_text(json_t *value) {
    const char *text = json_string_value(value);
    return text && strlen(text) == json_string_length(value) ? text : NULL;
}

bool build_team_child_init(int job_fd, size_t job_size, int evidence_fd, const char *test) {
    static const char *const names[] = {
        "read_file", "glob", "grep", "edit_file", "write_file", "shell", "board_read", "board_post"
    };
    struct stat st;
    int flags = fcntl(evidence_fd, F_GETFL);
#ifdef __APPLE__
    bool named = term_mac_memfd_named(evidence_fd, EVIDENCE_NAME);
#else
    char target[96];
    static const char expected[] = "/memfd:" EVIDENCE_NAME " (deleted)";
    ssize_t n = readlink("/proc/self/fd/5", target, sizeof target);
    bool named = n == (ssize_t)(sizeof expected - 1) && !memcmp(target, expected, sizeof expected - 1);
#endif
    if (child_evidence >= 0 || evidence_fd != BUILD_TEAM_EVIDENCE_FD || !build_team_test_valid(test) ||
        flags < 0 || (flags & O_ACCMODE) != O_RDWR || !named ||
        fstat(evidence_fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size != 0 ||
        fcntl(evidence_fd, F_GET_SEALS) != 0 || fcntl(evidence_fd, F_SETFD, FD_CLOEXEC) < 0)
        return false;

    // Read the ceiling from the sealed launcher job without consuming stdin.
    // A provider never supplies or changes this immutable native grant.
    char *wire = malloc(job_size);
    if (!wire) return false;
    json_t *job = pread(job_fd, wire, job_size, 0) == (ssize_t)job_size
        ? json_loadb(wire, job_size, JSON_REJECT_DUPLICATES, NULL) : NULL;
    free(wire);
    json_t *tools = json_object_get(job, "tools"), *value;
    size_t i, used = 0;
    unsigned mask = 0;
    bool valid = json_is_array(tools);
    json_array_foreach(tools, i, value) {
        const char *tool = json_text(value);
        unsigned j = 0;
        if (tool) {
            for (; j < sizeof names / sizeof *names; ++j)
                if (!strcmp(tool, names[j])) break;
        }
        if (!tool || j == sizeof names / sizeof *names || (mask & (1u << j))) {
            valid = false;
            break;
        }
        mask |= 1u << j;
        if (j >= 6) continue;
        size_t len = strlen(tool);
        if (used + len + 1 >= sizeof child_tools) { valid = false; break; }
        if (used) child_tools[used++] = ',';
        memcpy(child_tools + used, tool, len);
        used += len;
    }
    json_decref(job);
    if (!valid || !(mask & 7) || !(mask & 24) || !!(mask & 32) != !!*test ||
        !!(mask & 64) != !!(mask & 128)) return false;
    child_tools[used] = '\0';
    memcpy(child_test, test, strlen(test) + 1);
    child_board_read = !!(mask & 64);
    child_board_post = !!(mask & 128);
    child_evidence = evidence_fd;
    return true;
}

const char *build_team_child_mode(void) {
    return child_evidence < 0 ? "" : *child_test ? "build,test" : "build";
}

bool build_team_board_allowed(bool write) {
    return child_evidence < 0 || (write ? child_board_post : child_board_read);
}

static bool allowed(const char *name) {
    size_t n = strlen(name);
    for (const char *p = child_tools; *p;) {
        const char *end = strchr(p, ',');
        size_t len = end ? (size_t)(end - p) : strlen(p);
        if (len == n && !memcmp(name, p, n)) return true;
        if (!end) break;
        p = end + 1;
    }
    return false;
}

static size_t json_packet(json_t *value, uint8_t *out, size_t cap) {
    char *wire = value ? json_dumps(value, JSON_COMPACT) : NULL;
    json_decref(value);
    if (!wire) return sw_error("cannot encode builder result", out, cap);
    size_t len = strlen(wire);
    size_t n = len < cap ? sw_packet(true, wire, len, out, cap)
                        : sw_error("builder result exceeds limit", out, cap);
    free(wire);
    return n;
}

static json_t *test_receipt(const char *status, const char *output, const char *error, bool truncated) {
    return json_pack("{s:s,s:s,s:s,s:b}", "status", status, "output", output,
                     "error", error, "truncated", truncated);
}

static json_t *test_summary(json_t *tool) {
    const char *status = json_text(json_object_get(tool, "outcome"));
    const char *output = json_text(json_object_get(tool, "output"));
    const char *error = json_text(json_object_get(tool, "error"));
    json_t *truncated = json_object_get(tool, "truncated");
    if (!status || !output || !error || strlen(output) > 2048 || strlen(error) > 256 ||
        !json_is_boolean(truncated) || (strcmp(status, "passed") && strcmp(status, "failed") &&
        strcmp(status, "timeout") && strcmp(status, "refused") && strcmp(status, "error")))
        return test_receipt("error", "", "test result unavailable", false);
    return test_receipt(status, output, error, json_is_true(truncated));
}

static bool record_test(json_t *result) {
    json_t *summary = test_summary(result);
    char *wire = summary ? json_dumps(summary, JSON_COMPACT) : NULL;
    json_decref(summary);
    if (!wire) return false;
    size_t len = strlen(wire);
    bool ok = len <= EVIDENCE_LIMIT && pwrite(child_evidence, wire, len, 0) == (ssize_t)len &&
        fcntl(child_evidence, F_ADD_SEALS, EVIDENCE_SEALS) == 0;
    free(wire);
    return ok;
}

size_t build_team_child_dispatch(const char *op, const uint8_t *payload, size_t len,
                              int root_fd, const char *root, uint8_t *out, size_t cap) {
    if (child_evidence < 0 || !len || len > TOOL_REQUEST_LIMIT || !tool_config ||
        !tool_child_root_valid(root_fd, root)) return sw_error("builder scope unavailable", out, cap);
    json_t *request = json_loadb((const char *)payload, len, JSON_REJECT_DUPLICATES, NULL);
    size_t result = 0;
    const char *name = json_text(json_object_get(request, "name"));
    const char *arguments = json_text(json_object_get(request, "arguments"));
    if (!name || !arguments || json_object_size(request) != 2 || !allowed(name)) goto done;
    if (!strcmp(op, "build_define")) {
        if (!*arguments) result = json_packet(build_tool_definition(name, child_test), out, cap);
    } else {
        json_t *args = json_loads(arguments, JSON_REJECT_DUPLICATES, NULL);
        const char *error = NULL;
        if (json_is_object(args) && build_tool_validate(child_tools, child_test, name, args, &error)) {
            if (!strcmp(op, "build_validate")) {
                result = sw_packet(true, NULL, 0, out, cap);
            } else if (!strcmp(name, "shell") && child_test_used) {
                result = json_packet(json_pack("{s:s,s:s}", "status", "refused", "text",
                                     "approved test already attempted"), out, cap);
            } else if (child_test_used && (!strcmp(name, "edit_file") || !strcmp(name, "write_file"))) {
                result = json_packet(json_pack("{s:s,s:s}", "status", "refused", "text",
                                     "workspace frozen after test attempt"), out, cap);
            } else {
                bool test = !strcmp(name, "shell");
                bool mutation = !strcmp(name, "edit_file") || !strcmp(name, "write_file");
                if (test) child_test_used = true;
                json_t *value = mutation && mutation_attempts++ >= MUTATION_LIMIT
                    ? json_pack("{s:s,s:s}", "status", "refused", "text", "builder mutation limit reached")
                    : build_tool_call(root_fd, root, child_tools, child_test, name, args);
                if (!test || record_test(value)) result = json_packet(value, out, cap);
                else {
                    json_decref(value);
                    result = sw_error("cannot record builder test result", out, cap);
                }
            }
        }
        json_decref(args);
    }
done:
    json_decref(request);
    return result ? result : sw_error("invalid or unapproved builder tool", out, cap);
}

static json_t *read_test(int fd) {
    struct stat st = {0};
    if (fstat(fd, &st) == 0 && !st.st_size) return test_receipt("not_run", "", "", false);
    if (st.st_size > 0 && st.st_size <= EVIDENCE_LIMIT && fcntl(fd, F_GET_SEALS) == EVIDENCE_SEALS) {
        char wire[EVIDENCE_LIMIT];
        if (pread(fd, wire, (size_t)st.st_size, 0) == st.st_size) {
            json_t *value = json_loadb(wire, (size_t)st.st_size, JSON_REJECT_DUPLICATES, NULL);
            if (json_is_object(value)) return value;
            json_decref(value);
        }
    }
    return test_receipt("error", "", "test result unavailable", false);
}

size_t build_team_evidence(int baseline, int workspace, int evidence_fd, uint8_t *out, size_t cap) {
    json_t *patch = build_patch_json(baseline, workspace), *test = read_test(evidence_fd);
    size_t n = patch && test ? json_packet(json_pack("{s:O,s:O}", "patch", patch, "test", test), out, cap)
                             : sw_error("cannot collect builder evidence", out, cap);
    json_decref(test);
    json_decref(patch);
    return n;
}
