#include "internal/llm/providers/responses/responses.h"

#include <string.h>

static bool equals(json_t *value, const char *literal) {
    const char *text = json_string_value(value);
    size_t len = strlen(literal);
    return text && json_string_length(value) == len && memcmp(text, literal, len) == 0;
}

const char *gpt_failure(json_t *event) {
    json_t *response = json_object_get(event, "response");
    json_t *type = json_object_get(event, "type");
    json_t *status = json_object_get(response, "status");
    if (equals(type, "response.incomplete") || equals(status, "incomplete")) {
        json_t *details = json_object_get(response, "incomplete_details");
        json_t *reason = json_object_get(details, "reason");
        if (equals(reason, "max_output_tokens"))
            return "ChatGPT response reached the output limit.";
        if (equals(reason, "content_filter"))
            return "ChatGPT response stopped due to content filtering.";
        return "ChatGPT response was incomplete.";
    }

    // Responses emits a top-level code for an SSE error, or a nested error
    // object for a failed response or a JSON error envelope.
    json_t *code = json_object_get(json_object_get(response, "error"), "code");
    if (!json_is_string(code)) code = json_object_get(json_object_get(event, "error"), "code");
    if (!json_is_string(code)) code = json_object_get(event, "code");
    if (equals(code, "rate_limit_exceeded"))
        return "ChatGPT rate limited the request. Wait for the limit to reset.";
    if (equals(code, "insufficient_quota"))
        return "ChatGPT quota exhausted. Check the delegated account limits.";
    if (equals(code, "context_length_exceeded"))
        return "ChatGPT context limit exceeded. Shorten the request or start a new conversation.";
    if (equals(code, "server_error"))
        return "ChatGPT reported a server error. Check proxy and upstream health.";
    return "ChatGPT response failed.";
}

const char *gpt_http_error(unsigned status) {
    switch (status) {
    case 400: return "ChatGPT request rejected (HTTP 400). Check the model and request options.";
    case 401: return "ChatGPT authentication failed (HTTP 401). Check the delegated proxy credentials.";
    case 403: return "ChatGPT access denied (HTTP 403). Check delegated account access.";
    case 404: return "ChatGPT endpoint not found (HTTP 404). Check the configured proxy URL.";
    case 408: return "ChatGPT request timed out (HTTP 408). Check proxy and upstream health.";
    case 413: return "ChatGPT request too large (HTTP 413). Shorten the request.";
    case 422: return "ChatGPT request rejected (HTTP 422). Check the model and request options.";
    case 429: return "ChatGPT rate limited the request (HTTP 429). Check proxy or account limits.";
    case 500: return "ChatGPT server error (HTTP 500). Check proxy and upstream health.";
    case 502: return "ChatGPT proxy received a bad gateway response (HTTP 502). Check proxy and upstream health.";
    case 503: return "ChatGPT service unavailable (HTTP 503). Check proxy and upstream health.";
    case 504: return "ChatGPT gateway timed out (HTTP 504). Check proxy and upstream health.";
    default:
        if (status >= 500 && status < 600)
            return "ChatGPT server error. Check proxy and upstream health.";
        if (status >= 400 && status < 500)
            return "ChatGPT request rejected. Check the delegated proxy configuration.";
        return "Unexpected ChatGPT HTTP response. Check the configured proxy URL.";
    }
}
