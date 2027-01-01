#include "internal/app/proxy/relay.h"
#include <string.h>

int proxy_bearer_profile(const char *s) {
    // Go proxyprofile IDs for ungated inference with static Authorization: Bearer.
    // This does not enable account, CLI, or alternate-auth companion routes.
    static const char *const ids[] = {
        "openai",    "openrouter",        "xai",     "venice",      "nearai",
        "sambanova", "obscurify",         "zen",     "opencode-go", "ollama",
        "vllm",      "openai-compatible", "mistral",
    };
    if (!s)
        return 0;
    for (size_t i = 0; i < sizeof(ids) / sizeof(ids[0]); ++i)
        if (strcmp(s, ids[i]) == 0)
            return 1;
    return 0;
}
