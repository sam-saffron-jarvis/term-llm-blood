#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <jansson.h>
#define GPT_LIMIT (8u*1024u*1024u)
// Borrow inputs, returned json_t* new references. On error NULL or -1, static *err string only.
json_t *gpt_model(const char *name,const char **err); // {model:string,reasoning?:{effort:string}}
json_t *gpt_input(json_t *messages,const char **err); // {input:array}; system text as developer items, plus tool call and result items
json_t *gpt_tools(json_t *tools,const char **err); // OpenAI function definitions -> Responses tool array
json_t *gpt_request(json_t *body,const char **err); // combine these three projections
// A safety refusal: {provider, type, code, category, explanation}, or NULL.
json_t *gpt_refusal(const char *provider, const char *type, const char *code,
                    const char *category, const char *explanation);
json_t *gpt_responses_event_refusal(json_t *event);
json_t *gpt_responses_http_refusal(const char *body, size_t len);
void gpt_refusal_redact(json_t *refusal, const char *secret);
// Keep a refusal found in an HTTP error body. message is the error to show.
bool gpt_note_http_refusal(const char *body, size_t len, const char *message, const char *secret);

// Receive one bounded SSE stream. Complete data records dispatched to gpt_event by gpt_feed. JSON fallback allowed. No external service calls.
typedef struct {
    char *pending; size_t used,capacity;
    char *event_data; size_t event_len;
    json_t *calls; // initialized as empty object, keyed by decimal output_index
    json_t *queue; // initialized as empty array of ChatCompletions chunks for Blood ask_event
    size_t text_bytes, reasoning_bytes;
    bool completed, failed;
    bool bedrock_messages; // strict Messages streaming only (SSE or binary)
    bool scoped_worker, worker_refusal; // private delegated Responses streams only
    bool keep_streamed_arguments; // OpenCode Responses can finish with an empty snapshot.
    json_t *refusal;
    const char *error;
} Gpt;
int gpt_feed(Gpt *s,const char *data,size_t n,bool eof);
int gpt_event(Gpt *s,json_t *event); // parent owns dispatch
bool gpt_refusal_event(json_t *event);
int gpt_text(Gpt *s,json_t *event); // text, refusal and reasoning deltas
int gpt_call(Gpt *s,json_t *event); // output_item.added/done, function_call_arguments.delta/done, collect only
json_t *gpt_calls(Gpt *s,json_t *response); // returns ChatCompletions delta.tool_calls array, [] if none, fall back to response.output
json_t *gpt_usage(json_t *response); // ChatCompletion usage object, JSON null if absent, NULL if invalid
const char *gpt_failure(json_t *event); // safe static reason only, never echo message
const char *gpt_http_error(unsigned status); // safe static reason only
// Response headers that decide when a failed POST may be sent again. Zeroed
// per attempt; durations are milliseconds.
typedef struct {
    uint64_t retry_after_ms, retry_after, codex_reset;
    unsigned primary_used, secondary_used;
} GptHttpHeaders;
void gpt_http_header(GptHttpHeaders *headers, const char *line, size_t n);
bool gpt_retryable_status(unsigned status);
// The wait the server asked for, or 0 when it named none.
uint64_t gpt_retry_after(const GptHttpHeaders *headers, unsigned status, const char *body, size_t n);
uint64_t gpt_retry_backoff(unsigned attempt, unsigned random);
void gpt_duration(char *out, size_t cap, uint64_t ms);
void gpt_status_message(char *out, size_t cap, unsigned status, const GptHttpHeaders *headers,
                        const char *body, size_t n); // safe, no provider text
int gpt_emit(Gpt *s,json_t *delta,const char *finish,json_t *usage); // parent, borrows refs, finish NULL or stop/tool_calls/length, usage optional
