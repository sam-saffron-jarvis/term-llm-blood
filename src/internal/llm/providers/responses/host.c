#include "internal/llm/factory/provider.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/swarm/native.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *protocol;
static bool replay_stream, replay_refusal, tool_finish, binary_stream;
extern int bedrock_event_feed(Gpt *, const char *, size_t, bool);
extern int responses_replay_event(json_t *);
extern int responses_replay_seal(json_t *);

extern int gpt_final_text(Gpt *s,json_t *response);
static Gpt stream;
static size_t consumed;
static const char *failure;
static char reason[320];

void gpt_reset(void) {
    protocol=NULL;replay_stream=replay_refusal=tool_finish=binary_stream=false;
    json_decref(stream.queue); json_decref(stream.calls); json_decref(stream.refusal);
    free(stream.pending); free(stream.event_data);
    memset(&stream,0,sizeof stream); consumed=0;failure=NULL;
}
// A transport that knows more than a status code names the failure itself.
void gpt_fail(const char *message){
    if(failure)return;
    snprintf(reason,sizeof reason,"%s",message);
    failure=reason;
}
// The caller dropped every byte passed to gpt_drain so far. Partial lines and
// events are already held by the feeder, so a long stream is not kept whole.
void gpt_rewind(void){consumed=0;}
void gpt_start_provider(const char *wire){
    gpt_reset();
    replay_stream = !strcmp(wire, "grok-responses") || !strcmp(wire, "scoped-responses");
    stream.keep_streamed_arguments = replay_stream || !strcmp(wire, "opencode-responses");
    binary_stream = !strcmp(wire, "bedrock-eventstream");
    stream.bedrock_messages = binary_stream || !strcmp(wire,"bedrock-messages");
    protocol = stream.keep_streamed_arguments ? "responses" : wire;
    stream.queue=json_array();stream.calls=json_object();
}
int grok_calls_pending(void) {
    return stream.completed && !stream.failed && json_object_size(stream.calls) != 0;
}
int tool_batch_complete(void) { return tool_finish && stream.completed && !stream.failed && !failure; }
int gpt_uses_responses(void){return !protocol || !strcmp(protocol,"responses");}
bool gpt_note_http_refusal(const char *body, size_t len, const char *message, const char *secret) {
    if (!gpt_uses_responses()) return false;
    json_decref(stream.refusal);
    stream.refusal = gpt_responses_http_refusal(body, len);
    if (!stream.refusal) return false;
    gpt_refusal_redact(stream.refusal, secret);
    // The HTTP error stays the visible text, as in Go.
    json_object_set_new(stream.refusal, "error", json_string(message));
    return true;
}
char *gpt_prepare(const uint8_t *body,size_t len) {
    gpt_reset();
    // The refusal gate also protects tool-less and board-only worker runs:
    // a terminal refusal must supersede tentative text, even without a cwd.
    stream.scoped_worker = tool_child_mode() == 4 || sw_proc_workspace_root() != NULL || background_steer_attached();
    stream.queue=json_array();stream.calls=json_object();
    if(!stream.queue || !stream.calls || len>GPT_LIMIT)return NULL;
    json_t *input=json_loadb((const char *)body,len,JSON_REJECT_DUPLICATES,NULL);
    json_t *req=json_is_object(input)?gpt_request(input,&failure):NULL;
    json_decref(input);
    if(!req)return NULL;
    char *wire=json_dumps(req,JSON_COMPACT);json_decref(req);
    return wire;
}
int gpt_emit(Gpt *s,json_t *delta,const char *finish,json_t *usage) {
    if(json_array_size(s->queue)>65535)return -1;
    json_t *chunk=json_pack("{s:[{s:i,s:O}]}","choices","index",0,"delta",delta);
    if(!chunk)return -1;
    if(finish)json_object_set_new(json_array_get(json_object_get(chunk,"choices"),0),"finish_reason",json_string(finish));
    if(usage)json_object_set(chunk,"usage",usage);
    int rc = json_array_append_new(s->queue,chunk);
    if (!rc && finish) tool_finish = !strcmp(finish,"tool_calls");
    return rc;
}
int gpt_event(Gpt *s,json_t *event) {
    if(protocol){
        bool bedrock = s->bedrock_messages;
        if (bedrock || !strcmp(protocol,"opencode-messages")) {
            // Scoped Messages adapters must not finish a partial tool use.
            const char *kind = json_string_value(json_object_get(event, "type"));
            const char *stop = json_string_value(json_object_get(s->calls, "stop_reason"));
            // A scoped stream cannot overwrite a refusal with a successful
            // tool terminal. Allow the final stop to report the refusal.
            if (stop && !strcmp(stop, "refusal") &&
                (!kind || (strcmp(kind, "message_stop") && strcmp(kind, "ping")))) return -1;
            // A unary Messages object cannot replace a streamed message_stop.
            if (bedrock && (!kind || !strcmp(kind,"message") || json_object_get(event,"error"))) return -1;
            if (bedrock && strcmp(kind,"message_start") && strcmp(kind,"ping") &&
                !json_object_get(s->calls,"started") &&
                (!strncmp(kind,"content_block_",14) || !strcmp(kind,"message_delta"))) return -1;
            if (kind && !strcmp(kind, "message_start")) {
                if (json_object_get(s->calls, "started")) return -1;
                if (json_object_set_new(s->calls, "started", json_true())) return -1;
            }
            if (kind && !strcmp(kind, "message_stop")) {
                if (!json_object_get(s->calls, "started")) return -1;
                if (bedrock && json_object_get(s->calls,"next_tool") &&
                    (!stop || (strcmp(stop,"tool_use") && strcmp(stop,"refusal")))) return -1;
                const char *key;
                json_t *tool;
                json_object_foreach(json_object_get(s->calls, "blocks"), key, tool) {
                    (void)key;
                    if (json_is_object(tool) && !json_is_true(json_object_get(tool, "closed"))) return -1;
                }
            }
            return provider_anthropic_event(s, event);
        }
        if(!strcmp(protocol,"chat"))return provider_chat_event(s,event);
        if(!strcmp(protocol,"anthropic"))return provider_anthropic_event(s,event);
        if(!strcmp(protocol,"gemini"))return provider_gemini_event(s,event);
    }
    const char *type=json_string_value(json_object_get(event,"type"));
    if(!type || s->failed)return -1;
    if(!strcmp(type,"response.failed") || !strcmp(type,"error") || !strcmp(type,"response.incomplete")) {
        if (strcmp(type, "response.incomplete") && !s->refusal) s->refusal = gpt_responses_event_refusal(event);
        s->error=gpt_failure(event);s->failed=true;return -1;
    }
    if(s->completed)return -1;
    if (replay_stream) {
        if (responses_replay_event(event)) return -1;
        if (gpt_refusal_event(event)) replay_refusal=true;
    }
    if (s->scoped_worker && gpt_refusal_event(event)) s->worker_refusal = true;
    // A refusal supersedes tentative text and any collected calls. Do not
    // expose the provider's refusal body or dispatch a partial tool batch.
    if (s->worker_refusal && strcmp(type, "response.completed")) return 0;
    if(!strcmp(type,"response.completed")) {
        json_t *response=json_object_get(event,"response");
        if(!json_is_object(response))return -1;
        const char *status=json_string_value(json_object_get(response,"status"));
        if(status && strcmp(status,"completed"))return -1;
        if (s->worker_refusal) {
            json_t *delta = json_pack("{s:s}", "refusal", "provider refused");
            if (!delta) return -1;
            int rc = gpt_emit(s, delta, "stop", NULL);
            json_decref(delta);
            s->completed = rc == 0;
            return rc;
        }
        if(gpt_final_text(s,response))return -1;
        json_t *calls=gpt_calls(s,response); if(!calls)return -1;
        if (replay_stream && json_array_size(calls) && (replay_refusal || responses_replay_seal(calls))) {
            json_decref(calls);
            return -1;
        }
        json_t *delta=json_object(),*usage=gpt_usage(response);
        bool tools=json_array_size(calls)>0;
        if(tools)json_object_set(delta,"tool_calls",calls);
        int rc = delta && usage ? gpt_emit(s,delta,tools?"tool_calls":"stop",json_is_null(usage)?NULL:usage) : -1;
        json_decref(usage);json_decref(calls);json_decref(delta);
        s->completed=rc==0;return rc;
    }
    if(!strncmp(type,"response.output_item.",21) || !strncmp(type,"response.function_call_arguments.",33))return gpt_call(s,event);
    if(!strcmp(type,"response.output_text.delta") || !strcmp(type,"response.refusal.delta") || !strcmp(type,"response.reasoning_summary_text.delta") || !strcmp(type,"response.reasoning_text.delta"))return gpt_text(s,event);
    return 0;
}
// Only normalized, public deltas are returned. Never return a failed response
// body, an authentication header or the proxy configuration to the caller.
size_t gpt_drain(const char *data,size_t len,unsigned status,uint8_t *out,size_t cap) {
    if(!cap)return 0;
    if(status!=200 && status!=3 && status!=4) {
        // 0 to 2 are transport outcomes of the event loop, not HTTP statuses.
        if(!failure)failure=status==0?"ChatGPT connection failed or was cut off. Check the proxy URL, network and TLS.":
            status==1?"ChatGPT request timed out.":
            status==2?"ChatGPT response is too large":gpt_http_error(status);
    } else if(!failure && (len<consumed ||
              (binary_stream ? bedrock_event_feed : gpt_feed)(&stream,data?data+consumed:"",len-consumed,status==200))) {
        failure=stream.error?stream.error:"ChatGPT: invalid or incomplete response";
    }
    consumed=len;
    if(status==200 && !stream.completed && !failure)failure="ChatGPT: incomplete response";
    if(failure && !stream.refusal) {
        size_t n=strlen(failure);if(n>=cap)return 0;
        out[0]='-';memcpy(out+1,failure,n);return 1+n;
    }
    if(!stream.refusal && !json_array_size(stream.queue))return 0;
    size_t i,pos=1;json_t *event;out[0]=stream.refusal?'!':'+';
    if (stream.refusal) {
        // The first line is the refusal; text that arrived before it follows.
        size_t n = json_dumpb(stream.refusal, (char *)out + pos, cap - pos, JSON_COMPACT);
        if (!n || n >= cap - pos) return cap + 1;
        pos += n; out[pos++] = '\n';
    }
    json_array_foreach(stream.queue,i,event) {
        size_t n=json_dumpb(event,(char*)out+pos,cap-pos,JSON_COMPACT);
        if(!n || n>=cap-pos)return cap+1;
        pos+=n;out[pos++]='\n';
    }
    json_array_clear(stream.queue);return pos;
}
