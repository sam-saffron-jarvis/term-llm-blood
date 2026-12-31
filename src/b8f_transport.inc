/* Blood interprets both documents and selects a codec. Keep the bound proxy
 * transport under the launch snapshot, never under public metadata authority. */
uint64_t term_b8f_oc_start(const uint8_t *selected, size_t len, uint64_t ms) {
    uint64_t now = oc_ms();
    if (!now || !ms || ms > 86400000 || pv.running || pv.oc.active || pv.delegated.phase ||
        !len || len >= sizeof pv.oc.launch || memchr(selected, 0, len)) return 0;
    if (!pv.spec || !pv.sdk || strcmp(pv.name, "opencode-go") || strcmp(pv.spec->name, "opencode-go") ||
        reviewing || pv.rebind || lt_child_mode() != 0 || sw_proc_workspace_root() || b3_steer_attached() ||
        strlen(pv.oc.launch) != len || memcmp(pv.oc.launch, selected, len) || !b8f_oc_delegated(pv.root, pv.entry))
        return 3;
    if (!pv_allowed(pv.entry, pv.oc.launch)) return 0;

    json_t *proxy = json_object_get(pv.root, "proxy");
    const char *root = field(proxy, "url"), *token = field(proxy, "token");
    if (strlen(root) >= sizeof pv.oc.root || !img_valid_root(root) ||
        !*token || strlen(token) >= sizeof pv.oc.token) return 3;

    const int replay = pv.oc.scoped_replay;
    if (replay && (!pv.oc.prepared || !pv.oc.delegated || !*pv.oc.mount ||
                   strcmp(pv.oc.live_wire, pv.oc.launch))) return 0;
    if (!replay) {
        b8f_forget_scope();
        if (!b8f_public_prepare() || !oc_prepare(1)) { b8f_forget_scope(); return 0; }
        pv.oc.protocol = OC_CHAT;
    }
    pv.oc.deadline = now + ms;
    pv.oc.path_model[0] = 0;
    pv.oc.scoped_get_complete = 0;
    pv.oc.active = pv.oc.live = 1;
    pv.oc.live_confirmed = pv.oc.listing = pv.oc.adaptive = 0;
    pv.sdk = 0;
    pv.oc.scoped_stage = replay ? B8F_SELECT : B8F_DISCOVERY;
    if (replay) return 4u + pv.oc.protocol;
    if (oc_transfer(1, NULL)) return 2;
    pv_cancel();
    return 0;
}

uint64_t term_b8f_oc_scoped(const uint8_t *mount, size_t n) {
    if (pv.oc.scoped_stage != B8F_MOUNT || pv.running || pv.oc.phase || *pv.oc.mount ||
        !n || n >= sizeof pv.oc.mount || mount[0] != '/' || mount[n-1] == '/' || memchr(mount, 0, n)) return 0;
    char url[2700];
    int size = snprintf(url, sizeof url, "%s%.*s", pv.oc.root, (int)n, (const char *)mount);
    if (size < 0 || (size_t)size >= sizeof url || !img_valid_root(url)) return 0;
    memcpy(pv.oc.mount, mount, n);
    pv.oc.mount[n] = 0;
    pv.oc.scoped_stage = B8F_AVAILABILITY;
    if (oc_transfer(0, NULL)) return 1;
    pv_cancel();
    return 0;
}

uint64_t term_b8f_oc_public(void) {
    uint64_t now = oc_ms();
    if (pv.oc.scoped_stage != B8F_PUBLIC_READY || pv.running || pv.oc.phase ||
        !now || now >= pv.oc.deadline) return 0;
    pv.oc.scoped_stage = B8F_PUBLIC;
    if (!b8f_public_start(pv.oc.deadline - now)) { pv_cancel(); return 0; }
    pv.oc.phase = OC_CATALOG_PHASE;
    pv.running = 1;
    return 1;
}

uint64_t term_b8f_oc_limit(void) {
    return pv.oc.scoped_replay && pv.oc.scoped_stage == B8F_SELECT ? pv.oc.scoped_limit : 0;
}

uint64_t term_b8f_oc_allowed(const uint8_t *model, size_t len, uint64_t protocol, uint64_t limit) {
    if (pv.oc.scoped_stage != B8F_SELECT || pv.running || pv.oc.phase || protocol > OC_GEMINI ||
        !len || len != strlen(pv.oc.launch) || memcmp(model, pv.oc.launch, len) ||
        !pv_allowed(pv.entry, pv.oc.launch)) return 0;
    if (pv.oc.scoped_replay && (protocol != pv.oc.protocol || limit != pv.oc.scoped_limit)) return 0;
    memcpy(pv.oc.path_model, pv.oc.launch, len + 1);
    pv.oc.protocol = (enum OcProtocol)protocol;
    pv.oc.scoped_limit = limit;
    pv.oc.scoped_stage = B8F_READY;
    return 1;
}
