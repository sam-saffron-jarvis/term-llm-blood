#include <curl/curl.h>
#include <string.h>

// Catalog protocol headers from the pinned Go providers, not credentials.
static const char *const chatgpt[] = {
    "Originator: term-llm",
    NULL,
};
static const char *const grok[] = {
    "X-XAI-Token-Auth: xai-grok-cli",
    "X-Grok-Client-Version: 1.0.13",
    "X-Grok-Client-Mode: headless",
    "User-Agent: term-llm",
    NULL,
};
static const char *const copilot[] = {
    "Content-Type: application/json",
    "User-Agent: GitHubCopilotChat/0.35.0",
    "Copilot-Integration-Id: vscode-chat",
    "Editor-Version: vscode/1.107.0",
    "Editor-Plugin-Version: copilot-chat/0.35.0",
    "Openai-Intent: conversation-panel",
    "X-Github-Api-Version: 2026-08-01",
    NULL,
};

int delegated_client_headers(const char *type, struct curl_slist **out) {
    if (!type || !out) return -1;
    const char *const *lines;
    if (!strcmp(type, "chatgpt")) lines = chatgpt;
    else if (!strcmp(type, "grok")) lines = grok;
    else if (!strcmp(type, "copilot")) lines = copilot;
    else return 0;

    struct curl_slist *pending = NULL;
    for (; *lines; ++lines) {
        struct curl_slist *next = curl_slist_append(pending, *lines);
        if (!next) {
            curl_slist_free_all(pending);
            return -1;
        }
        pending = next;
    }
    // Preserve the caller's list on failure and add the complete profile on success.
    while (*out) out = &(*out)->next;
    *out = pending;
    return 0;
}
