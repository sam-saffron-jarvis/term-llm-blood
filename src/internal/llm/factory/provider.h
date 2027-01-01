#pragma once
#include "internal/llm/providers/responses/responses.h"
#include <curl/curl.h>
#include <string.h>
#include <stdlib.h>
// Arguments borrowed. json_t* and char* returns are owned by caller; static const errors, no private values.
typedef struct {const char *name,*model,*env,*root,*wire,*credential; int list;} PvSpec;
extern const PvSpec pv_specs[]; // sentinel .name=NULL; wire chat|responses|anthropic|gemini|sdk|ollama|chatgpt
const PvSpec *pv_spec(const char *type);
json_t *pv_yaml(const uint8_t *data,size_t n); // returns object, keys as Go config, no expansion
json_t *pv_index(json_t *root); // public object keyed by provider name={type,model,configured:bool,enabled:bool,wire,models:[string],allowed_models:[string]}, no secrets
json_t *pv_entry(json_t *root,const char *name); // borrowed object or NULL
int pv_uses_sdk(json_t *root,const char *name); // -1 invalid; 0 direct; 1 SDK for proxy-managed routes / special credentials
const PvSpec *named_direct_spec(json_t *root,const char *name); // eligible direct custom profile, not a model grant
const PvSpec *oc_named_scoped_spec(json_t *root,const char *name); // eligible scoped alias; discovery must still authorize this ID
const PvSpec *oc_scoped_list_spec(json_t *root,const char *name); // named listing only; exact discovery ID remains required
int img_valid_root(const char *root); // native URL syntax, no I/O
int oc_live_direct(json_t *root, json_t *entry); // custom-base classifier only
size_t pv_go_space(const unsigned char *s); // byte width of a leading Go whitespace rune, or zero
int oc_scoped_eligible(json_t *root, json_t *entry); // canonical scoped classifier only
int zen_canonical_direct(json_t *root,const char *name); // classifier only; not an authorization check
const char *zen_direct_config_model(const char *model); // canonical alias or NULL
json_t *delegated_body(const PvSpec *spec,json_t *entry,json_t *body,const char *thinking);
const char *delegated_scoped_kind(json_t *root,const char *name); // static scoped codec, not route authorization
int zen_named_scoped(json_t *root,const char *name); // exact named delegate; discovery must still authorize this ID
int bedrock_responses_scoped_config(json_t *root,const char *name,const char *selector);
int pv_agy_delegated(json_t *root); // canonical agy-bin proxy intent after pv_uses_sdk validation
int pv_valid_name(const char *s); int pv_valid_model(const char *s);
int pv_allowed(json_t *entry,const char *model); // 1 allowed else 0
char *pv_oc_escape_model(const char *model); // validated Gemini segment; release with curl_free
char *pv_endpoint(const PvSpec *spec,json_t *entry,const char *model,int listing); // safe fully composed URL
int pv_headers(const PvSpec *spec,json_t *entry,const char *name,struct curl_slist **headers); // 0 ok -1 fail
json_t *pv_chat_request(json_t *body,json_t *entry,const char *type);
json_t *pv_anthropic_request(json_t *body,json_t *entry);
json_t *pv_gemini_request(json_t *body,json_t *entry);
json_t *pv_responses_request(json_t *body,json_t *entry);
// input normal Chat Completions object; SSE events decoded by gpt_feed then dispatched below. 0 success, -1 reject. Set s->completed on terminal frame. Use gpt_emit, no direct output. s->calls object available for per-stream state.
int pv_chat_event(Gpt *s,json_t *event);
int pv_anthropic_event(Gpt *s,json_t *event);
int pv_gemini_event(Gpt *s,json_t *event);
json_t *pv_models_decode(const char *type,json_t *payload); // array of strings
char *pv_catalog(json_t *index,const char *name,int builtin,int configured,int as_json); // providers command
char *pv_model_output(const char *name,json_t *ids,int as_json);
// sibling provider-sdk transport, no shell, input is single JSON packet; stdout SSE. 3 pending/4 key/200 clean exit/0 fail/1 timeout.
int pv_sdk_begin(const char *packet,uint64_t ms);
unsigned pv_sdk_step(int keyboard,const char **data,size_t *length);
void pv_sdk_stop(void);
// parent owns transport, image hooks, policy dispatch, registry FFI, package.blood, Go main, integration
