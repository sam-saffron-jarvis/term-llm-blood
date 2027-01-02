// Local HTTP transport. libevent owns sockets and message framing. All API
// routing, response payloads and provider decisions belong to Blood.
#include "macos/compat.h"
#include <event2/event.h>
#include <event2/http.h>
#include <event2/keyvalq_struct.h>
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <jansson.h>
#include <openssl/evp.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <signal.h>
#include <sys/random.h>
#include "internal/serveui/assets.inc"
#include "internal/app/serve/uploads/upload_http.h"
#include "internal/live/voice.h"
#include "internal/live/page.inc"
static struct event_base *loop;
static struct evhttp *server;
static struct evhttp_request *pending;
static int writing;
static char *envelope;
static json_t *config;
static const char *mount,*secret;
static char expected[64],local[64];
#define WEB_METHODS (EVHTTP_REQ_GET|EVHTTP_REQ_POST|EVHTTP_REQ_HEAD|EVHTTP_REQ_PUT|EVHTTP_REQ_DELETE|EVHTTP_REQ_PATCH)
static const char *setting(const char *k){return json_string_value(json_object_get(config,k));}
static void reply(struct evhttp_request *r,int status,const char *type,const void *p,size_t n){
    struct evbuffer *b=evbuffer_new();if(!b){evhttp_send_error(r,500,NULL);return;}
    if(type)evhttp_add_header(evhttp_request_get_output_headers(r),"Content-Type",type);
    if(evhttp_request_get_command(r)!=EVHTTP_REQ_HEAD)evbuffer_add(b,p,n);
    evhttp_send_reply(r,status,NULL,b);evbuffer_free(b);
}
static void error_json(struct evhttp_request *r,int status){
    const char *body="{\"error\":{\"message\":\"Request refused or not supported by this local server\"}}";
    reply(r,status,"application/json",body,strlen(body));
}
// Keep the frontend's idle event channel open without blocking API dispatch.
struct feed {struct evhttp_request *req;struct event *tick;};
static void feed_close(struct evhttp_connection *con,void *data){
    (void)con;struct feed *f=data;event_free(f->tick);free(f);
}
static void feed_tick(evutil_socket_t fd,short events,void *data){
    (void)fd;(void)events;struct feed *f=data;
    struct evbuffer *buf=evbuffer_new();if(!buf)return;
    evbuffer_add_printf(buf,": heartbeat\n\n");evhttp_send_reply_chunk(f->req,buf);evbuffer_free(buf);
}
static void feed_begin(struct evhttp_request *r,const void *p,size_t n){
    struct feed *f=calloc(1,sizeof *f);
    struct evbuffer *buf=evbuffer_new();struct timeval interval={10,0};
    if(!f||!buf||!(f->tick=event_new(loop,-1,EV_PERSIST,feed_tick,f))||event_add(f->tick,&interval)){
        if(f && f->tick) event_free(f->tick);
        if(buf) evbuffer_free(buf);
        free(f);return error_json(r,503);
    }
    f->req=r;
    evhttp_connection_set_closecb(evhttp_request_get_connection(r),feed_close,f);
    evhttp_add_header(evhttp_request_get_output_headers(r),"Content-Type","text/event-stream");
    evhttp_send_reply_start(r,200,NULL);evbuffer_add(buf,p,n);evhttp_send_reply_chunk(r,buf);evbuffer_free(buf);
}
static int authorized(struct evhttp_request *r){
    if(!*secret)return 1;
    const char *value=evhttp_find_header(evhttp_request_get_input_headers(r),"Authorization");
    if(!value || strncmp(value,"Bearer ",7) || strlen(value+7)!=strlen(secret))return 0;
    unsigned diff=0;for(size_t i=0;secret[i];i++)diff|=(unsigned char)secret[i]^(unsigned char)value[7+i];return !diff;
}
static int is_session_prefix(const char *s,size_t n){
    return n>0 && n<=128 && strspn(s,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")==n;
}
static int is_session(const char *s){return is_session_prefix(s,strlen(s));}
static void shell(struct evhttp_request *r,int auth){
    struct evbuffer *b=evbuffer_new();if(!b){evhttp_send_error(r,500,NULL);return;}
    const char *p=web_index,*hit;
    while((hit=strchr(p,'@'))){
        evbuffer_add(b,p,hit-p);p=hit;
        if(!strncmp(p,"@BASE@",6)){evbuffer_add_printf(b,"%s",mount);p+=6;}
        else if(!strncmp(p,"@TITLE@",7)){evbuffer_add_printf(b,"%s",setting("title"));p+=7;}
        else if(!strncmp(p,"@SCRIPT@",8)){evbuffer_add_printf(b,"%s",setting(auth?"yes":"no"));p+=8;}
        else {evbuffer_add(b,p,1);p++;}
    }
    evbuffer_add(b,p,strlen(p));evhttp_add_header(evhttp_request_get_output_headers(r),"Content-Type","text/html; charset=utf-8");
    evhttp_send_reply(r,200,NULL,b);evbuffer_free(b);
}
// Ordinary deferred reads wait for the current turn to commit. The separately
// bounded recovery queue is also serviced while a Responses owner is busy.
struct wait_read {struct evhttp_request *request;char *json;};
static struct wait_read waiting[24];
static struct event *idle_timer;
static int idle_wake,run_busy;
static void release_disconnected(struct evhttp_request *r){
    // On timeout/EOF libevent can unlink an unfinished incoming request
    // before invoking closecb. An attached request remains libevent-owned.
    if(r&&!evhttp_request_get_connection(r))evhttp_request_free(r);
}
static void disconnected(struct evhttp_connection *con,void *arg){
    (void)con;(void)arg;release_disconnected(pending);
    pending=NULL;free(envelope);envelope=NULL;
}
static void set_pending(struct evhttp_request *r,char *encoded){
    pending=r;envelope=encoded;
    evhttp_connection_set_closecb(evhttp_request_get_connection(r),disconnected,NULL);
}
static struct evhttp_request *take_pending(void){
    struct evhttp_request *r=pending;
    if(r)evhttp_connection_set_closecb(evhttp_request_get_connection(r),NULL,NULL);
    pending=NULL;free(envelope);envelope=NULL;return r;
}
static void wait_closed(struct evhttp_connection *con,void *data){
    (void)con;struct wait_read *w=data;release_disconnected(w->request);
    free(w->json);w->json=NULL;w->request=NULL;
}
static int drain(void){
    for(size_t i=0;i<24;i++)if(waiting[i].request){
        struct wait_read *w=waiting+i;set_pending(w->request,w->json);
        w->request=NULL;w->json=NULL;return 1;
    }
    return 0;
}
static void stream_end(void){evhttp_send_reply_end(take_pending());}

#define WEB_RUN_OUTBOX (4u*1024u*1024u)
enum { WEB_RUN_QUEUE=8, WEB_RUN_STREAMS=4, WEB_RUN_SLOTS=WEB_RUN_QUEUE+WEB_RUN_STREAMS+1 };
struct run_request {
    struct evhttp_request *request;
    json_t *queued;
    uint64_t ticket;
    int reserved,streaming,ending;
};
static struct run_request run_requests[WEB_RUN_SLOTS];
static int run_stream_full(void){
    unsigned count=0;
    for(size_t i=0;i<WEB_RUN_SLOTS;i++)
        count+=run_requests[i].reserved||run_requests[i].streaming;
    return count>=WEB_RUN_STREAMS;
}
static uint64_t last_ticket;
static void run_release(struct run_request *slot){
    json_decref(slot->queued);
    *slot=(struct run_request){0};
}
static void run_closed(struct evhttp_connection *con,void *data){
    (void)con;struct run_request *slot=data;
    release_disconnected(slot->request);run_release(slot);
}
static void run_completed(struct evhttp_request *r,void *data){
    struct evhttp_connection *con=evhttp_request_get_connection(r);
    if(con)evhttp_connection_set_closecb(con,NULL,NULL);
    run_release(data);
}
static struct evhttp_request *run_detach(struct run_request *slot){
    struct evhttp_request *r=slot->request;
    evhttp_connection_set_closecb(evhttp_request_get_connection(r),NULL,NULL);
    evhttp_request_set_on_complete_cb(r,NULL,NULL);
    run_release(slot);return r;
}
static void run_abort(struct run_request *slot){
    evhttp_connection_free(evhttp_request_get_connection(run_detach(slot)));
}
static struct run_request *run_track(struct evhttp_request *r,json_t *queued){
    if(last_ticket>=INT64_MAX)return NULL; // JSON integers; never reuse a ticket.
    for(size_t i=0;i<WEB_RUN_SLOTS;i++)if(!run_requests[i].request){
        struct run_request *slot=run_requests+i;
        *slot=(struct run_request){.request=r,.queued=queued,.ticket=++last_ticket};
        evhttp_connection_set_closecb(evhttp_request_get_connection(r),run_closed,slot);
        return slot;
    }
    return NULL;
}
static struct run_request *run_find(uint64_t handle){
    for(size_t i=0;handle&&i<WEB_RUN_SLOTS;i++){
        struct run_request *slot=run_requests+i;
        if(slot->ticket==handle&&!slot->queued&&!slot->ending)return slot;
    }
    return NULL;
}
static void run_enqueue(struct evhttp_request *r,json_t *req){
    unsigned count=0;
    for(size_t i=0;i<WEB_RUN_SLOTS;i++)count+=run_requests[i].queued!=NULL;
    if(count<WEB_RUN_QUEUE && run_track(r,req))return;
    json_decref(req);error_json(r,503);
}
static struct run_request *run_first(void){
    struct run_request *first=NULL;
    for(size_t i=0;i<WEB_RUN_SLOTS;i++){
        struct run_request *slot=run_requests+i;
        if(slot->queued&&(!first||slot->ticket<first->ticket))first=slot;
    }
    return first;
}
static int run_drain_idle(void){
    struct run_request *slot;
    while((slot=run_first())){
        char *encoded=json_dumps(slot->queued,JSON_COMPACT);
        struct evhttp_request *r=run_detach(slot);
        if(encoded){set_pending(r,encoded);return 1;}
        error_json(r,503);
    }
    return 0;
}
uint64_t term_web_run_ctl(uint64_t op,uint8_t *out,size_t cap){
    if(!loop)return 0;
    if(op==0||op==1){
        if(writing||run_busy)return 0;
        struct evhttp_request *r=take_pending();
        if(!r)return 0;
        // Claim capacity before Blood consumes the Web POST's dedupe key.
        // Ended streams count until the last bytes flush or the peer closes.
        if(op==1&&run_stream_full()){error_json(r,503);return 0;}
        struct run_request *slot=run_track(r,NULL);
        if(!slot){error_json(r,503);return 0;}
        if(op==1){slot->reserved=1;run_busy=1;}
        return slot->ticket;
    }
    if(op==3){run_busy=0;return 1;}
    if(op==4 && run_busy && cap>=32 && json_is_true(json_object_get(config,"approvals"))){
        unsigned char nonce[16];
        static const char hex[]="0123456789abcdef";
        if(getrandom(nonce,sizeof nonce,0)!=sizeof nonce)return 0;
        for(size_t i=0;i<sizeof nonce;i++){
            out[2*i]=hex[nonce[i]>>4];out[2*i+1]=hex[nonce[i]&15];
        }
        return 32;
    }
    if(op!=2||!run_busy)return 0;
    event_base_loop(loop,EVLOOP_NONBLOCK);
    struct run_request *slot;
    while((slot=run_first())){
        int set=json_object_set_new(slot->queued,"handle",json_integer((json_int_t)slot->ticket));
        char *encoded=set?NULL:json_dumps(slot->queued,JSON_COMPACT);
        size_t n=encoded?strlen(encoded):0;
        if(!n||n>cap){free(encoded);error_json(run_detach(slot),503);continue;}
        memcpy(out,encoded,n);free(encoded);
        json_decref(slot->queued);slot->queued=NULL;return n;
    }
    return 0;
}
uint64_t term_web_run_reply(uint64_t handle,uint64_t status,const uint8_t *allow,size_t alen,const uint8_t *body,size_t len){
    struct run_request *slot=run_find(handle);
    if(!slot||slot->streaming)return 0;
    const char *method=NULL;
    if(alen==3 && !memcmp(allow,"GET",3))method="GET";
    if(alen==4 && !memcmp(allow,"POST",4))method="POST";
    struct evhttp_request *r=run_detach(slot);
    if(status<200||status>599||len>WEB_RUN_OUTBOX||(alen&&!method)){
        error_json(r,503);return 0;
    }
    struct evkeyvalq *h=evhttp_request_get_output_headers(r);
    struct evbuffer *buf=evbuffer_new();
    if(!buf||(len&&evhttp_request_get_command(r)!=EVHTTP_REQ_HEAD&&evbuffer_add(buf,body,len))||
       evhttp_add_header(h,"Content-Type","application/json; charset=utf-8")||
       (method&&evhttp_add_header(h,"Allow",method))){
        if(buf)evbuffer_free(buf);
        evhttp_remove_header(h,"Content-Type");evhttp_remove_header(h,"Allow");
        error_json(r,503);return 0;
    }
    evhttp_send_reply(r,(int)status,NULL,buf);evbuffer_free(buf);return 1;
}
static int run_sse_headers(struct evhttp_request *r,const uint8_t *data,size_t len){
    if(len>2048)return 0;
    json_t *obj=json_loadb((const char*)data,len,JSON_REJECT_DUPLICATES,NULL);
    const char *sid=json_string_value(json_object_get(obj,"id"));
    const char *rid=json_string_value(json_object_get(obj,"response"));
    json_t *number=json_object_get(obj,"number"),*seq=json_object_get(obj,"replay_through");
    json_t *status_obj=json_object_get(obj,"status");
    const char *status=json_string_value(status_obj);
    int ok=sid&&is_session(sid)&&rid&&is_session(rid)&&json_is_integer(number)&&json_integer_value(number)>=0;
    if(seq||status_obj)ok=ok&&json_is_integer(seq)&&json_integer_value(seq)>=0&&status&&
        (!strcmp(status,"in_progress")||!strcmp(status,"completed")||!strcmp(status,"failed")||!strcmp(status,"cancelled"));
    if(ok){
        char serial[32],through[32];
        snprintf(serial,sizeof serial,"%lld",(long long)json_integer_value(number));
        snprintf(through,sizeof through,"%lld",(long long)json_integer_value(seq));
        struct evkeyvalq *h=evhttp_request_get_output_headers(r);
        ok=!(evhttp_add_header(h,"Content-Type","text/event-stream; charset=utf-8")||
             evhttp_add_header(h,"X-Accel-Buffering","no")||evhttp_add_header(h,"X-Session-Id",sid)||
             evhttp_add_header(h,"X-Response-Id",rid)||evhttp_add_header(h,"X-Session-Number",serial)||
             (seq&&(evhttp_add_header(h,"X-Term-LLM-Replay-Through",through)||
                     evhttp_add_header(h,"X-Term-LLM-Response-Status",status))));
        if(!ok){
            const char *keys[]={"Content-Type","X-Accel-Buffering","X-Session-Id","X-Response-Id",
                "X-Session-Number","X-Term-LLM-Replay-Through","X-Term-LLM-Response-Status"};
            for(size_t i=0;i<sizeof keys/sizeof *keys;i++)evhttp_remove_header(h,keys[i]);
        }
    }
    json_decref(obj);return ok;
}
uint64_t term_web_run_sse(uint64_t handle,uint64_t op,const uint8_t *data,size_t len){
    struct run_request *slot=run_find(handle);
    if(!slot)return 0;
    struct evhttp_request *r=slot->request;
    if(op==0&&!slot->streaming){
        if(!slot->reserved&&run_stream_full()){
            error_json(run_detach(slot),503);return 0;
        }
        if(!run_sse_headers(r,data,len)){
            error_json(run_detach(slot),500);return 0;
        }
        slot->reserved=0;slot->streaming=1;evhttp_send_reply_start(r,200,NULL);return 1;
    }
    if(!slot->streaming)return 0;
    if(op==2&&!len){
        // Hold the bounded stream slot until libevent has flushed EOF or closed.
        slot->ending=1;
        evhttp_request_set_on_complete_cb(r,run_completed,slot);
        evhttp_send_reply_end(r);return 1;
    }
    if(op!=1)return 0;
    if(!len)return 1; // Non-writing liveness probe.
    struct bufferevent *bev=evhttp_connection_get_bufferevent(evhttp_request_get_connection(r));
    const size_t framing=32; // Chunk framing plus space for the terminating chunk.
    if(!bev||len>WEB_RUN_OUTBOX-framing||
       evbuffer_get_length(bufferevent_get_output(bev))>WEB_RUN_OUTBOX-framing-len){
        run_abort(slot);return 0;
    }
    struct evbuffer *buf=evbuffer_new();
    if(!buf||evbuffer_add(buf,data,len)){
        if(buf)evbuffer_free(buf);
        run_abort(slot);return 0;
    }
    evhttp_send_reply_chunk(r,buf);evbuffer_free(buf);return 1;
}
// A stateless completion owns the pending slot before it sends any headers.
// Keep it reserved even if the caller disconnects during an event-loop tick.
enum { STATELESS_STREAM=2, STATELESS_PENDING=3 };
uint64_t term_web_stream(uint64_t op,const uint8_t *data,size_t len){
    if(!pending)return 0;
    if(op==4){
        if(len)return 0;
        if(!writing){
            writing=STATELESS_PENDING;
            evhttp_connection_set_closecb(evhttp_request_get_connection(pending),disconnected,NULL);
        }
        if(writing!=STATELESS_PENDING && writing!=STATELESS_STREAM)return 0;
        return event_base_loop(loop,EVLOOP_NONBLOCK)>=0 && pending!=NULL;
    }
    if(op==0){
        writing=1;
        json_t *slot=json_loadb((const char*)data,len,JSON_REJECT_DUPLICATES,NULL);
        if(!slot)return 0;
        char number[32];snprintf(number,sizeof number,"%lld",(long long)json_integer_value(json_object_get(slot,"number")));
        struct evkeyvalq *h=evhttp_request_get_output_headers(pending);
        evhttp_add_header(h,"Content-Type","text/event-stream; charset=utf-8");evhttp_add_header(h,"X-Accel-Buffering","no");
        evhttp_add_header(h,"X-Session-Id",json_string_value(json_object_get(slot,"id")));
        evhttp_add_header(h,"X-Response-Id",json_string_value(json_object_get(slot,"response")));
        evhttp_add_header(h,"X-Session-Number",number);json_decref(slot);
        evhttp_connection_set_closecb(evhttp_request_get_connection(pending),disconnected,NULL);
        evhttp_send_reply_start(pending,200,NULL);
    }else if(op==3){
        if(len || writing!=STATELESS_PENDING)return 0;
        writing=STATELESS_STREAM;
        event_base_loop(loop,EVLOOP_NONBLOCK);if(!pending)return 0;
        struct evkeyvalq *h=evhttp_request_get_output_headers(pending);
        if(evhttp_add_header(h,"Content-Type","text/event-stream; charset=utf-8") || evhttp_add_header(h,"X-Accel-Buffering","no")){
            evhttp_remove_header(h,"Content-Type");
            evhttp_connection_set_closecb(evhttp_request_get_connection(pending),NULL,NULL);
            error_json(pending,500);pending=NULL;return 0;
        }
        evhttp_send_reply_start(pending,200,NULL);
    }else{
        if(writing==STATELESS_STREAM){
            event_base_loop(loop,EVLOOP_NONBLOCK);if(!pending)return 0;
        }
        struct evbuffer *b=evbuffer_new();
        if(!b){if(writing==STATELESS_STREAM)stream_end();return 0;}
        if(evbuffer_add(b,data,len) && writing==STATELESS_STREAM){evbuffer_free(b);stream_end();return 0;}
        evhttp_send_reply_chunk(pending,b);evbuffer_free(b);
        if(op==2){stream_end();return 1;}
    }
    event_base_loop(loop,EVLOOP_NONBLOCK);return pending!=NULL;
}

static void method_error(struct evhttp_request *r,const char *allow){
    evhttp_add_header(evhttp_request_get_output_headers(r),"Allow",allow);
    error_json(r,405);
}
static int completion_json(struct evkeyvalq *in){
    const char *type=evhttp_find_header(in,"Content-Type");
    if(!type)return 0;
    type+=strspn(type," \t");
    if(strncasecmp(type,"application/json",16))return 0;
    type+=16;
    type+=strspn(type," \t");
    return !*type || *type==';';
}

static void idle_tick(evutil_socket_t fd,short events,void *data){
    (void)fd;(void)events;(void)data;
    idle_wake=1;event_base_loopbreak(loop);
}
static const char *session_suffix(const char *path,const char *suffix){
    if(strncmp(path,"/v1/sessions/",13))return NULL;
    const char *id=path+13,*tail=strchr(id,'/');
    return tail&&tail!=id&&!strcmp(tail,suffix)?tail:NULL;
}
static int duplicate_header(const struct evkeyvalq *headers,const char *name){
    int seen=0;
    for(const struct evkeyval *kv=headers->tqh_first;kv;kv=kv->next.tqe_next){
        if(strcasecmp(kv->key,name))continue;
        if(seen)return 1;
        seen=1;
    }
    return 0;
}
static const char *recovery_sid(struct evkeyvalq *in){
    const char *sid=NULL;
    for(const struct evkeyval *kv=in->tqh_first;kv;kv=kv->next.tqe_next){
        if(strcasecmp(kv->key,"X-Term-LLM-Session-ID"))continue;
        // Distinguish absence from a supplied empty/invalid/ambiguous owner.
        if(sid||!is_session(kv->value))return NULL;
        sid=kv->value;
    }
    return sid?sid:"";
}

// Recognize the embedded client's selected-session bootstrap, not a sidebar
// listing. Require unique fields so the priority request has one selector.
static int selected_bootstrap(const struct evkeyvalq *fields){
    unsigned seen=0;
    for(const struct evkeyval *kv=fields->tqh_first;kv;kv=kv->next.tqe_next){
        unsigned bit;
        if(!strcmp(kv->key,"selected_session"))bit=1;
        else if(!strcmp(kv->key,"selected_only"))bit=2;
        else if(!strcmp(kv->key,"include_transcript"))bit=4;
        else if(!strcmp(kv->key,"include_widget_status"))bit=8;
        else return 0;
        if((seen&bit)||(bit!=1&&strcmp(kv->value,"1")))return 0;
        seen|=bit;
    }
    return seen==15;
}

static int startup_read(const char *path,const char *query,const char *sid){
    if(!strcmp(path,"/v1/attention")||!strcmp(path,"/v1/sidebar")||!strcmp(path,"/v1/sessions/status"))return 1;
    if(!query||!*query)return !strcmp(path,"/v1/capabilities")||!strcmp(path,"/v1/providers")||!strcmp(path,"/v1/sessions");
    return !sid && !strcmp(path,"/v1/sessions") &&
        (!strcmp(query,"filter=sidebar&limit=30&include_archived=0") ||
         !strcmp(query,"filter=sidebar&limit=30&include_archived=1"));
}

static void recovery_missing(struct evhttp_request *r){
    const char body[]="{\"error\":{\"type\":\"invalid_request_error\",\"message\":\"Not found\"}}";
    reply(r,404,"application/json; charset=utf-8",body,sizeof body-1);
}

static void receive(struct evhttp_request *r,void *opaque){
    (void)opaque;
    struct evkeyvalq *in=evhttp_request_get_input_headers(r),*out=evhttp_request_get_output_headers(r);
    evhttp_add_header(out,"X-Content-Type-Options","nosniff");evhttp_add_header(out,"Cache-Control","no-store");
    evhttp_add_header(out,"Referrer-Policy","no-referrer");evhttp_add_header(out,"X-Frame-Options","DENY");
    evhttp_add_header(out,"Content-Security-Policy","default-src 'self'; script-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' blob: data:; font-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'");
    const char *host=evhttp_find_header(in,"Host"),*origin=evhttp_find_header(in,"Origin"),*site=evhttp_find_header(in,"Sec-Fetch-Site");
    if(!host || (strcmp(host,expected+7)&&strcmp(host,local+7)) || (origin && strcmp(origin,!strcmp(host,expected+7)?expected:local)) || (site && strcmp(site,"same-origin") && strcmp(site,"none")))return error_json(r,403);
    const struct evhttp_uri *uri=evhttp_request_get_evhttp_uri(r);
    const char *path=evhttp_uri_get_path(uri),*query=evhttp_uri_get_query(uri);
    size_t n=strlen(mount);
    if(!path || *path!='/' || strncmp(path,mount,n) || (path[n] && path[n]!='/'))return error_json(r,404);
    path+=n;
    int cmd=evhttp_request_get_command(r),read=cmd==EVHTTP_REQ_GET||cmd==EVHTTP_REQ_HEAD;
    int web=json_is_true(json_object_get(config,"web")),api=json_is_true(json_object_get(config,"api"));
    int jobs=json_is_true(json_object_get(config,"jobs")) && !strncmp(path,"/v2/",4),health=api && !strcmp(path,"/healthz");
    int transcribe=(web||api) && !strcmp(path,"/v1/transcribe");
    int api_route=api && (!strcmp(path,"/v1/chat/completions") || (!web && (!strcmp(path,"/v1/models") || !strcmp(path,"/v1/providers"))));
    const char *state=web?session_suffix(path,"/state"):NULL,*approval=web?session_suffix(path,"/approval"):NULL;
    const char *upload_owner=web && *secret && !strcmp(path,"/uploads") &&
        json_is_true(json_object_get(config,"uploads"))?setting("upload_owner"):NULL;
    int recovery=web && (state || approval || !strncmp(path,"/v1/responses/",14));
    int meta_patch=web && ((cmd==EVHTTP_REQ_PATCH && (!strcmp(path,"/v1/sessions/pinned-order") || (!strncmp(path,"/v1/sessions/",13) && !strchr(path+13,'/')))) ||
        ((cmd==EVHTTP_REQ_POST || cmd==EVHTTP_REQ_DELETE) && (!strcmp(path,"/v1/push/presence") || !strncmp(path,"/v1/sessions/",13))) ||
        (cmd==EVHTTP_REQ_GET && !strncmp(path,"/v1/sessions/",13) && strstr(path,"/steering/")));
    int priority=recovery && (!state || cmd==EVHTTP_REQ_GET);
    // Reserve extended methods for route-specific Allow responses.
    if(!health && !api_route && !transcribe && !recovery && !upload_owner && !(cmd&WEB_METHODS) && (web||jobs))return evhttp_send_error(r,501,NULL);
    if(!web && !jobs && !health && !api_route && !transcribe)return error_json(r,404);
    int auth=!health && authorized(r);
    if(read && web && !jobs && !health){
        if(!strcmp(path,"/live") && lv_page_enabled())return reply(r,200,"text/html; charset=utf-8",live_page,sizeof(live_page)-1);
        if(!*path){char url[1024];snprintf(url,sizeof url,"%s/",mount);evhttp_add_header(out,"Location",url);return reply(r,302,"text/plain","",0);}
        if(!strcmp(path,"/") || !strcmp(path,"/index.html") || (!strncmp(path,"/s/",3)&&is_session(path+3)) || (!strncmp(path,"/chat/",6)&&is_session(path+6)))return shell(r,auth);
        for(size_t i=0;i<sizeof web_assets/sizeof *web_assets;i++)if(!strcmp(path,web_assets[i].route))return reply(r,200,web_assets[i].mime,web_assets[i].data,web_assets[i].size);
    }
    int asset=web && (!strncmp(path,"/files/",7)||!strncmp(path,"/images/",8)||!strncmp(path,"/media/",7));
    if(!health && !jobs && !upload_owner && !asset && strncmp(path,"/v1/",4) && strncmp(path,"/admin/",7))return error_json(r,404);
    if(!health && !auth && !asset)return error_json(r,401);
    if(upload_owner){
        if(duplicate_header(in,"Authorization"))return error_json(r,401);
        if(cmd!=EVHTTP_REQ_POST)return method_error(r,"POST");
        if(query)return error_json(r,400);
        if(writing && !pending)return error_json(r,503);
        if(pending||run_busy)return error_json(r,409);
        int status=500;
        json_t *result=web_upload_http_handle(r,upload_owner,&status);
        char *encoded=result?json_dumps(result,JSON_COMPACT):NULL;
        json_decref(result);
        if(!encoded)return error_json(r,500);
        reply(r,status,"application/json; charset=utf-8",encoded,strlen(encoded));
        free(encoded);return;
    }
    if(health){
        if(!read)return method_error(r,"GET, HEAD");
        // No provider, session or pending-slot state is needed for liveness.
        const char body[]="{\"status\":\"ok\"}";
        return reply(r,200,"application/json; charset=utf-8",body,sizeof body-1);
    }
    if(web && !jobs && !strncmp(path,"/v1/live/",9)){
        if(!*secret || !lv_page_enabled()) return error_json(r,404);
        if(query && *query)return error_json(r,400);
        return lv_http(r,path,cmd);
    }
    if(approval && !json_is_true(json_object_get(config,"approvals")))return recovery_missing(r);
    if(approval && duplicate_header(in,"Authorization"))return error_json(r,401);
    const char *sid=recovery?recovery_sid(in):evhttp_find_header(in,"X-Term-LLM-Session-ID");
    if(recovery&&!sid)return recovery_missing(r);
    if(approval){
        const char *id=path+13;
        size_t id_len=(size_t)(approval-id);
        if(!is_session_prefix(id,id_len) || (*sid&&(strlen(sid)!=id_len||memcmp(sid,id,id_len))))return recovery_missing(r);
        if(cmd!=EVHTTP_REQ_POST)return method_error(r,"POST");
        if(query)return error_json(r,400);
        if(duplicate_header(in,"Content-Type")||!completion_json(in))return error_json(r,415);
        if(duplicate_header(in,"Idempotency-Key"))return error_json(r,400);
    }
    if(state&&cmd!=EVHTTP_REQ_GET){
        size_t id_len=(size_t)(state-(path+13));
        if(*sid&&(strlen(sid)!=id_len||memcmp(sid,path+13,id_len)))return recovery_missing(r);
        return method_error(r,"GET");
    }
    if(writing && !pending)return error_json(r,503);
    if((pending||run_busy)&&!read&&!(run_busy&&(priority||meta_patch)))return error_json(r,409);
    struct evbuffer *input=evhttp_request_get_input_buffer(r);size_t len=evbuffer_get_length(input);
    if((approval&&len>4096)||(!transcribe&&len>262144))return error_json(r,413);
    const char *body=len?(const char*)evbuffer_pullup(input,-1):"";
    if(!body || (!transcribe&&memchr(body,0,len)))return error_json(r,400);
    if(approval){
        // Keep JSON syntax and duplicate-key handling unambiguous before an
        // approval request enters the auxiliary queue. Blood owns semantics.
        json_t *decision=json_loadb(body,len,JSON_REJECT_DUPLICATES,NULL);
        int object=json_is_object(decision);
        json_decref(decision);
        if(!object)return error_json(r,400);
    }
    const char *method=(cmd==EVHTTP_REQ_GET||(!recovery&&read))?"GET":cmd==EVHTTP_REQ_POST?"POST":
        cmd==EVHTTP_REQ_PATCH?"PATCH":cmd==EVHTTP_REQ_DELETE?"DELETE":cmd==EVHTTP_REQ_PUT?"PUT":"OTHER";
    const char *key=recovery&&!approval?NULL:evhttp_find_header(in,"Idempotency-Key");
    if(key&&!is_session(key))return error_json(r,400);
    const char *ct=evhttp_find_header(in,"Content-Type"),*rng=evhttp_find_header(in,"Range"),*ck=evhttp_find_header(in,"Cookie"),*ak=evhttp_find_header(in,"x-api-key"),
        *did=evhttp_find_header(in,"X-Term-LLM-Draft-ID"),*inm=evhttp_find_header(in,"If-None-Match"),*asrc=evhttp_find_header(in,"X-Term-LLM-Attention-Source");
    if(jobs&&!read&&len&&!completion_json(in))return error_json(r,415);
    struct evkeyvalq fields={0};
    int bootstrap=0;
    const char *selected_owner="";
    if(!recovery&&query&&*query){
        if(evhttp_parse_query_str(query,&fields)){evhttp_clear_headers(&fields);return error_json(r,400);}
        const char *selected=evhttp_find_header(&fields,"selected_session");
        bootstrap=web&&cmd==EVHTTP_REQ_GET&&!strcmp(path,"/v1/sessions")&&selected_bootstrap(&fields);
        if(bootstrap){
            // The selector can be a number; Blood checks the explicit owner
            // against the canonical SID after resolution, not the URL alias.
            selected_owner=recovery_sid(in);
            if(!selected_owner||!selected||!is_session(selected)){
                evhttp_clear_headers(&fields);return recovery_missing(r);
            }
        }
        if(selected&&read)sid=selected;
    }
    int valid=recovery||!sid||!*sid||is_session(sid),b64=transcribe&&len>0;
    char *b64_buf=b64?malloc(4*((len+2)/3)+1):NULL;
    if(b64&&!b64_buf){if(!recovery&&query&&*query)evhttp_clear_headers(&fields);return error_json(r,500);}
    size_t b64_len=b64?(size_t)EVP_EncodeBlock((unsigned char*)b64_buf,(const unsigned char*)body,(int)len):0;
    json_t *req=valid?json_pack("{s:s,s:s,s:s,s:s%,s:b,s:s,s:s,s:s,s:i,s:s,s:s,s:s,s:s,s:s,s:s,s:s,s:b,s:b}","method",method,"path",path,
        "query",query?query:"","body",b64?b64_buf:body,b64?b64_len:len,"body_b64",b64,"request_key",key?key:"","sid",sid?sid:"","draft_id",did?did:"","handle",0,
        "selected_owner",selected_owner,"content_type",ct?ct:"","range",rng?rng:"","cookie",ck?ck:"","api_key",ak?ak:"","if_none_match",inm?inm:"","attention_source",asrc?asrc:"","auth_ok",auth,"head",cmd==EVHTTP_REQ_HEAD):NULL;
    free(b64_buf);
    if(!recovery&&query&&*query)evhttp_clear_headers(&fields);
    if(!req)return error_json(r,400);
    // A waiting approval cannot drain ordinary queued reads after inference:
    // Chromium can exhaust all per-host sockets with metadata requests, leaving
    // no connection for the decision. Service bounded authenticated reads via
    // the same run queue (never a second response, mutation, or event feed).
    int metadata_read=web && cmd==EVHTTP_REQ_GET && !len &&
        (startup_read(path,query,sid) || (json_is_true(json_object_get(config,"approvals")) && strcmp(path,"/v1/events") && (strcmp(path,"/v1/sessions") || (query && *query))));
    if(run_busy&&(priority||bootstrap||metadata_read||meta_patch))return run_enqueue(r,req);
    char *encoded=json_dumps(req,JSON_COMPACT);json_decref(req);
    if(!encoded)return error_json(r,503);
    if(pending||run_busy){
        for(size_t i=0;i<24;i++)if(!waiting[i].request){
            waiting[i]=(struct wait_read){r,encoded};
            evhttp_connection_set_closecb(evhttp_request_get_connection(r),wait_closed,waiting+i);return;
        }
        free(encoded);return error_json(r,503);
    }
    set_pending(r,encoded);event_base_loopbreak(loop);
}
uint64_t term_web_open(const uint8_t *json,size_t size,uint64_t port){
    if(loop||port<1||port>65535)return 0;
    config=json_loadb((const char*)json,size,JSON_REJECT_DUPLICATES,NULL);
    if(!config || !(mount=setting("base")) || !(secret=setting("token")) || !setting("yes") || !setting("no") || !setting("title") || strlen(mount)>900)return 0;
    if(json_is_true(json_object_get(config,"approvals")) && !json_is_true(json_object_get(config,"web")))return 0;
    if(json_is_true(json_object_get(config,"uploads"))){
        const char *owner=setting("upload_owner");
        if(!owner || !*owner || !json_is_true(json_object_get(config,"approvals")))return 0;
    }
    snprintf(expected,sizeof expected,"http://127.0.0.1:%lu",(unsigned long)port);
    snprintf(local,sizeof local,"http://localhost:%lu",(unsigned long)port);
    if(*secret && json_is_true(json_object_get(config,"web")))lv_load(setting("file"));
    signal(SIGPIPE,SIG_IGN);loop=event_base_new();if(!loop || !(server=evhttp_new(loop)))return 0;
    if(json_is_true(json_object_get(config,"web")) && !(idle_timer=evtimer_new(loop,idle_tick,NULL)))return 0;
    evhttp_set_max_headers_size(server,32768);evhttp_set_max_body_size(server,9437184);evhttp_set_timeout(server,60);
    evhttp_set_allowed_methods(server,WEB_METHODS | (json_is_true(json_object_get(config,"api")) ?
        EVHTTP_REQ_OPTIONS|EVHTTP_REQ_TRACE|EVHTTP_REQ_CONNECT : 0));
    evhttp_set_gencb(server,receive,NULL);
    if(evhttp_bind_socket(server,"127.0.0.1",(uint16_t)port))return 0;
    fprintf(stderr,"term-llm serve listening on %s%s/\nauth: %s\n",expected,mount,*secret?"bearer":"disabled");return 1;
}
uint64_t term_web_next(uint8_t *out,size_t cap){
    const struct timeval interval={1,0};
    writing=0;
    for(;;){
        if(!pending && !run_drain_idle() && !drain()){
            idle_wake=0;
            if(idle_timer&&evtimer_add(idle_timer,&interval))return 0;
            int rc=event_base_dispatch(loop);
            if(idle_timer)event_del(idle_timer);
            if(rc)return 0;
            if(!pending){if(idle_wake)return UINT64_MAX;continue;}
        }
        size_t size=strlen(envelope);
        if(size>cap){error_json(take_pending(),413);continue;}
        memcpy(out,envelope,size);free(envelope);envelope=NULL;return size;
    }
}
uint64_t term_web_reply(uint64_t code,const uint8_t *body,size_t len){
    struct evhttp_request *r=take_pending();
    if(!r)return 0;
    if(code==1000)feed_begin(r,body,len);
    else if(code>=10000){struct evkeyvalq *h=evhttp_request_get_output_headers(r);const uint8_t *p=body,*end=body+len;while(p<end){const uint8_t *nl=memchr(p,'\n',(size_t)(end-p));if(!nl)break;if(nl==p){p=nl+1;break;}const uint8_t *col=memchr(p,':',(size_t)(nl-p));if(col&&col>p){char k[64],v[512];size_t kn=(size_t)(col-p),vn=(size_t)(nl-col-1);const uint8_t *vp=col+1;while(vn&&*vp==' '){vp++;vn--;}if(kn<sizeof k&&vn<sizeof v){memcpy(k,p,kn);k[kn]=0;memcpy(v,vp,vn);v[vn]=0;evhttp_remove_header(h,k);evhttp_add_header(h,k,v);}}p=nl+1;}reply(r,(int)(code-10000),evhttp_find_header(h,"Content-Type")?NULL:"application/json; charset=utf-8",p,(size_t)(end-p));}
    else reply(r,(int)code,"application/json; charset=utf-8",body,len);
    return 1;
}
