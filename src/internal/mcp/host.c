#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/mcp/mcp.h"
#include "internal/codemode/bridge_rpc.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// Only the foreground CLI owns this table. Exact catalogue lookup, never
// splitting a model-supplied tool name to decide which server to launch.
static Mp peers[MP_MAX];
static json_t *servers, *catalog, *routes;
static unsigned timeout=30000;
static char *policy_path;
uint64_t mp_now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return (uint64_t)t.tv_sec*1000+t.tv_nsec/1000000;
}
static void close_peer(size_t i) {
    Mp *s = &peers[i];
    if (!s->name[0]) return;
    if (!s->http && s->pid > 0) mp_stdio_close(s);
    json_decref(s->config); json_decref(s->init_result); json_decref(s->raw_tools);
    free(s->session);
    memset(s, 0, sizeof *s);
}

uint64_t term_mcp_close(void) {
    for (size_t i = 0; i < MP_MAX; ++i) close_peer(i);
    json_decref(servers);json_decref(catalog);json_decref(routes);
    servers=catalog=routes=NULL;
    free(policy_path);policy_path=NULL;
    return 0;
}
static bool name_ok(const char *s) {
    return s && *s && strlen(s)<=64 && strspn(s,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-. ")==strlen(s) && !strchr(s,' ');
}
static const char *getstr(json_t *o,const char *field) {
    return json_string_value(json_object_get(o,field));
}
static size_t peer_index(const char *name) {
    for (size_t i = 0; i < MP_MAX; ++i)
        if (peers[i].name[0] && !strcmp(peers[i].name, name)) return i;
    return MP_MAX;
}

// Remove only this peer's schemas and bindings. Occupied slots never move,
// so a failed launch or a stop cannot rebind another server's tool names.
static void disconnect_peer(size_t idx) {
    for (size_t i = json_array_size(catalog); i > 0; --i) {
        json_t *tool = json_array_get(catalog, i - 1);
        const char *name = getstr(json_object_get(tool, "function"), "name");
        json_t *link = json_object_get(routes, name);
        if (link && json_integer_value(json_array_get(link, 0)) == (json_int_t)idx)
            json_array_remove(catalog, i - 1);
    }
    const char *key;
    json_t *value;
    void *next;
    json_object_foreach_safe(routes, next, key, value) {
        if (json_integer_value(json_array_get(value, 0)) == (json_int_t)idx)
            json_object_del(routes, key);
    }
    close_peer(idx);
}

static bool save_tools; // the mcp info and run commands save the tool list
static int connect_peer(const char *name, json_t *cfg, const char *path, const char **err) {
    if (!name_ok(name) || !json_is_object(cfg)) { *err = "MCP server not found"; return -1; }
    if (peer_index(name) != MP_MAX) return 0;
    size_t idx = 0;
    while (idx < MP_MAX && peers[idx].name[0]) ++idx;
    if (idx == MP_MAX) { *err = "Too many MCP servers"; return -1; }
    if(mp_policy(path,name,err)) {
        static char denial[128];
        snprintf(denial,sizeof denial,"MCP server '%s' denied by access policy",name);
        *err=denial;return -1;
    }
    const char *type=getstr(cfg,"type"),*url=getstr(cfg,"url"),*cmd=getstr(cfg,"command");
    if((!url==!cmd) || (type && *type && strcmp(type,url?"http":"stdio")) || (url && !*url) || (cmd && !*cmd)) {
        *err="Unsupported MCP transport or ambiguous server settings";return -1;
    }
    if(json_object_get(cfg,"oauth") && !json_is_true(json_object_get(json_object_get(cfg,"oauth"),"disabled"))) {
        *err="MCP OAuth is not implemented";return -1;
    }
    if(mp_cancelled()) {*err="MCP interrupted";return -1;}
    Mp *s=&peers[idx];s->rd=s->wr=-1;s->http=url!=NULL;s->config=json_incref(cfg);strcpy(s->name,name);
    uint64_t end=mp_now()+timeout;
    json_t *raw = NULL, *tools = NULL;
    int rv = -1;
    if (!s->http && mp_stdio_start(s, err)) goto done;
    if (mp_init(s, end, err)) goto done;
    raw = mp_tools(s, end, err);
    if (!raw) goto done;
    tools = mp_catalog(name, raw, err);
    if(!tools)goto done;
    if(json_array_size(tools)!=json_array_size(raw) || json_array_size(catalog)+json_array_size(tools)>256) {
        *err="Unsupported MCP tool catalogue size";goto done;
    }
    size_t i;json_t *tool;
    json_array_foreach(tools,i,tool) {
        const char *full=getstr(json_object_get(tool,"function"),"name");
        const char *original=getstr(json_array_get(raw,i),"name");
        json_t *output = json_object_get(json_array_get(raw, i), "outputSchema");
        if (!json_is_object(output)) output = json_null();
        if(!full || !original || json_object_get(routes,full) || json_object_set_new(routes,full,json_pack("[isO]",(int)idx,original,output)) || json_array_append(catalog,tool)) {
            *err="Ambiguous MCP tool catalogue";goto done;
        }
    }
    char *wire = json_dumps(catalog, JSON_COMPACT);
    if (!wire || strlen(wire) >= 2 * MP_CAP) {
        free(wire);
        *err = "MCP tool catalogue exceeds size limit";
        goto done;
    }
    free(wire);
    if (save_tools) mp_cache_tools(name, raw);
    s->raw_tools = raw; raw = NULL; rv = 0;
done:
    json_decref(tools);
    json_decref(raw);
    if (rv) disconnect_peer(idx);
    return rv;
}
static json_t *script_route(const char *name, const char **err) {
    json_t *link = name && cm_rpc_name(name, strlen(name)) ? json_object_get(routes, name) : NULL;
    if (!link || !policy_path) {
        *err = "permission_denied: MCP tool not in the live catalogue";
        return NULL;
    }
    Mp *peer = &peers[json_integer_value(json_array_get(link, 0))];
    if (mp_policy(policy_path, peer->name, err)) {
        *err = "permission_denied: MCP server denied by live access policy";
        return NULL;
    }
    return link;
}

static json_t *invoke_raw(const char *name, json_t *args, bool script, const char **err) {
    json_t *link = script ? script_route(name, err) : (name ? json_object_get(routes, name) : NULL);
    if (!link || !json_is_object(args)) {
        if (!*err) *err = "Unknown MCP tool or invalid arguments";
        return NULL;
    }
    uint64_t now = mp_now(), end = now + timeout;
    if (script) {
        uint64_t deadline = cm_local_deadline_ms();
        if (!deadline || !now || now >= deadline || cm_local_stop() || mp_cancelled()) {
            *err = "cancelled: MCP script scope expired";
            return NULL;
        }
        if (deadline < end) end = deadline;
    }
    Mp *peer = &peers[json_integer_value(json_array_get(link, 0))];
    json_t *params = json_pack("{s:O,s:O}", "name", json_array_get(link, 1), "arguments", args);
    if (!params) return NULL;
    json_t *result = mp_rpc(peer, "tools/call", params, false, end, err);
    json_decref(params);
    if (script && !result) *err = "outcome_unknown: MCP RPC failed after dispatch; check effects before retrying";
    return result;
}

static char *invoke(const char *name, json_t *args, const char **err) {
    json_t *result = invoke_raw(name, args, false, err);
    if (!result) return NULL;
    bool failed = false;
    char *out = mp_result(result, &failed, err);
    json_decref(result);
    if (failed) { free(out); *err = "MCP tool reported an error"; return NULL; }
    return out;
}

static char *invoke_script(const char *name, json_t *args, const char **err) {
    json_t *result = invoke_raw(name, args, true, err);
    if (!result) return NULL;
    char *out = NULL;
    json_t *wire = NULL;
    *err = "result_limit: invalid MCP programmatic result; action completed";
    if (!json_is_object(result)) goto done;
    json_t *content = json_object_get(result, "content");
    json_t *structured = json_object_get(result, "structuredContent");
    json_t *failed = json_object_get(result, "isError");
    if ((content && !json_is_array(content)) || (failed && !json_is_boolean(failed))) goto done;
    wire = json_object();
    if (!wire ||
        (content ? json_object_set(wire, "content", content) : json_object_set_new(wire, "content", json_array())) < 0 ||
        (structured && !json_is_null(structured) && json_object_set(wire, "structuredContent", structured) < 0) ||
        (json_is_true(failed) && json_object_set_new(wire, "isError", json_true()) < 0)) goto done;
    out = json_dumps(wire, JSON_COMPACT | JSON_SORT_KEYS);
    if (out) {
        json_t *bounded = cm_rpc_host_reply(out, strlen(out), false);
        if (!bounded) {
            free(out);
            out = NULL;
            *err = "result_limit: MCP script result has unsupported content or exceeds bridge limits; action completed";
        }
        json_decref(bounded);
    }
done:
    json_decref(wire);
    json_decref(result);
    return out;
}
static char *names(bool connected) {
    char *out=NULL;size_t len=0;
    FILE *fp=open_memstream(&out,&len); if(!fp)return NULL;
    if(connected){
        for(size_t i=0;i<MP_MAX;i++) if(peers[i].name[0]) fprintf(fp,"%s (%s)\n",peers[i].name,peers[i].http?"http":"stdio");
        const char *key;json_t *value;
        json_object_foreach(routes,key,value)fprintf(fp,"  %s\n",key);
    }else{
        const char *key;json_t *cfg;
        json_object_foreach(servers,key,cfg)if(name_ok(key))fprintf(fp,"%s (%s)\n",key,getstr(cfg,"url")?"http":"stdio");
    }
    fflush(fp);
    if(!len)fputs("No MCP servers\n",fp);
    fclose(fp);return out;
}
static char *direct(json_t *argv,const char *path,const char **err) {
    const char *op=json_string_value(json_array_get(argv,0)),*name=json_string_value(json_array_get(argv,1));
    if(!op)return NULL;
    if(!strcmp(op,"list"))return names(false);
    save_tools=!strcmp(op,"info")||!strcmp(op,"run");
    if(!strcmp(op,"info")) {
        if(connect_peer(name,json_object_get(servers,name),path,err))return NULL;
        char *info=NULL;size_t len=0;
        FILE *f=open_memstream(&info,&len); if(!f)return NULL;
        fprintf(f,"MCP server '%s': %s\nAvailable tools (%zu):\n",name,peers[0].http?"http":"stdio",json_object_size(routes));
        const char *key;json_t *link;
        json_object_foreach(routes,key,link)fprintf(f,"  - %s (%s)\n",json_string_value(json_array_get(link,1)),key);
        fclose(f);return info;
    }
    if(strcmp(op,"run") || !name)return NULL;
    json_t *tail=json_array();
    for(size_t i=2;i<json_array_size(argv);i++)json_array_append(tail,json_array_get(argv,i));
    json_t *calls=mp_parse_run(tail,err);json_decref(tail);
    if(!calls)return NULL;
    char *out=NULL;size_t used=0;
    if(connect_peer(name,json_object_get(servers,name),path,err))goto done;
    size_t i;json_t *call;
    json_array_foreach(calls,i,call) {
        const char *sub=getstr(call,"name");char full[256];
        if(!sub || snprintf(full,sizeof full,"%s__%s",name,sub)>=(int)sizeof full)goto fail;
        char *part=invoke(full,json_object_get(call,"arguments"),err);
        if(!part)goto fail;
        size_t n=strlen(part);
        if(used+n+2>MP_CAP){free(part);*err="MCP output too large";goto fail;}
        char *next=realloc(out,used+n+2);if(!next){free(part);goto fail;}
        out=next;memcpy(out+used,part,n);free(part);used+=n;
        if(!used || out[used-1]!='\n')out[used++]='\n';
        out[used]=0;
    }
    goto done;
fail:free(out);out=NULL;
done:json_decref(calls);return out;
}
// The servers of a comma list that are configured and not restricted by the
// access policy, for an agent's implicit selection.
static char *selectable(json_t *req,const char **err) {
    json_t *all=mp_config(json_object_get(req,"sources"),json_is_true(json_object_get(req,"strict")),err);
    const char *path=getstr(req,"yaml"),*wanted=getstr(req,"servers");
    char *copy=wanted?strdup(wanted):NULL,*cursor=copy,*name,*out=NULL;
    size_t len=0;
    FILE *fp=all&&copy?open_memstream(&out,&len):NULL;
    while(fp && (name=strsep(&cursor,","))) {
        const char *denied=NULL;
        if(name_ok(name) && json_is_object(json_object_get(all,name)) && !mp_policy(path?path:"",name,&denied))
            fprintf(fp,"%s%s",ftell(fp)>0?",":"",name);
    }
    if(fp)fclose(fp);
    free(copy);json_decref(all);
    return out;
}
static json_t *runtime_config(json_t *req, bool strict, const char **err) {
    return mp_config(json_object_get(req, "sources"), strict, err);
}

static const char *runtime_path(json_t *req) {
    const char *p = getstr(req, "yaml");
    return p ? p : "";
}

// Never emit configuration bodies, resolved env, credentials or URLs.
static int server_row(json_t *rows, const char *name, json_t *cfg, json_t *overlays) {
    size_t idx = peer_index(name);
    bool ready = idx != MP_MAX;
    json_t *tools = json_array();
    if (!tools) return -1;
    if (ready) {
        const char *key;
        json_t *value;
        json_object_foreach(routes, key, value) {
            if (json_integer_value(json_array_get(value, 0)) == (json_int_t)idx &&
                json_array_append_new(tools, json_string(key))) {
                json_decref(tools);
                return -1;
            }
        }
    }
    bool http = ready ? peers[idx].http : getstr(cfg, "url") != NULL;
    return json_array_append_new(rows, json_pack("{s:s,s:s,s:b,s:b,s:o}",
        "name",name,"transport",http?"http":"stdio","ready",ready,
        "overlay",json_object_get(overlays,name)!=NULL,"tools",tools));
}

static char *available(json_t *req, const char **err) {
    json_t *overlays = runtime_config(req, true, err);
    if (!overlays) return NULL;
    json_t *all = json_is_true(json_object_get(req, "strict"))
        ? json_incref(overlays) : runtime_config(req, false, err);
    json_t *rows = json_array();
    char *out = NULL;
    if (!all || !rows) goto done;
    const char *name;
    json_t *cfg;
    json_object_foreach(all, name, cfg)
        if (server_row(rows, name, cfg, overlays)) goto done;
    for (size_t i = 0; i < MP_MAX; ++i) {
        if (peers[i].name[0] && !json_object_get(all, peers[i].name) &&
            server_row(rows, peers[i].name, peers[i].config, overlays)) goto done;
    }
    out = json_dumps(rows, JSON_COMPACT);
done:
    json_decref(overlays);
    json_decref(all);
    json_decref(rows);
    return out;
}

static char *runtime_change(const char *op, json_t *req, const char **err) {
    const char *name = getstr(req, "name");
    if (!name_ok(name)) { *err = "Invalid MCP server name"; return NULL; }
    size_t idx = peer_index(name);
    if (!strcmp(op, "disable")) {
        if (idx != MP_MAX) disconnect_peer(idx);
        return strdup("ok");
    }
    if (!strcmp(op, "enable") && idx != MP_MAX) return strdup("ok");
    const char *path = runtime_path(req);
    json_t *all = runtime_config(req, json_is_true(json_object_get(req, "strict")), err);
    if (!all) return NULL;
    json_t *cfg = json_object_get(all, name);
    json_t *expected = json_object_get(req, "expected");
    char *out = NULL;
    if (!cfg) { *err = "MCP server not found"; goto done; }
    if (expected && !json_equal(expected, cfg)) {
        *err = "MCP config changed after approval; start the server explicitly to retry";
        goto done;
    }
    if (mp_policy(path, name, err)) { *err = "MCP server denied by access policy"; goto done; }
    if (!policy_path) policy_path = strdup(path);
    if (!catalog) catalog = json_array();
    if (!routes) routes = json_object();
    if (!policy_path || !catalog || !routes) goto done;
    json_int_t t = json_integer_value(json_object_get(req, "timeout"));
    timeout = (t > 0 && t <= 600000) ? (unsigned)t : 30000;
    if (idx != MP_MAX) disconnect_peer(idx);
    if (!connect_peer(name, cfg, path, err)) out = strdup("ok");
done:
    json_decref(all);
    return out;
}

static char *catalogue_json(void) {
    json_t *out = json_array();
    for (size_t i = 0; out && i < MP_MAX; ++i)
        if (peers[i].name[0] && peers[i].raw_tools) json_array_append_new(out, json_pack("{s:s,s:O,s:O}", "server", peers[i].name, "init", peers[i].init_result ? peers[i].init_result : json_null(), "tools", peers[i].raw_tools));
    char *text = out ? json_dumps(out, JSON_COMPACT) : NULL; json_decref(out); return text;
}
static char *dispatch(const char *op,json_t *req,const char **err) {
    if(!strcmp(op,"catalogue"))return catalogue_json();
    if(!strcmp(op,"info"))return names(true);
    if(!strcmp(op,"preview"))return json_dumps(req,JSON_COMPACT|JSON_ENSURE_ASCII);
    if(!strcmp(op,"call"))return invoke(getstr(req,"name"),json_object_get(req,"arguments"),err);
    if(!strcmp(op,"script_call"))return invoke_script(getstr(req,"name"),json_object_get(req,"arguments"),err);
    if(!strcmp(op,"script_check"))return script_route(getstr(req,"name"),err)?strdup("yes"):NULL;
    if(!strcmp(op,"script_meta")) {
        json_t *link = script_route(getstr(req,"name"),err);
        if (!link) return NULL;
        return json_dumps(json_array_get(link,2), JSON_COMPACT | JSON_SORT_KEYS | JSON_ENCODE_ANY);
    }
    if(!strcmp(op,"check"))return json_object_get(routes,getstr(req,"name"))?strdup("yes"):NULL;
    if(!strcmp(op,"select"))return selectable(req,err);
    if(!strcmp(op,"available"))return available(req,err);
    if(!strcmp(op,"definitions"))return catalog ? json_dumps(catalog,JSON_COMPACT) : strdup("[]");
    if(!strcmp(op,"enable") || !strcmp(op,"disable") || !strcmp(op,"restart"))
        return runtime_change(op,req,err);
    if(strcmp(op,"open") && strcmp(op,"cli")) return NULL;
    term_mcp_close();
    const char *path=getstr(req,"yaml");if(!path)path="";
    json_t *argv=json_object_get(req,"args");
    if(json_is_string(json_array_get(argv,0)) && !strcmp(json_string_value(json_array_get(argv,0)),"path"))return mp_path();
    json_int_t t=json_integer_value(json_object_get(req,"timeout"));timeout=(t>0 && t<=600000)?(unsigned)t:30000;
    servers=mp_config(json_object_get(req,"sources"),json_is_true(json_object_get(req,"strict")),err);
    catalog=json_array();routes=json_object();
    if(!servers || !catalog || !routes)return NULL;
    if(!strcmp(op,"cli"))return direct(argv,path,err);
    const char *selected=getstr(req,"servers");if(!selected || !*selected)return NULL;
    policy_path=strdup(path);
    if(!policy_path)return NULL;
    char *copy=strdup(selected),*cursor=copy,*name;
    if(!copy)return NULL;
    while((name=strsep(&cursor,",")))if(connect_peer(name,json_object_get(servers,name),path,err)){free(copy);return NULL;}
    free(copy);return json_dumps(catalog,JSON_COMPACT);
}
uint64_t term_mcp(const uint8_t *op,size_t olen,const uint8_t *payload,size_t plen,uint8_t *out,size_t cap,int32_t cancel_fd) {
    if(olen>12 || !cap || plen>2*MP_CAP)return 0;
    char command[13];memcpy(command,op,olen);command[olen]=0;
    const char *err=NULL;
    json_t *req=json_loadb((const char*)payload,plen,JSON_REJECT_DUPLICATES,NULL);
    mp_cancel_fd=cancel_fd;
    char *value=json_is_object(req)?dispatch(command,req,&err):NULL;
    mp_cancel_fd=-1;
    json_decref(req);
    const char *text=value?value:(err?err:"MCP operation failed");
    size_t len=strlen(text);out[0]=value?'+':'-';
    if(len<cap)memcpy(out+1,text,len);
    free(value);return len<cap?len+1:0;
}
