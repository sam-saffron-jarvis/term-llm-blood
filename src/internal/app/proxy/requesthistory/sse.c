#include "internal/app/proxy/requesthistory/record.h"
#include <stdlib.h>
#include <string.h>

#define PR_SSE_EVENT_MAX (1u << 20)

static int payload_space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* Return 1 for the stream terminator; otherwise retain the latest usage. */
static int dispatch(const char *payload, size_t len, json_t **usage) {
    while (len && payload_space(*payload)) {
        payload++;
        len--;
    }
    while (len && payload_space(payload[len - 1]))
        len--;
    if (!len)
        return 0;
    if (len == 6 && memcmp(payload, "[DONE]", 6) == 0)
        return 1;

    json_t *event = json_loadb(payload, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *found = NULL;
    if (json_is_object(event)) {
        json_t *type = json_object_get(event, "type");
        json_t *object = json_object_get(event, "object");
        json_t *choices = json_object_get(event, "choices");
        json_t *counts = json_object_get(event, "usage");
        int chat_counts = json_object_get(counts, "prompt_tokens") ||
                          json_object_get(counts, "completion_tokens");
        if (strcmp(js_text(event, "type"), "response.completed") == 0) {
            json_t *response = json_object_get(event, "response");
            if (json_is_object(response))
                found = pr_usage(response);
        } else if (!type &&
                   (!object || strcmp(js_text(event, "object"), "chat.completion.chunk") == 0) &&
                   ((json_is_array(choices) && json_array_size(choices) == 0) ||
                    (!choices && (object || chat_counts)))) {
            found = pr_usage(event);
        }
    }
    json_decref(event);
    if (found) {
        json_decref(*usage);
        *usage = found;
    }
    return 0;
}

json_t *pr_sse(const char *data, size_t len) {
    if (!data || !len)
        return NULL;
    size_t cap = len < PR_SSE_EVENT_MAX ? len : PR_SSE_EVENT_MAX;
    char *payload = malloc(cap);
    if (!payload)
        return NULL;

    size_t pos = 0, used = 0, event_start = 0;
    int have_data = 0, oversized = 0, done = 0;
    json_t *usage = NULL;
    while (pos < len) {
        size_t start = pos;
        while (pos < len && data[pos] != '\n' && data[pos] != '\r')
            pos++;
        size_t n = pos - start;
        if (pos < len && data[pos++] == '\r' && pos < len && data[pos] == '\n')
            pos++;
        if (!n) {
            if (!oversized && dispatch(payload, used, &usage)) {
                done = 1;
                break;
            }
            used = 0;
            have_data = oversized = 0;
            event_start = pos;
            continue;
        }
        if (pos - event_start > cap)
            oversized = 1;
        if (oversized || n < 5 || memcmp(data + start, "data:", 5) != 0)
            continue;
        start += 5;
        n -= 5;
        if (n && data[start] == ' ') {
            start++;
            n--;
        }
        /* Joined data values are no longer than their original wire span. */
        if (have_data)
            payload[used++] = '\n';
        memcpy(payload + used, data + start, n);
        used += n;
        have_data = 1;
    }
    if (!done && !oversized)
        dispatch(payload, used, &usage);
    free(payload);
    return usage;
}
