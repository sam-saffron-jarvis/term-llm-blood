#define _GNU_SOURCE
#include "internal/search/search.h"
#include "internal/codemode/code.h"
#include "internal/mcp/mcp.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

char *search_exa_mcp(const char *path, const char *tool, json_t *args, const char **err) {
    char *raw = search_setting(path,"exa_mcp","url");
    char *url = raw ? mp_expand(raw,err) : NULL;
    free(raw);
    if (!url) return search_error(err,"search.exa_mcp.url: cannot resolve endpoint");
    search_trim(url);
    const char *endpoint = *url ? url : SEARCH_EXA_MCP_URL;
    raw = search_setting(path,"exa_mcp","api_key");
    const char *env = !strcmp(endpoint,SEARCH_EXA_MCP_URL) ? getenv("EXA_API_KEY") : NULL;
    if (!raw) { free(url); return search_error(err,"search.exa_mcp.api_key: cannot read credential"); }
    search_trim(raw);
    // The existing MCP client expands configured headers once, enforces
    // HTTPS except on loopback, and never follows credentialed redirects.
    const char *key = *raw ? raw : env && *env ? "${EXA_API_KEY}" : "";
    json_t *config = *key ? json_pack("{s:s,s:{s:s}}","url",endpoint,"headers","x-api-key",key) :
                          json_pack("{s:s}","url",endpoint);
    free(url);
    free(raw);
    if (!config) return search_error(err,"cannot allocate Exa MCP configuration");
    Mp client = {.config=config,.http=true,.rd=-1,.wr=-1};
    uint64_t end = mp_now() + 30000;
    uint64_t scope = cm_local_deadline_ms();
    if (scope && scope < end) end = scope;
    char *text = NULL;
    if (mp_init(&client,end,err) == 0) {
        json_t *params = json_pack("{s:s,s:O}","name",tool,"arguments",args);
        json_t *reply = params ? mp_rpc(&client,"tools/call",params,false,end,err) : NULL;
        if (reply) {
            // Exa concatenates the text of content items without separators.
            json_t *items = json_object_get(reply,"content"), *item;
            size_t i, len = 0;
            FILE *out = open_memstream(&text,&len);
            if (out) {
                json_array_foreach(items,i,item) {
                    if (!strcmp(search_text(item,"type"),"text")) fputs(search_text(item,"text"),out);
                    else {
                        char *encoded = json_dumps(item,JSON_COMPACT|JSON_ENCODE_ANY);
                        if (encoded) fputs(encoded,out);
                        free(encoded);
                    }
                }
                if (fclose(out) != 0) { free(text); text = NULL; }
                if (text && json_is_true(json_object_get(reply,"isError"))) {
                    search_error(err,"exa mcp %s returned error: %s",tool,text);
                    free(text);
                    text = NULL;
                }
            }
            json_decref(reply);
        } else {
            char *detail = strdup(*err ? *err : "unknown error");
            search_error(err,"call exa mcp %s: %s",tool,detail ? detail : "unknown error");
            free(detail);
        }
        json_decref(params);
    } else {
        char *detail = strdup(*err ? *err : "unknown error");
        search_error(err,"connect to exa mcp: %s",detail ? detail : "unknown error");
        free(detail);
    }
    free(client.pending);
    free(client.session);
    json_decref(config);
    return text;
}
