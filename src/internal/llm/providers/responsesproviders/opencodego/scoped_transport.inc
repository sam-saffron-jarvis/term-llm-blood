/* Blood interprets both documents and selects a codec. Keep the bound proxy
 * transport under the launch snapshot, never under public metadata authority. */
uint64_t term_opencode_scoped_start(const uint8_t *selected, size_t len, uint64_t ms,
                            const uint8_t *key, size_t kn, uint64_t followup) {
    uint64_t now = opencode_ms();
    if (!now || !ms || ms > 86400000 || followup > 1 || pv.running || pv.oc.active || pv.delegated.phase ||
        !len || len >= sizeof pv.oc.launch || memchr(selected, 0, len) ||
        !kn || strlen(pv.name) != kn || memcmp(pv.name, key, kn)) return 0;
    const int named = strcmp(pv.name, "opencode-go") != 0;
    if (!pv.spec || !pv.sdk || strcmp(pv.spec->name, "opencode-go") ||
        reviewing || pv.rebind || tool_child_mode() != 0 || sw_proc_workspace_root() || background_steer_attached() ||
        !(named ? opencode_named_scoped_spec(pv.root, pv.name) == pv.spec : opencode_scoped_eligible(pv.root, pv.entry)))
        return named && followup ? 0 : 3;
    // A named binding is launch-only; mismatched requests are not SDK work.
    if (strlen(pv.oc.launch) != len || memcmp(pv.oc.launch, selected, len)) return named ? 0 : 3;
    if (!provider_allowed(pv.entry, pv.oc.launch)) return 0;

    // A named launch discovers again on each new user turn, but may only
    // continue a tool round using the binding completed in that same turn.
    if (named && followup && !pv.oc.scoped_replay) return 0;

    json_t *proxy = json_object_get(pv.root, "proxy");
    const char *root = field(proxy, "url"), *token = field(proxy, "token");
    if (strlen(root) >= sizeof pv.oc.root || !img_valid_root(root) ||
        !*token || strlen(token) >= sizeof pv.oc.token) return 3;

    const int replay = pv.oc.scoped_replay && (!named || followup);
    if (replay && (!pv.oc.prepared || !pv.oc.delegated || !*pv.oc.mount ||
                   !provider_allowed(pv.entry, pv.oc.live_wire))) return 0;
    if (!replay) {
        opencode_scoped_forget_scope();
        // Prepare the scoped token once, including any caller tag. A continuation
        // keeps this token and mount; it does not resolve or tag the token again.
        if (!opencode_public_prepare() || !opencode_prepare_transport(1, 1)) { opencode_scoped_forget_scope(); return 0; }
        pv.oc.protocol = OPENCODE_CHAT;
    }
    pv.oc.deadline = now + ms;
    pv.oc.path_model[0] = 0;
    pv.oc.scoped_get_complete = 0;
    pv.oc.active = pv.oc.live = 1;
    pv.oc.live_confirmed = pv.oc.listing = pv.oc.adaptive = 0;
    pv.sdk = 0;
    pv.oc.scoped_stage = replay ? OPENCODE_SCOPED_SELECT : OPENCODE_SCOPED_DISCOVERY;
    if (replay) return 4u + pv.oc.protocol;
    if (opencode_transfer(1, NULL)) return 2;
    provider_cancel();
    return 0;
}

uint64_t term_opencode_scoped_mount(const uint8_t *mount, size_t n) {
    if (pv.oc.scoped_stage != OPENCODE_SCOPED_MOUNT || pv.running || pv.oc.phase || *pv.oc.mount ||
        !n || n >= sizeof pv.oc.mount || mount[0] != '/' || mount[n-1] == '/' || memchr(mount, 0, n)) return 0;
    char url[2700];
    int size = snprintf(url, sizeof url, "%s%.*s", pv.oc.root, (int)n, (const char *)mount);
    if (size < 0 || (size_t)size >= sizeof url || !img_valid_root(url)) return 0;
    memcpy(pv.oc.mount, mount, n);
    pv.oc.mount[n] = 0;
    pv.oc.scoped_stage = OPENCODE_SCOPED_AVAILABILITY;
    if (opencode_transfer(0, NULL)) return 1;
    provider_cancel();
    return 0;
}

uint64_t term_opencode_scoped_public(void) {
    uint64_t now = opencode_ms();
    if (pv.oc.scoped_stage != OPENCODE_SCOPED_PUBLIC_READY || pv.running || pv.oc.phase ||
        !now || now >= pv.oc.deadline) return 0;
    pv.oc.scoped_stage = OPENCODE_SCOPED_PUBLIC;
    if (!opencode_public_start(pv.oc.deadline - now)) { provider_cancel(); return 0; }
    pv.oc.phase = OPENCODE_CATALOG_PHASE;
    pv.running = 1;
    return 1;
}

/* Return only the previously approved wire ID and limits, never either
 * catalog or any provider configuration. No lookup on a continuation. */
uint64_t term_opencode_scoped_replay_id(uint8_t *out, size_t cap) {
    if (!pv.oc.scoped_replay || pv.oc.scoped_stage != OPENCODE_SCOPED_SELECT) return 0;
    size_t len = strlen(pv.oc.live_wire);
    if (!len || len > cap) return 0;
    memcpy(out, pv.oc.live_wire, len);
    return len;
}

uint64_t term_opencode_scoped_limit(uint64_t field) {
    if (!pv.oc.scoped_replay || pv.oc.scoped_stage != OPENCODE_SCOPED_SELECT) return 0;
    if (field == 1) return pv.oc.scoped_high;
    if (field == 2) return pv.oc.scoped_max;
    return pv.oc.scoped_limit;
}

uint64_t term_opencode_scoped_allowed(const uint8_t *model, size_t len, uint64_t protocol, uint64_t limit,
                             uint64_t high, uint64_t maximum) {
    if (pv.oc.scoped_stage != OPENCODE_SCOPED_SELECT || pv.running || pv.oc.phase || protocol > OPENCODE_GEMINI ||
        !len || len >= sizeof pv.oc.path_model || memchr(model, 0, len) ||
        !provider_allowed(pv.entry, pv.oc.launch)) return 0;
    char id[sizeof pv.oc.path_model];
    memcpy(id, model, len);
    id[len] = 0;
    /* Only an unchanged selector or a scoped spelling of its base is legal.
     * The prefix comparison is folded, but *both* policy checks are exact. */
    size_t selected = strlen(pv.oc.launch);
    if (strcmp(id, pv.oc.launch) && (len + 1 >= selected || pv.oc.launch[len] != '-' ||
                                    strncasecmp(id, pv.oc.launch, len))) return 0;
    if (!provider_allowed(pv.entry, id)) return 0;
    if (pv.oc.scoped_replay && (strcmp(id, pv.oc.live_wire) || protocol != pv.oc.protocol ||
        limit != pv.oc.scoped_limit || high != pv.oc.scoped_high || maximum != pv.oc.scoped_max)) return 0;
    memcpy(pv.oc.path_model, id, len + 1);
    pv.oc.protocol = (enum OpenCodeProtocol)protocol;
    pv.oc.scoped_limit = limit;
    pv.oc.scoped_high = high;
    pv.oc.scoped_max = maximum;
    pv.oc.scoped_stage = OPENCODE_SCOPED_READY;
    return 1;
}
