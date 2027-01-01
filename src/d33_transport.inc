/* Blood owns the discovery decision and operation path. curl, credentials,
 * existing wire codecs, and the cancellation deadline stay in this process.
 * No local provider key or endpoint is consulted for an authorized mount. */
extern int pv_d33_mode(json_t *, const char *);
extern int d33_headers(const char *, const char *, int, struct curl_slist **);
extern json_t *d33_body(const PvSpec *, json_t *, json_t *, const char *);
extern int d34_tag(char *, size_t, const char *);
extern int d34_extra_headers(const char *, struct curl_slist **);
extern int b8h_grok_headers(const json_t *, struct curl_slist **);
extern int b8h_grok_config(json_t *, json_t *, const char *);
extern int b8i_copilot_config(json_t *, json_t *, const char *);
static int b8i_headers(const json_t *);
static int b8t_openai_launch(const uint8_t *, size_t);
static uint64_t b8t_openai_submit(const uint8_t *, size_t, const uint8_t *, size_t);
static uint64_t b8u_zen_submit(const uint8_t *, size_t, const uint8_t *, size_t);
static int d33_http_request(int phase, const char *url, const char *wire, const json_t *request) {
    if (!b8o_delegated_provider()) return 0;
    const int grok_stream = phase == D33_STREAM && b8o_selected_is("grok");
    const int discovery = phase == D33_DISCOVERY;
    uint64_t now = oc_ms();
    if (!now || now >= pv.delegated.deadline) return 0;
    uint64_t ms = pv.delegated.deadline - now;
    pv.delegated.phase = phase;
    if (discovery && ms > 10000) ms=10000;
    if (pv.delegated.grok_stage == B8M_CATALOG && ms > 2000) ms=2000;
    if (pv.copilot.stage == B8I_CATALOG && ms > 30000) ms=30000;
    if (d33_headers(pv.spec->name, pv.delegated.token, discovery, &pv.headers) ||
        (phase == D33_CATALOG && d34_extra_headers(pv.spec->name, &pv.headers)) ||
        (grok_stream && b8h_grok_headers(request, &pv.headers)) ||
        (pv.copilot.stage == B8I_POST && b8o_selected_is("copilot") && b8i_headers(request)) ||
        http_start(url, wire, ms)) return 0;
    pv.running = 1;
    if (wire) gpt_start_provider(b8q_messages() ? "bedrock-messages" :
                                pv.copilot.stage == B8I_POST ? (pv.copilot.responses ? "scoped-responses" : "chat") :
                                grok_stream ? "grok-responses" : !strcmp(pv.name,"zen") ? "chat" : pv.spec->wire);
    return 1;
}

static int d33_http(int phase, const char *url, const char *wire) {
    return d33_http_request(phase,url,wire,NULL);
}

// Shared GET only after the caller has checked this exact local binding.
static uint64_t d33_discover(const uint8_t *model,size_t ml,uint64_t ms,int scoped) {
    json_t *proxy = json_object_get(pv.root,"proxy");
    const char *root=field(proxy,"url"), *token=field(proxy,"token");
    size_t len=strlen(root);
    if (!img_valid_root(root) || len>=sizeof pv.delegated.root || !*token ||
        strlen(token)>=sizeof pv.delegated.token) return 3;
    pv.sdk = 0;
    pv.delegated.phase=D33_DISCOVERY;
    strcpy(pv.delegated.provider,pv.name);
    if (ml) {
        memcpy(pv.delegated.model,model,ml);
        if (!pv_allowed(pv.entry,pv.delegated.model)) goto fail;
    }
    memcpy(pv.delegated.root,root,len+1);
    if (len && root[len-1]=='/') pv.delegated.root[len-1]=0;
    strcpy(pv.delegated.token,token);
    if (!cfg_provider_token(pv.path,root,pv.delegated.token,sizeof pv.delegated.token)) goto fail;
    if (!d34_tag(pv.delegated.token, sizeof pv.delegated.token, field(proxy,"tag"))) goto fail;
    uint64_t now=oc_ms();
    if (!now) goto fail;
    pv.delegated.deadline=now+ms;
    char url[2200];
    snprintf(url,sizeof url,"%s/_proxy/client/v2/providers",pv.delegated.root);
    if (scoped) {
        pv.copilot.stage=B8I_DISCOVERY;
        pv.copilot.attempted=1;
    }
    if (d33_http(D33_DISCOVERY,url,NULL)) return 2;
fail:
    pv_cancel();return 0;
}

// 3 is allowed only before doing I/O, never after a failed native attempt.
uint64_t term_d33_start(const uint8_t *path,size_t n,const uint8_t *name,size_t nl,
                        const uint8_t *model,size_t ml,uint64_t ms) {
    if (pv.running || pv.delegated.phase || pv.oc.active || !ms || ms>86400000) return 0;
    if (nl) {
        char id[sizeof pv.name];
        if (nl>=sizeof id || ml || memchr(name,0,nl)) return 0;
        memcpy(id,name,nl);id[nl]=0;
        if (!pv.root) return 3;
        if (!pv_spec(id) && !pv_entry(pv.root,id)) return 3; // Preserve the registry unknown-provider diagnostic.
        int selection=pv_d33_mode(pv.root,id);
        if (!selection) return 3;
        if (selection<0) return 0;
        if (json_is_false(json_object_get(pv_entry(pv.root,id),"enabled"))) return 5;
        if (choose(path,n,id)) return 0;
    } else if (!ml || !pv.spec || !pv.sdk) return 3;
    if (!pv.sdk) return 3;
    if (ml && (json_is_true(json_object_get(pv.entry,"use_websocket")) || *field(pv.entry,"service_tier"))) return 3;
    // The named Zen wire must be projected and admitted before discovery.
    if (ml && (!strcmp(pv.name,"chatgpt") || b8o_selected_is("zen"))) return 3;
    const int copilot = ml && b8o_selected_is("copilot");
    const int grok = ml && b8o_selected_is("grok");
    const int openai_alias = ml && b8o_selected_is("openai");
    if (openai_alias && !b8t_openai_launch(model,ml)) return 3;
    if (ml && ((!copilot && !strcmp(pv.spec->name,"copilot")) ||
              (!grok && !strcmp(pv.spec->name,"grok")))) return 3;
    if (copilot && (reviewing || pv.rebind ||
        strlen(pv.copilot.launch)!=ml || memcmp(model,pv.copilot.launch,ml) ||
        !b8i_copilot_config(pv.root,pv.entry,pv.copilot.launch))) return 3;
    if (grok && (reviewing || pv.rebind ||
        strlen(pv.grok_launch)!=ml || memcmp(model,pv.grok_launch,ml) ||
        !b8h_grok_config(pv.root,pv.entry,pv.grok_launch))) return 3;
    // Keep Go's alias/effort resolver when a provider needs custom model metadata.
    json_t *models=json_object_get(pv.entry,"models"), *item;
    if (ml && models) {
        size_t i;
        if (!json_is_array(models)) return 3;
        json_array_foreach(models,i,item) if (!json_is_string(item)) return 3;
    }
    if (ml && (!strcmp(pv.name,"vllm") || !strcmp(pv.spec->name,"openai_compatible")) && *field(pv.entry,"reasoning_effort")) return 3;
    if (ml && !strcmp(pv.name,"venice") && memchr(model,':',ml)) return 3;
    if ((copilot || openai_alias) && pv.copilot.attempted) return 0;
    int mode = pv_d33_mode(pv.root,pv.name);
    if (!mode) return 3;
    if (mode!=1 || ml>=sizeof pv.delegated.model || (ml && memchr(model,0,ml))) return 0;
    // Once the named Responses path passes preflight it never returns an
    // unhandled result from discovery, even on a local transport failure.
    uint64_t state=d33_discover(model,ml,ms,copilot || openai_alias);
    return openai_alias && state!=2 ? 0 : state;
}
uint64_t term_d33_name(uint8_t *out,size_t cap) {
    size_t n=strlen(pv.name);
    if (!b8o_delegated_provider() || n>cap) return 0;
    memcpy(out,pv.name,n);return n;
}
uint64_t term_d33_read(uint8_t *out,size_t cap) {
    long code=0;
    int phase=pv.delegated.phase;
    if ((phase!=D33_DISCOVERY && phase!=D33_CATALOG) || !b8o_delegated_provider() || !pv.running || !pv.easy ||
        curl_easy_getinfo(pv.easy,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK || code!=200 ||
        !pv.length || pv.length>cap ||
        (pv.copilot.stage && !pv.copilot.get_complete) ||
        (pv.delegated.grok_stage == B8M_CATALOG && !pv.delegated.grok_get_complete)) return 0;
    size_t n=pv.length;
    memcpy(out,pv.bytes,n);
    close_http();free(pv.bytes);pv.bytes=NULL;pv.length=pv.capacity=0;pv.running=0;
    // Page requests reuse only this snapshot and the original deadline.
    pv.delegated.phase=D33_READY;
    if (pv.copilot.stage==B8I_CATALOG) pv.copilot.stage=B8I_READY;
    pv.copilot.get_complete=0;
    if (pv.delegated.grok_stage==B8M_CATALOG) pv.delegated.grok_stage=B8M_RESOLVE;
    pv.delegated.grok_get_complete=0;
    return n;
}
uint64_t term_d33_submit(const uint8_t *mount,size_t n,const uint8_t *suffix,size_t sl,
                         const uint8_t *body,size_t len,const uint8_t *thinking,size_t tl) {
    char settings[512];
    if (tl >= sizeof settings || (tl && (strcmp(pv.name,"gemini") || !len || memchr(thinking,0,tl)))) return 0;
    if (tl) memcpy(settings,thinking,tl);
    settings[tl]=0;
    if (b8o_selected_is("openai")) {
        if (len) {
            if (tl || sl!=sizeof("/responses")-1 || memcmp(suffix,"/responses",sl)) return 0;
            return b8t_openai_submit(mount,n,body,len);
        }
        if (sl!=sizeof("/models")-1 || memcmp(suffix,"/models",sl)) return 0;
    }
    if (b8o_selected_is("zen")) {
        if (len) {
            if (tl || sl!=sizeof("/chat/completions")-1 || memcmp(suffix,"/chat/completions",sl)) return 0;
            return b8u_zen_submit(mount,n,body,len);
        }
        if (sl!=sizeof("/models")-1 || memcmp(suffix,"/models",sl)) return 0;
    }
    if (pv.copilot.stage || pv.delegated.phase!=D33_READY || !b8o_delegated_provider() || pv.running || !n || n>512 || mount[0]!='/' ||
        mount[n-1]=='/' || memchr(mount,0,n) || !sl || sl>4096 || suffix[0]!='/' ||
        memchr(suffix,0,sl) || len>GPT_LIMIT || (!!len != !!*pv.delegated.model)) return 0;
    char url[6800];
    int end=snprintf(url,sizeof url,"%s%.*s",pv.delegated.root,(int)n,(const char *)mount);
    if (end<1 || !img_valid_root(url) || (size_t)end+sl>=sizeof url) return 0;
    memcpy(url+end,suffix,sl);url[end+sl]=0;
    if (!len) return d33_http(D33_CATALOG,url,NULL);
    const int grok = b8o_selected_is("grok");
    if (grok && (sl != sizeof("/responses") - 1 || memcmp(suffix,"/responses",sl) ||
        (pv.delegated.grok_stage != B8M_NONE && pv.delegated.grok_stage != B8M_BOUND) ||
        (pv.grok_mount[0] && (n != strlen(pv.grok_mount) || memcmp(mount,pv.grok_mount,n))))) return 0;
    json_t *message=json_loadb((const char*)body,len,JSON_REJECT_DUPLICATES,NULL);
    const char *selected=pv.delegated.model;
    if (grok) {
        if (pv.delegated.grok_stage == B8M_BOUND) selected=pv.delegated.grok_model;
        if (!pv_allowed(pv.entry,selected)) { json_decref(message); return 0; }
    }
    if (!strcmp(pv.name,"zen") && (!strcasecmp(selected,"bigpickle") || !strcasecmp(selected,"big_pickle"))) selected="big-pickle";
    json_t *data=message && !strcmp(field(message,"model"),selected)
        ? d33_body(pv.spec,pv.entry,message,settings) : NULL;
    json_decref(message);
    char *encoded=data && (!grok || !b8h_attach_items(data)) ? json_dumps(data,JSON_COMPACT) : NULL;
    int ok=encoded && (!grok || (strlen(encoded)<=GPT_LIMIT && b8h_principal(mount,n))) && d33_http_request(D33_STREAM,url,encoded,data);
    if (ok && grok) b8h_submitted(mount,n);
    json_decref(data);
    free(encoded);return ok;
}
