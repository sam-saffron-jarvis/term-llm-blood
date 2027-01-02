// One foreground command per process. Only the native TLS layer sees the
// delegated token. No token in argv, environment, response buffers or errors.
#include "macos/compat.h"
#include "internal/llm/providers/responses/responses.h"
#include <curl/curl.h>
#include <openssl/sha.h>
#include <poll.h>
#include <stdint.h>
#include <sys/random.h>
#include <time.h>
extern int provider_active(void);
extern void provider_close(void),provider_cancel(void);
extern uint64_t provider_step(uint64_t),provider_read(uint64_t,uint8_t*,size_t);
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern uint64_t cfg_open_image(const char *,char *,size_t,char *,size_t,uint8_t *,size_t);
extern void gpt_reset(void);
extern char *gpt_prepare(const uint8_t *,size_t);
extern size_t gpt_drain(const char *,size_t,unsigned,uint8_t *,size_t);
extern void gpt_rewind(void),gpt_fail(const char *);
extern int img_valid_root(const char *);
// Go's limits for a hosted model. There is no total deadline unless the caller
// asks for one: a long answer may stream for as long as bytes keep arriving.
#define HEADER_WAIT_MS 120000u    // http.Transport.ResponseHeaderTimeout
#define STALL_MS 300000u          // stream.StallTimeout
#define RETRY_WINDOW_MS 1800000u  // DefaultRetryConfig.MaxElapsedTime
#define ERROR_BODY_LIMIT 65536u
// One Responses POST and its retries; body stays non-NULL until it is dropped.
typedef struct {
    char endpoint[4096],account[64],notice[64];
    char *body;
    uint64_t started,deadline,last,retry_at;
    unsigned attempts;
    int reauthorized,answered;
    GptHttpHeaders headers;
} Post;
static struct {
    char root[2048], token[8192];
    unsigned char *reply;
    size_t len,capacity,limit;
    int ready, posted, foreground;
    CURLM *multi;
    CURL *easy;
    struct curl_slist *headers;
    Post post;
} session;

// Borrow the actual native transport root, not a second config projection.
const char *tool_img_root(void) { return session.ready ? session.root : NULL; }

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

static void drop_post(void) {
    if (session.post.body) {
        explicit_bzero(session.post.body,strlen(session.post.body));
        free(session.post.body);
    }
    explicit_bzero(&session.post,sizeof session.post);
}

static uint64_t reset_image(void) {
    finish_transfer();
    drop_post();
    free(session.reply);
    gpt_reset();
    explicit_bzero(&session,sizeof session);
    return 0;
}

uint64_t term_img_close(void) {
    provider_close();
    return reset_image();
}

// When only the reviewer uses ChatGPT, retain the foreground provider.
uint64_t term_guard_open(const uint8_t *path,size_t n,uint8_t *out,size_t cap) {
    char file[4096];
    if(provider_active() || session.easy || session.post.retry_at)return 0;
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
    uint64_t result=term_guard_open(path,n,out,cap);
    if (result)session.foreground=1;
    return result;
}

// The guard-opened session now belongs to the main conversation, which may use
// the handover rules its discovery returns.
uint64_t term_img_foreground(void) {
    session.foreground=session.ready;
    return (uint64_t)session.ready;
}

int img_refusal_scope(char *root,size_t rlen,char *token,size_t tlen) {
    if (!session.ready || !session.foreground || strlen(session.root)>=rlen || strlen(session.token)>=tlen) return 0;
    strcpy(root,session.root);
    strcpy(token,session.token);
    return 1;
}

// The factory has already validated the exact route and pinned the credentials
// used for discovery. Installation does not read a changed file or start I/O.
void img_refusal_install(const char *root,const char *token) {
    reset_image();
    strcpy(session.root,root);
    strcpy(session.token,token);
    session.ready=1;
    session.foreground=1;
}

static uint64_t now_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)) return 0;
    return (uint64_t)now.tv_sec*1000+(uint64_t)now.tv_nsec/1000000;
}

// Tests may shorten a wait; no setting can lengthen or disable one.
static uint64_t wait_limit(uint64_t normal) {
    const char *value=getenv("TERM_LLM_TEST_STREAM_IDLE_MS");
    unsigned long long ms=value?strtoull(value,NULL,10):0;
    return ms && ms<normal ? ms : normal;
}

static size_t receive(char *data,size_t size,size_t count,void *ctx) {
    (void)ctx;
    if (!size || !count || count>(session.limit-session.len)/size) return 0;
    size_t amount=size*count,keep=amount;
    if (session.post.body) {
        session.post.last=now_ms();
        long code=0;
        if (curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK) return 0;
        // Only the start of an error body is needed to classify it.
        if (code!=200) {
            size_t room=session.len<ERROR_BODY_LIMIT?ERROR_BODY_LIMIT-session.len:0;
            if (keep>room) keep=room;
            if (!keep) return amount;
        }
    }
    size_t need=session.len+keep;
    if (need>session.capacity) {
        size_t cap=session.capacity?session.capacity:16384;
        while (cap<need) cap*=2;
        if (cap>session.limit) cap=session.limit;
        void *next=realloc(session.reply,cap);
        if (!next) return 0;
        session.capacity=cap; session.reply=next;
    }
    memcpy(session.reply+session.len,data,keep);session.len=need;
    return amount;
}

static size_t header_line(char *data,size_t size,size_t count,void *ctx) {
    (void)ctx;
    size_t n=size*count;
    session.post.last=now_ms();
    if (n>2) gpt_http_header(&session.post.headers,data,n);
    else {
        long code=0;
        if (curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&code)==CURLE_OK && code>=200) session.post.answered=1;
    }
    return n;
}

static int append(struct curl_slist **list,const char *value) {
    struct curl_slist *newlist=curl_slist_append(*list,value);
    if (!newlist) return 0;
    *list=newlist; return 1;
}

// Go picks a warm prompt cache with session_id. One command's rounds share one.
static const char *routing_id(void) {
    static char id[37];
    unsigned char r[16];
    if (*id) return id;
    if (getrandom(r,sizeof r,0)!=sizeof r) return NULL;
    r[6]=(r[6]&15)|64; r[8]=(r[8]&63)|128;
    snprintf(id,sizeof id,"%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
             r[0],r[1],r[2],r[3],r[4],r[5],r[6],r[7],r[8],r[9],r[10],r[11],r[12],r[13],r[14],r[15]);
    return id;
}

// Go's delegatedIdentity: a stable, non-secret account ID for one proxy route
// and caller, "proxy-" + hex(sha256(root NUL token)[:12]).
static int account_header(char *out,size_t cap,const char *prefix,int n) {
    unsigned char buffer[sizeof session.root+1024+sizeof session.token],sum[SHA256_DIGEST_LENGTH];
    char *root=(char *)buffer;
    int used=snprintf(root,sizeof session.root+1024,"%s%.*s",session.root,n,prefix);
    if (used<0 || (size_t)used>=sizeof session.root+1024) return 0;
    // Compare roots as Go does: lower-case origin and no default port.
    char *authority=strstr(root,"://");
    if (!authority) return 0;
    authority+=3;
    char *path=authority+strcspn(authority,"/");
    for (char *p=root;p<path;p++) if (*p>='A' && *p<='Z') *p+='a'-'A';
    const char *port=!strncmp(root,"https:",6)?":443":":80";
    size_t width=strlen(port);
    if ((size_t)(path-authority)>width && !memcmp(path-width,port,width)) {
        memmove(path-width,path,strlen(path)+1);
        used-=(int)width;
    }
    size_t token=strlen(session.token);
    memcpy(buffer+used+1,session.token,token);
    SHA256(buffer,(size_t)used+1+token,sum);
    explicit_bzero(buffer,sizeof buffer);
    char hex[25];
    for (int i=0;i<12;i++) snprintf(hex+i*2,3,"%02x",sum[i]);
    snprintf(out,cap,"ChatGPT-Account-ID: proxy-%s",hex);
    return 1;
}

// Build and start one transfer. ms is the total time left, or 0 for none.
static int start(const char *endpoint,const char *body,size_t len,unsigned action,uint64_t ms,int discovery) {
    CURL *handle=curl_easy_init();
    if (!handle) return 0;
    struct curl_slist *headers=NULL;
    int result=0;
    char auth[8240],routing[64];
    snprintf(auth,sizeof auth,"Authorization: Bearer %s",session.token);
    int ok=append(&headers,auth);
    explicit_bzero(auth,sizeof auth);
    if (!ok || !append(&headers,action==3?"Accept: text/event-stream":"Accept: application/json") ||
        !append(&headers,"X-Term-LLM-Proxy-App: term-llm-blood")) goto done;
    if (discovery && !append(&headers,"X-Term-LLM-Proxy-Capabilities: classification, classification-default, "
        "classification-names, embedding-names, embedding-default, stall-guard, mcp, on-refusal")) goto done;
    if (action && (!append(&headers,"originator: term-llm") || !append(&headers,"Expect:") ||
                   !append(&headers,"Content-Type: application/json"))) goto done;
    if (action==3) {
        const char *id=routing_id();
        if (!id) goto done;
        snprintf(routing,sizeof routing,"session_id: %s",id);
        if (!append(&headers,routing) || !append(&headers,session.post.account)) goto done;
        memset(&session.post.headers,0,sizeof session.post.headers);
        session.post.answered=0;
        session.post.last=now_ms();
    }
#define SET(k,v) do { if (curl_easy_setopt(handle,CURLOPT_##k,v)!=CURLE_OK) goto done; } while(0)
    SET(URL,endpoint); SET(HTTPHEADER,headers); SET(PROXY,""); SET(NOSIGNAL,1L);
    SET(FOLLOWLOCATION,0L); SET(PROTOCOLS_STR,"https,http"); SET(SSL_VERIFYPEER,1L); SET(SSL_VERIFYHOST,2L);
    SET(USERAGENT,"term-llm/blood"); SET(WRITEFUNCTION,receive);
    SET(CONNECTTIMEOUT_MS,10000L); SET(TIMEOUT_MS,(long)ms);
    if (action==3) SET(HEADERFUNCTION,header_line);
    if (action && action!=4) { SET(POSTFIELDSIZE_LARGE,(curl_off_t)len); SET(COPYPOSTFIELDS,(const char *)body); }
#undef SET
    session.multi=curl_multi_init();
    if (session.multi && curl_multi_add_handle(session.multi,handle)==CURLM_OK) result=1;
done:
    session.easy=handle; session.headers=headers;
    if (!result) finish_transfer();
    return result;
}

static int resend(void) {
    uint64_t now=now_ms();
    uint64_t left=!session.post.deadline?0:session.post.deadline>now?session.post.deadline-now:1;
    return start(session.post.endpoint,session.post.body,strlen(session.post.body),3,left,0);
}

// GET the catalogue, then perform at most one image POST. No redirects or
// alternate providers. Only a Responses POST that was refused is sent again.
uint64_t term_img_http(const uint8_t *prefix,size_t n,const uint8_t *body,size_t len,
                       uint64_t action,uint64_t ms) {
    int discovery=action==5;
    if (discovery)action=0;
    if (session.easy || session.post.retry_at || !session.ready || session.posted ||
        (!ms && action!=3) || ms>86400000 || action>4) return 0;
    char endpoint[4096];
    if (action) {
        if ((action==4 ? len!=0 : !len) || n<2 || n>1024 || prefix[0]!='/' || prefix[n-1]=='/') return 0;
        for (size_t i=0;i<n;i++) {
            unsigned char ch=prefix[i];
            if (ch=='/' && i && prefix[i-1]=='/') return 0;
            if (!((ch>='a'&&ch<='z')||(ch>='A'&&ch<='Z')||(ch>='0'&&ch<='9')||ch=='/'||ch=='_'||ch=='-'||ch=='~'||ch=='.')) return 0;
            if (i && ch=='.' && prefix[i-1]=='/' &&
                (i+1==n || prefix[i+1]=='/' || (prefix[i+1]=='.' && (i+2==n || prefix[i+2]=='/')))) return 0;
        }
        if(action==3)snprintf(endpoint,sizeof endpoint,"%s%.*s/responses",session.root,(int)n,(const char*)prefix);
        else if(action==4)snprintf(endpoint,sizeof endpoint,"%s%.*s/models?client_version=0.177.1",session.root,(int)n,(const char*)prefix);
        else snprintf(endpoint,sizeof endpoint,"%s%.*s/images/%s",session.root,(int)n,(const char*)prefix,action==1?"generations":"edits");
        if(action==1 || action==2)session.posted=1;
    } else snprintf(endpoint,sizeof endpoint,"%s/_proxy/client/v2/providers",session.root);
    session.limit=action==4?8u*1024*1024:action?36u*1024*1024:1024*1024;
    session.len=0;
    drop_post();
    if (action!=3) return start(endpoint,(const char *)body,len,(unsigned)action,ms,discovery)?3:0;
    char *request=gpt_prepare(body,len);
    if (!request) return 0;
    session.post.body=request;
    session.post.started=now_ms();
    // The caller keeps the exact deadline. This backstop sits just past it, so
    // millisecond rounding cannot make the transfer report the expiry first.
    session.post.deadline=ms?session.post.started+ms+10:0;
    memcpy(session.post.endpoint,endpoint,strlen(endpoint)+1);
    if (!account_header(session.post.account,sizeof session.post.account,(const char *)prefix,(int)n) ||
        !resend()) return 0;
    return 3;
}

// A Responses POST finished. Nothing has been shown unless the status is 200,
// so only an error status is ever sent again.
static uint64_t post_done(CURLcode status,long http) {
    finish_transfer();
    if (status==CURLE_OPERATION_TIMEDOUT) return 1;
    if (http<300 && status!=CURLE_OK) return status==CURLE_WRITE_ERROR?2:0;
    if (http==200) return 200;
    if (http<100) return 0;
    uint64_t now=now_ms();
    // The error body is only classified, never given to the response decoder.
    const char *body=(const char *)session.reply;
    size_t size=session.len;
    session.len=0;
    char message[320];
    gpt_status_message(message,sizeof message,(unsigned)http,&session.post.headers,body,size);
    // A refused request would be refused again, so it is never resent.
    if (gpt_note_http_refusal(body, size, message, session.token)) return (uint64_t)http;
    // Go re-authenticates once. A proxy that refreshed its own credential
    // after rejecting the request accepts the same delegated token then.
    if ((http==401 || http==403) && !session.post.reauthorized) {
        session.post.reauthorized=1;
        session.post.retry_at=now;
        return 3;
    }
    if (gpt_retryable_status((unsigned)http)) {
        uint64_t wait=gpt_retry_after(&session.post.headers,(unsigned)http,body,size);
        int asked=wait!=0;
        if (!wait) {
            unsigned random=0;
            if (getrandom(&random,sizeof random,0)!=sizeof random) random=500;
            wait=gpt_retry_backoff(session.post.attempts+1,random);
        }
        uint64_t elapsed=now-session.post.started;
        uint64_t window=elapsed<RETRY_WINDOW_MS?RETRY_WINDOW_MS-elapsed:0;
        if (wait<=window) {
            session.post.reauthorized=0;
            session.post.retry_at=now+wait;
            snprintf(session.post.notice,sizeof session.post.notice,"%u %llu.%03llu",++session.post.attempts,
                     (unsigned long long)(wait/1000),(unsigned long long)(wait%1000));
            return 3;
        }
        char delay[32],rest[32];
        gpt_duration(delay,sizeof delay,wait);
        gpt_duration(rest,sizeof rest,window);
        size_t used=strlen(message);
        snprintf(message+used,sizeof message-used,
                 " Not retried: %s %s exceeds the remaining retry window of %s (30 minutes in total).",
                 asked?"retry-after":"the next wait of",delay,rest);
    }
    gpt_fail(message);
    return (uint64_t)http;
}

// Waiting to send again. Keys, signals and deadlines stay responsive.
static uint64_t backoff_step(uint64_t keyboard) {
    uint64_t now=now_ms();
    if (session.post.deadline && now>=session.post.deadline) { session.post.retry_at=0; return 1; }
    if (now>=session.post.retry_at) { session.post.retry_at=0; return resend()?3:0; }
    uint64_t left=session.post.retry_at-now;
    struct pollfd input={STDIN_FILENO,POLLIN,0};
    int ready=poll(&input,keyboard?1:0,left<50?(int)left:50);
    return ready>0 && input.revents ? 4 : 3;
}

static int stalled(void) {
    uint64_t limit=wait_limit(session.post.answered?STALL_MS:HEADER_WAIT_MS);
    if (now_ms()-session.post.last<limit) return 0;
    char wait[32],message[128];
    gpt_duration(wait,sizeof wait,limit);
    snprintf(message,sizeof message,session.post.answered?
             "ChatGPT stream stalled: nothing received for %s.":
             "ChatGPT sent no response headers within %s.",wait);
    gpt_fail(message);
    return 1;
}

// 3 means in progress; 4 means the caller should consume terminal input.
// Every step is bounded even when the peer sends no bytes for several minutes.
uint64_t term_img_step(uint64_t keyboard) {
    if(provider_active())return provider_step(keyboard);
    if(session.post.retry_at)return backoff_step(keyboard);
    int active=0, count=0;
    uint64_t result=0;
    if (!session.multi) return 0;
    if (curl_multi_perform(session.multi,&active)!=CURLM_OK) goto done;
    if (active) {
        struct curl_waitfd input={STDIN_FILENO,CURL_WAIT_POLLIN,0};
        if (curl_multi_poll(session.multi,keyboard?&input:NULL,keyboard?1:0,50,&count)!=CURLM_OK) goto done;
        if (session.post.body && stalled()) { result=1; goto done; }
        return input.revents ? 4 : 3;
    }
    CURLMsg *msg=curl_multi_info_read(session.multi,&count);
    if (msg && msg->msg==CURLMSG_DONE) {
        CURLcode status=msg->data.result;
        long http=0;
        if (session.post.body) {
            if (curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&http)!=CURLE_OK) goto done;
            return post_done(status,http);
        }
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
    if(provider_active())return provider_read(status,out,cap);
    size_t waiting=strlen(session.post.notice);
    if(waiting && (status==3 || status==4)) { // "~ATTEMPT SECONDS", once
        if(waiting>=cap)return 0;
        out[0]='~';memcpy(out+1,session.post.notice,waiting);
        session.post.notice[0]=0;
        return waiting+1;
    }
    if(session.easy) {
        long code=0;
        if(curl_easy_getinfo(session.easy,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK || code!=200)return 0;
    }
    size_t written=gpt_drain((const char*)session.reply,session.len,(unsigned)status,out,cap);
    // The decoder keeps partial lines and events itself, so the raw stream it
    // has read is dropped rather than kept or counted against a size limit.
    if(session.post.body) { session.len=0;gpt_rewind(); }
    return written;
}
uint64_t term_gpt_stop(void) {
    provider_cancel();
    finish_transfer();drop_post();gpt_reset();free(session.reply);
    session.reply=NULL;session.len=session.capacity=0;
    return 0;
}
