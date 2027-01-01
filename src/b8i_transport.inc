/* Native transfer only: Blood authorizes the discovery mount and selects a
 * canonical model and wire from that mount's catalog. Keep the bearer, exact
 * mount and transport lifecycle here; there is no account or direct path. */
static int b8i_headers(const json_t *request) {
    if (d34_extra_headers("copilot",&pv.headers) || add_header("Copilot-Vision-Request: true")) return -1;
    if (!pv.copilot.responses) return 0;
    const char *session = field((json_t *)request,"prompt_cache_key");
    if (!*session || strcmp(session,pv.copilot.session)) return -1;
    char line[sizeof("session_id: ") + sizeof pv.copilot.session];
    snprintf(line,sizeof line,"session_id: %s",session);
    return add_header(line);
}

static const char *b8i_session(void) {
    if (!pv.copilot.session[0]) {
        unsigned char id[16];
        if (getrandom(id,sizeof id,0) != sizeof id) return NULL;
        for (size_t i=0; i<sizeof id; ++i) snprintf(pv.copilot.session + i*2,3,"%02x",id[i]);
    }
    return pv.copilot.session;
}

static int b8i_url(char *out, size_t cap, const char *mount, const char *suffix) {
    int end=snprintf(out,cap,"%s%s",pv.delegated.root,mount);
    if (end<1 || (size_t)end>=cap || !img_valid_root(out)) return 0;
    size_t len=strlen(suffix);
    if (len>=cap-(size_t)end) return 0;
    memcpy(out+end,suffix,len+1);
    return 1;
}

uint64_t term_b8i_copilot_catalog(const uint8_t *mount, size_t n) {
    if (!b8o_selected_is("copilot") || pv.copilot.stage!=B8I_DISCOVERY || pv.delegated.phase!=D33_READY || !b8o_delegated_provider() || pv.running ||
        n<2 || n>=sizeof pv.copilot.mount || mount[0]!='/' || mount[n-1]=='/' || memchr(mount,0,n)) return 0;
    // As with d33_submit, validate the composed path without normalization.
    // This exact admitted mount is the sole input to every subsequent URL.
    char url[2700];
    memcpy(pv.copilot.mount,mount,n);
    pv.copilot.mount[n]=0;
    if (!b8i_url(url,sizeof url,pv.copilot.mount,"/models")) return 0;
    pv.copilot.stage=B8I_CATALOG;
    if (d33_http(D33_CATALOG,url,NULL)) return 1;
    pv_cancel();
    return 0;
}

static uint64_t b8i_scoped_request(const uint8_t *id, size_t n, uint64_t responses,
                                   json_t *request, const uint8_t *effort,
                                   size_t el, uint64_t output_limit) {
    if (pv.copilot.stage!=B8I_READY || pv.delegated.phase!=D33_READY || !b8o_delegated_provider() || pv.running ||
        !n || n>=sizeof pv.copilot.id || memchr(id,0,n) || responses>1 || !request ||
        el>=sizeof pv.copilot.effort || (el && memchr(effort,0,el)) || output_limit>INT64_MAX) return 0;
    char model[sizeof pv.copilot.id], url[2700];
    memcpy(model,id,n);model[n]=0;
    const int bedrock = b8o_selected_is("bedrock");
    const char *suffix = bedrock ? "/openai/v1/responses" : responses ? "/responses" : "/chat/completions";
    if (!pv_allowed(pv.entry,model) || !pv_allowed(pv.entry,pv.delegated.model) ||
        !b8i_url(url,sizeof url,pv.copilot.mount,suffix)) return 0;
    // A continuation may not change the admitted model, family or settings.
    if (*pv.copilot.id && strcmp(model,pv.copilot.id)) return 0;
    if (*pv.copilot.id && (!bedrock || pv.copilot.responses) && (responses!=(uint64_t)pv.copilot.responses ||
        el!=strlen(pv.copilot.effort) || (el && memcmp(effort,pv.copilot.effort,el)) ||
        output_limit!=pv.copilot.output_limit)) return 0;

    char *wire=NULL;
    int ok=0;
    if (strcmp(field(request,"model"),model) || !json_is_true(json_object_get(request,"stream")) ||
        !json_is_array(json_object_get(request,responses ? "input" : "messages"))) goto done;
    if (responses) {
        // Keep private response items out of Blood and shared history.
        // Copilot/Bedrock retain their existing synthetic cache key; named
        // OpenAI uses the stateless envelope from the Responses codec.
        const int openai_alias=b8o_selected_is("openai");
        if ((bedrock || openai_alias) && !json_is_false(json_object_get(request,"store"))) goto done;
        if (json_object_get(request,"previous_response_id") || b8h_attach_items(request)) goto done;
        if (!openai_alias) {
            const char *session=b8i_session();
            if (!session || json_object_set_new(request,"prompt_cache_key",json_string(session))) goto done;
        }
    }
    wire=json_dumps(request,JSON_COMPACT);
    if (!wire || strlen(wire)>GPT_LIMIT) goto done;
    strcpy(pv.copilot.id,model);
    if (el) memcpy(pv.copilot.effort,effort,el);
    pv.copilot.effort[el]=0;
    pv.copilot.responses=(int)responses;
    pv.copilot.output_limit=output_limit;
    pv.copilot.stage=B8I_POST;
    ok=d33_http_request(D33_STREAM,url,wire,request);
done:
    free(wire);
    if (!ok) pv_cancel();
    return ok;
}

static uint64_t b8i_scoped_submit(const uint8_t *id, size_t n, uint64_t responses,
                                  const uint8_t *body, size_t len, const uint8_t *effort,
                                  size_t el, uint64_t output_limit) {
    if (!len || len>GPT_LIMIT) return 0;
    json_t *request=json_loadb((const char *)body,len,JSON_REJECT_DUPLICATES,NULL);
    uint64_t ok=b8i_scoped_request(id,n,responses,request,effort,el,output_limit);
    json_decref(request);
    return ok;
}

uint64_t term_b8i_copilot_submit(const uint8_t *id, size_t n, uint64_t responses,
                                  const uint8_t *body, size_t len, const uint8_t *effort,
                                  size_t el, uint64_t output_limit) {
    if (!b8o_selected_is("copilot")) return 0;
    return b8i_scoped_submit(id,n,responses,body,len,effort,el,output_limit);
}

// 1: no admitted scoped turn to continue. 0: cannot continue safely. A
// longer result exposes only route metadata, never mount, bearer or session.
uint64_t term_b8i_round(uint64_t followup, uint64_t ms, uint8_t *out, size_t cap) {
    const int launch_deadline=b8o_selected_is("openai") || b8o_selected_is("zen");
    if (followup>1 || (!b8o_selected_is("copilot") && !b8o_selected_is("bedrock") && !launch_deadline) || pv.running || pv.delegated.phase || pv.oc.active || !ms || ms>86400000) return 0;
    if (!followup) {
        if (pv.copilot.attempted) b8h_drop_items();
        b8i_forget_turn();
        pv.copilot.attempted=0;
        return 1;
    }
    if (!pv.copilot.attempted) return 1;
    uint64_t now=oc_ms();
    if (!pv.copilot_replay.phase || !now || reviewing || pv.rebind || !pv.sdk ||
        (launch_deadline && now>=pv.copilot_replay.deadline) ||
        strcmp(pv.name,pv.copilot_replay.provider) || strcmp(pv.copilot.launch,pv.copilot_replay.model) ||
        !pv_allowed(pv.entry,pv.copilot.launch) || !pv_allowed(pv.entry,pv.copilot.id)) return 0;
    json_t *choice=json_pack("{s:s,s:s,s:b,s:s,s:I}","selected",pv.copilot.launch,"id",pv.copilot.id,
        "responses",pv.copilot.responses,"effort",pv.copilot.effort,"output_limit",(json_int_t)pv.copilot.output_limit);
    size_t n=choice ? json_dumpb(choice,(char *)out,cap,JSON_COMPACT) : 0;
    json_decref(choice);
    if (n<2 || n>cap) return 0;
    pv.delegated=pv.copilot_replay;
    explicit_bzero(&pv.copilot_replay,sizeof pv.copilot_replay);
    if (!launch_deadline || now+ms<pv.delegated.deadline) pv.delegated.deadline=now+ms;
    pv.delegated.phase=D33_READY;
    pv.copilot.stage=B8I_READY;
    pv.sdk=0;
    return n;
}

#include "b8t_openai_transport.inc"
#include "b8u_zen_transport.inc"
