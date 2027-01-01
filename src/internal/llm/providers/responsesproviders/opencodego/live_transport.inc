/* Transport binding for availability-only discovery on an explicit OpenCode Go
 * API root. Keep URL, credentials, deadline and replay scope in the existing
 * native provider state; Blood decides the protocol and resolves the model. */
// 1 replay unchanged; 2 poll a new bound GET; 3 SDK-only before I/O;
// 4 replay a previously validated suffix split; 0 hard failure.
uint64_t term_opencode_live_catalog(const uint8_t *selected, size_t len, uint64_t ms) {
    uint64_t now = opencode_ms();
    if (!now || !ms || ms > 86400000 || pv.running || pv.oc.active || pv.delegated.phase ||
        !len || len >= sizeof pv.oc.launch || memchr(selected, 0, len)) return 0;
    const int named = strcmp(pv.name, "opencode-go") != 0;
    if (!pv.spec || !pv.sdk || strcmp(pv.spec->name, "opencode-go") || (named && !opencode_direct_bound()) ||
        reviewing || pv.rebind || tool_child_mode() != 0 || sw_proc_workspace_root() || background_steer_attached()) return 3;
    // Once a named launch is bound, a mismatched request must not turn into
    // an SDK launch. Keep the canonical binder's existing pre-dispatch gates.
    if (strlen(pv.oc.launch) != len || memcmp(pv.oc.launch, selected, len) ||
        (!named && !opencode_live_direct(pv.root, pv.entry))) return named ? 0 : 3;
    if (!provider_allowed(pv.entry, pv.oc.launch)) return 0;

    ProviderSpec chat = *pv.spec;
    chat.wire = "chat";
    if (!preflight_direct(&pv, &chat, pv.oc.launch) || !opencode_prepare(0) || pv.oc.delegated) return 0;
    // A new launch resets the wire binding. A continuation can reuse its
    // decision, never skip either model policy check or rediscover on denial.
    if (*pv.oc.live_wire && !provider_allowed(pv.entry, pv.oc.live_wire)) return 0;
    pv.oc.deadline = now + ms;
    pv.oc.path_model[0] = 0;
    pv.oc.active = pv.oc.live = 1;
    pv.oc.live_confirmed = pv.oc.listing = pv.oc.adaptive = 0;
    pv.sdk = 0;
    if (*pv.oc.live_wire) return strcmp(pv.oc.launch, pv.oc.live_wire) ? 4 : 1;
    pv.oc.protocol = OPENCODE_CHAT;
    opencode_clear_signatures();
    if (opencode_transfer(0, NULL)) return 2;
    provider_cancel();
    return 0;
}

uint64_t term_opencode_live_allowed(const uint8_t *model, size_t len, uint64_t protocol) {
    if (!pv.oc.live || !pv.oc.active || pv.oc.phase || pv.running ||
        (protocol != OPENCODE_CHAT && protocol != OPENCODE_RESPONSES && protocol != OPENCODE_GEMINI) ||
        !len || len >= sizeof pv.oc.path_model || memchr(model, 0, len)) return 0;
    // The only rewrite allowed by this transport is to remove a suffix.
    if (len > strlen(pv.oc.launch) || memcmp(model, pv.oc.launch, len) ||
        (pv.oc.launch[len] && pv.oc.launch[len] != '-')) return 0;
    char id[sizeof pv.oc.live_wire];
    memcpy(id, model, len);
    id[len] = 0;
    if (*pv.oc.live_wire && (strcmp(id, pv.oc.live_wire) || protocol != pv.oc.protocol)) return 0;
    if (!provider_valid_model(id) || !provider_allowed(pv.entry, id)) return 0;
    pv.oc.protocol = (enum OpenCodeProtocol)protocol;
    memcpy(pv.oc.path_model, id, len + 1);
    return 1;
}
