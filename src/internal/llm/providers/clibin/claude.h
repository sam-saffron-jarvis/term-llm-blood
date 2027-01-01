#pragma once
// Private to the claude-bin provider: one Claude Code child per user turn.
#include "internal/llm/factory/provider.h"
#include <stdint.h>

struct claude_proxy {
    char *connect;     // proxy URL with the scoped token as its password
    char *ca, *state;  // public CA file and isolated Claude configuration directory
    char *placeholder; // scoped access alias, never a vendor token
    char *scopes;
};

/* NULL on success, otherwise a message that names no secret. */
const char *claude_proxy_prepare(json_t *doc, const char *root, const char *token, struct claude_proxy *out);
void claude_proxy_free(struct claude_proxy *proxy);

/* A NULL terminated environment owned by the caller, or NULL. */
char **claude_env(const json_t *provider_env, const char *effort, int thinking, const struct claude_proxy *proxy);
void claude_env_free(char **env);

/* plan: {"args":[...],"effort":"","thinking":bool,"tools":bool,"prompt":"..."} */
const char *claude_launch(const json_t *plan, const json_t *provider_env, const struct claude_proxy *proxy,
                          const char *token, uint64_t ms);
uint64_t claude_step(int keyboard);
int claude_is_parked(void);
int claude_resume(uint64_t ms);
void claude_stop(void);
