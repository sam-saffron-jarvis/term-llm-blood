#define _GNU_SOURCE
#include "g26.h"
#include "lt.h"
#include <stdio.h>
#include <unistd.h>

// Single foreground CLI consumer. Never share a review, grant or model
// transcript with another operation. In particular there is no remembered yes.
static json_t *config, *target, *pending, *proposed;
static char *policy;
static bool delegated;

void g26_abort(void) {
    g26_pop();
    json_decref(pending); pending=NULL;
    json_decref(proposed); proposed=NULL;
}
void g26_close(void) {
    g26_abort();
    json_decref(target); target=NULL;
    free(policy);policy=NULL;delegated=false;
}
void g26_snapshot(json_t *root) {
    g26_close();
    json_decref(config);config=json_incref(root);
}
static const char *select_reviewer(void) {
    if (!target || !policy || !lt_base) return "missing Guardian configuration";
    if (delegated) return NULL; // Blood resolves the delegated mount before activating auto.
    return g26_push(config,lt_str(target,"provider"),lt_str(target,"model"),lt_config);
}
static char *setup(json_t *req,const char **err) {
    g26_close();
    const char *surface=lt_str(req,"surface"),*cli=lt_str(req,"cli");
    if (!config || !surface || !cli) { *err="cannot verify approval configuration";return NULL; }
    const char *mode=g26_mode(config,surface,cli,json_is_true(json_object_get(req,"resume")),err);
    if (!mode) return NULL;
    if (strcmp(mode,"auto") || !json_is_true(json_object_get(req,"needed"))) return strdup("prompt");
    const char *reason=NULL;
    target=g26_target(config,&reason);
    if (target) {
        delegated=!strcmp(lt_str(target,"provider"),"chatgpt");
        policy=g26_policy(lt_str(target,"policy_path"),&reason);
        if (policy) reason=select_reviewer();
        g26_pop();
    }
    if (reason || !target || !policy) {
        g26_close();
        if (json_is_true(json_object_get(req,"interactive"))) return strdup("warn");
        *err="auto approval unavailable: check Guardian provider and policy";
        return NULL;
    }
    char *result=NULL;
    if (asprintf(&result,"%s\n%lld",delegated ? (!strncmp(lt_base,"chatgpt:/",9) ? lt_base : "discover") : "native:/guardian",
                 (long long)lt_int(target,"timeout_ms",0))<0) return NULL;
    return result;
}
static char *start_review(json_t *req,const char **err) {
    g26_abort();
    json_t *call=json_object_get(req,"call");
    const char *name=lt_str(call,"name");
    if (!name || !policy || !target || json_object_size(call)!=2) return NULL;
    json_t *action=g26_action(name,json_object_get(call,"arguments"),err);
    if (!action) return NULL;
    char *transcript=g26_transcript(json_object_get(req,"messages"),err);
    char *prompt=transcript?g26_prompt(transcript,action):NULL;
    char *body=prompt?g26_body(lt_str(target,"model"),policy,prompt):NULL;
    free(prompt);free(transcript);
    if (!body || select_reviewer()) {
        free(body);json_decref(action);*err="Guardian could not review this exact action";return NULL;
    }
    pending=json_incref(call);proposed=action;
    return body;
}
// The only possible execution argument is the original, validated call, not
// a reviewer echo. Transfer ownership once, before any potential side effect.
json_t *g26_take(json_t *req,const char **err) {
    json_t *call=pending;pending=NULL;
    json_t *action=proposed;proposed=NULL;
    g26_pop();
    json_t *decision=NULL;
    const char *answer=lt_str(req,"answer");
    int verdict=call && action && answer && strlen(answer)==json_string_length(json_object_get(req,"answer")) ? g26_decision(answer,&decision) : -1;
    json_decref(decision);
    if (verdict==1) {
        json_t *now=g26_action(lt_str(call,"name"),json_object_get(call,"arguments"),err);
        if (!now || !json_equal(now,action)) verdict=-1;
        json_decref(now);
    }
    json_decref(action);
    if (verdict!=1) {
        json_decref(call);*err=verdict==0?"Guardian denied action":"Guardian review failed; action denied";return NULL;
    }
    return call;
}
char *g26_control(const char *op,json_t *req,const char **err) {
    if(!strcmp(op,"guard_setup"))return setup(req,err);
    if(!strcmp(op,"guard_start"))return start_review(req,err);
    if(!strcmp(op,"guard_abort")){g26_abort();return strdup("ok");}
    return NULL;
}
