#include "internal/app/serve/jobs/runner/result.h"

/* A process can emit arbitrary bytes, or be clipped mid-codepoint. */
json_t *js_output(const char *text) {
    if (!text)
        text = "";
    json_t *value = json_string(text);
    if (value)
        return value;

    size_t len = strlen(text);
    if (len > (SIZE_MAX - 1) / 3)
        return NULL;
    char *clean = malloc(3 * len + 1);
    if (!clean)
        return NULL;
    const unsigned char *p = (const unsigned char *)text;
    char *dst = clean;
    for (size_t i = 0; i < len;) {
        unsigned char c = p[i];
        size_t n = c < 0x80 ? 1 : c < 0xc2 ? 0 : c < 0xe0 ? 2 : c < 0xf0 ? 3 : c <= 0xf4 ? 4 : 0;
        if (n > len - i)
            n = 0;
        for (size_t j = 1; j < n; j++) {
            if ((p[i + j] & 0xc0) != 0x80)
                n = 0;
        }
        if (n >= 3 && ((c == 0xe0 && p[i + 1] < 0xa0) || (c == 0xed && p[i + 1] >= 0xa0) ||
                       (c == 0xf0 && p[i + 1] < 0x90) || (c == 0xf4 && p[i + 1] >= 0x90)))
            n = 0;
        if (n) {
            memcpy(dst, p + i, n);
            dst += n;
            i += n;
        } else {
            memcpy(dst, "\xef\xbf\xbd", 3);
            dst += 3;
            i++;
        }
    }
    value = json_stringn(clean, (size_t)(dst - clean));
    free(clean);
    return value;
}

int js_finish(sqlite3 *db, json_t *run, const char *status, int code, const char *out, const char *err,
              int truncated, int llm) {
    if (!json_is_object(run) || !*js_text(run, "id") || !status)
        return -1;

    const char *prev = js_text(run, "status");
    if (strcmp(prev, "running") &&
        (strcmp(status, "cancelled") ||
         (strcmp(prev, "queued") && strcmp(prev, "claimed") && strcmp(prev, "cancel_requested"))))
        return -1;
    const char *reason;
    if (!strcmp(status, "succeeded"))
        reason = "natural_completion";
    else if (!strcmp(status, "failed"))
        reason = "exception";
    else if (!strcmp(status, "cancelled"))
        reason = "cancelled";
    else if (!strcmp(status, "timed_out"))
        reason = "timeout";
    else
        return -1;

    char now[32];
    js_now(time(NULL), now);
    json_t *fields =
        json_pack("{s:s,s:s,s:s,s:i,s:s,s:b}", "status", status, "finished_at", now, "updated_at", now,
                  "exit_code", code, "exit_reason", reason, "truncated", !!truncated);
    if (!fields)
        return -1;
    int rc = json_object_set_new(fields, llm ? "response" : "stdout", js_output(out)) ||
             json_object_set_new(fields, "stderr", js_output(err)) || json_object_update(run, fields);
    json_decref(fields);
    if (rc || js_put(db, "runs", run, 0) != 0)
        return -1;
    return js_event(db, js_text(run, "id"), js_text(run, "status"), "run finished") == 0 ? 0 : -1;
}
