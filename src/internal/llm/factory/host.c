// Provider runtime shared by ask, chat, edit, exec and Info. One command-scoped
// snapshot. No bearer, endpoint, error body or config JSON crosses the FFI.
#include "macos/compat.h"
#include "internal/llm/factory/provider.h"
#include "internal/guardian/guardian.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/swarm/native.h"
static json_t *review_snapshot;
#include <unistd.h>
#include <sys/random.h>
#include <time.h>
#include <stdio.h>
#include <errno.h>
#include <limits.h>
#include <sys/stat.h>
#include <fcntl.h>

extern void gpt_reset(void);
extern int grok_calls_pending(void);
extern int tool_batch_complete(void);
extern size_t gpt_drain(const char *, size_t, unsigned, uint8_t *, size_t);
extern void gpt_start_provider(const char *);
enum { DELEGATED_DISCOVERY=1, DELEGATED_READY, DELEGATED_CATALOG, DELEGATED_STREAM };
enum GrokCatalogStage { GROK_CATALOG_IDLE, GROK_CATALOG_FETCH, GROK_CATALOG_RESOLVE, GROK_CATALOG_BOUND };
enum ScopedHttpStage { SCOPED_HTTP_IDLE, SCOPED_HTTP_DISCOVERY, SCOPED_HTTP_CATALOG, SCOPED_HTTP_READY, SCOPED_HTTP_POST };
enum OpenCodeProtocol { OPENCODE_CHAT, OPENCODE_RESPONSES, OPENCODE_MESSAGES, OPENCODE_GEMINI };
enum OpenCodeScopedStage {
    OPENCODE_SCOPED_IDLE, OPENCODE_SCOPED_DISCOVERY, OPENCODE_SCOPED_MOUNT, OPENCODE_SCOPED_AVAILABILITY, OPENCODE_SCOPED_PUBLIC_READY,
    OPENCODE_SCOPED_PUBLIC, OPENCODE_SCOPED_SELECT, OPENCODE_SCOPED_READY, OPENCODE_SCOPED_POST
};
struct RefusalScope { char root[2048], token[8192]; };
void img_refusal_install(const char *,const char *);
int img_refusal_scope(char *,size_t,char *,size_t);
static struct ProviderState {
    json_t *root, *entry, *snapshot, *refusal_catalog;
    int refusal_proxy, refusal_cached;
    struct RefusalScope refusal_scope;
    char refusal_wire_model[257];
    const ProviderSpec *spec;
    char name[256], path[4096];
    int sdk, running, cli_delegated, acy_tools, acy_live, claude_live, rebind;
    struct {
        char root[2048], mount[514], token[8192], session[64];
        int prepared, delegated, active, listing, phase, adaptive, live, live_confirmed;
        enum OpenCodeProtocol protocol;
        enum OpenCodeScopedStage scoped_stage;
        int scoped_get_complete, scoped_replay;
        uint64_t scoped_limit, scoped_high, scoped_max;
        char public_endpoint[8192];
        char path_model[257], selection[257];
        char launch[257], live_wire[257];
        json_t *signatures;
        size_t signature_bytes, call_serial;
        uint64_t deadline;
    } oc;
    uint64_t replay_handle;
    char grok_launch[257], grok_mount[513], grok_session[33];
    struct {
        char root[2048], token[8192], model[257], provider[256];
        uint64_t deadline;
        int phase;
        enum GrokCatalogStage grok_stage;
        int grok_get_complete;
        char grok_model[257], grok_effort[16];
        uint64_t grok_limit;
    } delegated, grok_replay, copilot_replay;
    // Shared scoped binding for Copilot, Bedrock, named OpenAI and Zen. Only
    // Copilot uses its catalog and protocol-specific request headers.
    struct {
        char launch[257], mount[513], id[257], effort[128], session[33];
        char invoke[832]; // Blood-encoded Bedrock Messages operation, pinned per turn
        char zen_wire[257]; // Blood-resolved and locally admitted before discovery
        uint64_t output_limit;
        enum ScopedHttpStage stage;
        int attempted, get_complete, responses;
    } copilot;
    CURL *easy; CURLM *multi; struct curl_slist *headers;
    char *bytes; size_t length, capacity;
    const char *sdk_bytes; size_t sdk_length;
} pv;

// The installed codec is separate from the selected provider key. All
// delegated operations retain the exact key that opened the transfer.
static int delegated_codec_is(const char *codec) {
    const char *kind = delegated_scoped_kind(pv.root,pv.name);
    return kind && pv.spec && !strcmp(kind,codec) && !strcmp(pv.spec->name,codec);
}
static int delegated_provider_active(void) {
    return pv.delegated.phase && !strcmp(pv.delegated.provider,pv.name);
}

// Read the installed codec, never a discovery hint. The exact selection is
// still exposed separately by term_delegated_name and remains the policy key.
uint64_t term_delegated_codec(void) {
    if (!pv.spec || !pv.root) return 1;
    const char *kind = delegated_scoped_kind(pv.root, pv.name);
    if (!kind) return 1;
    if (strcmp(kind, pv.spec->name)) return 0;
    if (!strcmp(kind, "grok")) return 2;
    if (!strcmp(kind, "copilot")) return 3;
    if (!strcmp(kind, "bedrock")) return 4;
    if (!strcmp(kind, "openai")) return 5;
    if (!strcmp(kind, "zen")) return 6;
    return 0;
}

static const char *field(json_t *obj,const char *key) {
    json_t *v=json_object_get(obj,key);const char *s=json_string_value(v);
    return s && strlen(s)==json_string_length(v) ? s : "";
}
extern uint64_t term_responses_replay_open(void);
extern void term_responses_replay_drop(uint64_t);
extern void term_responses_replay_clear_items(uint64_t);
extern int32_t term_responses_replay_has_pairs(uint64_t);
extern int64_t term_responses_replay_attach(uint64_t, const uint8_t *, size_t, uint8_t *, size_t);
extern int64_t term_responses_replay_attach_request(uint64_t, const uint8_t *, size_t, uint8_t *, size_t);
extern int64_t term_openai_scoped_request(const uint8_t *, size_t, const uint8_t *, size_t, const uint8_t *, size_t, const uint8_t *, size_t, uint64_t, uint8_t *, size_t, uint8_t *, size_t);

uint64_t responses_replay_active_handle(void) { return pv.replay_handle; }
void responses_replay_ensure(void) {
    if (!pv.replay_handle) pv.replay_handle = term_responses_replay_open();
}
static void responses_replay_clear_items(void) {
    if (pv.replay_handle) term_responses_replay_clear_items(pv.replay_handle);
}
static void responses_replay_clear(void) {
    if (pv.replay_handle) {
        term_responses_replay_drop(pv.replay_handle);
        pv.replay_handle = 0;
    }
}
static int responses_replay_attach(json_t *request) {
    if (!pv.replay_handle || !term_responses_replay_has_pairs(pv.replay_handle)) return 0;
    json_t *input = json_object_get(request, "input");
    char *raw = input ? json_dumps(input, JSON_COMPACT) : NULL;
    if (!raw) return -1;
    size_t raw_len = strlen(raw);
    size_t cap = raw_len + 4096;
    uint8_t *buf = malloc(cap);
    int64_t need = buf ? term_responses_replay_attach(pv.replay_handle, (const uint8_t *)raw, raw_len, buf, cap) : -1;
    if (need > (int64_t)cap) {
        explicit_bzero(buf, cap);
        free(buf);
        cap = (size_t)need;
        buf = malloc(cap);
        need = buf ? term_responses_replay_attach(pv.replay_handle, (const uint8_t *)raw, raw_len, buf, cap) : -1;
    }
    free(raw);
    if (need <= 0) {
        if (buf) { explicit_bzero(buf, cap); free(buf); }
        return need == 0 ? 0 : -1;
    }
    json_t *out = json_loadb((const char *)buf, (size_t)need, JSON_REJECT_DUPLICATES, NULL);
    explicit_bzero(buf, cap);
    free(buf);
    if (!out) return -1;
    return json_object_set_new(request, "input", out);
}
static size_t reply(uint8_t *out, size_t cap, int ok, const char *s) {
    if(!s || !cap || strlen(s)>=cap)return 0;
    size_t n=strlen(s);out[0]=ok?'+':'-';memcpy(out+1,s,n);return n+1;
}
static void free_headers(struct curl_slist *headers) {
    for(struct curl_slist *h=headers;h;h=h->next)explicit_bzero(h->data,strlen(h->data));
    curl_slist_free_all(headers);
}
static void close_http(void) {
    if (pv.multi && pv.easy) curl_multi_remove_handle(pv.multi,pv.easy);
    if (pv.easy) curl_easy_cleanup(pv.easy);
    if (pv.multi) curl_multi_cleanup(pv.multi);
    free_headers(pv.headers);pv.headers=NULL;pv.easy=NULL;pv.multi=NULL;
}
int provider_active(void){return pv.running;}
extern void acp_stop(void);
extern uint64_t acp_step(int);
extern void claude_stop(void);
extern int claude_is_parked(void);
extern uint64_t claude_step(int);
static void opencode_clear_signatures(void);
static void scoped_http_clear_turn(void) {
    explicit_bzero(&pv.copilot_replay,sizeof pv.copilot_replay);
    explicit_bzero(pv.copilot.session,sizeof pv.copilot.session);
    pv.copilot.mount[0]=pv.copilot.id[0]=pv.copilot.effort[0]=0;
    pv.copilot.invoke[0]=pv.copilot.zen_wire[0]=0;
    pv.copilot.responses=0;
    pv.copilot.output_limit=0;
}
static void opencode_scoped_forget_scope(void) {
    opencode_clear_signatures();
    explicit_bzero(pv.oc.token, sizeof pv.oc.token);
    pv.oc.root[0]=pv.oc.mount[0]=pv.oc.session[0]=pv.oc.live_wire[0]=0;
    pv.oc.prepared=pv.oc.delegated=pv.oc.scoped_replay=0;
    pv.oc.scoped_limit=pv.oc.scoped_high=pv.oc.scoped_max=0;
    pv.oc.public_endpoint[0]=0;
}
void provider_cancel(void) {
    if(pv.acy_live){acp_stop();pv.acy_live=0;}
    // A child waiting for tool results outlives the transfer that parked it.
    if(pv.claude_live){if(!claude_is_parked())claude_stop();pv.claude_live=0;}
    if((pv.cli_delegated || pv.copilot.stage) && pv.bytes)explicit_bzero(pv.bytes,pv.length);
    if(pv.running && pv.sdk)provider_sdk_stop();
    responses_replay_clear_items();
    if(!pv.grok_replay.phase && !pv.copilot_replay.phase)responses_replay_clear();
    if(pv.copilot.attempted && !pv.copilot_replay.phase)scoped_http_clear_turn();
    pv.copilot.stage=SCOPED_HTTP_IDLE;pv.copilot.get_complete=0;
    if(pv.refusal_cached==2)pv.refusal_cached=1;
    if(pv.delegated.phase){explicit_bzero(&pv.delegated,sizeof pv.delegated);pv.sdk=1;}
    if(pv.oc.active){
        if(pv.oc.scoped_stage){
            if(pv.oc.live_confirmed)pv.oc.scoped_replay=1;
            else opencode_scoped_forget_scope();
            pv.oc.scoped_stage=OPENCODE_SCOPED_IDLE;
            pv.oc.scoped_get_complete=0;
        }
        if(pv.oc.live){
            if(!pv.oc.live_confirmed)pv.oc.live_wire[0]=0;
            pv.oc.path_model[0]=0;
        }
        pv.oc.phase=0;pv.oc.active=0;pv.oc.live=0;pv.oc.live_confirmed=0;pv.sdk=1;
    }
    close_http();free(pv.bytes);pv.bytes=NULL;pv.capacity=pv.length=0;
    pv.sdk_bytes=NULL;pv.sdk_length=0;pv.running=0;
}
static bool reviewing;
// A review closes only its own provider, not the parked foreground child.
void provider_close(void){if(!reviewing)claude_stop();provider_cancel();responses_replay_clear();json_decref(pv.oc.signatures);json_decref(pv.refusal_catalog);json_decref(pv.root);json_decref(pv.snapshot);explicit_bzero(&pv,sizeof pv);}

// Web owns one immutable launch configuration, not a shared inference
// session. Drop the previous selection, tokens, signatures and transfer
// state even on failure. The next turn must pass prepare_selection again.
uint64_t term_provider_finish_turn(void) {
    json_t *root = pv.root, *snapshot = pv.snapshot;
    pv.root = pv.snapshot = NULL;
    provider_close();
    pv.root = root;
    pv.snapshot = snapshot;
    return 0;
}

// Public metadata is used for pure model resolution in Blood. Hold the same
// snapshot for native requests rather than re-reading YAML per tool round.
// Names that shell completion offers from sections other than providers.
uint64_t term_completion_names(const uint8_t *data,size_t len,uint8_t *out,size_t cap) {
    json_t *root=provider_yaml(data,len),*names=json_object(),*section,*value;
    uint64_t size=0;
    if(json_is_object(root) && names){
        const char *key,*sections[]={"classify","embed"};
        for(size_t i=0;i<2;i++){
            json_t *list=json_array();
            section=json_object_get(json_object_get(root,sections[i]),"providers");
            json_object_foreach(section,key,value)
                if(strlen(key)<=128) json_array_append_new(list,json_string(key));
            json_object_set_new(names,sections[i],list);
        }
        section=json_object_get(json_object_get(root,"image"),"venice");
        const char *fields[]={"model","edit_model"};
        for(size_t i=0;i<2;i++){
            value=json_object_get(section,fields[i]);
            if(json_is_string(value) && json_string_length(value)<=256) json_object_set(names,fields[i],value);
        }
        size=json_dumpb(names,(char*)out,cap,JSON_COMPACT);
    }
    json_decref(names);json_decref(root);
    return size<=cap?size:0;
}

uint64_t term_provider_index(const uint8_t *data,size_t len,uint8_t *out,size_t cap) {
    provider_close();pv.root=provider_yaml(data,len);
    if(!json_is_object(pv.root))return 0;
    pv.snapshot=json_stringn(len?(const char*)data:"",len);if(!pv.snapshot)return 0;
    guardian_snapshot(pv.root);
    json_decref(review_snapshot);review_snapshot=json_incref(pv.snapshot);
    json_t *index=provider_index(pv.root);if(!index)return 0;
    // Expand a ChatGPT base rule only for selectors our actual wire encoder
    // translates back to that exact base. Never strip arbitrary suffixes.
    json_t *chatgpt = json_object_get(index, "chatgpt");
    json_t *configured = json_object_get(json_object_get(pv.root, "providers"), "chatgpt");
    json_t *models = json_object_get(configured, "models");
    // A chat delegation cannot rely on flattened model metadata: an object
    // may configure aliases or change which efforts a base rule admits.
    if (chatgpt && json_object_set_new(chatgpt, "literal_catalog",
            json_boolean(!models || (json_is_array(models) && !json_array_size(models))))) {
        json_decref(index);
        return 0;
    }
    json_t *allow=json_object_get(chatgpt,"allowed_models");
    static const char *efforts[]={"low","medium","high","xhigh","max",NULL};
    size_t count=json_array_size(allow);
    if (allow && json_object_set_new(json_object_get(index,"chatgpt"),"catalog_allowed_models",json_copy(allow))) { json_decref(index); return 0; }
    for(size_t i=0;i<count;i++){
        const char *base=json_string_value(json_array_get(allow,i));
        for(size_t j=0;base && efforts[j];j++){
            char selected[272];snprintf(selected,sizeof selected,"%s-%s",base,efforts[j]);
            json_t *parsed=gpt_model(selected,NULL);
            if(parsed && !strcmp(field(parsed,"model"),base))json_array_append_new(allow,json_string(selected));
            json_decref(parsed);
        }
    }
    size_t n=json_dumpb(index,(char*)out,cap,JSON_COMPACT);json_decref(index);
    return n<=cap?n:0;
}
static const char *prepare_selection(struct ProviderState *next,const uint8_t *path,size_t n,const char *name) {
    if(pv.running || !next->root || !name || !provider_valid_name(name) || strlen(name)>=sizeof next->name ||
        n>=sizeof next->path || (n && memchr(path,0,n)))return "invalid provider selection";
    if(n)memcpy(next->path,path,n);
    next->path[n]=0;strcpy(next->name,name);
    json_t *entry=provider_entry(next->root,name);
    const char *type=field(entry,"type");
    if(!*type)type=entry && !provider_spec(name)?"openai_compatible":name;
    next->spec=provider_spec(type);next->entry=entry;
    if(!next->spec || (!entry && !strcmp(name,"openai_compatible")))return "unsupported provider";
    if(!strcmp(name,"agy-bin") && strcmp(type,name))return "agy-bin requires the canonical provider type";
    if(!strcmp(name,"claude-bin") && strcmp(type,name))return "claude-bin requires the canonical provider type";
    if(json_is_false(json_object_get(entry,"enabled")))return "provider is disabled";
    const char *mode=field(next->root,"provider_discovery");
    if(*mode && strcmp(mode,"env") && strcmp(mode,"auto") && strcmp(mode,"config"))return "invalid provider_discovery";
    if(!entry && !strcmp(mode,"config"))return "provider must be explicitly configured";
    if(strstr(next->spec->name,"-bin")){
        if(strcmp(name,next->spec->name) || (strcmp(name,"claude-bin") && strcmp(name,"grok-bin") && strcmp(name,"agy-bin")))
            return "unsupported provider: this companion requires engine-managed tool isolation";
        if(!strcmp(name,"grok-bin") && !json_object_get(entry,"proxy") && !json_object_get(next->root,"proxy"))
            return "companion requires a scoped proxy; no local login fallback";
        if(strcmp(name,"grok-bin") && json_object_size(json_object_get(entry,"headers")))
            return "unsupported provider configuration or policy";
    }
    next->sdk=provider_uses_sdk(next->root,name);
    if(next->sdk<0)return "unsupported provider configuration or policy";
    if(!strcmp(next->spec->wire,"sdk"))next->sdk=1;
    if(!strcmp(name,"agy-bin") || !strcmp(name,"claude-bin")){
        int delegated=provider_cli_delegated(next->root,name);
        if(delegated<0)return "unsupported provider configuration or policy";
        next->cli_delegated=delegated?1:0;
    }
    return NULL;
}
static void install_selection(const struct ProviderState *next) {
    memcpy(pv.name,next->name,sizeof pv.name);memcpy(pv.path,next->path,sizeof pv.path);
    pv.spec=next->spec;pv.entry=next->entry;pv.sdk=next->sdk;pv.cli_delegated=next->cli_delegated;
}

// Keep the registry SDK-backed: neither a Guardian override nor a live
// switch may acquire a new direct route. Only an already validated launch
// or live model listing may bind Zen to the existing Chat Completions wire.
static ProviderSpec zen_chat;
static int bind_direct_zen(void) {
    if (reviewing || !pv.spec || strcmp(pv.spec->name, "zen")) return 0;
    if (!strcmp(pv.name, "zen") ? !zen_canonical_direct(pv.root, pv.name) :
                                  named_direct_spec(pv.root, pv.name) != pv.spec) return 0;
    zen_chat = *pv.spec;
    zen_chat.wire = "chat";
    pv.spec = &zen_chat;
    pv.sdk = 0;
    return 1;
}
static const char *choose(const uint8_t *path,size_t n,const char *name) {
    struct ProviderState next={.root=pv.root};
    const char *error=prepare_selection(&next,path,n,name);
    if(!error)install_selection(&next);
    return error;
}
// A review runs only between complete foreground requests. Keep the primary
// route, per-provider state and original config snapshot intact across it.
static struct ProviderState primary;

static ProviderSpec ollama_review;
void guardian_pop(void) {
    if (!reviewing) return;
    provider_close();
    pv = primary;
    explicit_bzero(&primary,sizeof primary);
    reviewing = false;
}
const char *guardian_push(json_t *root,const char *name,const char *model,const char *path) {
    if (reviewing || pv.running || !root || !name || !model || !path) return "Guardian transport unavailable";
    primary = pv;
    memset(&pv,0,sizeof pv);
    reviewing = true;
    pv.root = json_incref(root);
    pv.snapshot = json_incref(review_snapshot);
    const char *failure = choose((const uint8_t *)path,strlen(path),name);
    if (!failure && (!provider_allowed(pv.entry,model) || strstr(pv.spec->name,"-bin") ||
        !strcmp(pv.spec->wire,"chatgpt") || (pv.sdk && !pv.snapshot))) failure="unsupported Guardian provider";
    if (!failure && !pv.sdk && !strcmp(pv.spec->wire,"ollama")) {
        // Ollama exposes Chat Completions under /v1, as in the main client.
        ollama_review=*pv.spec;
        ollama_review.wire="chat";
        ollama_review.root="http://127.0.0.1:11434/v1";
        pv.spec=&ollama_review;
        const char *url=field(pv.entry,"base_url");
        if (*url && !strstr(url,"/v1")) {
            json_t *copy=json_deep_copy(root);
            json_t *entry=provider_entry(copy,name);
            size_t n=strlen(url);while(n && url[n-1]=='/')n--;
            if(!entry || n>2030 || json_object_set_new(entry,"base_url",json_sprintf("%.*s/v1",(int)n,url))) {
                json_decref(copy);failure="invalid Guardian route";
            } else {json_decref(pv.root);pv.root=copy;pv.entry=entry;}
        }
    }
    if (failure) guardian_pop();
    return failure;
}

extern int provider_oc_mode(json_t *,json_t *);
extern int provider_delegated_mode(json_t *,const char *);
extern int img_valid_root(const char *);
extern int acp_guard(json_t *,const char *,int);

static int preflight_direct(const struct ProviderState *next,const ProviderSpec *spec,const char *model) {
    char *url=provider_endpoint(spec,next->entry,model,0);
    if(!url)return 0;
    explicit_bzero(url,strlen(url));free(url);
    struct curl_slist *headers=NULL;
    int ok=!provider_headers(spec,next->entry,next->name,&headers);
    free_headers(headers);
    return ok;
}

static int delegated_config(const struct ProviderState *next) {
    json_t *proxy=json_object_get(next->root,"proxy");
    const char *url=field(proxy,"url"),*token=field(proxy,"token");
    // Leave credential references, provider discovery and mount authorization
    // to the actual transport. Never resolve a delegated route as direct here.
    return strlen(url)<sizeof next->delegated.root && img_valid_root(url) &&
           *token && strlen(token)<sizeof next->delegated.token;
}

static int delegated_can_rebind(const struct ProviderState *next,const char *model) {
    const char *name=next->name;
    if(provider_delegated_mode(next->root,name)!=1 || strlen(model)>=sizeof next->delegated.model ||
       !strcmp(name,"chatgpt") || !strcmp(name,"copilot") || !strcmp(name,"grok") ||
       delegated_scoped_kind(next->root,name))return 0;
    // Match the inference (not catalog) pre-dispatch gates in term_delegated_start.
    json_t *entry=next->entry;
    if(json_is_true(json_object_get(entry,"use_websocket")) || *field(entry,"service_tier") ||
       ((!strcmp(name,"vllm") || !strcmp(next->spec->name,"openai_compatible")) && *field(entry,"reasoning_effort")) ||
       (!strcmp(name,"venice") && strchr(model,':')))return 0;
    json_t *models=json_object_get(entry,"models"),*item;size_t i;
    if(models && !json_is_array(models))return 0;
    json_array_foreach(models,i,item)if(!json_is_string(item))return 0;
    return delegated_config(next);
}

// This is a separate, command-scoped snapshot from the operator's YAML. It
// only creates an undeclared inference alias for a discovered replacement;
// it never installs any proxy-supplied credential, endpoint or header.
static json_t *refusal_proxy_root(json_t *root, const char *name, json_t *discovered) {
    if (!root || !provider_valid_name(name) || !strcmp(name,"debug") || !strcmp(name,"gemini-cli")) return NULL;
    if (provider_entry(root,name) || provider_spec(name)) return json_incref(root);
    const char *kind=field(json_object_get(discovered,"config"),"type");
    if (!*kind) {
        json_t *routes=json_object_get(discovered,"routes");
        if (json_array_size(routes)!=1) return NULL;
        kind=field(json_array_get(routes,0),"profile");
        if (!strcmp(kind,"openai-compatible") || !*kind) kind="openai_compatible";
    }
    if (!provider_spec(kind)) return NULL;
    json_t *copy=json_deep_copy(root);
    if (!copy) return NULL;
    json_t *providers=json_object_get(copy,"providers");
    if (!providers) {
        if (json_object_set_new(copy,"providers",json_object())) goto fail;
        providers=json_object_get(copy,"providers");
    }
    if (json_object_set_new(providers,name,json_pack("{s:s}","type",kind))) goto fail;
    return copy;
fail:
    json_decref(copy);
    return NULL;
}

static const ProviderSpec *refusal_proxy_spec(json_t *root, const char *name) {
    json_t *entry=provider_entry(root,name);
    const char *type=field(entry,"type");
    const ProviderSpec *spec=provider_spec(*type ? type : provider_spec(name) ? name : "openai_compatible");
    if (!spec || json_is_false(json_object_get(entry,"enabled")) ||
        provider_delegated_mode(root,name)!=1 || provider_uses_sdk(root,name)!=1) return NULL;
    const char *mode=field(root,"provider_discovery");
    if (!entry && !strcmp(mode,"config")) return NULL;
    return spec;
}

// ChatGPT uses the native Responses session rather than term_delegated_read.
// Pin its successfully authorized scope and restore the same local launch YAML.
uint64_t term_provider_chatgpt_discovery(const uint8_t *data,size_t n) {
    if (reviewing || pv.running || n>1048576 || !review_snapshot) return 0;
    json_t *root=provider_yaml((const uint8_t *)json_string_value(review_snapshot),json_string_length(review_snapshot));
    json_t *catalog=json_loadb((const char *)data,n,JSON_REJECT_DUPLICATES,NULL);
    struct RefusalScope scope={0};
    const char *url=field(json_object_get(root,"proxy"),"url");
    size_t len=strlen(url);
    while(len && url[len-1]=='/')--len;
    if (!catalog || !refusal_proxy_spec(root,"chatgpt") ||
        !img_refusal_scope(scope.root,sizeof scope.root,scope.token,sizeof scope.token) ||
        strlen(scope.root)!=len || memcmp(scope.root,url,len)) goto done;
    json_decref(pv.root);pv.root=json_incref(root);
    json_decref(pv.snapshot);pv.snapshot=json_incref(review_snapshot);
    json_decref(pv.refusal_catalog);pv.refusal_catalog=json_incref(catalog);
    strcpy(pv.name,"chatgpt");
    pv.entry=provider_entry(pv.root,pv.name);
    pv.refusal_scope=scope;
done:
    explicit_bzero(&scope,sizeof scope);
    json_decref(root);json_decref(catalog);
    return 0;
}

uint64_t term_provider_refusal_model(uint8_t *out,size_t cap) {
    size_t len=strlen(pv.refusal_wire_model);
    if (!pv.refusal_proxy || reviewing || len>cap) return 0;
    memcpy(out,pv.refusal_wire_model,len);
    return len;
}

uint64_t term_provider_refusal_discovery(const uint8_t *source,size_t len,uint8_t *out,size_t cap) {
    if (strlen(pv.name)!=len || memcmp(source,pv.name,len)) return 0;
    if (!pv.refusal_catalog || !*pv.refusal_scope.token || !pv.root || reviewing || !refusal_proxy_spec(pv.root,pv.name)) return 0;
    json_t *doc=json_pack("{s:O,s:{}}","catalog",pv.refusal_catalog,"bindings");
    if (!doc) return 0;
    json_t *bindings=json_object_get(doc,"bindings"), *row;
    size_t i;
    json_array_foreach(json_object_get(pv.refusal_catalog,"providers"),i,row) {
        const char *name=field(row,"id");
        if (strcmp(field(row,"family"),"inference")) continue;
        json_t *candidate=refusal_proxy_root(pv.root,name,row);
        if (!candidate) continue;
        const ProviderSpec *spec=refusal_proxy_spec(candidate,name);
        if (spec) {
            const char *profile=!strcmp(spec->name,"openai_compatible") ? "openai-compatible" : spec->name;
            if (json_object_set_new(bindings,name,json_pack("{s:s,s:s}","profile",profile,"model",spec->model ? spec->model : ""))) {
                json_decref(candidate);json_decref(doc);return 0;
            }
        }
        json_decref(candidate);
    }
    size_t n=json_dumpb(doc,(char *)out,cap,JSON_COMPACT);
    json_decref(doc);
    return n<=cap?n:0;
}

static json_t *refusal_proxy_candidate(const char *name) {
    size_t i;
    json_t *row;
    json_array_foreach(json_object_get(pv.refusal_catalog,"providers"),i,row)
        if (!strcmp(field(row,"id"),name) && !strcmp(field(row,"family"),"inference"))
            return refusal_proxy_root(pv.root,name,row);
    return NULL;
}

static const char *validate_rebind(const struct ProviderState *next,const char *model) {
    const ProviderSpec *spec=next->spec;
    const char *unsupported="provider has no supported native switch route";
    const char *invalid="cannot prepare provider route; check endpoint, credentials and headers";
    if(!strcmp(spec->wire,"chatgpt") || !strcmp(next->name,"chatgpt"))return unsupported;
    if(!next->sdk)return preflight_direct(next,spec,model)?NULL:invalid;
    if(!strcmp(next->name,"opencode-go") && !strcmp(spec->name,"opencode-go")) {
        if(strlen(model)>=sizeof next->oc.selection)return unsupported;
        int mode=provider_oc_mode(next->root,next->entry);
        if(mode==1)return delegated_config(next)?NULL:invalid;
        if(mode!=0)return unsupported;
        // The protocol resolver lives in Blood. Validate all supported direct
        // HTTP variants against the same entry without launching an OC session.
        static const char *const wires[]={"chat","responses","anthropic","gemini",NULL};
        ProviderSpec wire=*spec;
        for(size_t i=0;wires[i];i++){
            wire.wire=wires[i];
            if(!preflight_direct(next,&wire,model))return invalid;
        }
        return NULL;
    }
    if(!strcmp(next->name,"agy-bin") && next->cli_delegated &&
       strlen(model)<sizeof next->delegated.model && acp_guard(next->root,model,1))
        return delegated_config(next)?NULL:invalid;
    // claude-bin checks its route when it starts, direct or delegated.
    if(!strcmp(next->name,"claude-bin"))return NULL;
    return delegated_can_rebind(next,model)?NULL:unsupported;
}

uint64_t term_provider_open(const uint8_t *path,size_t n,const uint8_t *provider,size_t len,const uint8_t *model,size_t ml,uint64_t mode,uint8_t *out,size_t cap) {
    // 0 launches, 1 is a /model switch, and 2 replaces a provider that refused
    // the request. 3 replaces it only through the active global proxy.
    const int launch = mode != 1;
    char name[256],id[512];
    if(!out || cap<3 || mode>3 || !len || len>=sizeof name || memchr(provider,0,len) ||
       !ml || ml>=sizeof id || memchr(model,0,ml))return 0;
    if(mode && (reviewing || pv.running || pv.oc.active || pv.delegated.phase || pv.acy_live || pv.claude_live))
        return reply(out,cap,0,"provider route is busy");
    memcpy(name,provider,len);name[len]=0;memcpy(id,model,ml);id[ml]=0;
    // ChatGPT startup releases the foreground objects, but retains this same
    // command-scoped YAML for Guardian. Never reload the file on a switch.
    json_t *snapshot=pv.snapshot?pv.snapshot:mode?review_snapshot:NULL;
    json_t *restored=NULL;
    if(mode && !pv.root && snapshot)
        restored=provider_yaml((const uint8_t *)json_string_value(snapshot),json_string_length(snapshot));
    json_t *candidate=mode==3 ? refusal_proxy_candidate(name) : NULL;
    struct ProviderState next={.root=mode==3 ? candidate : pv.root?pv.root:restored,.snapshot=snapshot};
    const char *error=prepare_selection(&next,path,n,name);
    if(!error && mode==3 && (!refusal_proxy_spec(candidate,name) || !delegated_config(&next) ||
       !*pv.refusal_scope.token || ml>=sizeof next.delegated.model ||
       json_is_true(json_object_get(next.entry,"use_websocket")) || *field(next.entry,"service_tier")))
        error="provider has no supported native inference route for this request";
    if(!error && (!provider_valid_model(id) || !provider_allowed(next.entry,id)))error="model not permitted by provider policy";
    if(!error && mode==1)error=validate_rebind(&next,id);
    // Check everything that can fail before the refused route is given up.
    if(!error && mode==2 && !next.sdk && strcmp(next.spec->wire,"chatgpt") && !preflight_direct(&next,next.spec,id))
        error="cannot prepare provider route; check endpoint, credentials and headers";
    const int foreground = !error && launch && !reviewing && !tool_child_mode() &&
        !sw_proc_workspace_root() && !background_steer_attached();
    // Preserve the selected block and its SDK fallback. Only mark a named
    // foreground launch; the canonical pinned encoders never see aliases.
    const int opencode_launch = foreground && !strcmp(next.spec->name,"opencode-go");
    const int scoped_oc = opencode_launch && opencode_named_scoped_spec(next.root,name)==next.spec;
    const int named_oc = scoped_oc || (opencode_launch && named_direct_spec(next.root,name)==next.spec);
    const int named_openai = foreground && next.sdk && !strcmp(next.spec->name,"openai") &&
        delegated_scoped_kind(next.root,name) && provider_delegated_mode(next.root,name)==1;
    const int named_zen = foreground && next.sdk && ml<sizeof pv.copilot.launch &&
        strcmp(id,"fast") && zen_named_scoped(next.root,name);
    if((named_oc || named_openai || named_zen) && (pv.oc.active || pv.delegated.phase || pv.acy_live))error="provider route is busy";
    if(!error && mode){
        // Retire only foreground-owned state; the YAML objects and the
        // independent image/Guardian bindings survive the commit.
        json_incref(next.root);json_incref(next.snapshot);
        json_t *catalog=mode==3 ? json_incref(pv.refusal_catalog) : NULL;
        struct RefusalScope scope={0};
        if(mode==3)scope=pv.refusal_scope;
        if(pv.bytes)explicit_bzero(pv.bytes,pv.length);
        provider_close();
        pv.root=next.root;pv.snapshot=next.snapshot;pv.rebind=!launch;
        pv.refusal_catalog=catalog;pv.refusal_proxy=mode==3;pv.refusal_cached=mode==3;
        pv.refusal_scope=scope;
        if(mode==3) {
            strcpy(pv.refusal_wire_model,id);
            if(!strcmp(name,"chatgpt"))img_refusal_install(scope.root,scope.token);
        }
        explicit_bzero(&scope,sizeof scope);
    }
    if(!error){
        install_selection(&next);
        if(named_oc){
            // A new alias launch must not inherit another key's transport,
            // catalog resolution, credentials or opaque tool history.
            opencode_clear_signatures();
            explicit_bzero(&pv.oc,sizeof pv.oc);
        }else if(pv.oc.scoped_replay)opencode_scoped_forget_scope();
        const char *scoped_kind=delegated_scoped_kind(pv.root,name);
        pv.grok_launch[0]=0;
        if(foreground && scoped_kind && !strcmp(scoped_kind,"grok") &&
            ml<sizeof pv.grok_launch) memcpy(pv.grok_launch,id,ml+1);
        if(pv.copilot.attempted)responses_replay_clear();
        explicit_bzero(&pv.copilot,sizeof pv.copilot);
        explicit_bzero(&pv.copilot_replay,sizeof pv.copilot_replay);
        if(launch && scoped_kind && ml<sizeof pv.copilot.launch &&
            ((!strcmp(scoped_kind,"copilot") && (foreground || !strcmp(name,"copilot"))) ||
             (!strcmp(scoped_kind,"bedrock") && foreground) || named_openai || named_zen))
            memcpy(pv.copilot.launch,id,ml+1);
        pv.oc.launch[0]=pv.oc.live_wire[0]=0;
        if(launch && (named_oc || (!strcmp(name,"opencode-go") && !strcmp(pv.spec->name,"opencode-go"))) &&
            ml<sizeof pv.oc.launch) memcpy(pv.oc.launch,id,ml+1);
        if(launch && !named_zen && (!strcmp(name,"zen") || (foreground && strcmp(id,"fast"))))bind_direct_zen();
    }
    json_decref(restored);json_decref(candidate);
    // Signal the actual bound wire, not merely the requested provider name.
    // Web normalizes Zen aliases only for this direct wire.
    return reply(out,cap,!error,error?error:(pv.spec==&zen_chat?"Z":scoped_oc?"S":named_oc?"O":named_openai?"R":named_zen?"Y":"ok"));
}
#define OPENCODE_LIVE_CATALOG_LIMIT (4u * 1024u * 1024u)
enum { OPENCODE_DISCOVERY_PHASE = 1, OPENCODE_CATALOG_PHASE, OPENCODE_STREAM_PHASE };
static int bedrock_messages_active(void) {
    return pv.copilot.stage==SCOPED_HTTP_POST && *pv.copilot.invoke;
}
static int bedrock_messages_success(long status) {
    return status>=200 && status<300 && bedrock_messages_active();
}
static size_t receive(char *data,size_t size,size_t count,void *ctx){
    size_t limit = (pv.oc.live || (pv.oc.active && pv.oc.listing && strcmp(pv.name,"opencode-go"))) &&
        pv.oc.phase == OPENCODE_CATALOG_PHASE ? OPENCODE_LIVE_CATALOG_LIMIT : GPT_LIMIT;
    if (pv.oc.scoped_stage == OPENCODE_SCOPED_DISCOVERY || pv.copilot.stage == SCOPED_HTTP_DISCOVERY) limit = 1024u * 1024u;
    if (pv.delegated.grok_stage == GROK_CATALOG_FETCH) limit = 1024u * 1024u;
    if (pv.oc.scoped_stage == OPENCODE_SCOPED_PUBLIC) limit = GPT_LIMIT;
    if (!size || !count || pv.length > limit || count > (limit - pv.length) / size) return 0;
    (void)ctx;
    // Select the decoder once, before any body bytes have been consumed.
    // Like Go, treat non-AWS media as SSE, never sniff or retry a frame.
    if (!pv.length && bedrock_messages_active()) {
        char *type=NULL;
        if (curl_easy_getinfo(pv.easy,CURLINFO_CONTENT_TYPE,&type)!=CURLE_OK) return 0;
        if (type) {
            static const char aws[]="application/vnd.amazon.eventstream";
            type+=strspn(type," \t");
            size_t n=strcspn(type,";");
            while (n && (type[n-1]==' ' || type[n-1]=='\t')) --n;
            if (n==sizeof aws-1 && !strncasecmp(type,aws,n)) gpt_start_provider("bedrock-eventstream");
        }
    }
    size_t amount=size*count,need=pv.length+amount;
    if(need>pv.capacity){size_t next=pv.capacity?pv.capacity:16384;while(next<need)next*=2;
        char *p=realloc(pv.bytes,next);if(!p)return 0;pv.bytes=p;pv.capacity=next;}
    memcpy(pv.bytes+pv.length,data,amount);pv.length=need;return amount;
}
static int add_header(const char *s){struct curl_slist *list=curl_slist_append(pv.headers,s);if(!list)return -1;pv.headers=list;return 0;}
static int http_start_impl(const char *url,const char *body,uint64_t ms,int public_metadata){
    if(!url || !ms || ms>86400000 || (public_metadata && (body || pv.headers || pv.easy || pv.multi)))return -1;
    pv.easy=curl_easy_init();if(!pv.easy)return -1;
    const char *accept = !body || bedrock_messages_active() ? "Accept: application/json" :
        pv.copilot.stage == SCOPED_HTTP_POST || (delegated_provider_active() && delegated_codec_is("grok")) ||
        (pv.oc.live && (pv.oc.protocol == OPENCODE_RESPONSES || pv.oc.protocol == OPENCODE_GEMINI)) ?
        "Accept: text/event-stream" : "Accept: text/event-stream, application/json";
    if((!public_metadata && !pv.oc.active && !pv.delegated.phase && provider_headers(pv.spec,pv.entry,pv.name,&pv.headers)) || add_header("Expect:") ||
        add_header(accept) || (bedrock_messages_active() && add_header("Anthropic-Version: 2023-06-01")) ||
        (body && !(pv.copilot.stage == SCOPED_HTTP_POST && delegated_codec_is("copilot")) &&
         add_header("Content-Type: application/json")))return -1;
#define SET(k,v) if(curl_easy_setopt(pv.easy,CURLOPT_##k,v)!=CURLE_OK)return -1
    SET(URL,url);SET(HTTPHEADER,pv.headers);SET(PROXY,"");SET(NOSIGNAL,1L);
    SET(FOLLOWLOCATION,0L);SET(PROTOCOLS_STR,"https,http");SET(SSL_VERIFYPEER,1L);SET(SSL_VERIFYHOST,2L);
    // Go's HTTPS client honors the operator's system trust bundle. Retain
    // peer + host verification; never interpret a workspace-relative CA path.
    if (!public_metadata && (pv.delegated.phase || pv.oc.scoped_stage) && !strncmp(url,"https://",8)) {
        const char *bundle = getenv("SSL_CERT_FILE");
        if (bundle && *bundle) {
            if (*bundle != '/') return -1;
            SET(CAINFO,bundle);
        }
    }
    if(public_metadata){
        SET(PATH_AS_IS,1L);SET(NETRC,(long)CURL_NETRC_IGNORED);
    }else{
        SET(USERAGENT,"term-llm/blood");
    }
    SET(WRITEFUNCTION,receive);SET(CONNECTTIMEOUT_MS,10000L);SET(TIMEOUT_MS,(long)ms);
    if(body){SET(POSTFIELDSIZE_LARGE,(curl_off_t)strlen(body));SET(COPYPOSTFIELDS,body);}
#undef SET
    pv.multi=curl_multi_init();if(!pv.multi || curl_multi_add_handle(pv.multi,pv.easy)!=CURLM_OK)return -1;
    return 0;
}
static int http_start(const char *url,const char *body,uint64_t ms){
    return http_start_impl(url,body,ms,0);
}
#include "internal/llm/providers/responsesproviders/opencodego/public_catalog.inc"
static int sdk_start(json_t *body,const char *model,int listing,uint64_t ms){
    json_t *packet=json_pack("{s:s,s:s,s:s,s:O,s:b,s:O}","Kind",pv.spec->name,"Name",pv.name,"Model",model,"Snapshot",pv.snapshot,"List",listing,"Body",body?body:json_null());
    if(packet && !strcmp(pv.spec->name,"agy-bin") && !strcmp(pv.name,"agy-bin") &&
        json_object_set_new(packet,"AgyDelegated",json_boolean(pv.cli_delegated))){
        json_decref(packet);packet=NULL;
    }
    char *wire=packet?json_dumps(packet,JSON_COMPACT):NULL;json_decref(packet);
    if(!wire)return -1;
    int rc=provider_sdk_begin(wire,ms);explicit_bzero(wire,strlen(wire));free(wire);return rc;
}
static const char *begin(json_t *body,uint64_t ms){
    const char *model=field(body,"model");
    if(!pv.spec || pv.running || !json_is_object(body) || !provider_valid_model(model))return "invalid provider request";
    if(strstr(pv.spec->name,"-bin") && (strcmp(pv.spec->name,"agy-bin") || strcmp(pv.name,"agy-bin")) &&
        json_array_size(json_object_get(body,"tools")))
        return "CLI companions require --tools none; no approval bridge is available";
    if(!provider_allowed(pv.entry,model))return "model not permitted by allowed_models";
    if(pv.refusal_proxy || (pv.rebind && pv.sdk))return "provider has no supported native inference route for this request";
    const char *wire=pv.sdk || (pv.rebind && !strcmp(pv.spec->wire,"ollama"))?"chat":pv.spec->wire;
    gpt_start_provider(wire);pv.running=1;
    if(pv.sdk){if(sdk_start(body,model,0,ms))return "could not launch the provider SDK adapter";return NULL;}
    char *url=provider_endpoint(pv.spec,pv.entry,model,0);
    if(!url)return "invalid or missing provider endpoint";
    json_t *data=NULL;
    char *encoded=NULL;
    if(pv.spec==&zen_chat)data=delegated_body(pv.spec,pv.entry,body,"");
    else if(!strcmp(wire,"chat") && (!reviewing || guardian_compat_body(body)==0))
        encoded=provider_chat_request_wire(body,pv.entry,pv.spec->name);
    else if(!strcmp(wire,"anthropic"))data=provider_anthropic_request(body,pv.entry);
    else if(!strcmp(wire,"gemini"))data=provider_gemini_request(body,pv.entry);
    else if(!strcmp(wire,"responses"))encoded=provider_responses_request_wire(body,pv.entry,0);
    if(!encoded && data)encoded=json_dumps(data,JSON_COMPACT);
    json_decref(data);
    int rc=encoded?http_start(url,encoded,ms):-1;free(url);free(encoded);
    if(rc)return "could not prepare provider request; check credentials, headers and request capabilities";
    return NULL;
}
uint64_t term_provider_begin(const uint8_t *body,size_t len,uint64_t ms,uint8_t *out,size_t cap){
    if(!len || len>GPT_LIMIT)return 0;
    json_t *input=json_loadb((const char*)body,len,JSON_REJECT_DUPLICATES,NULL);
    const char *error=begin(input,ms);json_decref(input);
    if(error)provider_cancel();
    return reply(out,cap,!error,error?error:"ok");
}
uint64_t provider_step(uint64_t keyboard){
    if(!pv.running)return 0;
    if(pv.acy_live)return acp_step((int)keyboard);
    if(pv.claude_live)return claude_step((int)keyboard);
    if(pv.refusal_cached==2)return 200;
    if(pv.sdk)return provider_sdk_step((int)keyboard,&pv.sdk_bytes,&pv.sdk_length);
    int active=0,count=0;if(!pv.multi || curl_multi_perform(pv.multi,&active)!=CURLM_OK)return 0;
    if(active){struct curl_waitfd in={STDIN_FILENO,CURL_WAIT_POLLIN,0};
        if(curl_multi_poll(pv.multi,keyboard?&in:NULL,keyboard?1:0,50,&count)!=CURLM_OK)return 0;
        return in.revents?4:3;}
    CURLMsg *msg=curl_multi_info_read(pv.multi,&count);long status=0;
    if(!msg || msg->msg!=CURLMSG_DONE)return 0;
    if(msg->data.result==CURLE_OPERATION_TIMEDOUT)return 1;
    if(msg->data.result!=CURLE_OK || curl_easy_getinfo(pv.easy,CURLINFO_RESPONSE_CODE,&status)!=CURLE_OK || status<100)return 0;
    if(status==200 && (pv.oc.scoped_stage==OPENCODE_SCOPED_DISCOVERY ||
       pv.oc.scoped_stage==OPENCODE_SCOPED_AVAILABILITY || pv.oc.scoped_stage==OPENCODE_SCOPED_PUBLIC))
        pv.oc.scoped_get_complete=1;
    if(status==200 && (pv.copilot.stage==SCOPED_HTTP_DISCOVERY || pv.copilot.stage==SCOPED_HTTP_CATALOG))
        pv.copilot.get_complete=1;
    if (status==200 && pv.delegated.grok_stage==GROK_CATALOG_FETCH)
        pv.delegated.grok_get_complete=1;
    return bedrock_messages_success(status) ? 200 : (uint64_t)status;
}
uint64_t provider_read(uint64_t status,uint8_t *out,size_t cap){
    if(status==0 && pv.sdk && !strcmp(pv.name,"agy-bin"))
        return reply(out,cap,0,pv.cli_delegated ?
            "agy-bin proxy request failed; check the agy installation and delegated account; no local fallback, not retried" :
            "agy-bin direct request failed; check the agy installation and local login (term-llm agy-login); not retried");
    if(status!=200 && status!=3 && status!=4){
        char msg[140];snprintf(msg,sizeof msg,"provider request failed (HTTP %u); not retried",(unsigned)status);
        if (status >= 300 && !pv.sdk && gpt_note_http_refusal(pv.bytes,pv.length,msg,field(pv.entry,"api_key")))
            return gpt_drain(NULL,0,(unsigned)status,out,cap);
        return reply(out,cap,0,status==1?"provider timed out; not retried":status==0?"provider transport failed; not retried":msg);
    }
    if(!pv.sdk){
        long code=0;
        if(curl_easy_getinfo(pv.easy,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK || (code!=200 && !bedrock_messages_success(code)))return 0;
    }
    const char *data=pv.sdk?pv.sdk_bytes:pv.bytes;size_t n=pv.sdk?pv.sdk_length:pv.length;
    size_t result=gpt_drain(data,n,(unsigned)status,out,cap);
    if(result && result<=cap) {
        if (out[0]=='-') return reply(out,cap,0,"invalid or incomplete provider response; not retried");
        if (out[0]=='!') return result;
    }
    // Only a fully received, decoded tool batch can continue a scoped turn.
    if(pv.delegated.phase==DELEGATED_STREAM && delegated_provider_active() && delegated_codec_is("grok") && pv.grok_mount[0] &&
       status==200 && cap && result<=cap && grok_calls_pending())
        pv.grok_replay=pv.delegated;
    if(pv.copilot.stage==SCOPED_HTTP_POST && delegated_provider_active() && status==200 && cap && result<=cap && tool_batch_complete())
        pv.copilot_replay=pv.delegated;
    if(pv.oc.live && pv.oc.phase==OPENCODE_STREAM_PHASE && status==200 && cap && result<=cap)
        pv.oc.live_confirmed=1;
    return result;
}
static uint64_t fetch_models(void){
    // OAuth and delegated listing must use exactly their bound SDK route.
    if(!strcmp(pv.spec->wire,"chatgpt"))pv.sdk=1;
    pv.running=1;
    if(pv.sdk){if(sdk_start(NULL,"",1,30000))return 0;}
    else {
        char *url=provider_endpoint(pv.spec,pv.entry,"",1);
        int rc=http_start(url,NULL,20000);free(url);if(rc)return 0;
    }
    uint64_t status;do {status=provider_step(0);}while(status==3);
    return status;
}
static json_t *discover(json_t *info,int stale){
    if(stale || !pv.spec->list || strstr(pv.spec->name,"-bin")){
        json_t *ids=json_deep_copy(json_object_get(info,"models"));
        if(!ids)ids=json_array();
        const char *id=field(info,"model");
        if(*id)json_array_append_new(ids,json_string(id));
        json_array_extend(ids,json_object_get(info,"allowed_models"));
        return ids;
    }
    if(fetch_models()!=200)return NULL;
    const char *p=pv.sdk?pv.sdk_bytes:pv.bytes;
    json_t *doc=json_loadb(p?p:"",pv.sdk?pv.sdk_length:pv.length,JSON_REJECT_DUPLICATES,NULL);
    json_t *ids=provider_models_decode(pv.spec->name,doc);json_decref(doc);return ids;
}
static int opencode_direct_list(void);

uint64_t term_provider_list(const uint8_t *path,size_t n,const uint8_t *request,size_t rlen,uint8_t *out,size_t cap){
    json_t *args=json_loadb((const char*)request,rlen,JSON_REJECT_DUPLICATES,NULL);
    json_t *index=pv.root?provider_index(pv.root):NULL;
    const char *name=field(args,"name"),*error="invalid or unsupported provider configuration";
    char *text=NULL;
    size_t result=0;
    if(!index || !args)goto done;
    int as_json=json_is_true(json_object_get(args,"json"));
    if(*name && (!provider_valid_name(name)||!json_object_get(index,name))){
        static char missing[8300];
        snprintf(missing,sizeof missing,"provider '%s' not found. Use 'term-llm providers' to list available providers",name);
        error=missing;goto done;}
    if(!strcmp(field(args,"command"),"providers")){
        text=provider_catalog(index,name,json_is_true(json_object_get(args,"builtin")),json_is_true(json_object_get(args,"configured")),as_json);
    }else if(!strcmp(field(args,"command"),"models")){
        int stale=json_is_true(json_object_get(args,"stale")) || strstr(field(json_object_get(index,name),"type"),"-bin");
        if(stale){
            pv.entry=provider_entry(pv.root,name);
            pv.spec=provider_spec(field(json_object_get(index,name),"type"));
            if(!pv.spec)goto done;
        }else {error=choose(path,n,name);if(error)goto done;}
        error="model discovery failed; check provider configuration or use --stale";
        json_t *info=json_object_get(index,name);
        if(!json_is_true(json_object_get(info,"enabled")))goto done;
        const ProviderSpec *named = !stale ? named_direct_spec(pv.root, name) : NULL;
        const int named_oc = named && !strcmp(named->name,"opencode-go");
        if(named_oc || (!stale && bind_direct_zen())){
            // Only bounded successful raw catalogs cross into Blood. Never
            // retry a transport or catalog error through the SDK.
            uint64_t status=0;
            if(!named_oc)status=fetch_models();
            else if(opencode_direct_list()){do {status=provider_step(0);}while(status==3);}
            if(status==200 && pv.length && pv.length<cap){
                out[0]=named_oc?'O':'Z';
                memcpy(out+1,pv.bytes,pv.length);
                result=1+pv.length;
            }else if(named && status>=100 && status!=200){
                char msg[96];
                snprintf(msg,sizeof msg,"model discovery failed (HTTP %u); not retried",(unsigned)status);
                result=reply(out,cap,0,msg);
            }
            provider_cancel();
            goto done;
        }
        if(named){provider_cancel();goto done;}
        json_t *ids=discover(info,stale);
        if(ids){
            json_t *filtered=json_array(),*id;size_t i;
            json_array_foreach(ids,i,id)if(json_is_string(id)&&provider_allowed(pv.entry,json_string_value(id)))json_array_append(filtered,id);
            text=provider_model_output(name,filtered,as_json);json_decref(filtered);json_decref(ids);
        }
        provider_cancel();
    }
done:;
    if(!result)result=reply(out,cap,text!=NULL,text?text:error);
    free(text);json_decref(args);json_decref(index);return result;
}

// Private transport for Blood's OpenCode adapter. Same curl multi, deadlines,
// SSE queue and cancellation as other native transports. Only Blood interprets
// the discovery document, chooses models and constructs provider JSON.
extern int provider_oc_mode(json_t *, json_t *);
extern int cfg_provider_token(const char *, const char *, char *, size_t);
extern int delegated_tag_token(char *, size_t, const char *);
extern int img_valid_root(const char *);
static uint64_t opencode_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static int opencode_prepare_transport(int delegated, int scoped) {
    if (pv.oc.prepared) return 1;
    pv.oc.delegated = delegated;
    if (delegated) {
        json_t *p = json_object_get(pv.root, "proxy");
        const char *root = field(p, "url"), *token = field(p, "token"), *tag = field(p, "tag");
        if (!img_valid_root(root) || strlen(root) >= sizeof pv.oc.root || !*token ||
            strlen(token) >= sizeof pv.oc.token || (!scoped && *tag))
            return 0;
        strcpy(pv.oc.root, root);
        strcpy(pv.oc.token, token);
        size_t n = strlen(root);
        if (n && root[n - 1] == '/') pv.oc.root[n - 1] = 0;
        if (!cfg_provider_token(pv.path, root, pv.oc.token, sizeof pv.oc.token)) return 0;
        // Go enforces the proxy token minimum on the resolved value.
        if (scoped && (strlen(pv.oc.token) < 16 || !delegated_tag_token(pv.oc.token, sizeof pv.oc.token, tag)))
            return 0;
    }
    unsigned char id[16];
    if (getrandom(id, sizeof id, 0) != sizeof id) return 0;
    strcpy(pv.oc.session, "term-llm-");
    for (size_t i = 0; i < sizeof id; i++)
        snprintf(pv.oc.session + 9 + i * 2, 3, "%02x", id[i]);
    pv.oc.prepared = 1;
    return 1;
}
static int opencode_prepare(int mode) { return opencode_prepare_transport(mode == 1, 0); }
// Opaque provider metadata belongs only to the active local tool chain. It
// never becomes assistant text, a tool argument, a session field or a trace.
static void opencode_clear_signatures(void) {
    json_decref(pv.oc.signatures);
    pv.oc.signatures = NULL;
    pv.oc.signature_bytes = pv.oc.call_serial = 0;
}
static int opencode_is_google(void) { return pv.oc.active && pv.oc.protocol == OPENCODE_GEMINI; }
size_t provider_oc_call_index(size_t fallback) {
    return opencode_is_google() ? pv.oc.call_serial++ : fallback;
}
int provider_oc_signature(const char *id, json_t *fn, json_t *signature) {
    if (!opencode_is_google() || !json_string_length(signature)) return 0;
    size_t size = json_string_length(signature) + json_string_length(json_object_get(fn,"arguments"));
    if (size > GPT_LIMIT - pv.oc.signature_bytes) return -1;
    if (!pv.oc.signatures) pv.oc.signatures = json_object();
    if (!pv.oc.signatures || json_object_size(pv.oc.signatures) >= 1024 || json_object_get(pv.oc.signatures,id)) return -1;
    json_t *record = json_pack("{s:O,s:O}","function",fn,"signature",signature);
    if (!record || json_object_set_new(pv.oc.signatures,id,record)) return -1;
    pv.oc.signature_bytes += size;
    return 0;
}
uint64_t term_oc_call_index(uint64_t fallback) {
    return (uint64_t)provider_oc_call_index((size_t)fallback);
}
int32_t term_oc_signature(const uint8_t *id, size_t id_len, const uint8_t *name, size_t name_len,
                          const uint8_t *args, size_t args_len, const uint8_t *sig, size_t sig_len) {
    if (!opencode_is_google() || !sig_len) return 0;
    char id_buf[129];
    if (!id_len || id_len >= sizeof id_buf || memchr(id, 0, id_len)) return -1;
    memcpy(id_buf, id, id_len);
    id_buf[id_len] = 0;
    json_t *fn = json_pack("{s:s#,s:s#}", "name", (const char *)name, name_len,
                           "arguments", (const char *)args, args_len);
    json_t *signature = json_stringn((const char *)sig, sig_len);
    int rc = fn && signature ? provider_oc_signature(id_buf, fn, signature) : -1;
    json_decref(fn);
    json_decref(signature);
    return rc ? -1 : 0;
}
static int opencode_bind_signatures(char **wire) {
    json_t *root = json_loads(*wire, JSON_REJECT_DUPLICATES, NULL);
    if (!root) return -1;
    json_t *turns = json_object_get(root,"contents"), *turn, *part;
    size_t i,j,attached=0;
    int continuation=0, rc=-1;
    json_array_foreach(turns,i,turn) {
        json_array_foreach(json_object_get(turn,"parts"),j,part) {
            json_t *call = json_object_get(part,"functionCall");
            json_t *item = call ? call : json_object_get(part,"functionResponse");
            if (!item) continue;
            continuation=1;
            json_t *record = json_object_get(pv.oc.signatures,field(item,"id"));
            if (!record) continue;
            json_t *fn = json_object_get(record,"function");
            if (strcmp(field(fn,"name"),field(item,"name"))) goto done;
            if (call) {
                json_t *args = json_loads(field(fn,"arguments"),JSON_REJECT_DUPLICATES,NULL);
                int same = args && json_equal(args,json_object_get(call,"args"));
                json_decref(args);
                if (!same) goto done;
            }
            if (json_object_set(part,"thoughtSignature",json_object_get(record,"signature"))) goto done;
            attached++;
        }
    }
    if (!continuation) opencode_clear_signatures();
    if (attached) {
        if (attached != 2*json_object_size(pv.oc.signatures)) goto done;
        char *updated = json_dumps(root,JSON_COMPACT);
        if (!updated || strlen(updated)>GPT_LIMIT) { free(updated); goto done; }
        free(*wire); *wire=updated;
    }
    rc=0;
done:
    json_decref(root);
    return rc;
}

static int opencode_transfer(int discovery, const char *body) {
    uint64_t now = opencode_ms();
    if (!now || now >= pv.oc.deadline) return 0;
    uint64_t ms = pv.oc.deadline - now;
    const int opencode_scoped = pv.oc.scoped_stage != OPENCODE_SCOPED_IDLE;
    char url[3500], session[96], *direct = NULL;
    const int gemini = body && pv.oc.protocol == OPENCODE_GEMINI;
    const int messages = body && pv.oc.protocol == OPENCODE_MESSAGES;
    const int responses = body && pv.oc.protocol == OPENCODE_RESPONSES;
    const char *wire = gemini ? "gemini" : messages ? "anthropic" : responses ? "responses" : "chat";
    if (pv.oc.delegated) {
        const char *path = discovery ? "/_proxy/client/v2/providers" : !body ? "/models" :
                           messages ? "/messages/v1/messages" : responses ? "/responses" : "/chat/completions";
        char google_path[830];
        if (gemini) {
            char *escaped = opencode_scoped ? provider_oc_escape_model(pv.oc.path_model) : NULL;
            if (opencode_scoped && !escaped) return 0;
            int size = snprintf(google_path, sizeof google_path, "/gemini/models/%s:streamGenerateContent?alt=sse",
                                opencode_scoped ? escaped : pv.oc.path_model);
            curl_free(escaped);
            if (size < 0 || (size_t)size >= sizeof google_path) return 0;
            path = google_path;
        }
        if (snprintf(url, sizeof url, "%s%s%s", pv.oc.root, discovery ? "" : pv.oc.mount, path) >= (int)sizeof url) return 0;
        char auth[8256];
        if (messages && add_header("anthropic-version: 2023-06-01")) return 0;
        snprintf(auth, sizeof auth, "%s%s", messages ? "x-api-key: " : "Authorization: Bearer ", pv.oc.token);
        int rc = add_header(auth);
        if (gemini && !rc) {
            snprintf(auth, sizeof auth, "x-goog-api-key: %s", pv.oc.token);
            rc = add_header(auth);
        }
        explicit_bzero(auth, sizeof auth);
        if (rc) return 0;
        if (opencode_scoped && discovery) {
            if (add_header("X-Term-LLM-Proxy-Capabilities: classification, classification-default, "
                           "classification-names, embedding-names, embedding-default, stall-guard, mcp, on-refusal")) return 0;
        } else if (add_header(opencode_scoped ? "X-Term-LLM-Proxy-App: term-llm" : "X-Term-LLM-Proxy-App: term-llm-blood")) return 0;
    } else {
        ProviderSpec chat = *pv.spec;
        chat.wire = wire;
        if (discovery || provider_headers(&chat, pv.entry, pv.name, &pv.headers)) return 0;
        direct = provider_endpoint(&chat, pv.entry, pv.oc.path_model,
                             pv.oc.listing || (pv.oc.live && !body));
        if (!direct) return 0;
    }
    snprintf(session, sizeof session, "x-opencode-session: %s", pv.oc.session);
    if (messages && pv.oc.adaptive && add_header("anthropic-beta: thinking-binding-controls-2026-08-01")) {
        free(direct);
        return 0;
    }
    if (responses) {
        char routing[96];
        snprintf(routing, sizeof routing, "session_id: %s", pv.oc.session);
        if (add_header(routing)) { free(direct); return 0; }
    }
    // Go's direct catalog GET carries client attribution but not a session ID.
    const int named_catalog = !body && !pv.oc.delegated && strcmp(pv.name,"opencode-go");
    int failed = (!discovery && (add_header("x-opencode-client: term-llm") ||
                                 (!named_catalog && add_header(session)))) ||
                 http_start(direct ? direct : url, body, discovery && ms > 10000 ? 10000 : ms);
    free(direct);
    if (failed) return 0;
    pv.running = 1;
    pv.oc.phase = discovery ? OPENCODE_DISCOVERY_PHASE : body ? OPENCODE_STREAM_PHASE : OPENCODE_CATALOG_PHASE;
    if (body) gpt_start_provider(responses ? "opencode-responses" : messages ? "opencode-messages" : wire);
    return 1;
}
#include "internal/llm/providers/responsesproviders/opencodego/direct_transport.inc"

// 1 ready; 2 poll discovery first; 3 different provider type or SDK-only config.
uint64_t term_opencode_start(const uint8_t *path, size_t n, const uint8_t *selected, size_t len,
                       uint64_t ms, uint64_t protocol, const uint8_t *model, size_t ml) {
    if (protocol > OPENCODE_GEMINI || (protocol && !len)) return 0;
    if (pv.running || pv.oc.active || !ms || ms > 86400000) return 0;
    if (!len && choose(path, n, "opencode-go")) return 0;
    if (!pv.spec || strcmp(pv.name, "opencode-go")) return 0;
    if (strcmp(pv.spec->name, "opencode-go")) return 3;
    if (pv.oc.scoped_replay) opencode_scoped_forget_scope();
    pv.oc.live_wire[0] = 0;
    if (len) {
        char id[257];
        if (len >= sizeof id || memchr(selected, 0, len)) return 0;
        memcpy(id, selected, len);
        id[len] = 0;
        if (!provider_allowed(pv.entry, id)) return 0;
        if (protocol != OPENCODE_GEMINI || strcmp(pv.oc.selection, id)) opencode_clear_signatures();
        if (protocol == OPENCODE_GEMINI) {
            if (!ml || ml >= sizeof pv.oc.path_model || ml > len || memcmp(id, model, ml) ||
                (ml < len && id[ml] != '-')) return 0;
            for (size_t i=0; i<ml; i++) {
                unsigned char c=model[i];
                if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c!='-' && c!='.') return 0;
            }
            memcpy(pv.oc.path_model,model,ml); pv.oc.path_model[ml]=0;
            strcpy(pv.oc.selection,id);
        }
        pv.oc.adaptive = protocol == OPENCODE_MESSAGES && !strncmp(id, "claude-haiku-5-5", sizeof("claude-haiku-5-5") - 1);
    }
    int mode = provider_oc_mode(pv.root, pv.entry);
    if (mode == 2) return 3;
    if (!opencode_prepare(mode)) return 0;
    pv.oc.deadline = opencode_ms() + ms;
    pv.oc.active = 1;
    pv.oc.listing = !len;
    pv.oc.protocol = (enum OpenCodeProtocol)protocol;
    pv.sdk = 0;
    if (!pv.oc.delegated || *pv.oc.mount) return 1;
    return opencode_transfer(1, NULL) ? 2 : 0;
}
// Deliver bounded successful GET responses only. Never return HTTP errors.
uint64_t term_opencode_read(uint8_t *out, size_t cap) {
    long code = 0;
    enum OpenCodeScopedStage next = OPENCODE_SCOPED_IDLE;
    if (pv.oc.scoped_stage) {
        if (!pv.oc.scoped_get_complete) return 0;
        switch (pv.oc.scoped_stage) {
        case OPENCODE_SCOPED_DISCOVERY: next = OPENCODE_SCOPED_MOUNT; break;
        case OPENCODE_SCOPED_AVAILABILITY: next = OPENCODE_SCOPED_PUBLIC_READY; break;
        case OPENCODE_SCOPED_PUBLIC: next = OPENCODE_SCOPED_SELECT; break;
        default: return 0;
        }
    }
    if (!pv.oc.active || !pv.running ||
        (pv.oc.phase != OPENCODE_DISCOVERY_PHASE && pv.oc.phase != OPENCODE_CATALOG_PHASE) || !pv.easy ||
        curl_easy_getinfo(pv.easy, CURLINFO_RESPONSE_CODE, &code) != CURLE_OK || code != 200 ||
        !pv.length || pv.length > cap)
        return 0;
    size_t size = pv.length;
    memcpy(out, pv.bytes, size);
    close_http();
    free(pv.bytes);
    pv.bytes = NULL;
    pv.capacity = pv.length = 0;
    pv.running = 0;
    pv.oc.phase = 0;
    pv.oc.scoped_stage = next;
    pv.oc.scoped_get_complete = 0;
    return size;
}
#include "internal/llm/providers/responsesproviders/opencodego/live_transport.inc"
#include "internal/llm/providers/responsesproviders/opencodego/scoped_list_transport.inc"
#include "internal/llm/providers/responsesproviders/opencodego/scoped_transport.inc"

uint64_t term_opencode_submit(const uint8_t *mount, size_t n, const uint8_t *body, size_t len) {
    if (!pv.oc.active || pv.oc.phase || pv.running || (pv.oc.listing != (len == 0)) || len > GPT_LIMIT)
        return 0;
    if (pv.oc.scoped_stage && (pv.oc.scoped_stage != OPENCODE_SCOPED_READY || n || !len)) return 0;
    if (n) {
        if (!pv.oc.delegated || *pv.oc.mount || n >= sizeof pv.oc.mount || mount[0] != '/' ||
            memchr(mount, 0, n))
            return 0;
        char check[2700];
        snprintf(check, sizeof check, "%s%.*s", pv.oc.root, (int)n, (const char *)mount);
        if (!img_valid_root(check)) return 0;
        memcpy(pv.oc.mount, mount, n);
        pv.oc.mount[n] = 0;
    }
    if (pv.oc.delegated && !*pv.oc.mount) return 0;
    if (pv.oc.live) {
        // Gemini carries the model in the URL, not in its JSON body. For
        // the other wires the body must agree with the exact bound ID.
        if (!*pv.oc.path_model || !provider_allowed(pv.entry, pv.oc.path_model)) return 0;
        if (pv.oc.protocol != OPENCODE_GEMINI) {
            json_t *doc = json_loadb((const char *)body, len, JSON_REJECT_DUPLICATES, NULL);
            int same = !strcmp(field(doc, "model"), pv.oc.path_model);
            if (same && pv.oc.scoped_stage && pv.oc.protocol == OPENCODE_MESSAGES) {
                // Recompute per POST, including replay. This beta belongs to
                // the Blood Messages body, not the public catalog or mount.
                json_t *thinking = json_object_get(doc, "thinking");
                pv.oc.adaptive = !strcmp(field(thinking, "type"), "adaptive") &&
                                 json_is_object(json_object_get(thinking, "block_binding"));
            }
            json_decref(doc);
            if (!same) return 0;
        }
    }
    char *wire = NULL;
    if (len) {
        if (memchr(body, 0, len)) return 0;
        wire = strndup((const char *)body, len);
        if (!wire) return 0;
    }
    if (wire && pv.oc.protocol == OPENCODE_GEMINI && opencode_bind_signatures(&wire)) {
        free(wire);
        return 0;
    }
    if (pv.oc.scoped_stage) pv.oc.scoped_stage = OPENCODE_SCOPED_POST;
    int ok = opencode_transfer(0, wire);
    free(wire);
    if (ok && pv.oc.live) strcpy(pv.oc.live_wire, pv.oc.path_model);
    if (!ok && pv.oc.scoped_stage) provider_cancel();
    return ok;
}

static void grok_save_mount(const uint8_t *mount, size_t n);
static int grok_principal(const uint8_t *mount, size_t n);
#include "internal/proxyclient/transport.inc"
#include "internal/proxyclient/scoped_http_transport.inc"
#include "internal/llm/providers/bedrock/responses_transport.inc"
#include "internal/llm/providers/bedrock/messages_transport.inc"
#include "internal/llm/providers/responsesproviders/grok/binding.inc"
#include "internal/llm/providers/responsesproviders/grok/catalog_transport.inc"
#include "internal/llm/providers/agyacp/transport.inc"
#include "internal/llm/providers/clibin/transport.inc"
