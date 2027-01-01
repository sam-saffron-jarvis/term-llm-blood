/* Keep the loaded profile name and entry; the wire family is not a new
 * selection. No named transport is available to Guardian or a live switch. */
static int opencode_direct_bound(void) {
    return !reviewing && !pv.rebind && pv.spec && !strcmp(pv.spec->name,"opencode-go") &&
        named_direct_spec(pv.root,pv.name)==pv.spec;
}

static int opencode_direct_list(void) {
    if (!opencode_direct_bound() || pv.running || pv.oc.active || pv.oc.prepared || pv.delegated.phase) return 0;
    uint64_t now = opencode_ms();
    if (!now) return 0;
    pv.oc.deadline = now + 30000;
    pv.oc.active = pv.oc.listing = 1;
    pv.oc.protocol = OPENCODE_CHAT;
    pv.sdk = 0;
    return opencode_transfer(0,NULL);
}
