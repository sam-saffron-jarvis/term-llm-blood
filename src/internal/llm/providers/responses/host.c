// Thin C boundary over the Blood provider request & response/stream codecs.
// Holds only the opaque std.hot stream handle, credential redaction (so secrets
// never cross FFI into Blood), non-secret provider config allowlist projectors,
// and unchanged-prototype wrappers for C callers outside this package.
#include "internal/llm/providers/responses/responses.h"
#include "internal/llm/factory/provider.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/agentrun/steer.h"
#include "internal/swarm/native.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

_Static_assert(sizeof(GptHttpHeaders) == 32, "GptHttpHeaders ABI size");
_Static_assert(_Alignof(GptHttpHeaders) == 8, "GptHttpHeaders ABI alignment");

extern uint64_t term_gpt_open(void);
extern void term_gpt_reset(uint64_t);
extern void term_gpt_rewind(uint64_t);
extern void term_gpt_fail(uint64_t, const uint8_t *, size_t);
extern void term_gpt_start_provider(uint64_t, const uint8_t *, size_t);
extern int64_t term_gpt_prepare(uint64_t, uint32_t, const uint8_t *, size_t, uint32_t, uint8_t *, size_t);
extern int64_t term_gpt_model(const uint8_t *, size_t, uint8_t *, size_t);
extern int64_t term_gpt_request(const uint8_t *, size_t, uint8_t *, size_t);
extern uint64_t term_openai_scoped_wire_len(const uint8_t *, size_t, const uint8_t *, size_t);
extern int64_t term_provider_responses_request(const uint8_t *, size_t, const uint8_t *, size_t, uint64_t, uint8_t *, size_t);
extern int64_t term_provider_chat_request(const uint8_t *, size_t, const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *, size_t,
                                          uint8_t *, size_t);
extern int32_t term_gpt_uses_responses(uint64_t);
extern int32_t term_gpt_grok_calls_pending(uint64_t);
extern int32_t term_gpt_tool_batch_complete(uint64_t);
extern int32_t term_gpt_set_refusal(uint64_t, const uint8_t *, size_t);
extern uint64_t term_gpt_drain(uint64_t, uint64_t, const uint8_t *, size_t, uint64_t, uint32_t, uint8_t *, size_t);
extern uint64_t term_gpt_responses_http_refusal(const uint8_t *, size_t, uint8_t *, size_t);
extern void term_gpt_http_header(GptHttpHeaders *, const uint8_t *, size_t, int64_t);
extern int32_t term_gpt_retryable_status(uint32_t);
extern uint64_t term_gpt_retry_after(const GptHttpHeaders *, uint32_t, const uint8_t *, size_t, int64_t);
extern uint64_t term_gpt_retry_backoff(uint32_t, uint32_t);
extern void term_gpt_duration(uint64_t, uint8_t *, size_t);
extern void term_gpt_status_message(uint32_t, const GptHttpHeaders *, const uint8_t *, size_t, int64_t, uint8_t *, size_t);

extern uint64_t responses_replay_active_handle(void);
extern void responses_replay_ensure(void);

static uint64_t stream_handle;

static uint64_t ensure_stream(void) {
    if (!stream_handle) stream_handle = term_gpt_open();
    return stream_handle;
}

/* Map Blood error text onto a static C string pointer for callers of gpt_model/gpt_request. */
static const char *static_gpt_error(const uint8_t *msg, size_t len, const char *fallback) {
    static const char *const known[] = {
        "invalid ChatGPT model",
        "could not encode ChatGPT model",
        "Invalid ChatGPT request",
        "Invalid ChatGPT message history",
        "invalid ChatGPT tools array",
        "unsupported ChatGPT tool type",
        "invalid ChatGPT function definition",
        "invalid ChatGPT function parameters schema",
        "duplicate ChatGPT function name",
        "Invalid ChatGPT tool choice",
        "Invalid ChatGPT reasoning effort",
        "Cannot build ChatGPT request",
    };
    for (size_t i = 0; i < sizeof known / sizeof *known; ++i) {
        if (strlen(known[i]) == len && memcmp(known[i], msg, len) == 0) return known[i];
    }
    return fallback;
}

/* ---------- Non-secret config allowlist projectors ---------- */

static const char *clean_str(const json_t *v, size_t *out_len) {
    const char *s = json_string_value(v);
    if (!s) return NULL;
    size_t n = json_string_length(v);
    if (memchr(s, '\0', n)) return NULL;
    if (out_len) *out_len = n;
    return s;
}

static json_t *project_efforts(json_t *efforts) {
    if (!json_is_array(efforts)) return NULL;
    json_t *out = json_array();
    if (!out) return NULL;
    size_t i;
    json_t *v;
    json_array_foreach(efforts, i, v) {
        size_t n = 0;
        const char *s = clean_str(v, &n);
        if (json_array_append_new(out, s ? json_stringn(s, n) : json_null())) {
            json_decref(out);
            return NULL;
        }
    }
    return out;
}

// Allowlist projection of `entry` for Responses encoders: ONLY models[{id, reasoning_efforts}],
// model (unless omit_model), service_tier, and request_encrypted_reasoning (when false).
// Never reads api_key, headers, token, proxy, or any other config key.
char *gpt_project_responses_entry(json_t *entry, bool omit_model) {
    if (!json_is_object(entry)) return strdup("{}");
    json_t *out = json_object();
    if (!out) return NULL;

    json_t *models = json_object_get(entry, "models");
    if (json_is_array(models)) {
        json_t *m_out = json_array();
        if (!m_out) { json_decref(out); return NULL; }
        size_t i;
        json_t *row;
        json_array_foreach(models, i, row) {
            if (!json_is_object(row)) continue;
            json_t *r_out = json_object();
            if (!r_out) { json_decref(m_out); json_decref(out); return NULL; }
            size_t n = 0;
            const char *id = clean_str(json_object_get(row, "id"), &n);
            if (id && json_object_set_new(r_out, "id", json_stringn(id, n))) {
                json_decref(r_out); json_decref(m_out); json_decref(out); return NULL;
            }
            json_t *ef = project_efforts(json_object_get(row, "reasoning_efforts"));
            if (ef && json_object_set_new(r_out, "reasoning_efforts", ef)) {
                json_decref(r_out); json_decref(m_out); json_decref(out); return NULL;
            }
            if (json_array_append_new(m_out, r_out)) {
                json_decref(m_out); json_decref(out); return NULL;
            }
        }
        if (json_object_set_new(out, "models", m_out)) { json_decref(out); return NULL; }
    }

    if (!omit_model) {
        size_t n = 0;
        const char *m = clean_str(json_object_get(entry, "model"), &n);
        if (m && json_object_set_new(out, "model", json_stringn(m, n))) {
            json_decref(out); return NULL;
        }
    }

    json_t *tier = json_object_get(entry, "service_tier");
    if (tier) {
        size_t n = 0;
        const char *s = clean_str(tier, &n);
        if (json_object_set_new(out, "service_tier", s ? json_stringn(s, n) : json_null())) {
            json_decref(out); return NULL;
        }
    }

    if (json_is_false(json_object_get(entry, "request_encrypted_reasoning"))) {
        if (json_object_set_new(out, "request_encrypted_reasoning", json_false())) {
            json_decref(out); return NULL;
        }
    }

    char *wire = json_dumps(out, JSON_COMPACT);
    json_decref(out);
    return wire;
}

// Allowlist projection of `entry` for Chat Completions encoder: ONLY no_stream_options, max_output_tokens, vllm_thinking_param, and
// models[{id, alias, reasoning_efforts, max_output_tokens, default_reasoning_effort}].
// Never reads api_key, headers, token, proxy, or any other config key.
char *gpt_project_chat_entry(json_t *entry) {
    if (!entry) return strdup("{}");
    if (!json_is_object(entry)) return strdup("{}");
    json_t *out = json_object();
    if (!out) return NULL;

    json_t *omit = json_object_get(entry, "no_stream_options");
    if (omit && !json_is_null(omit)) {
        json_t *val = json_is_boolean(omit) ? json_incref(omit) : json_integer(1);
        if (json_object_set_new(out, "no_stream_options", val)) { json_decref(out); return NULL; }
    }

    size_t n = 0;
    const char *cap = clean_str(json_object_get(entry, "max_output_tokens"), &n);
    if (cap && json_object_set_new(out, "max_output_tokens", json_stringn(cap, n))) {
        json_decref(out); return NULL;
    }

    json_t *vllm = json_object_get(entry, "vllm_thinking_param");
    if (json_is_string(vllm)) {
        const char *s = json_string_value(vllm);
        size_t slen = strnlen(s, json_string_length(vllm));
        if (json_object_set_new(out, "vllm_thinking_param", json_stringn(s, slen))) {
            json_decref(out); return NULL;
        }
    }

    json_t *models = json_object_get(entry, "models");
    if (json_is_array(models)) {
        json_t *m_out = json_array();
        if (!m_out) { json_decref(out); return NULL; }
        size_t i;
        json_t *row;
        json_array_foreach(models, i, row) {
            if (!json_is_object(row)) continue;
            json_t *r_out = json_object();
            if (!r_out) { json_decref(m_out); json_decref(out); return NULL; }
            static const char *const str_keys[] = {"id", "alias", "max_output_tokens", "default_reasoning_effort"};
            for (size_t k = 0; k < 4; ++k) {
                size_t kn = 0;
                const char *ks = clean_str(json_object_get(row, str_keys[k]), &kn);
                if (ks && json_object_set_new(r_out, str_keys[k], json_stringn(ks, kn))) {
                    json_decref(r_out); json_decref(m_out); json_decref(out); return NULL;
                }
            }
            json_t *ef = project_efforts(json_object_get(row, "reasoning_efforts"));
            if (ef && json_object_set_new(r_out, "reasoning_efforts", ef)) {
                json_decref(r_out); json_decref(m_out); json_decref(out); return NULL;
            }
            if (json_array_append_new(m_out, r_out)) {
                json_decref(m_out); json_decref(out); return NULL;
            }
        }
        if (json_object_set_new(out, "models", m_out)) { json_decref(out); return NULL; }
    }

    char *wire = json_dumps(out, JSON_COMPACT);
    json_decref(out);
    return wire;
}

/* ---------- Request-side thin C wrappers ---------- */

json_t *gpt_model(const char *name, const char **err) {
    if (err) *err = NULL;
    uint8_t stack[512];
    const uint8_t *ptr = name ? (const uint8_t *)name : (const uint8_t *)"";
    size_t len = name ? strlen(name) : 0;
    int64_t need = term_gpt_model(ptr, len, stack, sizeof stack);
    if (need <= 0 || (size_t)need > sizeof stack) {
        if (err) *err = "could not encode ChatGPT model";
        return NULL;
    }
    if (stack[0] == '-') {
        if (err) *err = static_gpt_error(stack + 1, (size_t)(need - 1), "invalid ChatGPT model");
        return NULL;
    }
    json_t *res = json_loadb((const char *)(stack + 1), (size_t)(need - 1), JSON_REJECT_DUPLICATES, NULL);
    if (!res && err) *err = "could not encode ChatGPT model";
    return res;
}

json_t *gpt_request(json_t *body, const char **err) {
    if (err) *err = NULL;
    if (!json_is_object(body)) {
        if (err) *err = "Invalid ChatGPT request";
        return NULL;
    }
    char *raw = json_dumps(body, JSON_COMPACT);
    if (!raw) {
        if (err) *err = "Cannot build ChatGPT request";
        return NULL;
    }
    size_t raw_len = strlen(raw);
    size_t cap = raw_len + 4096;
    uint8_t *buf = malloc(cap);
    int64_t need = buf ? term_gpt_request((const uint8_t *)raw, raw_len, buf, cap) : 0;
    if (need > (int64_t)cap) {
        free(buf);
        cap = (size_t)need;
        buf = malloc(cap);
        need = buf ? term_gpt_request((const uint8_t *)raw, raw_len, buf, cap) : 0;
    }
    free(raw);
    if (!buf || need <= 0 || need > (int64_t)cap) {
        free(buf);
        if (err) *err = "Cannot build ChatGPT request";
        return NULL;
    }
    json_t *res = NULL;
    if (buf[0] == '-') {
        if (err) *err = static_gpt_error(buf + 1, (size_t)(need - 1), "Cannot build ChatGPT request");
    } else {
        res = json_loadb((const char *)(buf + 1), (size_t)(need - 1), JSON_REJECT_DUPLICATES, NULL);
        if (!res && err) *err = "Cannot build ChatGPT request";
    }
    free(buf);
    return res;
}

char *gpt_prepare(const uint8_t *body, size_t len) {
    uint32_t scoped = (tool_child_mode() == 4 || sw_proc_workspace_root() != NULL || background_steer_attached()) ? 1u : 0u;
    uint64_t h = ensure_stream();
    uint32_t is_null = body ? 0u : 1u;
    const uint8_t *ptr = body ? body : (const uint8_t *)"";
    size_t cap = (body && len <= GPT_LIMIT) ? (len + 4096) : 64;
    char *wire = malloc(cap + 1);
    if (!wire) return NULL;
    int64_t need = term_gpt_prepare(h, scoped, ptr, body ? len : 0u, is_null, (uint8_t *)wire, cap);
    if (need > (int64_t)cap) {
        free(wire);
        cap = (size_t)need;
        wire = malloc(cap + 1);
        if (!wire) return NULL;
        need = term_gpt_prepare(h, scoped, ptr, body ? len : 0u, is_null, (uint8_t *)wire, cap);
    }
    if (need <= 0 || need > (int64_t)cap) {
        free(wire);
        return NULL;
    }
    wire[need] = '\0';
    return wire;
}

size_t openai_scoped_wire_len(const char *model, json_t *entry) {
    if (!model) return 0;
    char *proj = gpt_project_responses_entry(entry, true);
    if (!proj) return 0;
    size_t n = (size_t)term_openai_scoped_wire_len((const uint8_t *)model, strlen(model),
                                                   (const uint8_t *)proj, strlen(proj));
    free(proj);
    return n;
}

char *provider_responses_request_wire(json_t *body, json_t *entry, uint64_t replay_handle) {
    if (!json_is_object(body)) return NULL;
    char *raw = json_dumps(body, JSON_COMPACT);
    if (!raw) return NULL;
    char *proj = gpt_project_responses_entry(entry, false);
    if (!proj) { free(raw); return NULL; }
    size_t raw_len = strlen(raw), proj_len = strlen(proj);
    size_t cap = raw_len + 4096;
    char *wire = malloc(cap + 1);
    int64_t need = wire ? term_provider_responses_request(
        (const uint8_t *)raw, raw_len, (const uint8_t *)proj, proj_len, replay_handle,
        (uint8_t *)wire, cap) : 0;
    if (need > (int64_t)cap) {
        free(wire);
        cap = (size_t)need;
        wire = malloc(cap + 1);
        need = wire ? term_provider_responses_request(
            (const uint8_t *)raw, raw_len, (const uint8_t *)proj, proj_len, replay_handle,
            (uint8_t *)wire, cap) : 0;
    }
    free(proj);
    free(raw);
    if (!wire || need <= 0 || need > (int64_t)cap) {
        free(wire);
        return NULL;
    }
    wire[need] = '\0';
    return wire;
}

json_t *provider_responses_request(json_t *body, json_t *entry) {
    char *wire = provider_responses_request_wire(body, entry, 0);
    if (!wire) return NULL;
    json_t *res = json_loadb(wire, strlen(wire), JSON_REJECT_DUPLICATES, NULL);
    free(wire);
    return res;
}

char *provider_chat_request_wire(json_t *body, json_t *entry, const char *type) {
    if (!json_is_object(body) || !type) return NULL;
    char *raw = json_dumps(body, JSON_COMPACT);
    if (!raw) return NULL;
    char *proj = gpt_project_chat_entry(entry);
    if (!proj) { free(raw); return NULL; }
    size_t raw_len = strlen(raw), proj_len = strlen(proj), type_len = strlen(type);
    char rewritten[257] = "";
    size_t cap = raw_len + 4096;
    char *wire = malloc(cap + 1);
    int64_t need = wire ? term_provider_chat_request(
        (const uint8_t *)raw, raw_len, (const uint8_t *)proj, proj_len,
        (const uint8_t *)type, type_len, (uint8_t *)rewritten, sizeof rewritten,
        (uint8_t *)wire, cap) : 0;
    if (need > (int64_t)cap) {
        free(wire);
        cap = (size_t)need;
        wire = malloc(cap + 1);
        need = wire ? term_provider_chat_request(
            (const uint8_t *)raw, raw_len, (const uint8_t *)proj, proj_len,
            (const uint8_t *)type, type_len, (uint8_t *)rewritten, sizeof rewritten,
            (uint8_t *)wire, cap) : 0;
    }
    free(proj);
    free(raw);
    // An alias or effort suffix must not reach a model the provider forbids.
    if (!wire || need <= 0 || need > (int64_t)cap ||
        (*rewritten && !provider_allowed(entry, rewritten))) {
        free(wire);
        return NULL;
    }
    wire[need] = '\0';
    return wire;
}

json_t *provider_chat_request(json_t *body, json_t *entry, const char *type) {
    char *wire = provider_chat_request_wire(body, entry, type);
    if (!wire) return NULL;
    json_t *res = json_loadb(wire, strlen(wire), JSON_REJECT_DUPLICATES, NULL);
    free(wire);
    return res;
}

/* ---------- Stream lifecycle, refusal redaction & retry wrappers ---------- */

void gpt_reset(void) {
    if (stream_handle) term_gpt_reset(stream_handle);
}

void gpt_rewind(void) {
    if (stream_handle) term_gpt_rewind(stream_handle);
}

void gpt_fail(const char *message) {
    if (!message) return;
    term_gpt_fail(ensure_stream(), (const uint8_t *)message, strlen(message));
}

void gpt_start_provider(const char *wire) {
    if (!wire) return;
    if (!strcmp(wire, "grok-responses") || !strcmp(wire, "scoped-responses"))
        responses_replay_ensure();
    term_gpt_start_provider(ensure_stream(), (const uint8_t *)wire, strlen(wire));
}

int grok_calls_pending(void) {
    return stream_handle ? (int)term_gpt_grok_calls_pending(stream_handle) : 0;
}

int tool_batch_complete(void) {
    return stream_handle ? (int)term_gpt_tool_batch_complete(stream_handle) : 0;
}

size_t gpt_drain(const char *data, size_t len, unsigned status, uint8_t *out, size_t cap) {
    if (!out || !cap) return 0;
    uint64_t null_len = (!data && len) ? (uint64_t)len : 0u;
    return (size_t)term_gpt_drain(ensure_stream(), responses_replay_active_handle(),
                                  data ? (const uint8_t *)data : NULL, data ? len : 0u,
                                  null_len, (uint32_t)status, out, cap);
}

json_t *gpt_responses_http_refusal(const char *body, size_t len) {
    if (!body || !len || len > GPT_LIMIT) return NULL;
    uint8_t stack[4096];
    uint64_t need = term_gpt_responses_http_refusal((const uint8_t *)body, len, stack, sizeof stack);
    if (!need) return NULL;
    if (need <= sizeof stack) return json_loadb((const char *)stack, (size_t)need, JSON_REJECT_DUPLICATES, NULL);
    uint8_t *buf = malloc((size_t)need);
    if (!buf) return NULL;
    uint64_t got = term_gpt_responses_http_refusal((const uint8_t *)body, len, buf, (size_t)need);
    json_t *refusal = got == need ? json_loadb((const char *)buf, (size_t)got, JSON_REJECT_DUPLICATES, NULL) : NULL;
    free(buf);
    return refusal;
}

// Keep secret redaction on the C side so credentials never cross FFI into Blood.
void gpt_refusal_redact(json_t *refusal, const char *secret) {
    if (!refusal || !secret) return;
    size_t n = strlen(secret);
    const char *text = json_string_value(json_object_get(refusal, "explanation")), *hit;
    if (!n || !text || !strstr(text, secret)) return;
    json_t *parts = json_string("");
    while (parts && (hit = strstr(text, secret))) {
        json_t *next = json_sprintf("%s%.*s[redacted]", json_string_value(parts), (int)(hit - text), text);
        json_decref(parts);
        parts = next;
        text = hit + n;
    }
    json_t *clean = parts ? json_sprintf("%s%s", json_string_value(parts), text) : NULL;
    json_decref(parts);
    json_object_set_new(refusal, "explanation", clean ? clean : json_string(""));
}

bool gpt_note_http_refusal(const char *body, size_t len, const char *message, const char *secret) {
    if (!term_gpt_uses_responses(ensure_stream())) return false;
    json_t *refusal = gpt_responses_http_refusal(body, len);
    if (!refusal) return false;
    gpt_refusal_redact(refusal, secret);
    json_object_set_new(refusal, "error", json_string(message ? message : ""));
    char *wire = json_dumps(refusal, JSON_COMPACT);
    json_decref(refusal);
    if (!wire) return false;
    int32_t ok = term_gpt_set_refusal(ensure_stream(), (const uint8_t *)wire, strlen(wire));
    free(wire);
    return ok != 0;
}

void gpt_http_header(GptHttpHeaders *headers, const char *line, size_t n) {
    if (!headers || !line || !n) return;
    term_gpt_http_header(headers, (const uint8_t *)line, n, (int64_t)time(NULL));
}

bool gpt_retryable_status(unsigned status) {
    return term_gpt_retryable_status((uint32_t)status) != 0;
}

uint64_t gpt_retry_after(const GptHttpHeaders *headers, unsigned status, const char *body, size_t n) {
    if (!headers) return 0;
    return term_gpt_retry_after(headers, (uint32_t)status, body ? (const uint8_t *)body : NULL,
                                body ? n : 0u, (int64_t)time(NULL));
}

uint64_t gpt_retry_backoff(unsigned attempt, unsigned random) {
    return term_gpt_retry_backoff((uint32_t)attempt, (uint32_t)random);
}

void gpt_duration(char *out, size_t cap, uint64_t ms) {
    if (!out || !cap) return;
    term_gpt_duration(ms, (uint8_t *)out, cap);
}

void gpt_status_message(char *out, size_t cap, unsigned status, const GptHttpHeaders *headers,
                        const char *body, size_t n) {
    if (!out || !cap || !headers) return;
    term_gpt_status_message((uint32_t)status, headers, body ? (const uint8_t *)body : NULL,
                            body ? n : 0u, (int64_t)time(NULL), (uint8_t *)out, cap);
}
