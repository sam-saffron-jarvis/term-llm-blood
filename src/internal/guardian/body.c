#include "internal/guardian/guardian.h"

/* Bound both input text and the serialized request, including JSON escaping. */
#define GUARDIAN_BODY_LIMIT (1024u * 1024u)

static size_t text_size(const char *text)
{
    if (!text) return 0;
    bool nonblank = false;
    size_t n = 0;
    for (; n <= GUARDIAN_BODY_LIMIT && text[n]; ++n) {
        if (!strchr(" \t\r\n\v\f", text[n])) nonblank = true;
    }
    return nonblank && n <= GUARDIAN_BODY_LIMIT ? n : 0;
}

char *guardian_body(const char *model, const char *policy, const char *prompt)
{
    static const char instructions[] =
        "\n\nReturn strict JSON only, with no markdown fences or commentary. "
        "Fields: risk_level, user_authorization, outcome, rationale. "
        "risk_level must be one of low, medium, high, critical. "
        "user_authorization must be one of high, medium, low, unknown. "
        "outcome must be allow or deny.";
    size_t model_len = text_size(model);
    size_t policy_len = text_size(policy);
    size_t prompt_len = text_size(prompt);
    if (!model_len || !policy_len || !prompt_len ||
        model_len + policy_len + prompt_len + sizeof(instructions) - 1 > GUARDIAN_BODY_LIMIT)
        return NULL;

    policy = guardian_trim_space(policy, &policy_len);
    char *system = malloc(policy_len + sizeof(instructions));
    if (!system) return NULL;
    memcpy(system, policy, policy_len);
    memcpy(system + policy_len, instructions, sizeof(instructions));

    json_t *request = json_pack("{s:s,s:[{s:s,s:s},{s:s,s:s}],s:b,s:i}",
                               "model", model, "messages",
                               "role", "developer", "content", system,
                               "role", "user", "content", prompt,
                               "stream", 1, "max_tokens", 2000);
    free(system);
    if (!request) return NULL;
    char *body = json_dumps(request, JSON_COMPACT);
    json_decref(request);
    if (body && strlen(body) > GUARDIAN_BODY_LIMIT) {
        free(body);
        return NULL;
    }
    return body;
}

/* Go's OpenAI-compatible providers fold developer text into the user turn. */
int guardian_compat_body(json_t *body) {
    json_t *messages = json_object_get(body, "messages");
    json_t *developer = json_array_get(messages, 0);
    const char *role = json_string_value(json_object_get(developer, "role"));
    if (!role || strcmp(role, "developer")) return 0;
    json_t *user = json_array_get(messages, 1);
    const char *policy = json_string_value(json_object_get(developer, "content"));
    const char *prompt = json_string_value(json_object_get(user, "content"));
    if (!policy || !prompt) return -1;
    return json_object_set_new(user, "content", json_sprintf("<developer>\n%s\n</developer>\n\n%s", policy, prompt)) ||
           json_array_remove(messages, 0) ? -1 : 0;
}
