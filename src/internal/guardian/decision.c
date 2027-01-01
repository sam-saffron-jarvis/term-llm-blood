#include "internal/guardian/guardian.h"

enum { MAX_DECISION_BYTES = 16384, MAX_ENUM_BYTES = 32, MAX_RATIONALE_BYTES = 2048 };

// Match Go's Unicode whitespace trimming, but never trim controls from enums.
static size_t space_width(const unsigned char *s, size_t n, bool rationale) {
    if (s[0] == ' ' || (rationale && s[0] >= '\t' && s[0] <= '\r'))
        return 1;
    if (n >= 2 && s[0] == 0xc2 && (s[1] == 0xa0 || (rationale && s[1] == 0x85)))
        return 2;
    if (n >= 3 && ((s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) ||
                   (s[0] == 0xe2 && s[1] == 0x80 &&
                    ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 ||
                     s[2] == 0xa9 || s[2] == 0xaf)) ||
                   (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) ||
                   (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80)))
        return 3;
    return 0;
}

static const char *trim_field(json_t *value, size_t *length, size_t max, bool rationale) {
    const char *s = json_string_value(value);
    size_t n = json_string_length(value);
    if (!s || !n || n > max)
        return NULL;

    size_t first = n, last = 0;
    for (size_t i = 0; i < n;) {
        size_t width = space_width((const unsigned char *)s + i, n - i, rationale);
        if (width) {
            i += width;
        } else {
            if (first == n)
                first = i;
            last = ++i;
        }
    }
    if (first == n)
        return NULL;
    *length = last - first;
    return s + first;
}

static const char *enum_field(json_t *value, const char *const *choices) {
    size_t n;
    const char *s = trim_field(value, &n, MAX_ENUM_BYTES, false);
    if (!s)
        return NULL;

    char lower[MAX_ENUM_BYTES + 1];
    for (size_t i = 0; i < n; ++i) {
        char c = s[i];
        if (c >= 'A' && c <= 'Z')
            c += 'a' - 'A';
        if (c < 'a' || c > 'z')
            return NULL;
        lower[i] = c;
    }
    lower[n] = '\0';
    for (; *choices; ++choices) {
        if (strcmp(lower, *choices) == 0)
            return *choices;
    }
    return NULL;
}

int guardian_decision(const char *content, json_t **decision) {
    if (!decision)
        return -1;
    *decision = NULL;
    if (!content)
        return -1;

    size_t n = 0;
    while (n <= MAX_DECISION_BYTES && content[n])
        ++n;
    if (n > MAX_DECISION_BYTES)
        return -1;

    // Match Go's first-open/last-close extraction. Ambiguous duplicate keys
    // and multiple JSON objects remain invalid at the native action gate.
    const char *first = strchr(content, '{');
    const char *last = strrchr(content, '}');
    if (first && last && first <= last) {
        content = first;
        n = (size_t)(last - first) + 1;
    }
    json_t *input = json_loadb(content, n, JSON_REJECT_DUPLICATES, NULL);
    int result = -1;
    if (!json_is_object(input))
        goto done;

    const char *const risks[] = {"low", "medium", "high", "critical", NULL};
    const char *const auths[] = {"high", "medium", "low", "unknown", NULL};
    const char *const outcomes[] = {"allow", "deny", NULL};
    const char *risk = enum_field(json_object_get(input, "risk_level"), risks);
    const char *auth = enum_field(json_object_get(input, "user_authorization"), auths);
    const char *outcome = enum_field(json_object_get(input, "outcome"), outcomes);
    json_t *reason = json_object_get(input, "rationale");
    const char *rationale = json_string_value(reason);
    size_t rationale_length = json_string_length(reason);
    if (!risk || !auth || !outcome || rationale_length > MAX_RATIONALE_BYTES ||
        (reason && !json_is_null(reason) && !rationale)) goto done;
    if (rationale) rationale = guardian_trim_space(rationale, &rationale_length);
    if (!rationale_length) {
        rationale = "no rationale provided";
        rationale_length = strlen(rationale);
    }

    bool allow = strcmp(outcome, "allow") == 0 &&
                 (strcmp(risk, "low") == 0 || strcmp(risk, "medium") == 0) &&
                 (strcmp(auth, "high") == 0 || strcmp(auth, "medium") == 0);
    json_t *normalized = json_object();
    if (!normalized ||
        json_object_set_new(normalized, "risk_level", json_string(risk)) != 0 ||
        json_object_set_new(normalized, "user_authorization", json_string(auth)) != 0 ||
        json_object_set_new(normalized, "outcome", json_string(allow ? "allow" : "deny")) != 0 ||
        json_object_set_new(normalized, "rationale", json_stringn(rationale, rationale_length)) != 0) {
        json_decref(normalized);
        goto done;
    }
    *decision = normalized;
    result = allow ? 1 : 0;

done:
    json_decref(input);
    return result;
}
