#pragma once
#include <curl/curl.h>
#include <jansson.h>
#include <stdbool.h>

#define SEARCH_EXA_MCP_URL "https://mcp.exa.ai/mcp"
#define SEARCH_READER_LIMIT 50000

struct search_response {
    char *body;
    size_t size;
    long status;
    bool stopped;
};

bool search_open(const char *path);
void search_close(void);
char *search_options(const char *path, const char *provider, const char **err);
char *search_setting(const char *path, const char *group, const char *key);
char *search_root(const char *raw, const char *fallback, const char **err);
char *search_error(const char **err, const char *format, ...);
char *search_trim(char *value);
const char *search_text(json_t *obj, const char *key);
CURLcode search_http(CURL *curl, const char *url, const char *payload,
                     struct curl_slist *headers, unsigned seconds,
                     bool redirects, size_t cap, size_t error_cap, struct search_response *out);
char *search_exa_mcp(const char *path, const char *tool, json_t *args, const char **err);
char *search_reader_text(const char *body, size_t size, bool stopped);

char *tool_web_search(json_t *args, const char **err);
char *tool_read_url(json_t *args, const char **err);
