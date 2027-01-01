#define _GNU_SOURCE
#include "internal/search/search.h"
#include "internal/mcp/mcp.h"
#include "internal/tools/local_tools.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const struct provider {
    const char *name, *root, *key_env, *header;
    int limit;
    bool optional_key;
} providers[] = {
    {"exa", "https://api.exa.ai", "EXA_API_KEY", "x-api-key: ", 100},
    {"perplexity", "https://api.perplexity.ai", "PERPLEXITY_API_KEY", "Authorization: Bearer ", 20},
    {"parallel", "https://api.parallel.ai/v1", "PARALLEL_API_KEY", "x-api-key: ", 20},
    {"tavily", "https://api.tavily.com", "TAVILY_API_KEY", "Authorization: Bearer ", 20},
    {"brave", "https://api.search.brave.com/res/v1", "BRAVE_API_KEY", "X-Subscription-Token: ", 20},
    {"google", "https://www.googleapis.com/customsearch/v1", "GOOGLE_SEARCH_API_KEY", NULL, 10},
    {"youcom", "https://api.you.com/v1", "YDC_API_KEY", "X-API-Key: ", 20, true},
    {"keenable", "https://api.keenable.ai/v1", "KEENABLE_API_KEY", "X-API-Key: ", 20, true},
    {"sofya", "https://sofya.co/v1", "SOFYA_API_KEY", "Authorization: Bearer ", 20},
    {"specstream", "https://api.specstream.ai/v1", "SPECSTREAM_API_KEY", "Authorization: Bearer ", 20},
    {"duckduckgo", "https://lite.duckduckgo.com", NULL, NULL, 0, true},
};

static const struct provider *find_provider(const char *name) {
    for (size_t i = 0; i < sizeof(providers)/sizeof(providers[0]); ++i)
        if (!strcmp(name,providers[i].name)) return providers+i;
    return NULL;
}

static char *credential(const char *raw, const char *env, const char **err) {
    const char *fallback = env ? getenv(env) : NULL;
    char *result = *raw ? mp_expand(raw,err) : strdup(fallback ? fallback : "");
    return result ? search_trim(result) : NULL;
}

static bool header(struct curl_slist **headers, const char *base, const char *value) {
    if (strpbrk(value,"\r\n")) return false;
    char *text;
    if (asprintf(&text,"%s%s",base,value) < 0) return false;
    struct curl_slist *next = curl_slist_append(*headers,text);
    free(text);
    if (!next) return false;
    *headers = next;
    return true;
}

static void emit(FILE *out, const char *title, const char *url, const char *snippet, bool *printed) {
    if (!*title || !*url) return;
    fprintf(out,"%s- [%s](%s)",*printed ? "\n" : "",title,url);
    if (*snippet) fprintf(out," - %s",snippet);
    *printed = true;
}

static char *join(json_t *items, const char *sep) {
    if (!json_array_size(items)) return NULL;
    char *text = NULL;
    size_t size = 0, i;
    json_t *item;
    FILE *out = open_memstream(&text,&size);
    if (!out) return NULL;
    json_array_foreach(items,i,item) {
        if (i) fputs(sep,out);
        const char *value = json_string_value(item);
        if (value) fputs(value,out);
    }
    if (fclose(out) != 0) { free(text); text = NULL; }
    return text;
}

static char *format_exa(char *content, long long max) {
    char *result = NULL;
    size_t size = 0;
    FILE *out = open_memstream(&result,&size);
    if (!out) return NULL;
    bool printed = false;
    for (char *block = content; block && max > 0;) {
        char *next = strstr(block,"\n---");
        if (next) { *next = 0; next += 4; }
        const char *title = "", *url = "";
        char *snippet = NULL;
        size_t len = 0;
        FILE *highlights = open_memstream(&snippet,&len);
        bool highlighted = false, added = false;
        for (char *line; (line = strsep(&block,"\n"));) {
            search_trim(line);
            if (!strncmp(line,"Title:",6)) { title = search_trim(line+6); highlighted = false; }
            else if (!strncmp(line,"URL:",4)) { url = search_trim(line+4); highlighted = false; }
            else if (!strncmp(line,"Highlights:",11)) highlighted = true;
            else if (highlighted && highlights && *line && strncmp(line,"Published:",10) && strncmp(line,"Author:",7)) {
                fprintf(highlights,"%s%s",added ? " " : "",line);
                added = true;
            }
        }
        if (highlights && fclose(highlights) != 0) { free(snippet); snippet = NULL; }
        if (snippet) {
            unsigned runes = 0;
            for (char *p = snippet; *p; ++p) {
                if (((unsigned char)*p & 0xc0) == 0x80) continue;
                if (runes++ == 500) {
                    size_t at = (size_t)(p-snippet);
                    char *next_snippet = realloc(snippet, at + 4);
                    if (next_snippet) { snippet = next_snippet; memcpy(snippet+at,"...",4); }
                    else *p = 0;
                    break;
                }
            }
        }
        if (*title && *url) { emit(out,title,url,snippet ? snippet : "",&printed); --max; }
        free(snippet);
        block = next;
    }
    if (!printed) fputs("No results found.",out);
    if (fclose(out) != 0) { free(result); result = NULL; }
    return result;
}

static char *format_json(json_t *doc, const char *name, long long max) {
    typedef const char *field;
    json_t *items = json_object_get(doc,"results"), *extra = NULL;
    field link = "url", snippet = "snippet", list = NULL, separator = " ";
    bool skip_url = false, cap_results = false;
    if (!strcmp(name,"exa")) { snippet = "text"; list = "highlights"; }
    else if (!strcmp(name,"parallel")) { list = "excerpts"; separator = "\n\n"; }
    else if (!strcmp(name,"tavily")) snippet = "content";
    else if (!strcmp(name,"brave")) { items = json_object_get(json_object_get(doc,"web"),"results"); snippet = "description"; }
    else if (!strcmp(name,"google")) { items = json_object_get(doc,"items"); link = "link"; }
    else if (!strcmp(name,"sofya")) { snippet = "description"; skip_url = cap_results = true; }
    else if (!strcmp(name,"keenable")) skip_url = true;
    else if (!strcmp(name,"youcom")) {
        extra = json_object_get(items,"news"); items = json_object_get(items,"web");
        snippet = "description"; list = "snippets"; separator = "\n\n"; skip_url = cap_results = true;
    } else if (!strcmp(name,"specstream")) {
        items = json_object_get(json_object_get(doc,"data"),"sources"); list = "highlights"; separator = "\n"; skip_url = cap_results = true;
    }
    char *result = NULL;
    size_t length = 0;
    FILE *out = open_memstream(&result,&length);
    if (!out) return NULL;
    bool printed = false, any = false;
    for (int group = 0; group < 2; ++group, items = extra) {
        size_t i; json_t *item;
        json_array_foreach(items,i,item) {
            const char *url = search_text(item,link), *text = search_text(item,snippet);
            if (skip_url && !*url) continue;
            if (cap_results && max-- <= 0) break;
            any = true;
            char *joined = list && (strcmp(name,"youcom") || !*text) ? join(json_object_get(item,list),separator) : NULL;
            char clip[204];
            if (joined && *joined) text = joined;
            else if (!strcmp(name,"sofya") && !*text) text = search_text(item,"content");
            else if (!strcmp(name,"exa") && strlen(text) > 200) {
                size_t end = 200;
                while (((unsigned char)text[end] & 0xc0) == 0x80) --end;
                memcpy(clip,text,end); memcpy(clip+end,"...",4); text = clip;
            }
            emit(out,search_text(item,"title"),url,text,&printed);
            free(joined);
        }
    }
    if (!any) fputs("No results found.",out);
    if (fclose(out) != 0) { free(result); result = NULL; }
    return result;
}

static char *query_escape(CURL *curl, const char *text) {
    char *value = curl_easy_escape(curl,text,0);
    if (!value) return NULL;
    char *out = value;
    for (const char *p = value; *p;) {
        if (!strncmp(p,"%20",3)) { *out++ = '+'; p += 3; }
        else *out++ = *p++;
    }
    *out = 0;
    return value;
}

static char *request_url(CURL *curl, const char *root, const char *name, const char *key, const char *cx,
                         const char *query, int max, json_t **body) {
    char *url = NULL;
    const char *path = "/search";
    if (!strcmp(name,"brave") || !strcmp(name,"google") || !strcmp(name,"specstream") ||
        !strcmp(name,"duckduckgo") || (!strcmp(name,"youcom") && !*key)) {
        char *q = query_escape(curl,query);
        if (!q) return NULL;
        if (!strcmp(name,"brave")) {
            if (asprintf(&url,"%s/web/search?count=%d&q=%s",root,max,q) < 0) url = NULL;
        } else if (!strcmp(name,"specstream")) {
            if (asprintf(&url,"%s/web-search?num=%d&q=%s&speed=fast",root,max,q) < 0) url = NULL;
        } else if (!strcmp(name,"google")) {
            char *encoded_key = query_escape(curl,key), *encoded_cx = query_escape(curl,cx);
            if (encoded_key && encoded_cx && asprintf(&url,"%s?cx=%s&key=%s&num=%d&q=%s",root,encoded_cx,encoded_key,max,q) < 0) url = NULL;
            curl_free(encoded_key); curl_free(encoded_cx);
        } else if (!strcmp(name,"youcom")) {
            if (asprintf(&url,"%s/agents/search?count=%d&query=%s",root,max,q) < 0) url = NULL;
        } else if (asprintf(&url,"%s/lite/?q=%s",root,q) < 0) url = NULL;
        curl_free(q);
        return url;
    }
    if (!strcmp(name,"parallel")) *body = json_pack("{s:[s],s:s,s:{s:i}}","search_queries",query,"mode","basic","advanced_settings","max_results",max);
    else if (!strcmp(name,"exa")) *body = json_pack("{s:s,s:i,s:s}","query",query,"numResults",max,"type","auto");
    else if (!strcmp(name,"tavily")) *body = json_pack("{s:s,s:s,s:i,s:s,s:b}","query",query,"search_depth","basic","max_results",max,"topic","general","include_answer",false);
    else if (!strcmp(name,"sofya")) *body = json_pack("{s:s,s:s,s:i}","query",query,"search_depth","snippets","max_results",max);
    else if (!strcmp(name,"youcom")) *body = json_pack("{s:s,s:i}","query",query,"count",max);
    else *body = json_pack("{s:s,s:i}","query",query,"max_results",max);
    if (!strcmp(name,"keenable") && !*key) path = "/search/public";
    if (*body && asprintf(&url,"%s%s",root,path) < 0) url = NULL;
    return url;
}

char *search_duckduckgo(char *html, long long max);

char *tool_web_search(json_t *args, const char **err) {
    const char *query = search_text(args,"query");
    char *trimmed = strdup(query);
    if (!trimmed) return search_error(err,"out of memory");
    if (!*search_trim(trimmed)) { free(trimmed); return search_error(err,"empty query"); }
    long long max = json_integer_value(json_object_get(args,"max_results"));
    if (max <= 0) max = 20;
    char *name = search_setting(tool_config,NULL,"provider"), *result = NULL;
    if (!name) { free(trimmed); return search_error(err,"Invalid search configuration"); }
    if (!*name || !strcmp(name,"exa_mcp")) {
        json_t *params = json_pack("{s:s,s:i}","query",trimmed,"numResults",max > 20 ? 20 : (int)max);
        char *content = search_exa_mcp(tool_config,"web_search_exa",params,err);
        if (content) { result = format_exa(content,max); free(content); }
        json_decref(params);
        goto done;
    }
    const struct provider *p = find_provider(name);
    if (!p) p = find_provider("duckduckgo");
    char *raw = search_setting(tool_config,p->name,"base_url");
    char *raw_key = p->key_env ? search_setting(tool_config,p->name,"api_key") : strdup("");
    char *raw_cx = !strcmp(p->name,"google") ? search_setting(tool_config,"google","cx") : strdup("");
    char *key = NULL, *cx = NULL, *root = NULL;
    if (!raw || !raw_key || !raw_cx) { *err = "Invalid search configuration"; goto settings_done; }
    search_trim(raw); search_trim(raw_key); search_trim(raw_cx);
    bool missing = (!p->optional_key && !*raw_key && !(getenv(p->key_env) && *getenv(p->key_env))) ||
        (!strcmp(p->name,"google") && !*raw_cx && !(getenv("GOOGLE_SEARCH_CX") && *getenv("GOOGLE_SEARCH_CX")));
    if (missing && !*raw) {
        p = find_provider("duckduckgo");
        free(raw); raw = search_setting(tool_config,p->name,"base_url");
        key = strdup(""); cx = strdup("");
    } else {
        key = credential(raw_key,p->key_env,err);
        cx = credential(raw_cx,!strcmp(p->name,"google") ? "GOOGLE_SEARCH_CX" : NULL,err);
    }
    if (!key || !cx) goto settings_done;
    const char *fallback = !strcmp(p->name,"youcom") && *key ? "https://ydc-index.io/v1" : p->root;
    root = search_root(raw,fallback,err);
    if (!root) {
        char *detail = strdup(*err ? *err : "invalid endpoint");
        search_error(err,"search.%s.base_url: %s",p->name,detail ? detail : "invalid endpoint");
        free(detail);
        goto settings_done;
    }
    if (!p->optional_key && !*key) { search_error(err,"%s search requires %s",p->name,p->key_env); goto settings_done; }
    if (!strcmp(p->name,"google") && !*cx) { *err = "google search requires GOOGLE_SEARCH_CX (Custom Search Engine ID)"; goto settings_done; }
    if (p->limit && max > p->limit) max = p->limit;
    if (!strcmp(p->name,"youcom") || !strcmp(p->name,"parallel")) query = trimmed;
    CURL *curl = curl_easy_init();
    json_t *body = NULL;
    struct curl_slist *headers = NULL;
    struct search_response response = {0};
    char *url = curl ? request_url(curl,root,p->name,key,cx,query,max > 100 ? 100 : (int)max,&body) : NULL;
    char *payload = body ? json_dumps(body,JSON_COMPACT) : NULL;
    if (!url || (body && !payload) || (body && !header(&headers,"Content-Type: ","application/json")) ||
        (p->header && *key && !header(&headers,p->header,key)) ||
        ((!strcmp(p->name,"brave") || !strcmp(p->name,"youcom") || !strcmp(p->name,"parallel") || !strcmp(p->name,"specstream")) &&
         !header(&headers,"Accept: ","application/json")) ||
        (!strcmp(p->name,"duckduckgo") && !header(&headers,"User-Agent: ","term-llm")) ||
        (!strcmp(p->name,"keenable") && !*key && !header(&headers,"X-Keenable-Title: ","term-llm")) ||
        (!strcmp(p->name,"youcom") && !header(&headers,"User-Agent: ","term-llm youdotcom-integration/samsaffron-term-llm"))) {
        *err = "create request: invalid search endpoint or credentials";
    } else {
        CURLcode code = search_http(curl,url,payload,headers,30,!*key,2u<<20,8u<<10,&response);
        if (response.status && response.status != 200 && (!code || response.stopped)) {
            const char *message = response.body ? search_trim(response.body) : "";
            const char *label = !strcmp(p->name,"youcom") ? "you.com" : p->name;
            json_t *diagnostic = json_loads(message,0,NULL);
            const char *api_error = search_text(json_object_get(diagnostic,"error"),"message");
            const char *ref = search_text(json_object_get(diagnostic,"error"),"ref_id");
            if ((!strcmp(p->name,"google") || !strcmp(p->name,"parallel")) && *api_error) message = api_error;
            if (!strcmp(p->name,"parallel") && *api_error && *ref)
                search_error(err,"parallel http %ld: %s (ref_id: %s)",response.status,message,ref);
            else if (response.status == 429 && !*key && !strcmp(p->name,"keenable"))
                search_error(err,"keenable http 429: %s (set KEENABLE_API_KEY to remove the keyless hourly limit)",message);
            else if (response.status == 429 && !*key && !strcmp(p->name,"youcom"))
                search_error(err,"you.com http 429: %s (keyless daily limit reached; set YDC_API_KEY for higher limits)",message);
            else search_error(err,"%s http %ld: %s",label,response.status,message);
            json_decref(diagnostic);
        } else if (response.stopped) *err = "read response: response exceeds 2097152 bytes";
        else if (code) search_error(err,"execute request: %s",curl_easy_strerror(code));
        else if (!strcmp(p->name,"duckduckgo")) result = search_duckduckgo(response.body,max);
        else {
            json_t *parsed = json_loadb(response.body ? response.body : "",response.size,0,NULL);
            if (!json_is_object(parsed)) *err = "parse response: invalid search response";
            else if (!strcmp(p->name,"google") && json_is_object(json_object_get(parsed,"error"))) {
                json_t *error = json_object_get(parsed,"error");
                search_error(err,"google search error %lld: %s",(long long)json_integer_value(json_object_get(error,"code")),search_text(error,"message"));
            } else result = format_json(parsed,p->name,max);
            json_decref(parsed);
        }
    }
    free(response.body);
    free(payload);
    free(url);
    json_decref(body);
    curl_slist_free_all(headers);
    curl_easy_cleanup(curl);
settings_done:
    free(raw); free(raw_key); free(raw_cx); free(key); free(cx); free(root);
done:
    free(name); free(trimmed);
    if (!result && !*err) *err = "cannot allocate search result";
    return result;
}
