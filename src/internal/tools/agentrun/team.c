#define _POSIX_C_SOURCE 200809L
#include "macos/compat.h"
#include "internal/tools/agentrun/team.h"
#include "internal/tools/agentrun/event.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/llm/providers/responses/responses.h"
#include "internal/tools/local_tools.h"
#include "internal/swarm/native.h"

#include <inttypes.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

// All mutable state belongs to the interactive parent event loop. Launched
// members run independently; tick performs bounded nonblocking reads/reaps.
enum {
    TEAM_LIMIT = 32, MEMBER_LIMIT = 8, JOB_LIMIT = 1024 * 1024,
    PACKET_LIMIT = 64 * 1024, TEXT_LIMIT = 8192,
    MEMBER_DEADLINE_MS = 125000, TERM_GRACE_MS = 250, GENERATION = 1,
};

enum status { QUEUED, RUNNING, CANCELLING, COMPLETED, FAILED, CANCELLED, INTERRUPTED };
static const char *const status_name[] = {
    "queued", "running", "cancelling", "completed", "failed", "cancelled", "interrupted",
};

struct member {
    enum status status;
    char id[33], model[265], agent[256], effort[8];
    const char *error;
    json_t *output;
    background_steer *mail;
    uint64_t queued, ack;
};

struct team {
    uint64_t number, deadline, escalate;
    char handle[32];
    size_t count, cap;
    int board;
    sw_proc_team *proc;
    enum status status, stopping;
    const char *error;
    bool forgotten, collected, killed;
    struct member members[MEMBER_LIMIT];
};

static struct team teams[TEAM_LIMIT];
static uint64_t serial;

static uint64_t now_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (uint64_t)ts.tv_sec * 1000 + (uint64_t)ts.tv_nsec / 1000000;
}

static void seal_member(struct member *member) {
    if (!member->mail) return;
    background_steer_seal(member->mail);
    (void)background_steer_state(member->mail, &member->queued, &member->ack);
    background_steer_destroy(member->mail);
    member->mail = NULL;
}

static void close_runtime(struct team *team) {
    for (size_t i = 0; i < team->count; ++i) seal_member(&team->members[i]);
    sw_proc_team_free(team->proc);
    team->proc = NULL;
    if (team->board >= 0) close(team->board);
    team->board = -1;
}

static void clear_team(struct team *team) {
    close_runtime(team);
    for (size_t i = 0; i < team->count; ++i) json_decref(team->members[i].output);
    *team = (struct team){.board = -1};
}

static const char *steering(uint64_t queued, uint64_t ack, bool closed) {
    if (!queued) return "";
    if (ack == queued) return "applied";
    return closed ? "unapplied" : "queued";
}

static json_t *team_row(const struct team *team, bool detail, uint64_t sequence,
                        size_t selected) {
    unsigned counts[INTERRUPTED + 1] = {0};
    json_t *members = json_array();
    if (!members) return NULL;
    for (size_t i = 0; i < team->count; ++i) {
        const struct member *m = &team->members[i];
        counts[m->status]++;
        uint64_t queued = m->queued, ack = m->ack;
        bool closed = !m->mail || background_steer_state(m->mail, &queued, &ack);
        json_t *value = json_pack("{s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:I,s:I}",
                                  "id", m->id, "agent", m->agent, "provider", "chatgpt",
                                  "model", m->model, "effort", m->effort, "status", status_name[m->status],
                                  "output", detail && m->output ? json_string_value(m->output) : "",
                                  "error", m->error ? m->error : "",
                                  "steering_sequence", (json_int_t)queued, "steering_ack", (json_int_t)ack);
        if (!value || json_object_set_new(value, "steering", json_string(steering(queued, ack, closed))) < 0) {
            json_decref(value);
            json_decref(members);
            return NULL;
        }
        if (json_array_append_new(members, value) < 0) {
            json_decref(members);
            return NULL;
        }
    }
    json_t *result = json_pack("{s:s,s:i,s:s,s:s,s:s,s:i,s:i,s:i,s:i,s:i,s:i,s:i,s:O}",
                               "handle", team->handle, "generation", GENERATION, "status", status_name[team->status],
                               "output", "", "error", team->error ? team->error : "", "total", (int)team->count,
                               "queued", (int)counts[QUEUED], "running", (int)counts[RUNNING],
                               "completed", (int)counts[COMPLETED], "failed", (int)counts[FAILED],
                               "cancelled", (int)counts[CANCELLED], "interrupted", (int)counts[INTERRUPTED],
                               "members", members);
    json_decref(members);
    if (result && sequence &&
        (json_object_set_new(result, "steering", json_string("queued")) < 0 ||
         json_object_set_new(result, "steering_sequence", json_integer((json_int_t)sequence)) < 0 ||
         json_object_set_new(result, "member", json_string(team->members[selected].id)) < 0)) {
        json_decref(result);
        return NULL;
    }
    return result;
}

static char *receipt(const struct team *team, bool detail, uint64_t sequence, size_t selected) {
    json_t *row = team_row(team, detail, sequence, selected);
    char *text = row ? json_dumps(row, JSON_COMPACT) : NULL;
    json_decref(row);
    return text;
}

static size_t reply_team(struct team *team, bool detail, uint64_t sequence, size_t member,
                         uint8_t *out, size_t cap) {
    char *text = receipt(team, detail, sequence, member);
    if (!text) return sw_error("background team receipt unavailable", out, cap);
    size_t n = sw_packet(true, text, strlen(text), out, cap);
    free(text);
    if (!n) return sw_error("background team receipt exceeds buffer", out, cap);
    if (detail) {
        background_event_suppress(team->handle, GENERATION);
        team->collected = true;
    }
    return n;
}

static void finish_team(struct team *team) {
    if (team->forgotten) { clear_team(team); return; }
    close_runtime(team);
    enum background_event_status event = BACKGROUND_EVENT_COMPLETED;
    team->status = COMPLETED;
    if (team->stopping == CANCELLED) {
        team->status = CANCELLED;
        event = BACKGROUND_EVENT_CANCELLED;
    } else {
        for (size_t i = 0; i < team->count; ++i) {
            if (team->members[i].status == INTERRUPTED) {
                team->status = INTERRUPTED;
                event = BACKGROUND_EVENT_INTERRUPTED;
                break;
            }
            if (team->members[i].status == FAILED) {
                team->status = FAILED;
                event = BACKGROUND_EVENT_FAILED;
            }
        }
    }
    char *text = receipt(team, true, 0, 0);
    background_event_finish(team->handle, GENERATION, event, text);
    free(text);
}

static void stop_team(struct team *team, enum status reason, const char *error, uint64_t now) {
    if (!team->proc || team->stopping) return;
    team->stopping = reason;
    team->status = CANCELLING;
    team->error = error;
    team->escalate = now + TERM_GRACE_MS;
    for (size_t i = 0; i < team->count; ++i) {
        struct member *member = &team->members[i];
        seal_member(member);
        if (member->status == RUNNING) sw_proc_team_signal(team->proc, i, SIGTERM);
        else if (member->status == QUEUED) {
            member->status = reason;
            member->error = reason == CANCELLED ? "not started: cancelled" : "not started: interrupted";
        }
    }
}

static const char *worker_error(const char *message) {
    static const char *const errors[] = {
        "interrupted", "swarm member timed out", "swarm max-turns exceeded",
        "invalid provider tool call", "provider requested an unadvertised tool",
        "board tool failed", "provider refused", "provider round failed",
        "provider returned no final text", "provider final text exceeds 8 KiB",
        "provider request exceeds 8 MiB", "cannot encode provider request",
        "cannot reopen delegated proxy", "delegated proxy root changed",
        "cannot watch swarm worker signals", "cannot load workspace read tools",
    };
    for (size_t i = 0; i < sizeof errors / sizeof errors[0]; ++i)
        if (!strcmp(message, errors[i])) return errors[i];
    return "provider round failed";
}

static void parse_outcome(struct member *member, const uint8_t *packet, size_t len) {
    json_t *row = json_loadb((const char *)packet, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *output = json_object_get(row, "output"), *error = json_object_get(row, "error");
    member->status = FAILED;
    member->error = "invalid worker outcome";
    if (json_object_size(row) == 2 && json_is_string(output) && json_is_string(error)) {
        size_t size = json_string_length(output);
        const char *message = json_string_value(error);
        if (size && size <= TEXT_LIMIT && !*message) {
            member->status = COMPLETED;
            member->error = NULL;
            member->output = json_incref(output);
        } else if (!size && *message) {
            member->error = worker_error(message);
            if (!strcmp(message, "interrupted")) member->status = INTERRUPTED;
        }
    }
    json_decref(row);
}

static void tick_team(struct team *team, uint64_t now) {
    if (!team->proc) return;
    if (!team->stopping && now >= team->deadline)
        stop_team(team, INTERRUPTED, "background team deadline exceeded", now);
    bool kill = team->stopping && !team->killed && now >= team->escalate;
    if (kill) team->killed = true;
    bool pending = false;
    for (size_t i = 0; i < team->count; ++i) {
        struct member *m = &team->members[i];
        if (m->status != RUNNING) continue;
        if (kill) sw_proc_team_signal(team->proc, i, SIGKILL);
        uint8_t packet[PACKET_LIMIT];
        size_t len;
        enum sw_worker_state state = sw_proc_team_poll(team->proc, i, packet, sizeof packet, &len);
        if (state == SW_WORKER_PENDING || state == SW_WORKER_BROKEN) {
            if (state == SW_WORKER_BROKEN) stop_team(team, INTERRUPTED, "worker supervision interrupted", now);
            pending = true;
            continue;
        }
        seal_member(m);
        if (team->stopping) {
            m->status = team->stopping;
            m->error = team->error;
        } else if (state == SW_WORKER_LOST || state == SW_WORKER_INTERRUPTED) {
            m->status = INTERRUPTED;
            m->error = "background member interrupted";
        } else if (state == SW_WORKER_DONE) parse_outcome(m, packet, len);
        else {
            m->status = FAILED;
            m->error = "background member process failed";
        }
    }
    if (!pending) finish_team(team);
}

static void tick(void) {
    uint64_t now = now_ms();
    for (size_t i = 0; i < TEAM_LIMIT; ++i) tick_team(&teams[i], now);
}

bool background_team_busy(void) {
    tick();
    for (size_t i = 0; i < TEAM_LIMIT; ++i) if (teams[i].proc) return true;
    return false;
}

static struct team *find_team(const uint8_t *handle, size_t len) {
    if (len <= 5 || len > 25 || memcmp(handle, "team-", 5)) return NULL;
    for (size_t i = 0; i < TEAM_LIMIT; ++i) {
        struct team *team = &teams[i];
        if (team->number && !team->forgotten && strlen(team->handle) == len && !memcmp(team->handle, handle, len))
            return team;
    }
    return NULL;
}

static const char *bounded_string(json_t *obj, const char *key, size_t limit) {
    json_t *value = json_object_get(obj, key);
    const char *text = json_string_value(value);
    size_t len = json_string_length(value);
    return text && len && len <= limit && strlen(text) == len ? text : NULL;
}

static bool member_metadata(struct member *member, json_t *row, size_t index) {
    if (json_object_size(row) != 4) return false;
    const char *agent = bounded_string(row, "agent", sizeof member->agent - 1);
    const char *model = bounded_string(row, "model", 256);
    const char *effort = bounded_string(row, "effort", sizeof member->effort - 1);
    const char *wire = bounded_string(row, "job", JOB_LIMIT);
    if (!wire || !agent || !model || !effort) return false;
    json_t *job = json_loads(wire, JSON_REJECT_DUPLICATES, NULL);
    const char *selector = bounded_string(job, "model", 256);
    const char *id = bounded_string(job, "id", sizeof member->id - 1);
    json_t *worker = json_object_get(job, "member");
    json_t *route = selector ? gpt_model(selector, NULL) : NULL;
    const char *effective_model = tool_str(route, "model");
    const char *effective_effort = tool_str(json_object_get(route, "reasoning"), "effort");
    bool valid_id = id && ((id[0] >= 'a' && id[0] <= 'z') || (id[0] >= 'A' && id[0] <= 'Z'));
    for (size_t i = 1; valid_id && id[i]; ++i) {
        char c = id[i];
        valid_id = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                   (c >= '0' && c <= '9') || c == '-' || c == '_';
    }
    bool exact = json_object_size(job) == 9 && valid_id &&
                 json_is_integer(worker) && json_integer_value(worker) == (json_int_t)(index + 1) &&
                 effective_model && effective_effort && !strcmp(effective_model, model) && !strcmp(effective_effort, effort);
    if (exact) {
        memcpy(member->id, id, strlen(id) + 1);
        memcpy(member->agent, agent, strlen(agent) + 1);
        memcpy(member->effort, effort, strlen(effort) + 1);
        snprintf(member->model, sizeof member->model, "chatgpt:%s", selector);
    }
    json_decref(route);
    json_decref(job);
    return exact;
}

static bool seed_board(const struct team *team) {
    json_t *names = json_array();
    if (!names) return false;
    for (size_t i = 0; i < team->count; ++i) {
        if (json_array_append_new(names, json_string(team->members[i].id)) != 0) {
            json_decref(names);
            return false;
        }
    }
    char *roster = json_dumps(names, JSON_COMPACT);
    json_decref(names);
    if (!roster) return false;
    uint8_t seeded[256];
    size_t n = term_swarm_board((const uint8_t *)"y", 1, team->board,
                                (const uint8_t *)roster, strlen(roster), 1, seeded, sizeof seeded);
    free(roster);
    if (!n || seeded[0] != '+') return false;
    for (size_t i = 0; i < team->count; ++i) {
        const struct member *member = &team->members[i];
        json_t *value = json_string(member->agent);
        char *quoted = value ? json_dumps(value, JSON_ENCODE_ANY | JSON_COMPACT) : NULL;
        json_decref(value);
        if (!quoted) return false;
        char message[4096];
        int len = snprintf(message, sizeof message, "Swarm roster: %s=%s", member->id, quoted);
        free(quoted);
        uint8_t reply[256];
        if (len <= 0 || (size_t)len >= sizeof message ||
            !sw_board_post(team->board, 0, (const uint8_t *)message, (size_t)len, reply, sizeof reply) ||
            reply[0] != '+') return false;
    }
    return true;
}

static struct team *reserve_slot(size_t count, size_t cap) {
    struct team *empty = NULL, *old = NULL;
    size_t occupied = 0;
    for (size_t i = 0; i < TEAM_LIMIT; ++i) {
        struct team *team = &teams[i];
        if (team->proc) {
            if (team->cap < cap) cap = team->cap;
            for (size_t j = 0; j < team->count; ++j) occupied += team->members[j].status == RUNNING;
        } else if (!team->number && !empty) empty = team;
        else if (team->number && team->collected && (!old || team->number < old->number)) old = team;
    }
    if (occupied + count > cap) return NULL;
    // Keep every uncollected receipt through this chat. Under pressure, only
    // one already collected generation may be evicted to admit a new roster.
    return empty ? empty : old;
}

static size_t start(const uint8_t *payload, size_t len, uint64_t slot, uint8_t *out, size_t cap) {
    if (!len || len > (size_t)MEMBER_LIMIT * JOB_LIMIT * 2 + 4096 || !payload || serial == UINT64_MAX ||
        slot > (uint64_t)INT_MAX + 1)
        return sw_error("invalid approved background team", out, cap);
    json_t *request = json_loadb((const char *)payload, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *jobs = json_object_get(request, "jobs"), *wake = json_object_get(request, "wake");
    json_t *limit = json_object_get(request, "concurrency");
    size_t count = json_array_size(jobs);
    json_int_t budget = json_integer_value(limit);
    const char *error = "invalid approved background team";
    struct team pending = {.board = -1, .count = count};
    if (json_object_size(request) != 3 || !json_is_boolean(wake) || !json_is_integer(limit) ||
        count < 2 || count > MEMBER_LIMIT || budget < (json_int_t)count || budget > MEMBER_LIMIT) {
        json_decref(request);
        return sw_error(error, out, cap);
    }
    pending.cap = (size_t)budget;
    int fds[MEMBER_LIMIT];
    for (size_t i = 0; i < count; ++i) fds[i] = -1;
    for (size_t i = 0; i < count; ++i)
        if (!member_metadata(&pending.members[i], json_array_get(jobs, i), i)) goto fail;
    tick();
    struct team *team = reserve_slot(count, pending.cap);
    if (!team) { error = "background team capacity reached"; goto fail; }
    pending.number = serial + 1;
    snprintf(pending.handle, sizeof pending.handle, "team-%" PRIu64, pending.number);
    if (strlen(pending.handle) >= cap) goto fail;
    pending.proc = sw_proc_team_create(tool_img_root(), slot ? (int)(slot - 1) : -1, count);
    pending.board = sw_board_create();
    error = "background team launcher unavailable";
    if (!pending.proc || pending.board < 0 || !seed_board(&pending)) goto fail;
    for (size_t i = 0; i < count; ++i) {
        pending.members[i].mail = background_steer_create(&fds[i]);
        if (!pending.members[i].mail) goto fail;
    }
    if (!background_event_begin(pending.handle, GENERATION, json_is_true(wake) ? BACKGROUND_EVENT_CONTINUE : BACKGROUND_EVENT_NOTICE)) {
        error = "background completion capacity reached";
        goto fail;
    }
    ++serial;
    if (team->number) clear_team(team);
    *team = pending;
    team->status = RUNNING;
    team->deadline = now_ms() + MEMBER_DEADLINE_MS;
    for (size_t i = 0; i < count; ++i) {
        const char *job = tool_str(json_array_get(jobs, i), "job");
        bool started = sw_proc_team_spawn(team->proc, i, (const uint8_t *)job, strlen(job), team->board, fds[i]);
        close(fds[i]);
        fds[i] = -1;
        if (started || sw_proc_team_tracked(team->proc, i)) team->members[i].status = RUNNING;
        if (!started) {
            // Do not retry after a partial admission. Give the parent the
            // real handle and transition to interrupted after draining.
            stop_team(team, INTERRUPTED, "background team launch interrupted", now_ms());
            break;
        }
    }
    for (size_t i = 0; i < count; ++i) if (fds[i] >= 0) close(fds[i]);
    json_decref(request);
    return sw_packet(true, team->handle, strlen(team->handle), out, cap);

fail:
    for (size_t i = 0; i < count; ++i) if (fds[i] >= 0) close(fds[i]);
    clear_team(&pending);
    json_decref(request);
    return sw_error(error, out, cap);
}

static bool op_is(const uint8_t *op, size_t n, const char *name) {
    return n == strlen(name) && !memcmp(op, name, n);
}

size_t background_team_dispatch(const uint8_t *op, size_t op_len, const uint8_t *payload,
                        size_t len, uint64_t slot, uint8_t *out, size_t cap) {
    if (op_is(op, op_len, "background_team_start")) return start(payload, len, slot, out, cap);
    if (op_is(op, op_len, "background_team_tick") && !len && !slot) {
        tick();
        return sw_packet(true, NULL, 0, out, cap);
    }
    if (op_is(op, op_len, "background_team_busy") && !len && !slot)
        return sw_packet(true, background_team_busy() ? "1" : "0", 1, out, cap);
    // Only called on chat exit, after reset has disarmed all deliveries.
    // Drain TERM, then escalate through the same nonblocking tick as cancel.
    // The workers also carry PDEATHSIG in case the parent itself is lost.
    if (op_is(op, op_len, "background_team_drain") && !len && !slot) {
        const struct timespec pause = {.tv_nsec = 10000000};
        for (unsigned attempt = 0; attempt < 75; ++attempt) {
            tick();
            bool live = false;
            for (size_t i = 0; i < TEAM_LIMIT; ++i) live |= teams[i].proc != NULL;
            if (!live) return sw_packet(true, NULL, 0, out, cap);
            nanosleep(&pause, NULL);
        }
        return sw_error("team cleanup deadline exceeded", out, cap);
    }
    if (op_is(op, op_len, "background_team_reset") && !len && !slot) {
        uint64_t now = now_ms();
        for (size_t i = 0; i < TEAM_LIMIT; ++i) {
            struct team *team = &teams[i];
            if (!team->number) continue;
            background_event_suppress(team->handle, GENERATION);
            team->forgotten = true;
            if (team->proc) stop_team(team, CANCELLED, "chat ended", now);
            else clear_team(team);
        }
        tick();
        return sw_packet(true, NULL, 0, out, cap);
    }
    bool steer = op_is(op, op_len, "background_team_steer");
    if (!payload || !len || (!steer && slot)) return sw_error("invalid background team operation", out, cap);
    const uint8_t *split = steer ? memchr(payload, '\n', len) : NULL;
    if (steer && !split) return sw_error("invalid background team steering request", out, cap);
    size_t head = split ? (size_t)(split - payload) : len;
    tick();
    struct team *team = find_team(payload, head);
    if (!team) return sw_error("unknown background team handle", out, cap);
    if (op_is(op, op_len, "background_team_status")) return reply_team(team, false, 0, 0, out, cap);
    if (op_is(op, op_len, "background_team_receipt")) {
        if (team->proc) return sw_error("background team has not finished", out, cap);
        return reply_team(team, true, 0, 0, out, cap);
    }
    if (op_is(op, op_len, "background_team_cancel")) {
        if (!team->proc) return sw_error("background team is not running", out, cap);
        stop_team(team, CANCELLED, "background team cancelled", now_ms());
        background_event_suppress(team->handle, GENERATION);
        return reply_team(team, false, 0, 0, out, cap);
    }
    if (steer) {
        if (team->status != RUNNING || slot >= team->count || team->members[slot].status != RUNNING)
            return sw_error("background team member is not running", out, cap);
        uint64_t sequence;
        int rc = background_steer_submit(team->members[slot].mail, split + 1, len - head - 1, &sequence);
        if (rc == 0) return sw_error("background team member already has pending steering", out, cap);
        if (rc == -1) return sw_error("background team member can no longer be steered", out, cap);
        if (rc != 1) return sw_error("invalid background team steering instruction", out, cap);
        return reply_team(team, false, sequence, (size_t)slot, out, cap);
    }
    return sw_error("invalid background team operation", out, cap);
}
