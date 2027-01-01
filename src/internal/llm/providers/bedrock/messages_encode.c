#include "internal/llm/factory/provider.h"

// This adapter is pure: it has no provider config, bearer, URL or I/O.
// Reuse the existing Messages codec for the staged conversation, including
// developer policy, function schemas, and the ordered tool-use/result blocks.
uint64_t term_bedrock_messages_encode(const uint8_t *body, size_t len, const uint8_t *id, size_t n,
                        uint64_t engine_turn, uint64_t output_limit, uint8_t *out, size_t cap) {
    char model[257];
    if (!len || len > GPT_LIMIT || !n || n >= sizeof model || memchr(id, 0, n) || engine_turn > 1)
        return 0;
    memcpy(model, id, n);
    model[n] = '\0';
    if (!provider_valid_model(model)) return 0;

    json_t *source = json_loadb((const char *)body, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *wire = NULL;
    size_t size = 0;
    if (!json_is_object(source)) goto done;

    // Apply the same model-family defaults as the Messages codec without
    // letting that codec reinterpret the full ID pinned to the URL. Go
    // treats an ARN as opaque. Adaptive-thinking modes requiring signed
    // history replay are not admitted by this adapter.
    const char *leaf = model;
    const char *qualified = strstr(model, "anthropic.claude-");
    if (qualified && !strchr(model, '/')) leaf = qualified + sizeof "anthropic." - 1;
    if (json_object_set_new(source, "model", json_string(leaf))) goto done;

    // The engine enables parallel proposals for its implicit auto choice.
    // Explicit helper choices stay on the existing serial/default policy.
    json_t *choice = json_object_get(source, "tool_choice");
    if (engine_turn && !choice && json_array_size(json_object_get(source, "tools")) &&
        json_object_set_new(source, "parallel_tool_calls", json_true())) goto done;

    json_t *limit = json_object_get(source, "max_tokens");
    json_t *completion = json_object_get(source, "max_completion_tokens");
    if (completion && !json_is_null(completion)) limit = completion;
    if (limit && !json_is_null(limit) && (!json_is_integer(limit) || json_integer_value(limit) < 0)) goto done;
    if (limit == completion && json_is_integer(completion) && !json_integer_value(completion))
        json_object_del(source, "max_tokens");

    wire = provider_anthropic_request(source, NULL);
    const char *converted = json_string_value(json_object_get(wire, "model"));
    if (!converted || strcmp(converted, leaf) || json_object_get(wire, "thinking")) goto done;
    if (output_limit && (uint64_t)json_integer_value(json_object_get(wire, "max_tokens")) > output_limit &&
        json_object_set_new(wire, "max_tokens", json_integer((json_int_t)output_limit))) goto done;
    // InvokeModelWithResponseStream conveys the model and streaming operation
    // in the URL; Bedrock requires the Anthropic version in the JSON body.
    json_object_del(wire, "model");
    json_object_del(wire, "stream");
    if (json_object_set_new(wire, "anthropic_version", json_string("bedrock-2023-05-31"))) goto done;
    size = json_dumpb(wire, (char *)out, cap, JSON_COMPACT);
    if (size > GPT_LIMIT) size = 0;
done:
    json_decref(wire);
    json_decref(source);
    return size;
}
