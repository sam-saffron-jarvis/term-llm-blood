#include "internal/llm/factory/provider.h"
#include <string.h>

static const char *text(json_t *obj, const char *key) {
    const char *s = json_string_value(json_object_get(obj,key));
    return s ? s : "";
}

/* Only CLI request fields cross this boundary, never the config object. */
extern json_t *gemini_delegated_body(json_t *, json_t *, const char *);
extern json_t *grok_request(json_t *);
json_t *delegated_body(const ProviderSpec *spec, json_t *entry, json_t *body, const char *thinking) {
    if (!spec || !json_is_object(body)) return NULL;
    size_t i,j;
    json_t *m,*part;
    json_array_foreach(json_object_get(body,"tools"),i,m)
        if (strcmp(text(m,"type"),"function")) return NULL;
    json_array_foreach(json_object_get(body,"messages"),i,m) {
        json_array_foreach(json_object_get(m,"content"),j,part) {
            const char *type=text(part,"type");
            if (!strcmp(type,"text")) continue;
            if (strcmp(type,"image_url") || strncmp(text(json_object_get(part,"image_url"),"url"),"data:image/",11)) return NULL;
        }
    }
    if (!strcmp(spec->wire,"anthropic")) return provider_anthropic_request(body,entry);
    if (!strcmp(spec->wire,"gemini")) return gemini_delegated_body(body,entry,thinking);
    if (!strcmp(spec->name,"grok")) return grok_request(body);
    if (!strcmp(spec->wire,"responses")) return provider_responses_request(body,entry);
    if (strcmp(spec->wire,"chat") && strcmp(spec->name,"zen")) return NULL;
    static const char *keys[]={"model","messages","tools","tool_choice","temperature","top_p","stop","reasoning_effort","max_tokens","response_format","parallel_tool_calls",NULL};
    json_t *input=json_object(), *out=NULL;
    if (!input) return NULL;
    for (i=0; keys[i]; ++i) {
        json_t *value=json_object_get(body,keys[i]);
        if (value && json_object_set(input,keys[i],value)) goto done;
    }
    json_t *limit=json_object_get(body,"max_completion_tokens");
    if (json_is_integer(limit) && json_object_set(input,"max_tokens",limit)) goto done;
    out=provider_chat_request(input,entry,spec->name);
done:
    json_decref(input);
    return out;
}
