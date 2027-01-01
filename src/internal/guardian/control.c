#define _GNU_SOURCE
#include "internal/classify/transport/http.h"
#include "internal/guardian/guardian.h"
#include "internal/tools/local_tools.h"
#include <stdio.h>
#include <unistd.h>

// Single foreground CLI consumer. Never share a review, grant or model
// transcript with another operation. In particular there is no remembered yes;
// only an explicit --approval yolo or --yolo skips review.
static json_t *config, *target, *pending, *proposed;
static char *policy;
static bool delegated, unattended;

void guardian_abort(void) {
    guardian_pop();
    json_decref(pending); pending=NULL;
    json_decref(proposed); proposed=NULL;
}
void guardian_close(void) {
    guardian_abort();
    json_decref(target); target=NULL;
    free(policy);policy=NULL;delegated=false;unattended=false;
}
void guardian_snapshot(json_t *root) {
    guardian_close();
    json_decref(config);config=json_incref(root);
    classify_snapshot(root);
}
// The classify backend has an LLM reviewer only when a fallback is configured.
static bool has_reviewer(void) { return target && *tool_str(target,"provider"); }
static const char *select_reviewer(void) {
    if (!target || !policy || !tool_base) return "missing Guardian configuration";
    if (!has_reviewer() || delegated) return NULL; // Blood resolves the delegated mount before activating auto.
    return guardian_push(config,tool_str(target,"provider"),tool_str(target,"model"),tool_config);
}
// "route\nms\nclassify": an empty route means there is no LLM reviewer.
static char *describe(void) {
    json_t *classify=json_object_get(target,"classify");
    char *settings=classify?json_dumps(classify,JSON_COMPACT):NULL;
    if (classify && !settings) return NULL;
    const char *route=!has_reviewer() ? "" : !delegated ? "native:/guardian" :
        !strncmp(tool_base,"chatgpt:/",9) ? tool_base : "discover";
    char *result=NULL;
    if (asprintf(&result,"%s\n%lld\n%s",route,(long long)tool_int(target,"timeout_ms",0),settings?settings:"")<0) result=NULL;
    free(settings);
    return result;
}
static char *setup(json_t *req,const char **err) {
    guardian_close();
    const char *surface=tool_str(req,"surface"),*cli=tool_str(req,"cli");
    if (!config || !surface || !cli) { *err="cannot verify approval configuration";return NULL; }
    const char *mode=guardian_mode(config,surface,cli,json_is_true(json_object_get(req,"resume")),err);
    if (!mode) return NULL;
    if (!strcmp(mode,"yolo")) { unattended=true;return strdup("yolo"); }
    if (strcmp(mode,"auto") || !json_is_true(json_object_get(req,"needed"))) return strdup("prompt");
    const char *reason=NULL;
    target=guardian_target(config,&reason);
    if (target) {
        delegated=!strcmp(tool_str(target,"provider"),"chatgpt");
        policy=guardian_policy(tool_str(target,"policy_path"),&reason);
        if (policy) reason=select_reviewer();
        guardian_pop();
    }
    if (reason || !target || !policy) {
        guardian_close();
        if (json_is_true(json_object_get(req,"interactive"))) return strdup("warn");
        *err="auto approval unavailable: check Guardian provider and policy";
        return NULL;
    }
    return describe();
}
// With the classify backend the reply is "llm body\naction": the action is
// what the classifier is asked about, and the body is empty when there is no
// LLM reviewer or it cannot be given the evidence.
static char *review_request(char *body,json_t *action) {
    if (!json_object_get(target,"classify")) return body;
    const char *type=tool_str(action,"type");
    bool shell=!strcmp(type,"shell");
    json_t *view=json_pack("{s:s,s:s,s:s,s:s,s:s}","type",type,
        "tool",shell?"":tool_str(action,"tool"),
        "command",shell?tool_str(action,"command"):"",
        "path",shell?"":tool_str(action,"path"),
        "workdir",shell?tool_str(action,"workdir"):"");
    char *encoded=view?json_dumps(view,JSON_COMPACT):NULL;
    char *result=NULL;
    if (encoded && asprintf(&result,"%s\n%s",body?body:"",encoded)<0) result=NULL;
    json_decref(view);free(encoded);free(body);
    return result;
}
static char *start_review(json_t *req,const char **err) {
    guardian_abort();
    json_t *call=json_object_get(req,"call");
    const char *name=tool_str(call,"name");
    if (!name || !policy || !target || json_object_size(call)!=2) return NULL;
    json_t *action=guardian_action(name,json_object_get(call,"arguments"),err);
    if (!action) return NULL;
    char *body=NULL;
    if (has_reviewer()) {
        char *transcript=guardian_transcript(json_object_get(req,"messages"),err);
        char *prompt=transcript?guardian_prompt(transcript,action):NULL;
        body=prompt?guardian_body(tool_str(target,"model"),policy,prompt):NULL;
        free(prompt);free(transcript);
        if (body && select_reviewer()) { free(body);body=NULL; }
    }
    char *reply=NULL;
    if (body || json_object_get(target,"classify")) reply=review_request(body,action);
    if (!reply) { json_decref(action);*err="Guardian could not review this exact action";return NULL; }
    *err=NULL;
    pending=json_incref(call);proposed=action;
    return reply;
}
// The only possible execution argument is the original, validated call, not
// a reviewer echo. Transfer ownership once, before any potential side effect.
json_t *guardian_take(json_t *req,const char **err) {
    json_t *call=pending;pending=NULL;
    json_t *action=proposed;proposed=NULL;
    guardian_pop();
    json_t *decision=NULL;
    const char *answer=tool_str(req,"answer");
    int verdict=call && action && answer && strlen(answer)==json_string_length(json_object_get(req,"answer")) ? guardian_decision(answer,&decision) : -1;
    json_decref(decision);
    if (verdict==1) {
        json_t *now=guardian_action(tool_str(call,"name"),json_object_get(call,"arguments"),err);
        if (!now || !json_equal(now,action)) verdict=-1;
        json_decref(now);
    }
    json_decref(action);
    if (verdict!=1) {
        json_decref(call);*err=verdict==0?"Guardian denied action":"Guardian review failed; action denied";return NULL;
    }
    return call;
}
char *guardian_control(const char *op,json_t *req,const char **err) {
    if(!strcmp(op,"guard_setup"))return setup(req,err);
    if(!strcmp(op,"guard_start"))return start_review(req,err);
    if(!strcmp(op,"guard_abort")){guardian_abort();return strdup("ok");}
    if(!strcmp(op,"guard_judge")) {
        json_t *decision=NULL;
        const char *answer=tool_str(req,"answer");
        char *result=answer && strlen(answer)==json_string_length(json_object_get(req,"answer")) &&
            guardian_decision(answer,&decision)>=0 ? json_dumps(decision,JSON_COMPACT) : NULL;
        json_decref(decision);
        if(!result)*err="invalid Guardian verdict";
        return result;
    }
    if(!strcmp(op,"guard_policy"))return policy?strdup(policy):NULL;
    if(!strcmp(op,"guard_log")) {
        const char *record=tool_str(req,"record");
        json_t *classify=json_object_get(target,"classify");
        return record&&classify?guardian_log(tool_str(classify,"log_path"),record):NULL;
    }
    return NULL;
}

// Yolo covers the local mutations Guardian would otherwise review, plus the
// patch tool. Every other consent still asks.
bool guardian_unattended(const char *name) {
    return unattended && name && (!strcmp(name,"shell") || !strcmp(name,"write_file") ||
        !strcmp(name,"edit_file") || !strcmp(name,"unified_diff"));
}
