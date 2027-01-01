// One foreground command per process. Only the native TLS layer sees the
// delegated token. No token in argv, environment, response buffers or errors.
#include "macos/compat.h"
#include <curl/curl.h>
#include <stdint.h>
extern int pv_active(void);
extern void pv_close(void),pv_cancel(void);
extern uint64_t pv_step(uint64_t),pv_read(uint64_t,uint8_t*,size_t);
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern uint64_t cfg_open_image(const char *,char *,size_t,char *,size_t,uint8_t *,size_t);
extern void gpt_reset(void);
extern char *gpt_prepare(const uint8_t *,size_t);
extern size_t gpt_drain(const char *,size_t,unsigned,uint8_t *,size_t);
extern int img_valid_root(const char *);
static struct {
    char root[2048], token[8192];
    unsigned char *reply;
    size_t len,capacity,limit;
    int ready, posted;
    CURLM *multi;
    CURL *easy;
    struct curl_slist *headers;
} session;

// Borrow the actual native transport root, not a second config projection.
const char *lt_img_root(void) { return session.ready ? session.root : NULL; }

// The Blood event loop owns timing, cancellation, and rendering. Never hold
// a pointer into a Blood slice between calls, even while libcurl is paused.
static void finish_transfer(void) {
    if (session.multi && session.easy) curl_multi_remove_handle(session.multi,session.easy);
    if (session.easy) curl_easy_cleanup(session.easy);
    if (session.multi) curl_multi_cleanup(session.multi);
    if (session.headers) explicit_bzero(session.headers->data,strlen(session.headers->data));
    curl_slist_free_all(session.headers);
    session.multi=NULL; session.easy=NULL; session.headers=NULL;
}

static uint64_t reset_image(void) {
    finish_transfer();
    free(session.reply);
    gpt_reset();
    explicit_bzero(&session,sizeof session);
    return 0;
}

uint64_t term_img_close(void) {
    pv_close();
    return reset_image();
}

// When only the reviewer uses ChatGPT, retain the foreground provider.
uint64_t term_guard_open(const uint8_t *path,size_t n,uint8_t *out,size_t cap) {
    char file[4096];
    if(pv_active() || session.easy)return 0;
    reset_image();
    if (!n || n>=sizeof file || memchr(path,0,n)) return 0;
    memcpy(file,path,n); file[n]=0;
    uint64_t written=cfg_open_image(file,session.root,sizeof session.root,session.token,sizeof session.token,out,cap);
    if (!written) return reset_image();
    size_t len=strlen(session.root);
    if (len && session.root[len-1]=='/') session.root[len-1]=0;
    if (!img_valid_root(session.root) || !session.token[0]) return reset_image();
    session.ready=1;
    return written;
}

uint64_t term_img_open(const uint8_t *path,size_t n,uint8_t *out,size_t cap) {
    term_img_close();
    return term_guard_open(path,n,out,cap);
}

static size_t receive(char *data,size_t size,size_t count,void *ctx) {
    (void)ctx;
    if (!size || !count || count>(session.limit-session.len)/size) return 0;
    size_t amount=size*count,need=session.len+amount;
    if (need>session.capacity) {
        size_t cap=session.capacity?session.capacity:16384;
        while (cap<need) cap*=2;
        if (cap>session.limit) cap=session.limit;
        void *next=realloc(session.reply,cap);
        if (!next) return 0;
        session.capacity=cap; session.reply=next;
    }
    memcpy(session.reply+session.len,data,amount);session.len=need;
    return amount;
}

static int append(struct curl_slist **list,const char *value) {
    struct curl_slist *newlist=curl_slist_append(*list,value);
    if (!newlist) return 0;
    *list=newlist; return 1;
}

// GET the catalogue, then perform at most one POST. No redirects, retries,
// alternate providers or second requests when the response grows.
uint64_t term_img_http(const uint8_t *prefix,size_t n,const uint8_t *body,size_t len,
                       uint64_t action,uint64_t ms) {
    if (session.easy || !session.ready || session.posted || !ms || ms>86400000 || action>3) return 0;
    char endpoint[4096],auth[8240];
    if (action) {
        if (!len || n<2 || n>1024 || prefix[0]!='/' || prefix[n-1]=='/') return 0;
        for (size_t i=0;i<n;i++) {
            unsigned char ch=prefix[i];
            if (ch=='/' && i && prefix[i-1]=='/') return 0;
            if (!((ch>='a'&&ch<='z')||(ch>='A'&&ch<='Z')||(ch>='0'&&ch<='9')||ch=='/'||ch=='_'||ch=='-'||ch=='~'||ch=='.')) return 0;
            if (i && ch=='.' && prefix[i-1]=='/' &&
                (i+1==n || prefix[i+1]=='/' || (prefix[i+1]=='.' && (i+2==n || prefix[i+2]=='/')))) return 0;
        }
        if(action==3)snprintf(endpoint,sizeof endpoint,"%s%.*s/responses",session.root,(int)n,(const char*)prefix);
        else snprintf(endpoint,sizeof endpoint,"%s%.*s/images/%s",session.root,(int)n,(const char*)prefix,action==1?"generations":"edits");
        if(action!=3)session.posted=1;
    } else snprintf(endpoint,sizeof endpoint,"%s/_proxy/client/v2/providers",session.root);
    session.limit=action?36u*1024*1024:1024*1024;
    session.len=0;
    CURL *handle=curl_easy_init();
    if (!handle) return 0;
    struct curl_slist *headers=NULL;
    uint64_t result=0;
    char *request=NULL;
    if(action==3) {
        request=gpt_prepare(body,len);
        if(!request)goto done;
        body=(const uint8_t*)request;len=strlen(request);
    }
    snprintf(auth,sizeof auth,"Authorization: Bearer %s",session.token);
    int ok=append(&headers,auth);
    explicit_bzero(auth,sizeof auth);
    if (!ok || !append(&headers,action==3?"Accept: text/event-stream":"Accept: application/json") ||
        !append(&headers,"X-Term-LLM-Proxy-App: term-llm-blood")) goto done;
    if (action && (!append(&headers,"originator: term-llm") || !append(&headers,"Expect:") ||
                   !append(&headers,"Content-Type: application/json"))) goto done;
#define SET(k,v) do { if (curl_easy_setopt(handle,CURLOPT_##k,v)!=CURLE_OK) goto done; } while(0)
    SET(URL,endpoint); SET(HTTPHEADER,headers); SET(PROXY,""); SET(NOSIGNAL,1L);
    SET(FOLLOWLOCATION,0L); SET(PROTOCOLS_STR,"https,http"); SET(SSL_VERIFYPEER,1L); SET(SSL_VERIFYHOST,2L);
    SET(USERAGENT,"term-llm/blood"); SET(WRITEFUNCTION,receive);
    SET(CONNECTTIMEOUT_MS,10000L); SET(TIMEOUT_MS,(long)ms);
    if (action) { SET(POSTFIELDSIZE_LARGE,(curl_off_t)len); SET(COPYPOSTFIELDS,(const char *)body); }
    session.multi=curl_multi_init();
    if (session.multi && curl_multi_add_handle(session.multi,handle)==CURLM_OK) result=3;
done:
    free(request);
    session.easy=handle; session.headers=headers;
    if (!result) finish_transfer();
    return result;
#undef SET
}

// 3 means in progress; 4 means the caller should consume terminal input.
// Every step is bounded even when the peer sends no bytes for several minutes.
uint64_t term_img_step(uint64_t keyboard) {
    if(pv_active())return pv_step(keyboard);
    int active=0, count=0;
    uint64_t result=0;
    if (!session.multi) return 0;
    if (curl_multi_perform(session.multi,&active)!=CURLM_OK) goto done;
    if (active) {
        struct curl_waitfd input={STDIN_FILENO,CURL_WAIT_POLLIN,0};
        if (curl_multi_poll(session.multi,keyboard?&input:NULL,keyboard?1:0,50,&count)!=CURLM_OK) goto done;
        return input.revents ? 4 : 3;
    }
    CURLMsg *msg=curl_multi_info_read(session.multi,&count);
    if (msg && msg->msg==CURLMSG_DONE) {
        CURLcode status=msg->data.result;
        long http=0;
        if (status==CURLE_OK && curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&http)==CURLE_OK && http>=100) result=(uint64_t)http;
        else if (status==CURLE_OPERATION_TIMEDOUT) result=1;
        else if (status==CURLE_WRITE_ERROR) result=2;
    }
done:
    finish_transfer();
    return result;
}

uint64_t term_img_read(uint8_t *out,size_t cap) {
    size_t n=session.len;
    if (n && n<=cap) {
        memcpy(out,session.reply,n);
        free(session.reply);session.reply=NULL;session.len=session.capacity=0;
    }
    return n;
}

uint64_t term_gpt_read(uint64_t status,uint8_t *out,size_t cap) {
    if(pv_active())return pv_read(status,out,cap);
    if(session.easy) {
        long code=0;
        if(curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK || code!=200)return 0;
    }
    return gpt_drain((const char*)session.reply,session.len,(unsigned)status,out,cap);
}
uint64_t term_gpt_stop(void) {
    pv_cancel();
    finish_transfer();gpt_reset();free(session.reply);
    session.reply=NULL;session.len=session.capacity=0;
    return 0;
}
