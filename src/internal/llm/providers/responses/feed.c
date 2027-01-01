#include "internal/llm/factory/provider.h"

#include <stdlib.h>
#include <string.h>

// Store framing state in the allocation owned by Gpt.pending. Gpt.used
// counts only payload bytes, not this header.
typedef struct {
    enum { FEED_UNKNOWN, FEED_SSE, FEED_JSON, FEED_EOF } mode;
    size_t event_capacity;
    enum { SSE_DATA, SSE_IGNORE, SSE_ERROR } bedrock_event;
    char bytes[];
} FeedState;

static int feed_error(Gpt *s, const char *message) {
    s->failed = true;
    if (!s->error) s->error = message;
    return -1;
}

static bool reserve(char **buffer, size_t *capacity, size_t header, size_t need) {
    if (need <= *capacity) return true;
    size_t size = *capacity ? *capacity : 256;
    while (size < need) size *= 2;
    char *next = realloc(*buffer, header + size);
    if (!next) return false;
    *buffer = next;
    *capacity = size;
    return true;
}

static int append_pending(Gpt *s, const char *data, size_t n) {
    if (n > GPT_LIMIT - s->used) return feed_error(s, "ChatGPT response is too large");
    if (!reserve(&s->pending, &s->capacity, sizeof(FeedState), s->used + n))
        return feed_error(s, "Could not allocate ChatGPT response buffer");
    if (n) {
        FeedState *state = (FeedState *)s->pending;
        memcpy(state->bytes + s->used, data, n);
        s->used += n;
    }
    return 0;
}

static bool json_space(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

static int dispatch(Gpt *s, json_t *event) {
    int rc = gpt_event(s, event);
    if (rc != 0 || s->failed) return feed_error(s, "Invalid ChatGPT event");
    return 0;
}

static int feed_record(Gpt *s) {
    FeedState *state = (FeedState *)s->pending;
    int event_type = state->bedrock_event;
    state->bedrock_event = SSE_DATA;
    if (!s->event_len) return 0;
    // Every data line appended one LF. SSE removes the final one on dispatch.
    const char *data = s->event_data;
    size_t n = s->event_len - 1;
    s->event_len = 0;
    if (s->bedrock_messages) {
        // Go skips whitespace-only SSE records before interpreting event names.
        // Reuse the final LF slot for a terminator; do not trim nonblank JSON.
        s->event_data[n] = '\0';
        const unsigned char *p = (const unsigned char *)data;
        size_t width;
        while ((width = provider_go_space(p))) p += width;
        if (!*p) return 0;
    }
    while (n && json_space(*data)) { ++data; --n; }
    while (n && json_space(data[n - 1])) --n;
    // The sentinel is not a Responses completion event.
    if (n == 6 && memcmp(data, "[DONE]", n) == 0) {
        if (s->bedrock_messages && !s->completed) return feed_error(s, "Bedrock: missing message_stop");
        return 0;
    }
    if (event_type == SSE_IGNORE) return 0;
    if (event_type == SSE_ERROR) return feed_error(s, "Bedrock: SSE provider error");
    json_t *event = json_loadb(data, n, JSON_REJECT_DUPLICATES, NULL);
    int rc = json_is_object(event) ? dispatch(s, event) : feed_error(s, "Invalid ChatGPT event JSON");
    json_decref(event);
    return rc;
}

static int feed_line(Gpt *s, const char *line, size_t n) {
    if (n && line[n - 1] == '\r') --n;
    if (!n) return feed_record(s);
    // Bedrock's SSE source uses the named event before inspecting JSON.
    // In particular a ping/extension cannot smuggle a terminal or tool call.
    if (s->bedrock_messages && n >= 6 && !memcmp(line, "event:", 6)) {
        static const char *const names[] = {"message_start", "message_delta", "message_stop",
            "content_block_start", "content_block_delta", "content_block_stop"};
        size_t start = n > 6 && line[6] == ' ' ? 7 : 6;
        const char *name = line + start;
        size_t len = n - start;
        FeedState *state = (FeedState *)s->pending;
        state->bedrock_event = len ? SSE_IGNORE : SSE_DATA;
        if (len == 5 && !memcmp(name, "error", len)) state->bedrock_event = SSE_ERROR;
        for (size_t i = 0; i < sizeof names / sizeof *names; ++i) {
            if (len == strlen(names[i]) && !memcmp(name, names[i], len)) state->bedrock_event = SSE_DATA;
        }
        return 0;
    }
    if (n < 4 || memcmp(line, "data", 4) != 0 || (n > 4 && line[4] != ':')) return 0;
    size_t value = n > 4 ? 5 : 4;
    if (value < n && line[value] == ' ') ++value;
    size_t len = n - value;
    if (len >= GPT_LIMIT - s->event_len) return feed_error(s, "ChatGPT event is too large");
    FeedState *state = (FeedState *)s->pending;
    if (!reserve(&s->event_data, &state->event_capacity, 0, s->event_len + len + 1))
        return feed_error(s, "Could not allocate ChatGPT event buffer");
    memcpy(s->event_data + s->event_len, line + value, len);
    s->event_len += len;
    s->event_data[s->event_len++] = '\n';
    return 0;
}

static int feed_sse(Gpt *s, const char *data, size_t n) {
    while (n) {
        const char *lf = memchr(data, '\n', n);
        size_t len = lf ? (size_t)(lf - data) : n;
        if (!lf || s->used) {
            if (append_pending(s, data, len) < 0) return -1;
            if (!lf) break;
            FeedState *state = (FeedState *)s->pending;
            if (feed_line(s, state->bytes, s->used) < 0) return -1;
            s->used = 0;
        } else {
            if (len > GPT_LIMIT) return feed_error(s, "ChatGPT response line is too large");
            if (feed_line(s, data, len) < 0) return -1;
        }
        data = lf + 1;
        n -= len + 1;
    }
    return 0;
}

static int feed_json(Gpt *s) {
    FeedState *state = (FeedState *)s->pending;
    json_t *response = json_loadb(state->bytes, s->used, JSON_REJECT_DUPLICATES, NULL);
    extern int gpt_uses_responses(void);
    if(!gpt_uses_responses()){
        int status=json_is_object(response)?dispatch(s,response):-1;
        json_decref(response);return status;
    }
    json_t *error = json_object_get(response, "error");
    const char *status = json_string_value(json_object_get(response, "status"));
    if (!status || strcmp(status, "completed") != 0 ||
        !json_is_array(json_object_get(response, "output")) || (error && !json_is_null(error))) {
        json_decref(response);
        return feed_error(s, "Invalid or incomplete ChatGPT JSON response");
    }
    json_t *event = json_pack("{s:s,s:O}", "type", "response.completed", "response", response);
    json_decref(response);
    if (!event) return feed_error(s, "Could not allocate ChatGPT completion event");
    int rc = dispatch(s, event);
    json_decref(event);
    return rc;
}

int gpt_feed(Gpt *s, const char *data, size_t n, bool eof) {
    if (s->failed) return -1;
    if (n && (!data || memchr(data, '\0', n))) return feed_error(s, "Invalid ChatGPT response bytes");
    if (n && !s->pending) {
        if (!reserve(&s->pending, &s->capacity, sizeof(FeedState), 1))
            return feed_error(s, "Could not allocate ChatGPT response buffer");
        *(FeedState *)s->pending = (FeedState){0};
    }
    FeedState *state = (FeedState *)s->pending;
    // The reader can retry EOF with a larger output buffer. Do not dispatch twice.
    if (state && state->mode == FEED_EOF)
        return n ? feed_error(s, "Unexpected ChatGPT response bytes after EOF") : 0;
    if (n && state->mode == FEED_UNKNOWN) {
        size_t prefix = 0;
        while (prefix < n && json_space(data[prefix])) ++prefix;
        if (append_pending(s, data, prefix) < 0) return -1;
        data += prefix;
        n -= prefix;
        state = (FeedState *)s->pending;
        if (n) {
            state->mode = *data == '{' ? FEED_JSON : FEED_SSE;
            if (state->mode == FEED_SSE) {
                // Leading whitespace can include empty records but no data.
                size_t start = s->used;
                while (start && state->bytes[start - 1] != '\n') --start;
                memmove(state->bytes, state->bytes + start, s->used - start);
                s->used -= start;
            }
        }
    }
    if (state && state->mode == FEED_JSON) {
        if (append_pending(s, data, n) < 0) return -1;
        if (eof && feed_json(s) < 0) return -1;
    } else {
        if (n && feed_sse(s, data, n) < 0) return -1;
        if (eof && s->bedrock_messages && s->pending) {
            // Go dispatches the last SSE record at a clean HTTP EOF even
            // without the final blank line. An incomplete JSON event fails.
            if (s->used && feed_line(s, ((FeedState *)s->pending)->bytes, s->used) < 0) return -1;
            s->used = 0;
            if (feed_record(s) < 0) return -1;
        }
        if (eof && (s->used || s->event_len))
            return feed_error(s, "Truncated ChatGPT response stream");
    }
    if (eof) {
        if (!s->completed) return feed_error(s, "ChatGPT response did not complete");
        ((FeedState *)s->pending)->mode = FEED_EOF;
    }
    return 0;
}
