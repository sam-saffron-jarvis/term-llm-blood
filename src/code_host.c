#define _GNU_SOURCE
#include "code.h"
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define EVAL_MS 2000
#define CELL_MS 2250
#define POLL_MS 20

// One CLI session owns the table; never entered concurrently. The child only
// has the private snapshot, its result socket and (if admitted) its RO reply.
struct cell {
    char id[24];
    pid_t pid;
    int fd;
    uint64_t deadline;
    uint64_t rpc_deadline;
    json_t *receipt;
    struct cm_reply *reply;
    uint32_t read_mask;
    uint32_t calls;
    size_t reply_bytes;
    bool limited;
};
static struct cell cells[8];
static json_t *state;
static uint64_t sequence;

static uint64_t now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return (uint64_t)t.tv_sec*1000 + t.tv_nsec/1000000;
}

static uint64_t earlier(uint64_t a,uint64_t b) {
    return a<b?a:b;
}

// Leave the signal pending so the CLI's watcher handles it as usual.
static bool interrupted(void) {
    sigset_t pending;
    return sigpending(&pending) != 0 || sigismember(&pending,SIGINT) == 1 ||
           sigismember(&pending,SIGTERM) == 1 || sigismember(&pending,SIGHUP) == 1 ||
           sigismember(&pending,SIGQUIT) == 1;
}

static void finish(struct cell *c) {
    if (c->pid > 0) {
        kill(c->pid,SIGKILL);
        while (waitpid(c->pid,NULL,0)<0 && errno==EINTR) {}
        close(c->fd);
        c->pid=0;
    }
    if (c->reply) {
        munmap(c->reply,sizeof *c->reply);
        c->reply=NULL;
    }
}

static void forget(struct cell *c) {
    finish(c);
    json_decref(c->receipt);
    memset(c,0,sizeof *c);
}

uint64_t term_code_reset(void) {
    for (size_t i=0;i<8;i++) forget(&cells[i]);
    json_decref(state); state=NULL;
    return 0;
}

static json_t *failure(const char *id,const char *reason) {
    return cm_receipt("failed",id,"",reason,10000);
}

static void fail_cell(struct cell *c,const char *reason) {
    finish(c);
    c->receipt=failure(c->id,reason);
}

static json_t *interrupt_cells(void) {
    for (size_t i=0;i<8;i++) {
        struct cell *c=&cells[i];
        if (!c->pid) continue;
        finish(c);
        c->receipt=cm_receipt("cancelled",c->id,"","Interrupted",10000);
    }
    return failure("","Interrupted");
}

static uint32_t tool_bit(const char *name) {
    if (!name) return 0;
    if (!strcmp(name,"read_file")) return CM_READ_FILE;
    if (!strcmp(name,"grep")) return CM_READ_GREP;
    if (!strcmp(name,"glob")) return CM_READ_GLOB;
    return 0;
}

static bool caller_expired(uint64_t caller_end) {
    uint64_t now=now_ms();
    return !now || now>=caller_end;
}

static void collect_final(struct cell *c,const char *data,size_t len,uint64_t caller_end) {
    finish(c);
    json_t *pkt=cm_packet(data,len);
    if (!pkt) {
        c->receipt=failure(c->id,"Script timed out, exhausted limits or failed to start");
        return;
    }
    const char *out=json_string_value(json_object_get(pkt,"output"));
    const char *error=json_string_value(json_object_get(pkt,"error"));
    bool ok=json_is_true(json_object_get(pkt,"ok"));
    json_t *next=NULL;
    if (ok) {
        // Prepare against a private reference; don't publish if interrupted
        // during packet validation or the potentially allocating state merge.
        next=json_incref(state);
        if (cm_commit(&next,json_object_get(pkt,"writes"))) {
            json_decref(next); next=NULL;
            ok=false; error="State size limit exceeded";
        }
    }
    c->receipt=cm_receipt(ok?"completed":"failed",c->id,out,error,10000);
    // A buffered terminal packet may have finished before the cell deadline
    // even if collected later; the child enforced its own evaluator budget.
    if (interrupted() || caller_expired(caller_end)) {
        json_decref(c->receipt);
        c->receipt=failure(c->id,"Script interrupted or timed out");
    } else if (next && c->receipt) {
        json_decref(state);
        state=next;
        next=NULL;
    }
    json_decref(next);
    json_decref(pkt);
}

static const char limit_reply[]="{\"error\":\"limit_exceeded\"}";

static const char *rejection(const char *err) {
    if (err && !strcmp(err,"unknown_tool")) return "{\"error\":\"unknown_tool\"}";
    if (err && !strcmp(err,"invalid_arguments")) return "{\"error\":\"invalid_arguments\"}";
    if (err && !strcmp(err,"tool_unavailable")) return "{\"error\":\"tool_unavailable\"}";
    return NULL;
}

static void broker(struct cell *c,const char *data,size_t len,uint32_t authority,
                   uint64_t deadline,uint64_t caller_end) {
    uint32_t id=c->calls+1;
    json_t *request=cm_request(data,len,id);
    if (!request || c->limited) {
        json_decref(request);
        fail_cell(c,"Invalid Code Mode broker request");
        return;
    }
    const char *name=json_string_value(json_object_get(request,"name"));
    const size_t remaining=CM_MAX_REPLY_TOTAL-c->reply_bytes;
    const char *wire=NULL;
    char *encoded=NULL;
    c->calls=id;
    // Reserve a worst-case reply before dispatch, and room to reject the
    // next request. Once limited, no more requests can reach native tools.
    if (id>CM_MAX_CALLS || remaining<CM_MAX_REPLY+sizeof limit_reply-1) {
        c->limited=true;
        wire=limit_reply;
    } else if (!(tool_bit(name) & c->read_mask & authority)) {
        wire=rejection("unknown_tool");
    } else {
        cm_local_begin(deadline);
        bool stopped=cm_local_stop();
        const char *err=NULL;
        char *text=stopped?NULL:cm_lt_invoke(c->read_mask & authority,name,
                                         json_object_get(request,"arguments"),&err);
        stopped=cm_local_stop();
        cm_local_end();
        if (stopped) {
            encoded=cm_tool_reply("",true,true);
        } else {
            wire=text?NULL:rejection(err);
            if (!wire) encoded=cm_tool_reply(text?text:(err?err:"Local tool failed"),!text,false);
        }
        free(text);
        if (!wire) wire=encoded;
    }
    json_decref(request);
    if (interrupted() || caller_expired(earlier(c->rpc_deadline,caller_end))) {
        fail_cell(c,"Script interrupted or timed out");
    } else {
        size_t used=wire?strnlen(wire,CM_MAX_REPLY+1):0;
        if (!used || used>remaining || used>CM_MAX_REPLY) {
            fail_cell(c,"Cannot encode Code Mode broker reply");
        } else {
            c->reply_bytes+=used;
            cm_reply_publish(c->reply,id,wire,used);
        }
    }
    free(encoded);
}

// Peek the seqpacket tag without draining a queued Q during passive or
// unrelated harvesting. Only dispatch()'s positive selected wait sets end.
static void harvest(struct cell *c,uint32_t authority,uint64_t end,uint64_t caller_end) {
    if (!c->pid || interrupted() || caller_expired(caller_end)) return;
    char tag;
    ssize_t n=recv(c->fd,&tag,1,MSG_DONTWAIT|MSG_PEEK|MSG_TRUNC);
    if (n<0 && (errno==EAGAIN || errno==EINTR) && now_ms()<c->deadline) return;
    if (n<=0) {
        fail_cell(c,"Script timed out, exhausted limits or failed to start");
        return;
    }
    if (tag=='Q') {
        if (!c->reply || n>CM_MAX_REQUEST) {
            fail_cell(c,"Invalid Code Mode broker request");
            return;
        }
        if (now_ms()>=c->rpc_deadline) {
            fail_cell(c,"Script timed out");
            return;
        }
        uint64_t deadline=earlier(c->rpc_deadline,earlier(end,caller_end));
        if (!end || now_ms()>=deadline || interrupted()) return;
        char data[CM_MAX_REQUEST];
        ssize_t got=recv(c->fd,data,sizeof data,MSG_DONTWAIT|MSG_TRUNC);
        if (got==n) broker(c,data,(size_t)got,authority,deadline,caller_end);
        else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode broker request");
        return;
    }
    if (n>CM_MAX_PACKET) {
        fail_cell(c,"Invalid Code Mode terminal packet");
        return;
    }
    if (interrupted() || caller_expired(caller_end)) return;
    char data[CM_MAX_PACKET];
    ssize_t got=recv(c->fd,data,sizeof data,MSG_DONTWAIT|MSG_TRUNC);
    if (got==n) collect_final(c,data,(size_t)got,caller_end);
    else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode terminal packet");
}

static int start(struct cell *c,const char *code,uint32_t offered,uint64_t caller_end) {
    char *snapshot=json_dumps(state,JSON_COMPACT), *roster_wire=NULL;
    uint32_t mask=0;
    struct cm_reply *rw=NULL;
    const struct cm_reply *ro=NULL;
    int rc=-1;
    if (!snapshot) goto done;
    if (offered) {
        json_t *roster=cm_lt_describe(offered);
        if (!json_is_array(roster)) { json_decref(roster); goto done; }
        size_t i; json_t *entry;
        json_array_foreach(roster,i,entry) {
            uint32_t bit=tool_bit(json_string_value(json_object_get(entry,"name")));
            if (!(bit & offered) || (bit & mask)) {
                json_decref(roster);
                goto done;
            }
            mask|=bit;
        }
        if (mask) roster_wire=json_dumps(roster,JSON_COMPACT);
        json_decref(roster);
        if (mask && (!roster_wire || cm_reply_open(&rw,&ro))) goto done;
    }
    if (interrupted() || now_ms()>=caller_end) goto done;
    int pair[2];
    if (socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair)) goto done;
    pid_t owner=getpid();
    uint64_t fork_ms=now_ms();
    pid_t pid=fork();
    if (pid==0) {
        if (prctl(PR_SET_PDEATHSIG,SIGKILL) || getppid()!=owner) _exit(1);
        if (dup2(pair[1],3)<0 || close_range(4,~0u,0)) _exit(1);
        close(0); close(1); close(2);
        sigset_t empty; sigemptyset(&empty);
        if (clearenv() || sigprocmask(SIG_SETMASK,&empty,NULL)) _exit(1);
        signal(SIGALRM,SIG_DFL); alarm(3);
        if (cm_isolate(3)) _exit(1);
        char *packet=cm_eval(code,snapshot,EVAL_MS,roster_wire,ro);
        if (!packet) _exit(1);
        size_t len=strnlen(packet,CM_MAX_PACKET+1);
        if (len>CM_MAX_PACKET || write(3,packet,len)!=(ssize_t)len) _exit(1);
        _exit(0);
    }
    if (ro) { munmap((void *)ro,sizeof *ro); ro=NULL; }
    close(pair[1]);
    if (pid<0) { close(pair[0]); goto done; }
    c->pid=pid; c->fd=pair[0]; c->deadline=fork_ms+CELL_MS;
    c->rpc_deadline=fork_ms+EVAL_MS;
    c->read_mask=mask; c->reply=rw; rw=NULL;
    snprintf(c->id,sizeof c->id,"s%llu",(unsigned long long)++sequence);
    rc=0;
 done:
    if (ro) munmap((void *)ro,sizeof *ro);
    if (rw) munmap(rw,sizeof *rw);
    free(roster_wire);
    free(snapshot);
    return rc;
}

static void wait_selected(struct cell *c,uint32_t authority,uint64_t end,uint64_t caller_end) {
    while (c->pid && !interrupted()) {
        uint64_t now=now_ms();
        if (now>=caller_end) {
            fail_cell(c,"Script timed out");
            break;
        }
        if (now>=c->deadline || now>=end) {
            harvest(c,0,0,caller_end);
            break;
        }
        harvest(c,authority,end,caller_end);
        if (!c->pid || interrupted()) break;
        now=now_ms();
        uint64_t wake=earlier(c->deadline,earlier(end,caller_end));
        if (now>=wake) continue;
        struct pollfd p={c->fd,POLLIN,0};
        int rc=poll(&p,1,(int)earlier(POLL_MS,wake-now));
        if (rc<0 && errno!=EINTR) fail_cell(c,"Cannot wait for cell");
    }
}

static json_t *dispatch(const char *name,json_t *args,uint32_t authority,uint64_t caller_end) {
    const char *reason=cm_validate(name,args);
    if (reason) return failure("",reason);
    if (interrupted()) return interrupt_cells();
    bool spawn=!strcmp(name,"spawn_script"), cancel=!strcmp(name,"cancel_script");
    const char *id=spawn?"":json_string_value(json_object_get(args,"cell_id"));
    struct cell *c=NULL;
    for (size_t i=0;i<8;i++) {
        struct cell *slot=&cells[i];
        if (spawn ? !slot->id[0] : !strcmp(slot->id,id)) c=slot;
    }
    if (!c) return failure(id,spawn?"Eight pending cells; collect or cancel one":"Unknown or collected cell");
    if (cancel) {
        // Cancel before touching any queued request or staged terminal write.
        if (c->pid) {
            finish(c);
            c->receipt=cm_receipt("cancelled",c->id,"","",10000);
        }
    } else {
        if (!state) state=json_object();
        if (!state) return failure(id,"Cannot allocate cell state");
        json_t *w=json_object_get(args,"max_wait");
        uint64_t wait_ms=1000*(json_is_integer(w)?json_integer_value(w):60);
        uint64_t end=now_ms()+wait_ms;
        // Preserve prior terminal receipts and state from completed siblings;
        // this pass never consumes an unrelated cell's queued request.
        for (size_t i=0;i<8;i++) {
            if (&cells[i]!=c) harvest(&cells[i],0,0,caller_end);
        }
        if (interrupted()) return interrupt_cells();
        if (now_ms()>=caller_end) {
            if (c->pid) fail_cell(c,"Script timed out");
            else if (spawn) return failure("","Script timed out");
        }
        if (spawn && start(c,json_string_value(json_object_get(args,"code")),authority,caller_end)) {
            if (interrupted()) return interrupt_cells();
            return failure("","Cannot start cell");
        }
        if (wait_ms) wait_selected(c,authority,end,caller_end);
        else if (!spawn) harvest(c,0,0,caller_end);
    }
    if (interrupted()) return interrupt_cells();
    if (c->pid) return cm_receipt(spawn?"running":"yielded",c->id,"","",10000);
    json_t *r=c->receipt; c->receipt=NULL;
    if (!r) r=failure(c->id,"Cell failed");
    json_t *cap=json_object_get(args,"max_output_tokens");
    if (r && json_is_integer(cap)) {
        json_t *trimmed=cm_receipt(json_string_value(json_object_get(r,"status")),c->id,
          json_string_value(json_object_get(r,"output")),json_string_value(json_object_get(r,"error")),json_integer_value(cap));
        json_decref(r);r=trimmed;
    }
    forget(c);
    return r;
}

uint64_t term_code_run(const uint8_t *name,size_t n,const uint8_t *args,size_t len,
                       uint64_t read_mask,uint64_t budget_ms,uint8_t *out,size_t cap) {
    uint64_t start_ms=now_ms();
    if (!start_ms || n>32 || !n || memchr(name,0,n) || len>CM_MAX_PACKET) return 0;
    char tool[33]; memcpy(tool,name,n);tool[n]=0;
    json_t *input=json_loadb((const char*)args,len,JSON_REJECT_DUPLICATES,NULL);
    json_t *r=json_is_object(input)?dispatch(tool,input,read_mask & CM_READ_MASK,start_ms+earlier(budget_ms,CELL_MS)):
                                  failure("","Expected JSON object");
    json_decref(input);
    if (!r) return 0;
    size_t size=json_dumpb(r,(char*)out,cap,JSON_COMPACT);
    json_decref(r);return size<=cap?size:0;
}
