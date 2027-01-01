#include "internal/llm/providers/responses/responses.h"
#include <string.h>

#define GPT_MODEL_MAX 256u

static bool ascii_alnum(unsigned char ch) {
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
           (ch >= '0' && ch <= '9');
}

static bool model_base_is(const char *name, size_t len, const char *base) {
    if (len != strlen(base)) return false;
    for (size_t i = 0; i < len; ++i) {
        char ch = name[i];
        if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
        if (ch != base[i]) return false;
    }
    return true;
}

static bool model_supports_effort(const char *name, size_t len, const char *effort) {
    bool common = !strcmp(effort, "low") || !strcmp(effort, "medium") ||
                  !strcmp(effort, "high");
    // Go's legacy ChatGPT selection records these efforts for this model.
    if (model_base_is(name, len, "gpt-6.2-sol")) return common;
    // Codex's reviewer model. Go splits this from the proxy's live catalog,
    // which is not read here, so its efforts are listed.
    if (model_base_is(name, len, "codex-auto-review")) return common || !strcmp(effort, "xhigh");
    if (!common && strcmp(effort, "xhigh") && strcmp(effort, "max")) return false;

    // Match Go's delegated static ChatGPT catalog where it specifies efforts.
    // Do not infer support by prefix: unknown or literal IDs may end in an effort.
    static const char *const bases[] = {
        "gpt-6.3-astra", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna",
        "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
    };
    for (size_t i = 0; i < sizeof(bases) / sizeof(bases[0]); ++i) {
        if (model_base_is(name, len, bases[i])) return true;
    }
    return false;
}

json_t *gpt_model(const char *name, const char **err) {
    if (err) *err = NULL;
    if (!name || !ascii_alnum((unsigned char)name[0])) {
        if (err) *err = "invalid ChatGPT model";
        return NULL;
    }
    size_t len = 1;
    for (; name[len]; ++len) {
        unsigned char ch = (unsigned char)name[len];
        if (len == GPT_MODEL_MAX || (!ascii_alnum(ch) && ch != '-' && ch != '.' && ch != '_')) {
            if (err) *err = "invalid ChatGPT model";
            return NULL;
        }
    }

    const char *suffix = strrchr(name, '-');
    json_t *result;
    if (suffix && model_supports_effort(name, (size_t)(suffix - name), suffix + 1)) {
        result = json_pack("{s:s%,s:{s:s}}", "model", name, (size_t)(suffix - name),
                           "reasoning", "effort", suffix + 1);
    } else {
        result = json_pack("{s:s}", "model", name);
    }
    if (!result && err) *err = "could not encode ChatGPT model";
    return result;
}
