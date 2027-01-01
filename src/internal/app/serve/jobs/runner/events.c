#include "internal/app/serve/jobs/runner/events.h"
#include <errno.h>
#include <unistd.h>

// The wire format is private between the self-exec actor and scheduler, not
// provider JSON. Never transport arguments, provider call IDs, or tool output.
enum { PHASE, TOOL_START, TOOL_END, TURN, TURN_USAGE };
static const char phase_name[] = "provider_request";
static const char tool_name[] = "read_file";
static const char start_kind[] = "tool_start", end_kind[] = "tool_end";
static const char turn_kind[] = "turn_complete";

static int is_text(const uint8_t *raw, size_t len, const char *literal) {
    return raw && len == strlen(literal) && !memcmp(raw, literal, len);
}

uint64_t term_named_job_event(uint64_t op, const uint8_t *name, size_t len, uint64_t a, uint64_t b,
                        uint64_t c) {
    json_t *frame = NULL;
    switch (op) {
    case PHASE:
        if (is_text(name, len, phase_name))
            frame = json_pack("{s:s,s:s}", "type", "phase", "phase", phase_name);
        break;
    case TOOL_START:
    case TOOL_END:
        if (!is_text(name, len, tool_name) || a == 0 || a > NAMED_JOB_EVENT_COUNT_CAP || b > 1)
            break;
        if (op == TOOL_START)
            frame =
                json_pack("{s:s,s:s,s:i}", "type", start_kind, "tool", tool_name, "seq", (int)a);
        else
            frame = json_pack("{s:s,s:s,s:i,s:b}", "type", end_kind, "tool", tool_name, "seq",
                              (int)a, "success", (int)b);
        break;
    case TURN:
    case TURN_USAGE:
        if (a == 0 || a > NAMED_JOB_EVENT_COUNT_CAP || b > INT32_MAX || c > INT32_MAX)
            break;
        if (op == TURN)
            frame = json_pack("{s:s,s:i}", "type", turn_kind, "turn", (int)a);
        else
            frame = json_pack("{s:s,s:i,s:i,s:i}", "type", turn_kind, "turn", (int)a,
                              "input_tokens", (int)b, "output_tokens", (int)c);
        break;
    }
    if (!frame)
        return 0;
    char buf[NAMED_JOB_EVENT_LINE_CAP];
    size_t n = json_dumpb(frame, buf, sizeof(buf) - 1, JSON_COMPACT);
    json_decref(frame);
    if (!n || n >= sizeof(buf))
        return 0;
    buf[n++] = '\n';
    ssize_t written;
    do {
        written = write(4, buf, n);
    } while (written < 0 && errno == EINTR);
    return written == (ssize_t)n;
}

static int store_event(NamedJobEvents *r, sqlite3 *db, const char *rid, json_t *frame) {
    const char *kind = js_text(frame, "type");
    size_t fields = json_object_size(frame);
    json_t *data = NULL;
    char message[128];
    unsigned active_call = r->active_call, calls = r->calls, requests = r->requests,
             turns = r->turns;
    if (!strcmp(kind, "phase")) {
        if (fields != 2 || strcmp(js_text(frame, "phase"), phase_name) || active_call ||
            requests != turns)
            return -1;
        ++requests;
        snprintf(message, sizeof message, "%s", phase_name);
        data = json_pack("{s:s}", "text", phase_name);
    } else if (!strcmp(kind, start_kind) || !strcmp(kind, end_kind)) {
        int start = !strcmp(kind, start_kind);
        json_int_t seq = json_integer_value(json_object_get(frame, "seq"));
        json_t *success = json_object_get(frame, "success");
        if (strcmp(js_text(frame, "tool"), tool_name) || seq < 1 || seq > NAMED_JOB_EVENT_COUNT_CAP)
            return -1;
        char id[24];
        snprintf(id, sizeof id, "call-%u", (unsigned)seq);
        if (start) {
            if (fields != 3 || active_call || !turns || requests != turns || seq != calls + 1)
                return -1;
            active_call = ++calls;
            snprintf(message, sizeof message, "→ %s: %s", tool_name, tool_name);
            data = json_pack("{s:s,s:s,s:s}", "tool", tool_name, "info", tool_name, "id", id);
        } else {
            if (fields != 4 || seq != active_call || !json_is_boolean(success))
                return -1;
            active_call = 0;
            snprintf(message, sizeof message, "← %s (%s)", tool_name,
                     json_is_true(success) ? "ok" : "failed");
            data = json_pack("{s:s,s:b,s:s}", "tool", tool_name, "success", json_is_true(success),
                             "id", id);
        }
    } else if (!strcmp(kind, turn_kind)) {
        if (requests != turns + 1 ||
            json_integer_value(json_object_get(frame, "turn")) != turns + 1)
            return -1;
        ++turns;
        if (fields == 2) {
            snprintf(message, sizeof message, "turn %u complete", turns);
            data = json_pack("{s:i}", "turn", (int)turns);
        } else if (fields == 4) {
            json_t *input = json_object_get(frame, "input_tokens");
            json_t *output = json_object_get(frame, "output_tokens");
            json_int_t in = json_integer_value(input), out = json_integer_value(output);
            if (!json_is_integer(input) || !json_is_integer(output) || in < 0 || in > INT32_MAX ||
                out < 0 || out > INT32_MAX)
                return -1;
            snprintf(message, sizeof message, "turn %u complete (%d in, %d out tokens)", turns,
                     (int)in, (int)out);
            data = json_pack("{s:i,s:i,s:i}", "turn", (int)turns, "input_tokens", (int)in,
                             "output_tokens", (int)out);
        } else {
            return -1;
        }
    } else {
        return -1;
    }
    int rc = js_event_active(db, rid, kind, message, data);
    json_decref(data);
    if (!rc) {
        r->calls = calls;
        r->active_call = active_call;
        r->requests = requests;
        r->turns = turns;
    }
    return rc;
}

int named_job_events_drain(NamedJobEvents *r, int fd, sqlite3 *db, const char *rid) {
    char chunk[512];
    for (;;) {
        ssize_t n = read(fd, chunk, sizeof chunk);
        if (n < 0)
            return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? 0 : -1;
        if (n == 0)
            return r->used ? -1 : 1;
        for (ssize_t i = 0; i < n; i++) {
            if (chunk[i] != '\n') {
                if (r->used == sizeof(r->line) - 1)
                    return -1;
                r->line[r->used++] = chunk[i];
                continue;
            }
            if (++r->count > NAMED_JOB_EVENT_COUNT_CAP)
                return -1;
            json_t *frame = json_loadb(r->line, r->used, JSON_REJECT_DUPLICATES, NULL);
            r->used = 0;
            int rc = json_is_object(frame) ? store_event(r, db, rid, frame) : -1;
            json_decref(frame);
            if (rc)
                return -1;
        }
    }
}
