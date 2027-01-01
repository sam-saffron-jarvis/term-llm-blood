#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/mcp/mcp.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// Only the foreground CLI owns this table. Exact catalogue lookup, never
// splitting a model-supplied tool name to decide which server to launch.
static Mp peers[MP_MAX];
static size_t count;
static json_t *servers, *catalog, *routes;
static unsigned timeout=30000;
uint64_t mp_now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return (uint64_t)t.tv_sec*1000+t.tv_nsec/1000000;
}
uint64_t term_mcp_close(void) {
    while(count) {
        Mp *s=&peers[--count];
        if(!s->http && s->pid>0) mp_stdio_close(s);
        free(s->session); memset(s,0,sizeof *s);
    }
    json_decref(servers);json_decref(catalog);json_decref(routes);
    servers=catalog=routes=NULL;
    return 0;
}
static bool name_ok(const char *s) {
    return s && *s && strlen(s)<=64 && strspn(s,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-. ")==strlen(s) && !strchr(s,' ');
}
static const char *getstr(json_t *o,const char *field) {
    return json_string_value(json_object_get(o,field));
}
static int connect_peer(const char *name,const char *path,const char **err) {
    if(count>=MP_MAX || !name_ok(name)) {*err="Invalid MCP server name or too many servers";return -1;}
    for(size_t i=0;i<count;i++) if(!strcmp(peers[i].name,name))return 0;
    json_t *cfg=json_object_get(servers,name);
    if(!json_is_object(cfg)) {*err="MCP server not found";return -1;}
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
    size_t idx=count++;
    Mp *s=&peers[idx];s->rd=s->wr=-1;s->http=url!=NULL;s->config=cfg;strcpy(s->name,name);
    uint64_t end=mp_now()+timeout;
    if(!s->http && mp_stdio_start(s,err))return -1;
    if(mp_init(s,end,err))return -1;
    json_t *raw=mp_tools(s,end,err);
    if(!raw)return -1;
    json_t *tools=mp_catalog(name,raw,err);
    int rv=-1;
    if(!tools)goto done;
    if(json_array_size(tools)!=json_array_size(raw) || json_array_size(catalog)+json_array_size(tools)>256) {
        *err="Unsupported MCP tool catalogue size";goto done;
    }
    size_t i;json_t *tool;
    json_array_foreach(tools,i,tool) {
        const char *full=getstr(json_object_get(tool,"function"),"name");
        const char *original=getstr(json_array_get(raw,i),"name");
        if(!full || !original || json_object_get(routes,full) || json_object_set_new(routes,full,json_pack("[is]",(int)idx,original)) || json_array_append(catalog,tool)) {
            *err="Ambiguous MCP tool catalogue";goto done;
        }
    }
    rv=0;
done:json_decref(tools);json_decref(raw);return rv;
}
static char *invoke(const char *name,json_t *args,const char **err) {
    json_t *link=name?json_object_get(routes,name):NULL;
    if(!link || !json_is_object(args)) {*err="Unknown MCP tool or invalid arguments";return NULL;}
    Mp *s=&peers[json_integer_value(json_array_get(link,0))];
    json_t *params=json_pack("{s:O,s:O}","name",json_array_get(link,1),"arguments",args);
    if(!params)return NULL;
    json_t *result=mp_rpc(s,"tools/call",params,false,mp_now()+timeout,err);json_decref(params);
    if(!result)return NULL;
    bool failed=false;
    char *out=mp_result(result,&failed,err);json_decref(result);
    if(failed){free(out);*err="MCP tool reported an error";return NULL;}
    return out;
}
static char *names(bool connected) {
    char *out=NULL;size_t len=0;
    FILE *fp=open_memstream(&out,&len); if(!fp)return NULL;
    if(connected){
        for(size_t i=0;i<count;i++)fprintf(fp,"%s (%s)\n",peers[i].name,peers[i].http?"http":"stdio");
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
    if(!strcmp(op,"info")) {
        if(connect_peer(name,path,err))return NULL;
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
    if(connect_peer(name,path,err))goto done;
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
static char *dispatch(const char *op,json_t *req,const char **err) {
    if(!strcmp(op,"info"))return names(true);
    if(!strcmp(op,"preview"))return json_dumps(req,JSON_COMPACT|JSON_ENSURE_ASCII);
    if(!strcmp(op,"call"))return invoke(getstr(req,"name"),json_object_get(req,"arguments"),err);
    if(!strcmp(op,"check"))return json_object_get(routes,getstr(req,"name"))?strdup("yes"):NULL;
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
    char *copy=strdup(selected),*cursor=copy,*name;
    if(!copy)return NULL;
    while((name=strsep(&cursor,",")))if(connect_peer(name,path,err)){free(copy);return NULL;}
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
