#include "internal/llm/providers/responses/responses.h"

#include <curl/curl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>

// Go's providerhttp.RetryableStatus and ChatGPT rate-limit parsing. Provider
// text is read only for numbers and a plan name; it is never repeated.

bool gpt_retryable_status(unsigned status) {
    return status == 408 || status == 425 || status == 429 || (status >= 500 && status <= 599);
}

// Saturate instead of wrapping a large server delay into an earlier retry.
static uint64_t scaled(unsigned long long value, uint64_t unit) {
    return value > UINT64_MAX / unit ? UINT64_MAX : value * unit;
}

static bool header_value(const char *line, size_t n, const char *name, char *out, size_t cap) {
    size_t len = strlen(name);
    if (n <= len || strncasecmp(line, name, len) || line[len] != ':') return false;
    const char *value = line + len + 1;
    n -= len + 1;
    while (n && (*value == ' ' || *value == '\t')) { ++value; --n; }
    while (n && (value[n - 1] == '\r' || value[n - 1] == '\n' || value[n - 1] == ' ')) --n;
    if (n >= cap) return false;
    memcpy(out, value, n);
    out[n] = 0;
    return true;
}

// A positive integer first token, as Go's ParseRetryAfterValue reads it.
static unsigned long long count(const char *value) {
    if (*value < '0' || *value > '9') return 0;
    char *end = NULL;
    unsigned long long number = strtoull(value, &end, 10);
    return !*end || strchr(" ,;.", *end) ? number : 0;
}

void gpt_http_header(GptHttpHeaders *headers, const char *line, size_t n) {
    char value[128];
    if (header_value(line, n, "Retry-After-Ms", value, sizeof value)) {
        headers->retry_after_ms = count(value);
    } else if (header_value(line, n, "Retry-After", value, sizeof value)) {
        headers->retry_after = scaled(count(value), 1000);
        if (!headers->retry_after) {
            time_t when = curl_getdate(value, NULL), now = time(NULL);
            if (when > now) headers->retry_after = scaled((unsigned long long)(when - now), 1000);
        }
    } else if (header_value(line, n, "X-Codex-Primary-Reset-After-Seconds", value, sizeof value)) {
        headers->codex_reset = scaled(count(value), 1000);
    } else if (header_value(line, n, "X-Codex-Primary-Used-Percent", value, sizeof value)) {
        headers->primary_used = (unsigned)(count(value) % 1000);
    } else if (header_value(line, n, "X-Codex-Secondary-Used-Percent", value, sizeof value)) {
        headers->secondary_used = (unsigned)(count(value) % 1000);
    }
}

uint64_t gpt_retry_after(const GptHttpHeaders *headers, unsigned status, const char *body, size_t n) {
    uint64_t header = headers->retry_after_ms ? headers->retry_after_ms : headers->retry_after;
    if (header || status != 429) return header;
    if (headers->codex_reset) return headers->codex_reset;
    json_t *root = n ? json_loadb(body, n, 0, NULL) : NULL;
    json_t *error = json_object_get(root, "error");
    json_int_t seconds = json_integer_value(json_object_get(error, "resets_in_seconds"));
    json_int_t at = json_integer_value(json_object_get(error, "resets_at"));
    json_decref(root);
    time_t now = time(NULL);
    if (seconds <= 0 && at > (json_int_t)now) seconds = at - (json_int_t)now;
    return seconds > 0 ? scaled((unsigned long long)seconds, 1000) : 0;
}

// Go's fallback: 1s doubling with jitter in [0.5, 1.5], capped at 30s.
uint64_t gpt_retry_backoff(unsigned attempt, unsigned random) {
    uint64_t base = 1000ull << (attempt > 6 ? 5 : attempt ? attempt - 1 : 0);
    uint64_t wait = base / 2 + base * (random % 1001) / 1000;
    return wait > 30000 ? 30000 : wait;
}

// Go's formatDuration.
void gpt_duration(char *out, size_t cap, uint64_t ms) {
    unsigned long long seconds = ms / 1000;
    if (seconds < 60) snprintf(out, cap, "%llu seconds", seconds);
    else if (seconds < 3600 && seconds % 60) snprintf(out, cap, "%llum %llus", seconds / 60, seconds % 60);
    else if (seconds < 3600) snprintf(out, cap, "%llu minutes", seconds / 60);
    else if (seconds % 3600 / 60) snprintf(out, cap, "%lluh %llum", seconds / 3600, seconds % 3600 / 60);
    else snprintf(out, cap, "%llu hours", seconds / 3600);
}

static bool plan_name(const char *s) {
    size_t n = s ? strlen(s) : 0;
    if (!n || n > 24) return false;
    for (size_t i = 0; i < n; ++i)
        if (!((s[i] >= 'a' && s[i] <= 'z') || s[i] == '_' || s[i] == '-')) return false;
    return true;
}

static bool overloaded(json_t *error) {
    const char *code = json_string_value(json_object_get(error, "code"));
    const char *type = json_string_value(json_object_get(error, "type"));
    return (code && strstr(code, "overloaded")) || (type && strstr(type, "overloaded"));
}

void gpt_status_message(char *out, size_t cap, unsigned status, const GptHttpHeaders *headers,
                        const char *body, size_t n) {
    json_t *root = n ? json_loadb(body, n, 0, NULL) : NULL;
    json_t *error = json_object_get(root, "error");
    uint64_t wait = gpt_retry_after(headers, status, body, n);
    char reset[64];
    gpt_duration(reset, sizeof reset, wait);
    if (status == 529 || (status >= 400 && overloaded(error))) {
        snprintf(out, cap, "ChatGPT is overloaded (HTTP %u). Try again shortly.", status);
    } else if (status == 429 && wait) {
        const char *plan = json_string_value(json_object_get(error, "plan_type"));
        char used[64] = "";
        if (headers->primary_used && headers->secondary_used)
            snprintf(used, sizeof used, " (usage: primary %u%%, weekly %u%%)",
                     headers->primary_used, headers->secondary_used);
        else if (headers->primary_used)
            snprintf(used, sizeof used, " (usage: primary %u%%)", headers->primary_used);
        else if (headers->secondary_used)
            snprintf(used, sizeof used, " (usage: weekly %u%%)", headers->secondary_used);
        snprintf(out, cap, "ChatGPT usage limit reached (HTTP 429%s%s%s). Resets in %s%s.",
                 plan_name(plan) ? ", " : "", plan_name(plan) ? plan : "",
                 plan_name(plan) ? " plan" : "", reset, used);
    } else {
        snprintf(out, cap, "%s", gpt_http_error(status));
    }
    json_decref(root);
}
