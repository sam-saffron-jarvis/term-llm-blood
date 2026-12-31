/* Transport binding for availability-only discovery on an explicit OpenCode Go
 * API root. Keep URL, credentials, deadline and replay scope in the existing
 * native provider state; Blood decides the protocol and resolves the model. */
// 1 replay unchanged; 2 poll a new bound GET; 3 SDK-only before I/O;
// 4 replay a previously validated suffix split; 0 hard failure.
uint64_t term_b8d_oc_catalog(const uint8_t *selected, size_t len, uint64_t ms) {
    uint64_t now = oc_ms();
    if (!now || !ms || ms > 86400000 || pv.running || pv.oc.active || pv.delegated.phase ||
        !len || len >= sizeof pv.oc.launch || memchr(selected, 0, len)) return 0;
    if (!pv.spec || !pv.sdk || strcmp(pv.name, "opencode-go") || strcmp(pv.spec->name, "opencode-go") ||
        reviewing || pv.rebind || lt_child_mode() != 0 || sw_proc_workspace_root() || b3_steer_attached() ||
        strlen(pv.oc.launch) != len || memcmp(pv.oc.launch, selected, len) || !b8d_oc_direct(pv.root, pv.entry)) return 3;
    if (!pv_allowed(pv.entry, pv.oc.launch)) return 0;

    PvSpec chat = *pv.spec;
    chat.wire = "chat";
    if (!preflight_direct(&pv, &chat, pv.oc.launch) || !oc_prepare(0) || pv.oc.delegated) return 0;
    // A new launch resets the wire binding. A continuation can reuse its
    // decision, never skip either model policy check or rediscover on denial.
    if (*pv.oc.live_wire && !pv_allowed(pv.entry, pv.oc.live_wire)) return 0;
    pv.oc.deadline = now + ms;
    pv.oc.protocol = OC_CHAT;
    pv.oc.active = pv.oc.live_chat = 1;
    pv.oc.live_confirmed = pv.oc.listing = pv.oc.adaptive = 0;
    pv.sdk = 0;
    if (*pv.oc.live_wire) return strcmp(pv.oc.launch, pv.oc.live_wire) ? 4 : 1;
    if (oc_transfer(0, NULL)) return 2;
    pv_cancel();
    return 0;
}

uint64_t term_b8d_oc_allowed(const uint8_t *model, size_t len) {
    if (!pv.oc.live_chat || !pv.oc.active || pv.oc.phase || pv.running ||
        !len || len >= sizeof pv.oc.live_wire || memchr(model, 0, len)) return 0;
    // The only rewrite allowed by this transport is to remove a suffix.
    if (len > strlen(pv.oc.launch) || memcmp(model, pv.oc.launch, len) ||
        (pv.oc.launch[len] && pv.oc.launch[len] != '-')) return 0;
    char id[sizeof pv.oc.live_wire];
    memcpy(id, model, len);
    id[len] = 0;
    return (!*pv.oc.live_wire || !strcmp(id, pv.oc.live_wire)) && pv_allowed(pv.entry, id);
}
