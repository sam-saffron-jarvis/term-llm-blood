// Bedrock is a foreground, proxy-only codec, not an AWS client.
// Reuse the scoped Responses binding, deadline and opaque tool replay. Keep
// the registry SDK-backed for every other protocol and call site.
static int bedrock_responses_candidate(void) {
    return !reviewing && !pv.rebind && pv.sdk && !pv.running && !pv.delegated.phase &&
           !pv.oc.active && !pv.copilot.attempted && delegated_codec_is("bedrock") &&
           bedrock_responses_scoped_config(pv.root,pv.name,pv.copilot.launch) && delegated_config(&pv);
}

// Return 1 for pre-I/O SDK selection. Project only non-secret identity fields
// from the already opened snapshot; never serialize the provider or proxy.
uint64_t term_bedrock_responses_config(const uint8_t *selector,size_t sl,uint8_t *out,size_t cap) {
    // A same-provider live switch changes the request but not the opened
    // startup snapshot. Keep it on the SDK path before native resolution.
    if (!bedrock_responses_candidate() || sl!=strlen(pv.copilot.launch) || memcmp(selector,pv.copilot.launch,sl)) return 1;
    json_t *config = json_pack("{s:s}","provider",pv.name);
    if (!config) return 0;
    json_t *map = json_object_get(pv.entry,"model_map");
    json_t *region = json_object_get(pv.entry,"region");
    if ((map && json_object_set(config,"model_map",map)) ||
        (region && json_object_set(config,"region",region))) {
        json_decref(config);
        return 0;
    }
    size_t n = json_dumpb(config,(char *)out,cap,JSON_COMPACT);
    json_decref(config);
    return n > cap ? 1 : n;
}

uint64_t term_bedrock_responses_start(const uint8_t *selector,size_t sl,const uint8_t *id,size_t n,uint64_t ms) {
    if (!bedrock_responses_candidate() || !ms || ms>86400000 || !n || n>=sizeof pv.copilot.id || memchr(id,0,n) ||
        sl!=strlen(pv.copilot.launch) || memcmp(selector,pv.copilot.launch,sl)) return 0;
    memcpy(pv.copilot.id,id,n);
    pv.copilot.id[n]=0;
    if (!provider_allowed(pv.entry,pv.copilot.id)) return 0;
    return delegated_discover(selector,sl,ms,1);
}

static int bedrock_responses_bind_mount(const uint8_t *mount,size_t ml,int responses) {
    if (!delegated_codec_is("bedrock") || !pv.copilot.attempted || pv.delegated.phase!=DELEGATED_READY ||
        !delegated_provider_active() || pv.running) return 0;
    if (pv.copilot.stage==SCOPED_HTTP_DISCOVERY) {
        // Only the first POST supplies a discovery-authorized mount. Follow-ups
        // supply no route information: the original binding must still exist.
        if (ml<2 || ml>=sizeof pv.copilot.mount || mount[0]!='/' || mount[ml-1]=='/' || memchr(mount,0,ml)) return 0;
        memcpy(pv.copilot.mount,mount,ml);
        pv.copilot.mount[ml]=0;
        pv.copilot.stage=SCOPED_HTTP_READY;
    } else if (pv.copilot.stage!=SCOPED_HTTP_READY || ml || pv.copilot.responses!=responses || !*pv.copilot.mount) return 0;
    return 1;
}

uint64_t term_bedrock_responses_submit(const uint8_t *mount,size_t ml,const uint8_t *id,size_t n,
                         const uint8_t *wire,size_t len,const uint8_t *effort,size_t el) {
    if (!bedrock_responses_bind_mount(mount,ml,1)) return 0;
    return scoped_http_submit(id,n,1,wire,len,effort,el,0);
}
