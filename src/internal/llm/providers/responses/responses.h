#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <jansson.h>
#define GPT_LIMIT (8u*1024u*1024u)

// Request-side codecs (implemented in Blood; thin C wrappers with unchanged prototypes).
json_t *gpt_model(const char *name,const char **err);
json_t *gpt_request(json_t *body,const char **err);
size_t openai_scoped_wire_len(const char *model, json_t *entry);

// Non-secret config allowlist projectors and direct wire-byte request helpers.
char *gpt_project_responses_entry(json_t *entry, bool omit_model);
char *gpt_project_chat_entry(json_t *entry);
char *provider_responses_request_wire(json_t *body, json_t *entry, uint64_t replay_handle);
char *provider_chat_request_wire(json_t *body, json_t *entry, const char *type);

// Safety refusal helpers (classification in Blood; secret redaction stays in C).
json_t *gpt_responses_http_refusal(const char *body, size_t len);
void gpt_refusal_redact(json_t *refusal, const char *secret);
bool gpt_note_http_refusal(const char *body, size_t len, const char *message, const char *secret);

// Stream lifecycle and drain (all state and decoding live in Blood behind an opaque handle).
void gpt_reset(void);
void gpt_rewind(void);
void gpt_fail(const char *message);
void gpt_start_provider(const char *wire);
char *gpt_prepare(const uint8_t *body, size_t len);
size_t gpt_drain(const char *data, size_t len, unsigned status, uint8_t *out, size_t cap);
int grok_calls_pending(void);
int tool_batch_complete(void);

// Response headers that decide when a failed POST may be sent again. Zeroed
// per attempt; durations are milliseconds.
typedef struct {
    uint64_t retry_after_ms, retry_after, codex_reset;
    unsigned primary_used, secondary_used;
} GptHttpHeaders;
void gpt_http_header(GptHttpHeaders *headers, const char *line, size_t n);
bool gpt_retryable_status(unsigned status);
uint64_t gpt_retry_after(const GptHttpHeaders *headers, unsigned status, const char *body, size_t n);
uint64_t gpt_retry_backoff(unsigned attempt, unsigned random);
void gpt_duration(char *out, size_t cap, uint64_t ms);
void gpt_status_message(char *out, size_t cap, unsigned status, const GptHttpHeaders *headers,
                        const char *body, size_t n);
