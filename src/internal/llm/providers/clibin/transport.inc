// A delegated launch needs discovery and then the worker metadata, both over
// the shared HTTP transport. A provider's own proxy names its mount directly.
// A failure on either path never falls back to the personal login.
#include "internal/llm/providers/clibin/claude.h"
static json_t *claude_plan;
static uint64_t claude_ms;
static char claude_error[512];

static uint64_t claude_fail(const char *message) {
    snprintf(claude_error, sizeof claude_error, "%s", message);
    return 0;
}

/* Only the bridge can act, and it only proposes calls to term-llm, so Claude
 * Code must not ask for permission itself. It refuses the short flag as root. */
static int claude_settings(json_t *plan, const json_t *entry) {
    json_t *args = json_object_get(plan, "args");
    const int thinking = !json_is_false(json_object_get(entry, "thinking_summaries"));
    const char *extra[8] = {0};
    int n = 0;
    if (geteuid() == 0) {
        extra[n++] = "--permission-mode";
        extra[n++] = "bypassPermissions";
    } else
        extra[n++] = "--dangerously-skip-permissions";
    if (!json_is_true(json_object_get(entry, "enable_hooks"))) {
        extra[n++] = "--settings";
        extra[n++] = "{\"disableAllHooks\":true}";
    }
    if (thinking) {
        extra[n++] = "--thinking-display";
        extra[n++] = "summarized";
    }
    for (int i = 0; i < n; i++)
        if (json_array_append_new(args, json_string(extra[i])))
            return 0;
    return !json_object_set_new(plan, "thinking", json_boolean(thinking));
}

static uint64_t claude_start_child(const struct claude_proxy *proxy) {
    const char *error = claude_launch(claude_plan, json_object_get(pv.entry, "env"), proxy,
                                      proxy ? pv.delegated.token : NULL, claude_ms);
    json_decref(claude_plan);
    claude_plan = NULL;
    if (error)
        return claude_fail(error);
    pv.claude_live = pv.running = 1;
    return 1;
}

static uint64_t claude_metadata(const char *mount) {
    char url[sizeof pv.delegated.root + 64];
    size_t n = strlen(pv.delegated.root);
    if (n + strlen(mount) >= sizeof pv.delegated.root)
        return claude_fail("invalid Claude proxy route");
    strcpy(pv.delegated.root + n, mount);
    if (!img_valid_root(pv.delegated.root))
        return claude_fail("invalid Claude proxy route");
    snprintf(url, sizeof url, "%s/.well-known/term-llm/claude-proxy", pv.delegated.root);
    return delegated_http(DELEGATED_CATALOG, url, NULL) ? 3 : claude_fail("could not contact the Claude proxy");
}

/* 1 running, 2 waiting for discovery, 3 waiting for metadata, 0 failed. */
uint64_t term_claude_start(const uint8_t *model, size_t ml, const uint8_t *plan, size_t n, uint64_t ms) {
    claude_error[0] = 0;
    if (!pv.spec || strcmp(pv.name, "claude-bin") || strcmp(pv.spec->name, "claude-bin") || pv.running ||
        pv.delegated.phase || ms > 86400000 || !ml || ml >= sizeof pv.delegated.model || memchr(model, 0, ml))
        return claude_fail("provider is not ready");
    char id[257] = {0};
    memcpy(id, model, ml);
    if (!provider_allowed(pv.entry, id))
        return claude_fail("model not permitted by allowed_models");
    const char *trace = getenv("TERM_LLM_CLI_WIRE_TRACE");
    if (trace && *trace)
        return claude_fail("TERM_LLM_CLI_WIRE_TRACE is not supported; unset it");
    claude_stop();
    json_decref(claude_plan);
    claude_plan = json_loadb((const char *)plan, n, JSON_REJECT_DUPLICATES, NULL);
    claude_ms = ms;
    if (!json_is_object(claude_plan))
        return claude_fail("invalid Claude Code request");
    if (!claude_settings(claude_plan, pv.entry))
        return claude_fail("could not prepare the Claude Code request");
    json_t *own = json_object_get(pv.entry, "proxy");
    if (!pv.cli_delegated && !own)
        return claude_start_child(NULL);

    json_t *proxy = own ? own : json_object_get(pv.root, "proxy");
    const char *root = field(proxy, "url"), *token = field(proxy, "token");
    size_t len = strlen(root);
    uint64_t now = opencode_ms();
    while (len && root[len - 1] == '/')
        --len;
    if (!now || !len || len >= sizeof pv.delegated.root || !img_valid_root(root) || !*token ||
        strlen(token) >= sizeof pv.delegated.token)
        return claude_fail("unsupported Claude proxy configuration");
    memcpy(pv.delegated.root, root, len);
    pv.delegated.root[len] = 0;
    strcpy(pv.delegated.token, token);
    strcpy(pv.delegated.provider, pv.name);
    pv.delegated.deadline = now + (ms ? ms : 120000);
    pv.delegated.phase = DELEGATED_READY;
    pv.sdk = 0;
    if (!cfg_provider_token(pv.path, root, pv.delegated.token, sizeof pv.delegated.token) ||
        (!own && !delegated_tag_token(pv.delegated.token, sizeof pv.delegated.token, field(proxy, "tag"))))
        return claude_fail("could not read the Claude proxy token");
    if (own)
        return claude_metadata("");
    char url[2200];
    snprintf(url, sizeof url, "%s/_proxy/client/v2/providers", pv.delegated.root);
    return delegated_http(DELEGATED_DISCOVERY, url, NULL) ? 2 : claude_fail("could not contact the Claude proxy");
}

uint64_t term_claude_bind(const uint8_t *mount, size_t n) {
    char path[513] = {0};
    if (pv.delegated.phase != DELEGATED_READY || !claude_plan || pv.running || !n || n >= sizeof path ||
        mount[0] != '/' || memchr(mount, 0, n))
        return claude_fail("invalid Claude proxy route");
    memcpy(path, mount, n);
    return claude_metadata(path);
}

uint64_t term_claude_ready(void) {
    long status = 0;
    if (!claude_plan || pv.delegated.phase != DELEGATED_CATALOG || !pv.running || !pv.easy ||
        curl_easy_getinfo(pv.easy, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK || status != 200 || !pv.length ||
        pv.length > 65536)
        return claude_fail("the proxy returned invalid Claude worker metadata");
    json_t *doc = json_loadb(pv.bytes, pv.length, JSON_REJECT_DUPLICATES, NULL);
    close_http();
    explicit_bzero(pv.bytes, pv.length);
    free(pv.bytes);
    pv.bytes = NULL;
    pv.length = pv.capacity = 0;
    pv.running = 0;
    struct claude_proxy proxy = {0};
    const char *error = json_is_object(doc) ? claude_proxy_prepare(doc, pv.delegated.root, pv.delegated.token, &proxy)
                                            : "the proxy returned invalid Claude worker metadata";
    uint64_t ok = error ? claude_fail(error) : claude_start_child(&proxy);
    claude_proxy_free(&proxy);
    json_decref(doc);
    return ok;
}

/* Continue the child that is waiting for tool results. */
uint64_t term_claude_resume(uint64_t ms) {
    if (!pv.spec || strcmp(pv.name, "claude-bin") || pv.running || pv.delegated.phase || ms > 86400000 ||
        !claude_resume(ms))
        return 0;
    pv.claude_live = pv.running = 1;
    return 1;
}

uint64_t term_claude_error(uint8_t *out, size_t cap) {
    size_t n = strlen(claude_error);
    if (n > cap)
        return 0;
    memcpy(out, claude_error, n);
    return n;
}
