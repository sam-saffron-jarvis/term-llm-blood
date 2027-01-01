#include "internal/live/voice.h"

static int ascii_alnum(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

int lv_valid(const char *s) {
    if (!s || !ascii_alnum((unsigned char)*s))
        return 0;
    for (size_t i = 1; s[i]; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (i >= 128 || !(ascii_alnum(c) || c == '-' || c == '_' || c == '.'))
            return 0;
    }
    return 1;
}

static const char *setting(json_t *obj, const char *name, const char *fallback) {
    json_t *value = json_object_get(obj, name);
    if (!value)
        return fallback;
    const char *s = json_string_value(value);
    size_t len = json_string_length(value);
    if (!s || memchr(s, '\0', len))
        return NULL;
    return len ? s : fallback;
}

/* Authorization uses a literal bearer token, not a secret-source expression. */
static int literal_key(const char *s) {
    if (!s || !*s || *s == '=')
        return 0;
    size_t i = 0;
    for (; s[i] && s[i] != '='; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (i >= 4096 || !(ascii_alnum(c) || strchr("-._~+/", c)))
            return 0;
    }
    for (; s[i] == '='; ++i) {
        if (i >= 4096)
            return 0;
    }
    return !s[i];
}

json_t *lv_settings(json_t *live) {
    if (!json_is_true(json_object_get(live, "enabled")))
        return NULL;
    const char *provider = setting(live, "provider", NULL);
    if (!provider || strcmp(provider, "openai"))
        return NULL;

    json_t *openai = json_object_get(live, "openai");
    if (!json_is_object(openai))
        return NULL;
    const char *name;
    json_t *value;
    json_object_foreach(openai, name, value) {
        if (!strcmp(name, "headers") && json_is_object(value) && !json_object_size(value))
            continue;
        if (strcmp(name, "model") && strcmp(name, "voice") && strcmp(name, "base_url") &&
            strcmp(name, "api_key"))
            return NULL;
    }

    const char *model = setting(openai, "model", "gpt-live-1");
    const char *voice = setting(openai, "voice", "marin");
    const char *base = setting(openai, "base_url", "https://api.openai.com/v1");
    const char *key = setting(openai, "api_key", NULL);
    const char *instructions = setting(live, "instructions", "");
    if (!lv_valid(model) || !lv_valid(voice) || !base || !literal_key(key) || !instructions)
        return NULL;

    static const char family[] = "gpt-realtime";
    size_t n = sizeof(family) - 1;
    int realtime = !strncmp(model, family, n) &&
                   (!model[n] || (model[n] == '-' && ascii_alnum((unsigned char)model[n + 1])));
    if ((!realtime && strcmp(model, "gpt-live-1")) || !proxy_valid_url(base, 1))
        return NULL;

    return json_pack("{s:s,s:s,s:s,s:s,s:s,s:b}", "model", model, "voice", voice, "instructions",
                     instructions, "base_url", base, "api_key", key, "realtime", realtime);
}
