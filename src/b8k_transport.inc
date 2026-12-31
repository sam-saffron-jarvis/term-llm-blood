/* Keep the loaded profile name and entry; the wire family is not a new
 * selection. No named transport is available to Guardian or a live switch. */
static int b8k_bound_oc(void) {
    return !reviewing && !pv.rebind && pv.spec && !strcmp(pv.spec->name,"opencode-go") &&
        b8k_named_spec(pv.root,pv.name)==pv.spec;
}

static int b8k_oc_list(void) {
    if (!b8k_bound_oc() || pv.running || pv.oc.active || pv.oc.prepared || pv.delegated.phase) return 0;
    uint64_t now = oc_ms();
    if (!now) return 0;
    pv.oc.deadline = now + 30000;
    pv.oc.active = pv.oc.listing = 1;
    pv.oc.protocol = OC_CHAT;
    pv.sdk = 0;
    return oc_transfer(0,NULL);
}
