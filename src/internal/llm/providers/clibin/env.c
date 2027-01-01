#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/llm/providers/clibin/claude.h"
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

extern char **environ;

/* Claude Code is only the authenticated model transport and MCP client here.
 * These switch off prompt and tool features that term-llm owns. */
static const char *const isolation[] = {
    "CLAUDE_CODE_DISABLE_WORKFLOWS=1",        "DISABLE_GROWTHBOOK=1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1", "CLAUDE_CODE_DISABLE_AGENT_VIEW=1",
    "CLAUDE_CODE_DISABLE_CRON=1",             "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1",      "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1",
    "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1",
    "ENABLE_TOOL_SEARCH=false",               "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1",
    NULL};
#define BETAS "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS"

/* Inherited values that break or override this provider. Provider env may still
 * set the last two. */
static const char *const ignored[] = {"ANTHROPIC_API_KEY", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_EFFORT_LEVEL",
                                      "MAX_MCP_OUTPUT_TOKENS", NULL};

/* Replaced or removed when the child must use a scoped proxy. */
static const char *const routed[] = {
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_CONFIG_DIR",
    "ANTHROPIC_PROFILE", "ANTHROPIC_UNIX_SOCKET", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_SERVICE_ACCOUNT_ID",
    "ANTHROPIC_WORKSPACE_ID", "ANTHROPIC_GOOGLE_CLOUD_BASE_URL", "ANTHROPIC_GOOGLE_CLOUD_LOCATION",
    "ANTHROPIC_GOOGLE_CLOUD_PROJECT", "ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID", "ANTHROPIC_AWS_API_KEY",
    "ANTHROPIC_AWS_BASE_URL", "ANTHROPIC_AWS_WORKSPACE_ID", "CLAUDE_CODE_API_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_SCOPES", "CLAUDE_CODE_OAUTH_CLIENT_ID",
    "CLAUDE_CODE_CUSTOM_OAUTH_URL", "CLAUDE_CODE_SESSIONS_OAUTH_TOKEN", "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
    "CLAUDE_CODE_API_KEY_HELPER_FD", "CLAUDE_CODE_HOST_CREDS_FILE", "CLAUDE_CODE_HOST_AUTH_ENV_VAR",
    "CCR_OAUTH_TOKEN_FILE", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_USE_MANTLE", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
    "ANTHROPIC_BEDROCK_REGION_PREFIX", "ANTHROPIC_BEDROCK_SERVICE_TIER", "ANTHROPIC_VERTEX_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID", "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_FOUNDRY_AUTH_TOKEN", "ANTHROPIC_FOUNDRY_RESOURCE", "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy", "NODE_EXTRA_CA_CERTS",
    "NODE_TLS_REJECT_UNAUTHORIZED", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST",
    "CLAUDE_CODE_SIMPLE", "TERM_LLM_CLAUDE_PROXY_ROOT", NULL};

static int same_key(const char *entry, const char *key) {
    size_t n = strcspn(entry, "=");
    return strlen(key) >= n && !strncmp(entry, key, n) && (!key[n] || key[n] == '=');
}

static int listed(const char *const *list, const char *entry) {
    for (; *list; ++list)
        if (same_key(entry, *list))
            return 1;
    return 0;
}

struct vars {
    char **items;
    size_t count, capacity;
    int failed;
};

static void add(struct vars *v, char *entry) {
    if (!entry) {
        v->failed = 1;
        return;
    }
    if (v->count + 1 >= v->capacity) {
        size_t next = v->capacity ? v->capacity * 2 : 128;
        char **grown = realloc(v->items, next * sizeof *grown);
        if (!grown) {
            free(entry);
            v->failed = 1;
            return;
        }
        v->items = grown;
        v->capacity = next;
    }
    v->items[v->count++] = entry;
    v->items[v->count] = NULL;
}

static void add_pair(struct vars *v, const char *key, const char *value) {
    char *entry = NULL;
    add(v, asprintf(&entry, "%s=%s", key, value) < 0 ? NULL : entry);
}

void claude_env_free(char **env) {
    for (char **p = env; p && *p; ++p) {
        explicit_bzero(*p, strlen(*p));
        free(*p);
    }
    free(env);
}

/* Go's os.ExpandEnv for the two spellings a configuration uses. */
static char *expand(const char *s) {
    char *out = NULL;
    size_t size = 0;
    FILE *f = open_memstream(&out, &size);
    if (!f)
        return NULL;
    while (*s) {
        if (*s != '$') {
            fputc(*s++, f);
            continue;
        }
        const char *name = s + 1;
        int braced = *name == '{';
        name += braced;
        size_t n = 0;
        while (isalnum((unsigned char)name[n]) || name[n] == '_')
            ++n;
        if (!n || (braced && name[n] != '}')) {
            fputc(*s++, f);
            continue;
        }
        char key[256];
        if (n < sizeof key) {
            memcpy(key, name, n);
            key[n] = 0;
            const char *value = getenv(key);
            if (value)
                fputs(value, f);
        }
        s = name + n + braced;
    }
    if (fclose(f)) {
        free(out);
        return NULL;
    }
    return out;
}

static int truthy(char **env, const char *key) {
    for (; env && *env; ++env) {
        if (!same_key(*env, key))
            continue;
        const char *value = strchr(*env, '=');
        if (value && *++value && strcmp(value, "0") && strcasecmp(value, "false"))
            return 1;
    }
    return 0;
}

char **claude_env(const json_t *provider_env, const char *effort, int thinking, const struct claude_proxy *proxy) {
    struct vars v = {0};
    int root = geteuid() == 0;
    const char *key;
    json_t *value;
    for (char **p = environ; *p; ++p) {
        size_t n = strcspn(*p, "=");
        char *name = strndup(*p, n);
        int drop = !name || !n || !(*p)[n] || listed(ignored, *p) || listed(isolation, *p) ||
                   json_object_get(provider_env, name) || (root && same_key(*p, "IS_SANDBOX")) ||
                   (proxy && listed(routed, *p));
        free(name);
        if (!drop)
            add(&v, strdup(*p));
    }
    if (*effort)
        add_pair(&v, "CLAUDE_CODE_EFFORT_LEVEL", effort);
    json_object_foreach((json_t *)provider_env, key, value) {
        if (!strcmp(key, "ANTHROPIC_API_KEY") || (*effort && !strcmp(key, "CLAUDE_CODE_EFFORT_LEVEL")) ||
            (root && !strcmp(key, "IS_SANDBOX")) || listed(isolation, key) || (proxy && listed(routed, key)))
            continue;
        char *expanded = expand(json_string_value(value));
        if (expanded) {
            add_pair(&v, key, expanded);
            explicit_bzero(expanded, strlen(expanded));
        } else
            v.failed = 1;
        free(expanded);
    }
    /* term-llm truncates tool output itself. Claude Code's lower limit would
     * save the result to a file that this child has no tool to read. */
    if (!json_object_get(provider_env, "MAX_MCP_OUTPUT_TOKENS"))
        add_pair(&v, "MAX_MCP_OUTPUT_TOKENS", "200000");
    /* Claude Code refuses bypassPermissions as root without this marker. */
    if (root && !truthy(v.items, "CLAUDE_CODE_BUBBLEWRAP"))
        add_pair(&v, "IS_SANDBOX", "1");
    for (const char *const *p = isolation; *p; ++p)
        if (!thinking || !same_key(*p, BETAS)) /* summaries need the betas */
            add(&v, strdup(*p));
    if (proxy) {
        /* Mark routing as managed so a settings file cannot replace the proxy. */
        add_pair(&v, "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST", "1");
        add_pair(&v, "HTTPS_PROXY", proxy->connect);
        add_pair(&v, "HTTP_PROXY", proxy->connect);
        add_pair(&v, "NO_PROXY", "localhost,127.0.0.1,::1");
        add_pair(&v, "no_proxy", "localhost,127.0.0.1,::1");
        add_pair(&v, "NODE_EXTRA_CA_CERTS", proxy->ca);
        add_pair(&v, "ANTHROPIC_CUSTOM_HEADERS", "X-Term-LLM-Proxy-App: term-llm");
        add_pair(&v, "CLAUDE_CONFIG_DIR", proxy->state);
        add_pair(&v, "ANTHROPIC_CONFIG_DIR", proxy->state);
        add_pair(&v, "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "3");
        if (*proxy->scopes)
            add_pair(&v, "CLAUDE_CODE_OAUTH_SCOPES", proxy->scopes);
    }
    if (v.failed) {
        claude_env_free(v.items);
        return NULL;
    }
    return v.items;
}
