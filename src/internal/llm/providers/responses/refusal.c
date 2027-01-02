#include "internal/llm/factory/provider.h"

#include <regex.h>

// Match Go's TrimSpace before checking either the code or the explanation.
static size_t trim(const char **text) {
    const unsigned char *s = (const unsigned char *)*text;
    size_t width;
    while ((width = provider_go_space(s))) s += width;
    const unsigned char *end = s;
    for (const unsigned char *p = s; *p;) {
        width = provider_go_space(p);
        if (width) p += width;
        else end = ++p;
    }
    *text = (const char *)s;
    return (size_t)(end - s);
}

// Go's flaggedPrompt requires an affirmative statement at a sentence boundary.
// Its \s and \b are ASCII even when the explanation is UTF-8.
#define SPACE "[ \t\r\n\f]"
#define SUBJECT "(prompt|request|content|input)"
// Go's Unicode case folding also accepts long s for s. Keep it out of the
// boundary class itself: Go's \b still treats it as a non-word character.
#define S "(s|ſ)"
#define ARTICLE "((your|the|thi" S ")" SPACE "+)?"
#define BOUNDARY "([^a-zA-Z0-9_]|$)"
static bool flagged_prompt(const char *message, size_t len) {
    static const char pattern[] = "(^|[.:;,!?]" SPACE "*)("
        ARTICLE SUBJECT SPACE "+((wa" S "|i" S "|ha" S SPACE "+been)" SPACE "+)?flagged" BOUNDARY
        "|we" SPACE "+(have" SPACE "+)?flagged" SPACE "+" ARTICLE SUBJECT BOUNDARY
        "|flagged([.!]?$|" SPACE "+(a" S "|for|by)" BOUNDARY "))";
    regex_t re;
    bool flagged = false;
    if (!regcomp(&re, pattern, REG_EXTENDED | REG_ICASE | REG_NOSUB)) {
        regmatch_t match = { .rm_so = 0, .rm_eo = (regoff_t)len };
        flagged = regexec(&re, message, 1, &match, REG_STARTEND) == 0;
        regfree(&re);
    }
    return flagged;
}
#undef BOUNDARY
#undef ARTICLE
#undef S
#undef SUBJECT
#undef SPACE

json_t *gpt_refusal(const char *provider, const char *type, const char *code,
                    const char *category, const char *explanation) {
    return json_pack("{s:s,s:s,s:s,s:s,s:s}", "provider", provider, "type", type, "code", code,
                     "category", category ? category : "", "explanation", explanation ? explanation : "");
}

// Go's classifyResponsesError. Returns NULL for an error that is not a refusal.
static json_t *classify(json_t *error, json_t *detail) {
    if (!json_is_object(error)) return NULL;
    json_t *msg = json_object_get(error, "message");
    json_t *type = json_object_get(error, "type"), *param = json_object_get(error, "param");
    if ((msg && !json_is_null(msg) && !json_is_string(msg)) ||
        (type && !json_is_null(type) && !json_is_string(type)) ||
        (param && !json_is_null(param) && !json_is_string(param))) return NULL;
    const char *code = json_string_value(json_object_get(error, "code"));
    if (!code) return NULL;
    const char *message = json_string_value(msg);
    if (!message || !*message) message = json_string_value(detail);
    if (!message) message = "";
    size_t n = trim(&code), len = trim(&message);
    const char *kind = NULL;
    if (n == sizeof("cyber_policy") - 1 && !memcmp(code, "cyber_policy", n)) kind = "cyber";
    else if (n == sizeof("invalid_prompt") - 1 && !memcmp(code, "invalid_prompt", n) &&
             len && flagged_prompt(message, len)) kind = "policy";
    if (!kind) return NULL;
    json_t *refusal = gpt_refusal("Responses API", kind, *kind == 'c' ? "cyber_policy" : "invalid_prompt", NULL, NULL);
    if (refusal && json_object_set_new(refusal, "explanation", json_stringn(message, len))) {
        json_decref(refusal);
        return NULL;
    }
    return refusal;
}

json_t *gpt_responses_event_refusal(json_t *event) {
    json_t *error = json_object_get(event, "error");
    if (!error || json_is_null(error)) error = json_object_get(json_object_get(event, "response"), "error");
    return classify(error, NULL);
}

json_t *gpt_responses_http_refusal(const char *body, size_t len) {
    if (!body || !len || len > GPT_LIMIT) return NULL;
    json_t *payload = json_loadb(body, len, JSON_REJECT_DUPLICATES, NULL);
    json_t *error = json_object_get(payload, "error");
    json_t *refusal = error && !json_is_null(error) ? classify(error, NULL) :
        classify(payload, json_object_get(payload, "detail"));
    json_decref(payload);
    return refusal;
}

// The provider may echo a configured header or the credential back at us.
void gpt_refusal_redact(json_t *refusal, const char *secret) {
    if (!refusal || !secret) return;
    size_t n = strlen(secret);
    const char *text = json_string_value(json_object_get(refusal, "explanation")), *hit;
    if (!n || !text || !strstr(text, secret)) return;
    json_t *parts = json_string("");
    while (parts && (hit = strstr(text, secret))) {
        json_t *next = json_sprintf("%s%.*s[redacted]", json_string_value(parts), (int)(hit - text), text);
        json_decref(parts);
        parts = next;
        text = hit + n;
    }
    json_t *clean = parts ? json_sprintf("%s%s", json_string_value(parts), text) : NULL;
    json_decref(parts);
    json_object_set_new(refusal, "explanation", clean ? clean : json_string(""));
}
