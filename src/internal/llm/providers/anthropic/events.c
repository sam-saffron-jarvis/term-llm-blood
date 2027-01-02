#include "internal/llm/factory/provider.h"

#include <limits.h>
#include <stdio.h>
#include <strings.h>

static const char *event_string(json_t *value) {
    const char *str = json_string_value(value);
    size_t len = json_string_length(value);
    return str && len <= GPT_LIMIT && !memchr(str, '\0', len) ? str : NULL;
}

static int emit_text(Gpt *s, json_t *text, bool thinking) {
    if (!event_string(text)) return -1;
    size_t len = json_string_length(text);
    size_t *bytes = thinking ? &s->reasoning_bytes : &s->text_bytes;
    if (!len) return 0;
    if (*bytes > GPT_LIMIT || len > GPT_LIMIT - *bytes) return -1;
    json_t *delta = json_pack("{s:O}", thinking ? "reasoning_content" : "content", text);
    if (!delta) return -1;
    int rc = gpt_emit(s, delta, NULL, NULL);
    json_decref(delta);
    if (!rc) *bytes += len;
    return rc;
}

static int emit_tool(Gpt *s, json_t *index, json_t *id, json_t *value) {
    json_t *delta = id ? json_pack("{s:[{s:O,s:O,s:s,s:{s:O}}]}", "tool_calls",
                                  "index", index, "id", id, "type", "function",
                                  "function", "name", value)
                       : json_pack("{s:[{s:O,s:{s:O}}]}", "tool_calls", "index", index,
                                   "function", "arguments", value);
    if (!delta) return -1;
    int rc = gpt_emit(s, delta, NULL, NULL);
    json_decref(delta);
    return rc;
}

static int block_key(json_t *index, char key[32]) {
    if (!json_is_integer(index) || json_integer_value(index) < 0) return -1;
    int len = snprintf(key, 32, "%" JSON_INTEGER_FORMAT, json_integer_value(index));
    return len < 0 || len >= 32 ? -1 : 0;
}

static int block_start(Gpt *s, const char *key, json_t *block) {
    const char *type = event_string(json_object_get(block, "type"));
    if (!type || !*type) return -1;
    json_t *blocks = json_object_get(s->calls, "blocks");
    if (!blocks) {
        if (json_object_set_new(s->calls, "blocks", json_object())) return -1;
        blocks = json_object_get(s->calls, "blocks");
    }
    if (json_object_get(blocks, key) || json_object_size(blocks) >= 65536) return -1;
    if (strcmp(type, "tool_use")) {
        // Server tool blocks may also receive input_json_delta, but are not local calls.
        if (json_object_set_new(blocks, key, json_null())) return -1;
        if (!strcmp(type, "text")) return emit_text(s, json_object_get(block, "text"), false);
        if (!strcmp(type, "thinking")) return emit_text(s, json_object_get(block, "thinking"), true);
        return 0;
    }

    json_t *id = json_object_get(block, "id"), *name = json_object_get(block, "name");
    const char *id_str = event_string(id), *name_str = event_string(name);
    json_t *input = json_object_get(block, "input");
    if (!id_str || !*id_str || !name_str || !*name_str || (input && !json_is_object(input)))
        return -1;
    json_int_t dense = json_integer_value(json_object_get(s->calls, "next_tool"));
    json_t *tool = json_pack("{s:I}", "index", dense);
    if (!tool) return -1;
    if (input ? json_object_set(tool, "input", input)
              : json_object_set_new(tool, "input", json_object())) {
        json_decref(tool);
        return -1;
    }
    if (json_object_set_new(blocks, key, tool) ||
        json_object_set_new(s->calls, "next_tool", json_integer(dense + 1))) return -1;
    return emit_tool(s, json_object_get(tool, "index"), id, name);
}

static int block_stop(Gpt *s, json_t *tool) {
    json_t *input = json_object_get(tool, "input");
    if (!input) return 0;
    // The initial input is usually an empty placeholder. Use it only if no
    // argument fragments were sent (also how whole Messages JSON is represented).
    char *args = json_dumps(input, JSON_COMPACT);
    if (!args) return -1;
    size_t len = strlen(args);
    json_t *value = len <= GPT_LIMIT ? json_stringn(args, len) : NULL;
    free(args);
    if (!value) return -1;
    int rc = emit_tool(s, json_object_get(tool, "index"), NULL, value);
    json_decref(value);
    if (!rc) json_object_del(tool, "input");
    return rc;
}

static int block_delta(Gpt *s, json_t *event) {
    json_t *delta = json_object_get(event, "delta");
    const char *type = event_string(json_object_get(delta, "type"));
    if (!type || !*type) return -1;
    if (!strcmp(type, "text_delta")) return emit_text(s, json_object_get(delta, "text"), false);
    if (!strcmp(type, "thinking_delta")) return emit_text(s, json_object_get(delta, "thinking"), true);
    if (strcmp(type, "input_json_delta")) return 0;

    char key[32];
    if (block_key(json_object_get(event, "index"), key)) return -1;
    json_t *tool = json_object_get(json_object_get(s->calls, "blocks"), key);
    if (!tool) return -1;
    if (json_is_null(tool)) return 0;
    json_t *fragment = json_object_get(delta, "partial_json");
    if (!event_string(fragment) || json_is_true(json_object_get(tool, "closed"))) return -1;
    if (!json_string_length(fragment)) return 0;
    int rc = emit_tool(s, json_object_get(tool, "index"), NULL, fragment);
    if (!rc) json_object_del(tool, "input");
    return rc;
}

static bool cyber_refusal(const char *text) {
    const unsigned char *category = (const unsigned char *)text;
    if (!category) return false;
    size_t width;
    while ((width = provider_go_space(category))) category += width;
    if (strncasecmp((const char *)category, "cyber", 5)) return false;
    category += 5;
    while ((width = provider_go_space(category))) category += width;
    return *category == '\0';
}

static int record_message(Gpt *s, json_t *message, json_t *usage) {
    json_t *reason = json_object_get(message, "stop_reason");
    if (reason && !json_is_null(reason)) {
        const char *str = event_string(reason);
        if (!str || (*str && json_object_set(s->calls, "stop_reason", reason))) return -1;
        json_t *details = json_object_get(message, "stop_details");
        if (details && !json_is_null(details) && json_object_set(s->calls, "stop_details", details)) return -1;
    }
    if (!usage || json_is_null(usage)) return 0;
    if (!json_is_object(usage)) return -1;
    json_t *counts = json_object_get(s->calls, "usage");
    if (!counts) {
        if (json_object_set_new(s->calls, "usage", json_object())) return -1;
        counts = json_object_get(s->calls, "usage");
    }
    const char *keys[] = {"input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                          "output_tokens"};
    for (size_t i = 0; i < sizeof keys / sizeof *keys; ++i) {
        json_t *value = json_object_get(usage, keys[i]);
        if (!value || json_is_null(value)) continue;
        if (!json_is_integer(value) || json_integer_value(value) < 0) return -1;
        // Updates are cumulative; a delta can omit the initial prompt counts.
        json_t *previous = json_object_get(counts, keys[i]);
        if (i == 3 || !previous || json_integer_value(value) > json_integer_value(previous)) {
            if (json_object_set(counts, keys[i], value)) return -1;
        }
    }
    return 0;
}

static json_t *normalized_usage(json_t *counts) {
    json_t *input = json_object_get(counts, "input_tokens");
    json_t *output_count = json_object_get(counts, "output_tokens");
    json_int_t prompt = json_integer_value(input);
    json_int_t output = json_integer_value(output_count);
    json_t *reads = json_object_get(counts, "cache_read_input_tokens");
    json_t *writes = json_object_get(counts, "cache_creation_input_tokens");
    json_int_t cached = json_integer_value(reads), created = json_integer_value(writes);
#if JSON_INTEGER_IS_LONG_LONG
    const json_int_t max = LLONG_MAX;
#else
    const json_int_t max = LONG_MAX;
#endif
    // Anthropic separates cached tokens from input_tokens; ChatCompletions includes them.
    if (cached > max - prompt || created > max - prompt - cached) return NULL;
    prompt += cached + created;
    if (output > max - prompt) return NULL;
    json_t *usage = json_pack("{s:I}", "total_tokens", prompt + output);
    if (!usage) return NULL;
    if (((input || reads || writes) && json_object_set_new(usage, "prompt_tokens", json_integer(prompt))) ||
        (output_count && json_object_set(usage, "completion_tokens", output_count))) {
        json_decref(usage);
        return NULL;
    }
    if (!reads && !writes) return usage;
    json_t *details = json_pack("{s:I,s:I}", "cached_tokens", cached, "cache_write_tokens", created);
    if (json_object_set_new(usage, "prompt_tokens_details", details)) {
        json_decref(usage);
        return NULL;
    }
    return usage;
}

static int message_stop(Gpt *s) {
    const char *reason = json_string_value(json_object_get(s->calls, "stop_reason"));
    if (reason && !strcmp(reason, "refusal")) {
        json_t *details = json_object_get(s->calls, "stop_details");
        const char *category = event_string(json_object_get(details, "category"));
        json_decref(s->refusal);
        s->refusal = gpt_refusal("Claude", cyber_refusal(category) ? "cyber" : "", "refusal", category,
                                 event_string(json_object_get(details, "explanation")));
        // A finished tool call rules out handing the request over, and the
        // tokens were spent even though the answer is dropped.
        const char *at;
        json_t *block, *counts = json_object_get(s->calls, "usage");
        json_object_foreach(json_object_get(s->calls, "blocks"), at, block)
            if (json_is_true(json_object_get(block, "closed"))) json_object_set_new(s->refusal, "tools", json_true());
        if (counts) json_object_set_new(s->refusal, "usage", normalized_usage(counts));
        s->failed = true;
        return -1;
    }
    const char *finish = "stop";
    if (reason && (!strcmp(reason, "max_tokens") || !strcmp(reason, "model_context_window_exceeded")))
        finish = "length";
    else if ((reason && !strcmp(reason, "tool_use")) ||
             (!reason && json_integer_value(json_object_get(s->calls, "next_tool"))))
        finish = "tool_calls";

    const char *key;
    json_t *tool;
    json_t *blocks = json_object_get(s->calls, "blocks");
    json_object_foreach(blocks, key, tool) {
        if (block_stop(s, tool)) return -1;
    }
    json_t *counts = json_object_get(s->calls, "usage");
    json_t *usage = counts ? normalized_usage(counts) : NULL;
    json_t *delta = json_object();
    int rc = delta && (!counts || usage) ? gpt_emit(s, delta, finish, usage) : -1;
    json_decref(delta);
    json_decref(usage);
    if (!rc) s->completed = true;
    return rc;
}

int provider_anthropic_event(Gpt *s, json_t *event) {
    if (!json_is_object(event) || !json_is_object(s->calls) || s->failed) return -1;
    json_t *kind = json_object_get(event, "type");
    const char *type = event_string(kind);
    if (kind && (!type || !*type)) return -1;
    if (type && !strcmp(type, "error")) {
        s->error = "Anthropic: API error";
        s->failed = true;
        return -1;
    }
    if (type && !strcmp(type, "ping")) return 0;
    if (s->completed) return -1;
    if (!type || !strcmp(type, "message")) {
        json_t *content = json_object_get(event, "content");
        if (!json_is_array(content) || json_array_size(content) > 65536 ||
            record_message(s, event, json_object_get(event, "usage"))) return -1;
        size_t i;
        json_t *block;
        json_array_foreach(content, i, block) {
            char key[32];
            snprintf(key, sizeof key, "%zu", i);
            if (block_start(s, key, block) ||
                block_stop(s, json_object_get(json_object_get(s->calls, "blocks"), key))) return -1;
        }
        return message_stop(s);
    }
    if (!strcmp(type, "message_start")) {
        json_t *message = json_object_get(event, "message");
        return json_is_object(message) ? record_message(s, message, json_object_get(message, "usage")) : -1;
    }
    if (!strcmp(type, "message_delta")) {
        json_t *delta = json_object_get(event, "delta");
        return (!delta || json_is_object(delta)) ? record_message(s, delta, json_object_get(event, "usage")) : -1;
    }
    if (!strcmp(type, "message_stop")) return message_stop(s);
    if (!strcmp(type, "content_block_delta")) return block_delta(s, event);
    if (!strcmp(type, "content_block_start") || !strcmp(type, "content_block_stop")) {
        char key[32];
        if (block_key(json_object_get(event, "index"), key)) return -1;
        if (!strcmp(type, "content_block_start"))
            return block_start(s, key, json_object_get(event, "content_block"));
        json_t *tool = json_object_get(json_object_get(s->calls, "blocks"), key);
        if (!json_is_object(tool)) return 0;
        if (block_stop(s, tool)) return -1;
        return json_object_set_new(tool, "closed", json_true());
    }
    return 0;
}
