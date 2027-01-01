/* Listing is not a launch or a live rebind. Reuse the scoped GET lifecycle
 * without installing a model, preparing a POST or retaining a replay slot.
 * Only an ineligible local profile can return 3 to the existing dispatcher. */
uint64_t term_opencode_scoped_list_start(const uint8_t *path, size_t n, const uint8_t *name, size_t len,
                          uint64_t ms, uint64_t refresh) {
    char key[sizeof pv.name];
    if (!pv.root || !len || len >= sizeof key || memchr(name, 0, len) || !ms || ms > 30000) return 0;
    memcpy(key, name, len);
    key[len] = 0;
    if (json_is_false(json_object_get(provider_entry(pv.root, key), "enabled"))) return 5;
    const ProviderSpec *spec = opencode_scoped_list_spec(pv.root, key);
    if (!spec) return 3;
    if (reviewing || pv.rebind || pv.running || pv.delegated.phase || pv.oc.active || pv.oc.prepared ||
        tool_child_mode() || sw_proc_workspace_root() || background_steer_attached()) return 3;
    // Reject refresh only for our own eligible delegation, before any I/O.
    // A direct or otherwise SDK-only profile keeps its original dispatcher.
    if (refresh) return 6;
    if (choose(path, n, key) || pv.spec != spec || !pv.sdk) return 0;
    uint64_t now = opencode_ms();
    // Listing can use availability alone. Invalidate even a partially built
    // URL so public_start cannot contact it or substitute another origin.
    if (!opencode_public_prepare()) pv.oc.public_endpoint[0] = 0;
    if (!now || !opencode_prepare_transport(1, 1)) {
        opencode_scoped_forget_scope();
        return 0;
    }
    pv.oc.deadline = now + ms;
    pv.oc.active = pv.oc.listing = 1;
    pv.oc.scoped_stage = OPENCODE_SCOPED_DISCOVERY;
    pv.sdk = 0;
    // Both states own discovery. Distinguish omitted allowed_models (2)
    // from a local setting, including an explicit empty sequence (4).
    if (opencode_transfer(1, NULL)) return json_object_get(pv.entry, "allowed_models") ? 4 : 2;
    provider_cancel();
    return 0;
}
