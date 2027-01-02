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
    // Encode the Responses request and attach any sealed replay items in a
    // single Blood pass, omitting entry.model so a displaced default never
    // supplies its effort and avoiding C JSON round-trips.
    size_t wire_len=openai_scoped_wire_len(pv.delegated.model,pv.entry);
    if (!wire_len || wire_len>=sizeof pv.copilot.id) return 0;
    char *proj=gpt_project_responses_entry(pv.entry,true);
    if (!proj) return 0;
    size_t proj_len=strlen(proj);
    char effort[sizeof pv.copilot.effort];
    effort[0]=0;
    size_t cap=len+4096;
    char *wire=malloc(cap+1);
    int64_t wn=wire ? term_openai_scoped_request(
        body,len,(const uint8_t *)pv.delegated.model,strlen(pv.delegated.model),
        (const uint8_t *)pv.delegated.model,wire_len,(const uint8_t *)proj,proj_len,
        pv.replay_handle,(uint8_t *)effort,sizeof effort,(uint8_t *)wire,cap) : 0;
    if (wn>(int64_t)cap) {
        explicit_bzero(wire,cap);
        free(wire);
        cap=(size_t)wn;
        wire=malloc(cap+1);
        wn=wire ? term_openai_scoped_request(
            body,len,(const uint8_t *)pv.delegated.model,strlen(pv.delegated.model),
            (const uint8_t *)pv.delegated.model,wire_len,(const uint8_t *)proj,proj_len,
            pv.replay_handle,(uint8_t *)effort,sizeof effort,(uint8_t *)wire,cap) : 0;
    }
    free(proj);
    uint64_t ok=0;
    if (wn<0) {
        provider_cancel();
    } else if (wire && wn>0 && wn<=(int64_t)cap) {
        wire[wn]=0;
        ok=scoped_http_send_wire((const uint8_t *)pv.delegated.model,wire_len,1,
                                 wire,(size_t)wn,NULL,(const uint8_t *)effort,strlen(effort),0);
    }
    if (wire) { explicit_bzero(wire,cap); free(wire); }
    return ok;
}
