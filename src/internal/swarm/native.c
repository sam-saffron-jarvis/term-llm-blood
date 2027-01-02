#define _GNU_SOURCE
#include "internal/swarm/native.h"
#include "internal/tools/agentrun/builder/team.h"
#include "internal/tools/agentrun/team.h"
#include "internal/tools/local_tools.h"

#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int board_fd = -1;
static bool parent_active, child_checked, builder_ready;

enum { SWARM_SLOTS = 128, CHILD_BOARD_FD = 3 };

size_t sw_packet(bool ok, const void *data, size_t len, uint8_t *out, size_t cap) {
    if (!out || len >= cap || (len && !data)) return 0;
    out[0] = ok ? '+' : '-';
    if (len) memcpy(out + 1, data, len);
    return len + 1;
}

size_t sw_error(const char *error, uint8_t *out, size_t cap) {
    return sw_packet(false, error, strlen(error), out, cap);
}

static bool is(const uint8_t *data, size_t len, const char *text) {
    return len == strlen(text) && !memcmp(data, text, len);
}

uint64_t term_swarm(const uint8_t *op, size_t op_len, const uint8_t *payload,
                    size_t len, uint64_t slot, uint8_t *out, size_t cap) {
    if (!out || !cap) return 0;
    const char *background_prefix = "background_team_";
    if (op_len >= strlen(background_prefix) && !memcmp(op, background_prefix, strlen(background_prefix))) {
        if (parent_active || child_checked || tool_child_mode() != 0)
            return sw_error("background team requires an idle native parent launcher", out, cap);
        return background_team_dispatch(op, op_len, payload, len, slot, out, cap);
    }
    if (is(op, op_len, "manifest") && !slot && !parent_active && !child_checked)
        return sw_manifest(payload, len, out, cap);
    bool scoped_begin = is(op, op_len, "begin_workspace");
    bool build_begin = is(op, op_len, "begin_build");
    if (!parent_active && !child_checked &&
        (scoped_begin || build_begin || (is(op, op_len, "begin") && !slot))) {
        if (background_team_busy()) return sw_error("a background team is still active", out, cap);
        size_t n;
        if (build_begin) {
            char test[257];
            if (slot > INT_MAX || len >= sizeof test || (len && memchr(payload, 0, len)))
                return sw_error("invalid approved builder scope", out, cap);
            if (len) memcpy(test, payload, len);
            test[len] = '\0';
            n = sw_proc_begin_build(tool_img_root(), (int)slot, test, out, cap);
        } else {
            if ((scoped_begin && (!is(payload, len, "board") || slot > INT_MAX)) ||
                (len && !is(payload, len, "board")))
                return sw_error("invalid swarm board selection", out, cap);
            n = sw_proc_begin(tool_img_root(), scoped_begin ? (int)slot : -1, out, cap);
        }
        if (!n || out[0] != '+') return n;
        if (build_begin || len) {
            board_fd = sw_board_create();
            if (board_fd < 0) {
                (void)sw_proc_stop(out, cap);
                return sw_error("cannot create swarm board", out, cap);
            }
        }
        parent_active = true;
        return n;
    }
    if (is(op, op_len, "child_check") && !len && !slot && !parent_active && !child_checked) {
        bool board;
        if (!sw_proc_child_check(&board)) return sw_error("invalid swarm worker launch", out, cap);
        child_checked = true;
        if (board) board_fd = CHILD_BOARD_FD;
        const char *mode = build_team_child_mode();
        return sw_packet(true, mode, strlen(mode), out, cap);
    }
    if (is(op, op_len, "workspace") && !len && !slot && child_checked && sw_proc_workspace_root())
        return sw_packet(true, "4", 1, out, cap);
    if (is(op, op_len, "workspace_protect") && !slot && child_checked) {
        const char *workspace = sw_proc_workspace_root();
        if (!workspace || tool_config || !len || len >= PATH_MAX || memchr(payload, 0, len) ||
            !tool_child_root_valid(4, workspace))
            return sw_error("cannot protect scoped worker configuration", out, cap);
        char path[PATH_MAX];
        memcpy(path, payload, len);
        path[len] = '\0';
        tool_config = realpath(path, NULL);
        if (!tool_config) return sw_error("cannot protect scoped worker configuration", out, cap);
        // Snapshot the sealed job's actual config/token before opening transport.
        tool_config_child_protect_init();
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (child_checked && !slot) {
        const char *build_op = is(op, op_len, "build_define") ? "build_define" :
            is(op, op_len, "build_validate") ? "build_validate" :
            is(op, op_len, "build_tool") ? "build_tool" : NULL;
        if (build_op && builder_ready)
            return build_team_child_dispatch(build_op, payload, len, 4, sw_proc_workspace_root(), out, cap);
    }
    if (is(op, op_len, "root_match") && !len && !slot && child_checked) {
        if (!sw_proc_root_match(tool_img_root())) return sw_error("delegated proxy root changed", out, cap);
        if (*build_team_child_mode()) {
            // The broker may resolve a relative --config during transport
            // startup. Discard its original cwd before enabling any tool.
            const char *workspace = sw_proc_workspace_root();
            if (!workspace || !tool_config || !tool_child_root_valid(4, workspace) || fchdir(4) < 0)
                return sw_error("builder scope unavailable", out, cap);
            builder_ready = true;
        }
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (is(op, op_len, "spawn") && parent_active && slot < SWARM_SLOTS)
        return sw_proc_spawn((unsigned)slot, payload, len, board_fd, out, cap);
    if (is(op, op_len, "poll") && parent_active && !len && slot < SWARM_SLOTS)
        return sw_proc_poll((unsigned)slot, out, cap);
    if (is(op, op_len, "patch_build") && parent_active && !len && slot < BUILD_TEAM_MEMBER_MAX)
        return sw_proc_patch_build((unsigned)slot, out, cap);
    if (is(op, op_len, "reap") && parent_active && !len && !slot) {
        sw_proc_reap();
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (is(op, op_len, "stop") && !len && !slot && !child_checked) {
        size_t n = sw_proc_stop(out, cap);
        if (board_fd >= 0) close(board_fd);
        board_fd = -1;
        parent_active = false;
        return n;
    }
    if (is(op, op_len, "pause") && !len && slot <= 25 && (parent_active || child_checked)) {
        struct timespec delay = { .tv_nsec = (long)slot * 1000000L };
        if (nanosleep(&delay, NULL) < 0 && errno != EINTR)
            return sw_error("cannot wait for swarm activity", out, cap);
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (is(op, op_len, "board_post") && board_fd >= 0 &&
        ((parent_active && !slot) ||
         (child_checked && slot && slot <= SWARM_SLOTS && build_team_board_allowed(true))))
        return sw_board_post(board_fd, slot, payload, len, out, cap);
    if (op_len == 1 && board_fd >= 0) {
        if ((*op == 'y' && ((parent_active && len) || (child_checked && !len))) ||
            (*op == 'F' && parent_active && !len) ||
            (child_checked && ((*op == 'P' && slot && slot <= SWARM_SLOTS && build_team_board_allowed(true)) ||
              (*op == 'r' && len <= 3 && build_team_board_allowed(false)) ||
              ((*op == 't' || *op == 'T' || *op == 'F') && !len && build_team_board_allowed(false)))))
            return term_swarm_board(op, op_len, board_fd, payload, len, slot, out, cap);
    }
    return sw_error("invalid native swarm operation", out, cap);
}
