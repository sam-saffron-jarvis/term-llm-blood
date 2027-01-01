#include "internal/llm/factory/provider.h"

#include <limits.h>
#include <stdio.h>

static const char *gemini_string(json_t *value, size_t limit) {
    const char *text = json_string_value(value);
    size_t len = json_string_length(value);
    return text && len <= limit && !memchr(text, '\0', len) ? text : NULL;
}

static int gemini_emit(Gpt *s, json_t *delta, const char *finish, json_t *usage) {
    if (!delta) return -1;
    int rc = gpt_emit(s, delta, finish, usage);
    json_decref(delta);
    return rc;
}

static int gemini_text(Gpt *s, json_t *text, bool thought) {
    if (!gemini_string(text, GPT_LIMIT)) return -1;
    size_t len = json_string_length(text);
    if (!len) return 0;
    size_t *used = thought ? &s->reasoning_bytes : &s->text_bytes;
    if (*used > GPT_LIMIT - len) return -1;
    const char *key = thought ? "reasoning_content" : "content";
    if (gemini_emit(s, json_pack("{s:O}", key, text), NULL, NULL)) return -1;
    *used += len;
    return 0;
}

extern int provider_oc_signature(const char *,json_t *,json_t *);
extern size_t provider_oc_call_index(size_t);
static int gemini_call(Gpt *s, json_t *call, json_t *signature) {
    if (!json_is_object(call)) return -1;
    const char *name = gemini_string(json_object_get(call, "name"), 64);
    json_t *id_value = json_object_get(call, "id");
    const char *id = id_value ? gemini_string(id_value, 128) : "";
    json_t *args = json_object_get(call, "args");
    json_t *partial = json_object_get(call, "partialArgs");
    json_t *continuing = json_object_get(call, "willContinue");
    // This transport requests complete native function calls, not argument deltas.
    if (!name || !*name || !id || (args && !json_is_object(args)) ||
        (partial && (!json_is_array(partial) || json_array_size(partial))) ||
        (continuing && !json_is_false(continuing))) return -1;

    json_t *ids = json_object_get(s->calls, "gemini_ids");
    if (!ids) {
        if (json_object_set_new(s->calls, "gemini_ids", json_object())) return -1;
        ids = json_object_get(s->calls, "gemini_ids");
    }
    size_t index = json_object_size(ids);
    bool native = *id != '\0';
    char fallback[64];
    if (!native) {
        // Native IDs stay intact for function responses. Skip any already used ID.
        snprintf(fallback, sizeof fallback, "call_gemini_%zu", provider_oc_call_index(index));
        for (size_t suffix = 1; json_object_get(ids, fallback); ++suffix)
            snprintf(fallback, sizeof fallback, "call_gemini_%zu_%zu", index, suffix);
        id = fallback;
    }
    json_t *previous = json_object_get(ids, id);
    if (!previous && index >= 65536) return -1;
    char *encoded = args ? json_dumps(args, JSON_COMPACT | JSON_SORT_KEYS) : NULL;
    if (args && (!encoded || strlen(encoded) > GPT_LIMIT)) {
        free(encoded);
        return -1;
    }
    json_t *fn = json_pack("{s:s,s:s}", "name", name, "arguments", encoded ? encoded : "{}");
    free(encoded);
    if (!fn) return -1;
    int rc;
    if (previous) {
        // Only a native ID identifies a replay; identical anonymous calls may be distinct.
        rc = json_equal(previous, fn) ? 0 : -1;
    } else if (provider_oc_signature(id, fn, signature) || json_object_set(ids, id, native ? fn : json_null())) {
        rc = -1;
    } else {
        json_t *delta = json_pack("{s:[{s:I,s:s,s:s,s:O}]}", "tool_calls",
                                  "index", (json_int_t)index, "id", id,
                                  "type", "function", "function", fn);
        rc = gemini_emit(s, delta, NULL, NULL);
    }
    json_decref(fn);
    return rc;
}

static json_int_t gemini_count(json_t *usage, const char *key) {
    json_t *value = json_object_get(usage, key);
    return !value ? 0 : json_is_integer(value) ? json_integer_value(value) : -1;
}

static int gemini_usage(json_t *meta, json_t **usage) {
    if (!json_is_object(meta)) return -1;
    json_int_t prompt = gemini_count(meta, "promptTokenCount");
    json_int_t candidates = gemini_count(meta, "candidatesTokenCount");
    json_int_t thoughts = gemini_count(meta, "thoughtsTokenCount");
    json_int_t total = gemini_count(meta, "totalTokenCount");
    json_int_t cached = gemini_count(meta, "cachedContentTokenCount");
#if JSON_INTEGER_IS_LONG_LONG
    const json_int_t max = LLONG_MAX;
#else
    const json_int_t max = LONG_MAX;
#endif
    if (prompt < 0 || candidates < 0 || thoughts < 0 || total < 0 || cached < 0 ||
        candidates > max - thoughts) return -1;
    json_int_t completion = candidates + thoughts;
    if (!json_object_get(meta, "totalTokenCount")) {
        if (prompt > max - completion) return -1;
        total = prompt + completion;
    }
    *usage = json_pack("{s:I}", "total_tokens", total);
    if (!*usage) return -1;
    if ((json_object_get(meta, "promptTokenCount") &&
         json_object_set_new(*usage, "prompt_tokens", json_integer(prompt))) ||
        ((json_object_get(meta, "candidatesTokenCount") || json_object_get(meta, "thoughtsTokenCount")) &&
         json_object_set_new(*usage, "completion_tokens", json_integer(completion)))) return -1;
    if (json_object_get(meta, "cachedContentTokenCount") &&
        json_object_set_new(*usage, "prompt_tokens_details",
                            json_pack("{s:I}", "cached_tokens", cached))) return -1;
    if (json_object_get(meta, "thoughtsTokenCount") &&
        json_object_set_new(*usage, "completion_tokens_details",
                            json_pack("{s:I}", "reasoning_tokens", thoughts))) return -1;
    return 0;
}

int provider_gemini_event(Gpt *s, json_t *event) {
    if (s->failed) return -1;
    json_t *usage = NULL;
    if (!json_is_object(event) || !json_is_object(s->calls)) goto fail;
    json_t *error = json_object_get(event, "error");
    if (error && !json_is_null(error)) goto fail;
    json_t *feedback = json_object_get(event, "promptFeedback");
    json_t *block_value = json_object_get(feedback, "blockReason");
    if (block_value) {
        const char *block = gemini_string(block_value, 64);
        if (!block || (*block && strcmp(block, "BLOCK_REASON_UNSPECIFIED"))) goto fail;
    }

    json_t *candidates = json_object_get(event, "candidates");
    if (candidates && (!json_is_array(candidates) || json_array_size(candidates) > 1)) goto fail;
    json_t *candidate = json_array_get(candidates, 0);
    if (candidate && !json_is_object(candidate)) goto fail;
    json_t *reason_value = json_object_get(candidate, "finishReason");
    const char *reason = reason_value ? gemini_string(reason_value, 64) : "";
    if (!reason) goto fail;
    bool stop = !strcmp(reason, "STOP");
    bool length = !strcmp(reason, "MAX_TOKENS");
    if (*reason && !stop && !length && strcmp(reason, "FINISH_REASON_UNSPECIFIED")) goto fail;

    json_t *meta = json_object_get(event, "usageMetadata");
    if (meta && gemini_usage(meta, &usage)) goto fail;
    json_t *content = json_object_get(candidate, "content");
    json_t *parts = json_object_get(content, "parts");
    if ((content && !json_is_object(content)) || (parts && !json_is_array(parts))) goto fail;
    if (!s->completed) {
        size_t i;
        json_t *part;
        json_array_foreach(parts, i, part) {
            if (!json_is_object(part)) goto fail;
            json_t *text = json_object_get(part, "text");
            json_t *thought = json_object_get(part, "thought");
            json_t *call = json_object_get(part, "functionCall");
            json_t *signature = json_object_get(part, "thoughtSignature");
            if (signature && !gemini_string(signature,GPT_LIMIT)) goto fail;
            if (json_is_true(thought) && json_string_length(signature) &&
                json_object_set(s->calls,"last_signature",signature)) goto fail;
            if (!json_string_length(signature)) signature=json_object_get(s->calls,"last_signature");
            if ((thought && !json_is_boolean(thought)) ||
                (text && gemini_text(s, text, json_is_true(thought))) ||
                (call && gemini_call(s, call, signature))) goto fail;
        }
    } else if (stop || length) {
        // A repeated terminal frame may contain already-emitted parts.
        if (length != json_is_true(json_object_get(s->calls, "gemini_length"))) goto fail;
    } else if (json_array_size(parts)) {
        goto fail;
    }

    const char *finish = NULL;
    if (!s->completed) {
        if (length) finish = "length";
        else if (stop) finish = json_object_size(json_object_get(s->calls, "gemini_ids"))
                                    ? "tool_calls" : "stop";
        if (length && json_object_set_new(s->calls, "gemini_length", json_true())) goto fail;
    }
    // Usage is cumulative. A trailing usage-only frame may update the totals.
    bool changed = usage && !json_equal(usage, json_object_get(s->calls, "gemini_usage"));
    if (changed && json_object_set(s->calls, "gemini_usage", usage)) goto fail;
    if ((finish || changed) && gemini_emit(s, json_object(), finish, changed ? usage : NULL)) goto fail;
    if (finish) s->completed = true;
    json_decref(usage);
    return 0;

fail:
    json_decref(usage);
    if (!s->error) s->error = "Gemini: invalid or unsuccessful response";
    s->failed = true;
    return -1;
}
