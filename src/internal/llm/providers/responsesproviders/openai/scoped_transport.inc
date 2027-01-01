// The exact startup selection owns the native Responses HTTP lifecycle.
extern int openai_scoped_config(json_t *, json_t *, const char *);
extern size_t openai_scoped_wire_len(const char *, json_t *);

static int openai_scoped_launch(const uint8_t *model, size_t n) {
    return !reviewing && !pv.rebind && n && n==strlen(pv.copilot.launch) &&
        !memcmp(model,pv.copilot.launch,n) && provider_delegated_mode(pv.root,pv.name)==1 &&
        openai_scoped_config(pv.root,pv.entry,pv.copilot.launch);
}

// 1 means unsupported before I/O; 0 means invalid or denied, never fallback.
// The '+' prefix distinguishes success for a one-byte wire model.
uint64_t term_openai_scoped_model(const uint8_t *model, size_t n, uint8_t *out, size_t cap) {
    if (!delegated_codec_is("openai") || pv.running || pv.oc.active) return 0;
    if (!pv.delegated.phase) {
        if (!pv.sdk || !openai_scoped_launch(model,n)) return 1;
    } else if (pv.delegated.phase!=DELEGATED_READY || pv.copilot.stage!=SCOPED_HTTP_DISCOVERY ||
               !delegated_provider_active() || n!=strlen(pv.delegated.model) || memcmp(model,pv.delegated.model,n)) return 0;
    char id[sizeof pv.copilot.id];
    size_t len=openai_scoped_wire_len(pv.copilot.launch,pv.entry);
    if (!len || len>=sizeof id || len>=cap) return 0;
    memcpy(id,pv.copilot.launch,len);id[len]=0;
    if (!provider_allowed(pv.entry,pv.copilot.launch) || !provider_allowed(pv.entry,id)) return 0;
    out[0]='+';
    memcpy(out+1,id,len);
    return len+1;
}

static uint64_t openai_scoped_submit(const uint8_t *mount, size_t n, const uint8_t *body, size_t len) {
    if (!pv.copilot.attempted || pv.delegated.phase!=DELEGATED_READY || !delegated_provider_active() ||
        pv.running || !len || len>GPT_LIMIT) return 0;
    if (pv.copilot.stage==SCOPED_HTTP_DISCOVERY) {
        // Only a successful discovery supplies a mount. A subsequent tool
        // round has no mount input: it consumes the sealed binding instead.
        if (n<2 || n>=sizeof pv.copilot.mount || mount[0]!='/' || mount[n-1]=='/' || memchr(mount,0,n)) return 0;
        memcpy(pv.copilot.mount,mount,n);pv.copilot.mount[n]=0;
        pv.copilot.stage=SCOPED_HTTP_READY;
    } else if (pv.copilot.stage!=SCOPED_HTTP_READY || n || !pv.copilot.responses || !*pv.copilot.mount) return 0;
    json_t *envelope=json_loadb((const char *)body,len,JSON_REJECT_DUPLICATES,NULL);
    json_t *request=NULL;
    if (!strcmp(field(envelope,"model"),pv.delegated.model)) {
        // Go instantiates the adapter with the startup override as its
        // configured model. Never let a displaced default supply its effort.
        json_t *entry=json_copy(pv.entry);
        if (entry) {
            json_object_del(entry,"model");
            request=delegated_body(pv.spec,entry,envelope,"");
            json_decref(entry);
        }
    }
    json_decref(envelope);
    const char *id=field(request,"model");
    const char *effort=field(json_object_get(request,"reasoning"),"effort");
    size_t wire_len=openai_scoped_wire_len(pv.delegated.model,pv.entry);
    uint64_t ok=0;
    if (strlen(id)==wire_len && !memcmp(id,pv.delegated.model,wire_len))
        ok=scoped_http_request((const uint8_t *)id,wire_len,1,request,(const uint8_t *)effort,strlen(effort),0);
    json_decref(request);
    return ok;
}
