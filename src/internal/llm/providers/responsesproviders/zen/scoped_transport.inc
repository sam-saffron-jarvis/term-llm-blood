// Blood resolves Zen's wire model; the binding owns the exact selected
// alias, admitted model pair, deadline, mount and caller bearer.
uint64_t term_zen_scoped_start(const uint8_t *selected,size_t sl,const uint8_t *id,size_t n,uint64_t ms) {
    if (!delegated_codec_is("zen") || !zen_named_scoped(pv.root,pv.name) ||
        reviewing || pv.rebind || !pv.sdk || pv.running || pv.delegated.phase || pv.oc.active ||
        pv.copilot.attempted || pv.copilot.stage || !ms || ms>86400000 ||
        !sl || sl>=sizeof pv.delegated.model || sl!=strlen(pv.copilot.launch) || memcmp(selected,pv.copilot.launch,sl) ||
        !n || n>=sizeof pv.copilot.zen_wire || memchr(id,0,n)) return 0;
    char wire[sizeof pv.copilot.zen_wire];
    memcpy(wire,id,n);wire[n]=0;
    if (!provider_allowed(pv.entry,pv.copilot.launch) || !provider_allowed(pv.entry,wire)) return 0;
    memcpy(pv.copilot.zen_wire,wire,n+1);
    return delegated_discover(selected,sl,ms,1)==2 ? 2 : 0;
}

static uint64_t zen_scoped_submit(const uint8_t *mount,size_t n,const uint8_t *body,size_t len) {
    if (!pv.copilot.attempted || pv.delegated.phase!=DELEGATED_READY || !delegated_provider_active() ||
        pv.running || len>GPT_LIMIT) return 0;
    if (pv.copilot.stage==SCOPED_HTTP_DISCOVERY) {
        if (n<2 || n>=sizeof pv.copilot.mount || mount[0]!='/' || mount[n-1]=='/' || memchr(mount,0,n)) return 0;
        memcpy(pv.copilot.mount,mount,n);pv.copilot.mount[n]=0;
        pv.copilot.stage=SCOPED_HTTP_READY;
    } else if (pv.copilot.stage!=SCOPED_HTTP_READY || n || pv.copilot.responses || !*pv.copilot.mount) return 0;

    json_t *envelope=json_loadb((const char *)body,len,JSON_REJECT_DUPLICATES,NULL);
    json_t *request=delegated_body(pv.spec,pv.entry,envelope,"");
    json_decref(envelope);
    const char *id=field(request,"model"), *effort=field(request,"reasoning_effort");
    uint64_t ok=0;
    if (*id && !strcmp(id,pv.copilot.zen_wire))
        ok=scoped_http_request((const uint8_t *)id,strlen(id),0,request,(const uint8_t *)effort,strlen(effort),0);
    json_decref(request);
    return ok;
}
