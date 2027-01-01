// The only route to a delegated ACP worker is an authenticated v2 binding
// validated in Blood followed by matching, validated scoped metadata. The
// private bootstrap body never crosses the public provider/event interface.
extern int acp_guard(json_t *, const char *, int);
extern int acp_launch(json_t *, const char *, const char *, int, uint64_t);
static int acp_worker(json_t *doc) {
    if (!!doc != !!pv.cli_delegated ||
        !acp_launch(doc, pv.delegated.root, pv.delegated.token, pv.acy_tools, pv.delegated.deadline))
        return 0;
    pv.acy_live = 1;
    pv.running = 1;
    return 1;
}
uint64_t term_acp_start(const uint8_t *model, size_t ml, uint64_t tools, uint64_t ms) {
    if (!pv.spec || strcmp(pv.name, "agy-bin") || strcmp(pv.spec->name, "agy-bin") || !pv.sdk ||
        pv.running || pv.delegated.phase || !ms || ms > 86400000 || !ml ||
        ml >= sizeof pv.delegated.model || memchr(model, 0, ml))
        return 0;
    char id[257] = {0};
    memcpy(id, model, ml);
    if (!provider_allowed(pv.entry, id) || !acp_guard(pv.root, id, pv.cli_delegated))
        return 0;
    uint64_t now = opencode_ms();
    if (!now)
        return 0;
    pv.acy_tools = tools != 0;
    pv.delegated.deadline = now + ms;
    pv.delegated.phase = DELEGATED_READY;
    strcpy(pv.delegated.provider, pv.name);
    pv.sdk = 0;
    if (!pv.cli_delegated)
        return acp_worker(NULL);
    json_t *proxy = json_object_get(pv.root, "proxy");
    const char *root = field(proxy, "url"), *token = field(proxy, "token");
    size_t n = strlen(root);
    if (!n || n >= sizeof pv.delegated.root || !img_valid_root(root) || !*token ||
        strlen(token) >= sizeof pv.delegated.token)
        return 0;
    strcpy(pv.delegated.root, root);
    if (root[n - 1] == '/')
        pv.delegated.root[n - 1] = 0;
    char *bearer = pv.delegated.token;
    strcpy(bearer, token);
    if (!cfg_provider_token(pv.path, root, bearer, sizeof pv.delegated.token) ||
        !delegated_tag_token(bearer, sizeof pv.delegated.token, field(proxy, "tag")) ||
        strncmp(bearer, "sk-tlp-", 7) || !bearer[7])
        return 0;
    char url[2200];
    snprintf(url, sizeof url, "%s/_proxy/client/v2/providers", pv.delegated.root);
    return delegated_http(DELEGATED_DISCOVERY, url, NULL) ? 2 : 0;
}
uint64_t term_acp_bind(const uint8_t *mount, size_t n) {
    if (!pv.cli_delegated || pv.delegated.phase != DELEGATED_READY || pv.running || !n || n > 512 ||
        mount[0] != '/' || memchr(mount, 0, n))
        return 0;
    char url[2700];
    int used = snprintf(url, sizeof url, "%s%.*s", pv.delegated.root, (int)n, (const char *)mount);
    if (used <= 0 || (size_t)used + 50 >= sizeof url || !img_valid_root(url))
        return 0;
    strcpy(url + used, "/.well-known/term-llm/agy-proxy");
    return delegated_http(DELEGATED_CATALOG, url, NULL);
}
uint64_t term_acp_ready(void) {
    long status = 0;
    if (!pv.cli_delegated || pv.delegated.phase != DELEGATED_CATALOG || !pv.running || !pv.easy ||
        curl_easy_getinfo(pv.easy, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK || status != 200 ||
        !pv.length || pv.length > 65536)
        return 0;
    json_t *doc = json_loadb(pv.bytes, pv.length, JSON_REJECT_DUPLICATES, NULL);
    close_http();
    explicit_bzero(pv.bytes, pv.length);
    free(pv.bytes);
    pv.bytes = NULL;
    pv.length = pv.capacity = 0;
    pv.running = 0;
    int ok = json_is_object(doc) && acp_worker(doc);
    json_decref(doc);
    return ok;
}
