#include "internal/llm/factory/provider.h"

/* Built-ins in Go providerspec display order. Roots are API prefixes, not
 * operation URLs. env is the registry's enabling variable (a host for Ollama).
 * Optional keys for compatible providers are resolved from the entry name. */
const ProviderSpec provider_specs[] = {
    {"anthropic",   "claude-sonnet-4-6",    "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1",                  "anthropic", "api_key", 1},
    {"openai",      "gpt-6.1-sol",          "OPENAI_API_KEY",    "https://api.openai.com/v1",                     "responses", "api_key", 1},
    {"chatgpt",     "gpt-6.1-sol-medium",   NULL,                "https://chatgpt.com/backend-api/codex",         "chatgpt",   "oauth",   1},
    {"grok",        "grok-4.6",             NULL,                "https://cli-chat-proxy.grok.com/v1",            "sdk",       "oauth",   1},
    {"gemini",      "gemini-3-flash-preview","GEMINI_API_KEY",    "https://generativelanguage.googleapis.com/v1beta", "gemini", "api_key", 1},
    {"openrouter",  "openrouter/free",     "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1",                  "chat",      "api_key", 1},
    {"xai",         "grok-4-1-fast",        "XAI_API_KEY",       "https://api.x.ai/v1",                           "chat",      "api_key", 1},
    {"venice",      "venice-uncensored",    "VENICE_API_KEY",    NULL,                                           "chat",      "api_key", 1},
    {"nearai",      "zai-org/GLM-5.1-FP8",  "NEARAI_API_KEY",    "https://cloud-api.near.ai/v1",                  "chat",      "api_key", 1},
    {"sambanova",   "gpt-oss-120b",         "SAMBANOVA_API_KEY", "https://api.sambanova.ai/v1",                   "chat",      "api_key", 1},
    {"obscurify",   "z-ai/glm-5.3",         "OBSCURIFY_API_KEY", "https://obscurify.ai/v1",                       "chat",      "api_key", 1},
    {"zen",         "deepseek-v4-flash",    "ZEN_API_KEY",       "https://opencode.ai/zen/v1",                    "sdk",       "api_key", 1},
    {"opencode-go", "glm-5.2",              "OPENCODE_API_KEY",  "https://opencode.ai/zen/go/v1",                 "sdk",       "api_key", 1},
    {"copilot",     "gpt-4.1",              NULL,                "https://api.githubcopilot.com",                "sdk",       "oauth",   1},
    {"claude-bin",  "sonnet",               NULL,                NULL,                                           "sdk",       "none",    1},
    {"grok-bin",    "grok-4.6",             NULL,                NULL,                                           "sdk",       "oauth",   1},
    {"cursor-bin",  "auto-smart",           "CURSOR_API_KEY",    NULL,                                           "sdk",       "oauth",   1},
    {"agy-bin",     "gemini-3.6-flash-high", NULL,                NULL,                                           "sdk",       "oauth",   1},
    {"vibe-bin",    "mistral-large-4-0",     NULL,                NULL,                                           "sdk",       "oauth",   1},
    {"ollama",      "qwen2.5-coder:7b",      "OLLAMA_HOST",       "http://127.0.0.1:11434",                        "ollama",    "none",    1},
    {"vllm",        NULL,                   NULL,                NULL,                                           "chat",      "none",    1},
    {"bedrock",     NULL,                   NULL,                NULL,                                           "sdk",       "aws",     0},
    {0},
};

/* A supported type, but not a built-in provider name. */
static const ProviderSpec compatible = {
    "openai_compatible", NULL, NULL, NULL, "chat", "none", 1,
};

const ProviderSpec *provider_spec(const char *type) {
    if (!type) return NULL;
    for (const ProviderSpec *spec = provider_specs; spec->name; ++spec) {
        if (strcmp(spec->name, type) == 0) return spec;
    }
    return strcmp(compatible.name, type) == 0 ? &compatible : NULL;
}
