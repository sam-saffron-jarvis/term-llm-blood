#pragma once
#include "internal/llm/providers/responses/responses.h"
#include <curl/curl.h>
#include <string.h>
#include <stdlib.h>
// Arguments borrowed. json_t* and char* returns are owned by caller; static const errors, no private values.
typedef struct {const char *name,*model,*env,*root,*wire,*credential; int list;} ProviderSpec;
extern const ProviderSpec provider_specs[]; // sentinel .name=NULL; wire chat|responses|anthropic|gemini|sdk|ollama|chatgpt
const ProviderSpec *provider_spec(const char *type);
json_t *provider_yaml(const uint8_t *data,size_t n); // returns object, keys as Go config, no expansion
json_t *provider_index(json_t *root); // public object keyed by provider name={type,model,configured:bool,enabled:bool,wire,models:[string],allowed_models:[string]}, no secrets
json_t *provider_entry(json_t *root,const char *name); // borrowed object or NULL
int provider_uses_sdk(json_t *root,const char *name); // -1 invalid; 0 direct; 1 SDK for proxy-managed routes / special credentials
const ProviderSpec *named_direct_spec(json_t *root,const char *name); // eligible direct custom profile, not a model grant
const ProviderSpec *opencode_named_scoped_spec(json_t *root,const char *name); // eligible scoped alias; discovery must still authorize this ID
const ProviderSpec *opencode_scoped_list_spec(json_t *root,const char *name); // named listing only; exact discovery ID remains required
int img_valid_root(const char *root); // native URL syntax, no I/O
int opencode_live_direct(json_t *root, json_t *entry); // custom-base classifier only
size_t provider_go_space(const unsigned char *s); // byte width of a leading Go whitespace rune, or zero
int opencode_scoped_eligible(json_t *root, json_t *entry); // canonical scoped classifier only
int zen_canonical_direct(json_t *root,const char *name); // classifier only; not an authorization check
const char *zen_direct_config_model(const char *model); // canonical alias or NULL
json_t *delegated_body(const ProviderSpec *spec,json_t *entry,json_t *body,const char *thinking);
const char *delegated_scoped_kind(json_t *root,const char *name); // static scoped codec, not route authorization
int zen_named_scoped(json_t *root,const char *name); // exact named delegate; discovery must still authorize this ID
int bedrock_responses_scoped_config(json_t *root,const char *name,const char *selector);
int provider_cli_delegated(json_t *root,const char *name); // proxy intent of a native CLI provider after provider_uses_sdk validation
int provider_valid_name(const char *s); int provider_valid_model(const char *s);
int provider_allowed(json_t *entry,const char *model); // 1 allowed else 0
char *provider_oc_escape_model(const char *model); // validated Gemini segment; release with curl_free
char *provider_endpoint(const ProviderSpec *spec,json_t *entry,const char *model,int listing); // safe fully composed URL
int provider_headers(const ProviderSpec *spec,json_t *entry,const char *name,struct curl_slist **headers); // 0 ok -1 fail
json_t *provider_chat_request(json_t *body,json_t *entry,const char *type);
json_t *provider_anthropic_request(json_t *body,json_t *entry);
json_t *provider_gemini_request(json_t *body,json_t *entry);
json_t *provider_responses_request(json_t *body,json_t *entry);
// input normal Chat Completions object; SSE events decoded by gpt_feed then dispatched below. 0 success, -1 reject. Set s->completed on terminal frame. Use gpt_emit, no direct output. s->calls object available for per-stream state.
int provider_chat_event(Gpt *s,json_t *event);
int provider_anthropic_event(Gpt *s,json_t *event);
int provider_gemini_event(Gpt *s,json_t *event);
json_t *provider_models_decode(const char *type,json_t *payload); // array of strings
char *provider_catalog(json_t *index,const char *name,int builtin,int configured,int as_json); // providers command
char *provider_model_output(const char *name,json_t *ids,int as_json);
// sibling provider-sdk transport, no shell, input is single JSON packet; stdout SSE. 3 pending/4 key/200 clean exit/0 fail/1 timeout.
int provider_sdk_begin(const char *packet,uint64_t ms);
unsigned provider_sdk_step(int keyboard,const char **data,size_t *length);
void provider_sdk_stop(void);
// parent owns transport, image hooks, policy dispatch, registry FFI, package.blood, Go main, integration
