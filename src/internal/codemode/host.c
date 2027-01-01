#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/codemode/code.h"
#include "internal/codemode/bridge_rpc.h"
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
#define CODE_BRIDGE_WALL_SECONDS 180
#define CODE_BRIDGE_WALL_MS (1000U * CODE_BRIDGE_WALL_SECONDS)
#define CODE_BRIDGE_ROSTER_BYTES 65536
#define CELL_SLOTS 8

struct observation {
    uint64_t deadline;
    unsigned max_tokens;
    bool spawn;
};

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

    // Only interactive bridged cells hold a roster and a pending callback.
    json_t *roster;
    json_t *pending;
    bool claimed;
    bool admitted;
    struct observation observation;
};
static struct cell cells[CELL_SLOTS];
static struct cell bridge_cells[CELL_SLOTS];
static json_t *state;
static json_t *bridge_state;
static uint64_t bridge_epoch;
static bool bridge_bound;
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
    json_decref(c->roster);
    json_decref(c->pending);
    memset(c,0,sizeof *c);
}

uint64_t term_code_reset(void) {
    for (size_t i=0;i<CELL_SLOTS;i++) forget(&cells[i]);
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
    for (size_t i=0;i<CELL_SLOTS;i++) {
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

static void collect_final(struct cell *c,const char *data,size_t len,uint64_t caller_end,
                          json_t **session_state) {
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
        next=json_incref(*session_state);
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
        json_decref(*session_state);
        *session_state=next;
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
    if (got==n) collect_final(c,data,(size_t)got,caller_end,&state);
    else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode terminal packet");
}

static int start(struct cell *c,const char *code,uint32_t offered,uint64_t caller_end,
                 json_t *snapshot_state,json_t *bridge_roster) {
    bool bridged=bridge_roster!=NULL;
    char *snapshot=json_dumps(snapshot_state,JSON_COMPACT), *roster_wire=NULL;
    uint32_t mask=0;
    struct cm_reply *rw=NULL;
    const struct cm_reply *ro=NULL;
    int rc=-1;
    if (!snapshot || !CM_ISOLATION_AVAILABLE) goto done;
    if (bridged) {
        roster_wire=json_dumps(bridge_roster,JSON_COMPACT);
        if (!roster_wire || (json_array_size(bridge_roster) && cm_reply_open(&rw,&ro))) goto done;
    } else if (offered) {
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
        signal(SIGALRM,SIG_DFL); alarm(bridged ? CODE_BRIDGE_WALL_SECONDS : 3);
        if (cm_isolate(3)) _exit(1);
        char *packet=cm_eval(code,snapshot,EVAL_MS,roster_wire,ro,bridged);
        if (!packet) _exit(1);
        size_t len=strnlen(packet,CM_MAX_PACKET+1);
        if (len>CM_MAX_PACKET || write(3,packet,len)!=(ssize_t)len) _exit(1);
        _exit(0);
    }
    if (ro) { munmap((void *)ro,sizeof *ro); ro=NULL; }
    close(pair[1]);
    if (pid<0) { close(pair[0]); goto done; }
    c->pid=pid; c->fd=pair[0]; c->deadline=fork_ms+(bridged ? CODE_BRIDGE_WALL_MS : CELL_MS);
    c->rpc_deadline=fork_ms+EVAL_MS;
    c->read_mask=mask; c->reply=rw; rw=NULL;
    c->roster=json_incref(bridge_roster);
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
    for (size_t i=0;i<CELL_SLOTS;i++) {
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
        for (size_t i=0;i<CELL_SLOTS;i++) {
            if (&cells[i]!=c) harvest(&cells[i],0,0,caller_end);
        }
        if (interrupted()) return interrupt_cells();
        if (now_ms()>=caller_end) {
            if (c->pid) fail_cell(c,"Script timed out");
            else if (spawn) return failure("","Script timed out");
        }
        if (spawn && start(c,json_string_value(json_object_get(args,"code")),authority,caller_end,state,NULL)) {
            if (interrupted()) return interrupt_cells();
            return failure("",CM_ISOLATION_AVAILABLE ? "Cannot start cell" : CM_ISOLATION_ERROR);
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

// The interactive pump owns tool effects, and the host owns their exactly-once
// admission. A detached callback can be observed again, but never re-admitted.
static const char callback_unknown[]="Code Mode callback outcome_unknown; not replayed";

uint64_t term_code_bridge_reset(void) {
    for (size_t i=0;i<CELL_SLOTS;i++) forget(&bridge_cells[i]);
    json_decref(bridge_state); bridge_state=NULL;
    bridge_bound=false;
    return bridge_epoch==UINT64_MAX ? 0 : bridge_epoch+1;
}

static struct cell *code_bridge_find(const char *id) {
    for (size_t i=0;i<CELL_SLOTS;i++)
        if (!strcmp(bridge_cells[i].id,id)) return &bridge_cells[i];
    return NULL;
}

static bool code_bridge_roster_has(json_t *roster,const char *name) {
    size_t i; json_t *entry;
    json_array_foreach(roster,i,entry) {
        const char *listed=json_string_value(json_object_get(entry,"name"));
        if (listed && !strcmp(listed,name)) return true;
    }
    return false;
}

static json_t *code_bridge_roster(const uint8_t *wire,size_t len) {
    if (!wire || !len || len>CODE_BRIDGE_ROSTER_BYTES) return NULL;
    json_t *roster=json_loadb((const char *)wire,len,JSON_REJECT_DUPLICATES,NULL);
    if (!json_is_array(roster) || json_array_size(roster)>CM_RPC_MAX_ROSTER) goto invalid;
    size_t i; json_t *entry;
    json_array_foreach(roster,i,entry) {
        json_t *field=json_object_get(entry,"name");
        const char *name=json_string_value(field);
        if (!name || !cm_rpc_request_name(name,json_string_length(field)) ||
            !json_is_object(json_object_get(entry,"inputSchema")) ||
            !json_is_string(json_object_get(entry,"description"))) goto invalid;
        for (size_t k=0;k<i;k++)
            if (!strcmp(name,json_string_value(json_object_get(json_array_get(roster,k),"name"))))
                goto invalid;
    }
    return roster;
 invalid:
    json_decref(roster);
    return NULL;
}

static bool code_bridge_unknown(const struct cell *c) {
    return c->pending && c->admitted;
}

static void code_bridge_interrupt(void) {
    for (size_t i=0;i<CELL_SLOTS;i++) {
        struct cell *c=&bridge_cells[i];
        if (!c->pid) continue;
        finish(c);
        c->receipt=cm_receipt("cancelled",c->id,"",code_bridge_unknown(c)?callback_unknown:"Interrupted",10000);
    }
}

static bool code_bridge_peer_closed(const struct cell *c) {
    struct pollfd p={c->fd,POLLIN,0};
    int rc=poll(&p,1,0);
    return (rc<0 && errno!=EINTR) ||
           (rc>0 && (p.revents & (POLLHUP|POLLERR|POLLNVAL)));
}

static void code_bridge_publish(struct cell *c,const char *wire,size_t bytes) {
    if (!bytes || bytes>CM_MAX_REPLY || bytes>CM_MAX_REPLY_TOTAL-c->reply_bytes) {
        fail_cell(c,"Cannot encode Code Mode broker reply");
        return;
    }
    c->reply_bytes+=bytes;
    cm_reply_publish(c->reply,c->calls,wire,bytes);
}

// Passive harvesting never admits a callback, not even one that is queued
// behind a pending script in a different cell. Once claimed, a request remains
// the only outstanding one for this cell until resolved or killed.
static void code_bridge_harvest(struct cell *c,uint64_t admit_until) {
    if (!c->pid || interrupted()) return;
    if (caller_expired(c->deadline)) {
        fail_cell(c,code_bridge_unknown(c)?callback_unknown:"Code Mode cell wall limit exceeded");
        return;
    }
    if (c->pending) {
        if (code_bridge_peer_closed(c))
            fail_cell(c,code_bridge_unknown(c)?callback_unknown:"Code Mode callback peer closed");
        return;
    }
    char tag;
    ssize_t n=recv(c->fd,&tag,1,MSG_DONTWAIT|MSG_PEEK|MSG_TRUNC);
    if (n<0 && (errno==EAGAIN || errno==EINTR)) return;
    if (n<=0) {
        fail_cell(c,"Script timed out, exhausted limits or failed to start");
        return;
    }
    if (tag=='Q') {
        if (!c->reply || n>CM_MAX_REQUEST || c->limited) {
            fail_cell(c,"Invalid Code Mode broker request");
            return;
        }
        if (!admit_until || caller_expired(admit_until) || interrupted()) return;
        char data[CM_MAX_REQUEST];
        ssize_t got=recv(c->fd,data,sizeof data,MSG_DONTWAIT|MSG_TRUNC);
        if (got<0 && errno==EINTR) return;
        uint32_t id=c->calls+1;
        json_t *request=got==n?cm_bridge_request(data,(size_t)got,id):NULL;
        if (!request) {
            fail_cell(c,"Invalid Code Mode broker request");
            return;
        }
        c->calls=id;
        const char *name=json_string_value(json_object_get(request,"name"));
        if (id>CM_MAX_CALLS || CM_MAX_REPLY_TOTAL-c->reply_bytes<CM_MAX_REPLY+sizeof limit_reply-1) {
            c->limited=true;
            code_bridge_publish(c,limit_reply,sizeof limit_reply-1);
        } else if (!code_bridge_roster_has(c->roster,name)) {
            const char *wire=rejection("unknown_tool");
            code_bridge_publish(c,wire,strlen(wire));
        } else {
            c->pending=request;
            return;
        }
        json_decref(request);
        return;
    }
    if (n>CM_MAX_PACKET) {
        fail_cell(c,"Invalid Code Mode terminal packet");
        return;
    }
    char data[CM_MAX_PACKET];
    ssize_t got=recv(c->fd,data,sizeof data,MSG_DONTWAIT|MSG_TRUNC);
    if (got==n) collect_final(c,data,(size_t)got,c->deadline,&bridge_state);
    else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode terminal packet");
}

static json_t *code_bridge_callback(struct cell *c) {
    const struct observation *o=&c->observation;
    uint64_t deadline=earlier(o->deadline,c->deadline);
    if (interrupted() || caller_expired(deadline)) return NULL;
    if (code_bridge_peer_closed(c)) {
        fail_cell(c,code_bridge_unknown(c)?callback_unknown:"Code Mode callback peer closed");
        return NULL;
    }
    json_t *r=json_pack("{s:s,s:s,s:s,s:s,s:I,s:O,s:O,s:I,s:I,s:b}",
        "status","callback","cell_id",c->id,"output","","error","",
        "request_id",(json_int_t)c->calls,
        "name",json_object_get(c->pending,"name"),"arguments",json_object_get(c->pending,"arguments"),
        "deadline_ms",(json_int_t)deadline,
        "wall_ms",(json_int_t)c->deadline,"resumed",(int)c->admitted);
    if (r) {
        if (interrupted() || caller_expired(deadline)) {
            json_decref(r);
            return NULL;
        }
        c->claimed=true;
        c->admitted=true;
    } else {
        fail_cell(c,code_bridge_unknown(c)?callback_unknown:"Cannot allocate Code Mode callback receipt");
    }
    return r;
}

static json_t *code_bridge_receipt(struct cell *c) {
    if (c->pid) return cm_receipt(c->observation.spawn?"running":"yielded",c->id,"","",10000);
    json_t *r=c->receipt;
    c->receipt=NULL;
    if (!r) r=failure(c->id,"Cell failed");
    if (r && c->observation.max_tokens<10000) {
        json_t *trimmed=cm_receipt(json_string_value(json_object_get(r,"status")),c->id,
            json_string_value(json_object_get(r,"output")),json_string_value(json_object_get(r,"error")),
            c->observation.max_tokens);
        json_decref(r); r=trimmed;
    }
    forget(c);
    return r;
}

static json_t *code_bridge_observe(struct cell *c) {
    while (c->pid && !interrupted()) {
        uint64_t end=earlier(c->deadline,c->observation.deadline);
        code_bridge_harvest(c,end);
        uint64_t now=now_ms();
        if (!c->pid || !now || now>=end || interrupted()) break;
        if (c->pending) {
            json_t *r=code_bridge_callback(c);
            if (r) return r;
            break;
        }
        struct pollfd p={c->fd,POLLIN,0};
        int rc=poll(&p,1,(int)earlier(POLL_MS,end-now));
        if (rc<0 && errno!=EINTR) fail_cell(c,"Cannot wait for cell");
    }
    if (interrupted()) code_bridge_interrupt();
    return code_bridge_receipt(c);
}

static uint64_t code_bridge_dump(json_t *r,uint8_t *out,size_t cap) {
    if (!r) return 0;
    size_t n=json_dumpb(r,(char *)out,cap,JSON_COMPACT);
    json_decref(r);
    return n<=cap?n:0;
}

static json_t *code_bridge_dispatch(const char *name,json_t *args,const uint8_t *roster,size_t roster_len,
                            uint64_t started,uint64_t budget_ms) {
    const char *invalid=cm_validate(name,args);
    if (invalid) return failure("",invalid);
    if (interrupted()) {
        code_bridge_interrupt();
        return failure("","Interrupted");
    }
    bool spawn=!strcmp(name,"spawn_script");
    bool cancel=!strcmp(name,"cancel_script");
    const char *id=spawn?"":json_string_value(json_object_get(args,"cell_id"));
    struct cell *c=code_bridge_find(id);
    if (!c) return failure(id,spawn?"Eight pending cells; collect or cancel one":"Unknown or collected cell");
    if (cancel) {
        // Never read a staged terminal packet when the selected action is cancel.
        if (c->pid) {
            finish(c);
            c->receipt=cm_receipt("cancelled",c->id,"",code_bridge_unknown(c)?callback_unknown:"",10000);
        }
        return code_bridge_receipt(c);
    }
    if (c->claimed) return failure(id,"Code Mode callback is already claimed");
    for (size_t i=0;i<CELL_SLOTS;i++)
        if (&bridge_cells[i]!=c) code_bridge_harvest(&bridge_cells[i],0);
    if (interrupted()) {
        code_bridge_interrupt();
        return failure(id,"Interrupted");
    }
    json_t *wait=json_object_get(args,"max_wait");
    json_t *tokens=json_object_get(args,"max_output_tokens");
    uint64_t wait_ms=1000*(json_is_integer(wait)?(uint64_t)json_integer_value(wait):60);
    uint64_t caller_end=started+earlier(budget_ms,CODE_BRIDGE_WALL_MS);
    if (spawn) {
        if (!bridge_state) bridge_state=json_object();
        if (!bridge_state) return failure("","Cannot allocate cell state");
        json_t *parsed=code_bridge_roster(roster,roster_len);
        if (!parsed) return failure("","Invalid Code Mode bridge roster");
        int rc=start(c,json_string_value(json_object_get(args,"code")),0,caller_end,bridge_state,parsed);
        json_decref(parsed);
        if (rc) return failure("",CM_ISOLATION_AVAILABLE ? "Cannot start code cell" : CM_ISOLATION_ERROR);
    }
    c->observation=(struct observation){
        .deadline=earlier(started+wait_ms,caller_end),
        .max_tokens=json_is_integer(tokens)?(unsigned)json_integer_value(tokens):10000,
        .spawn=spawn,
    };
    if (!wait_ms && spawn) return code_bridge_receipt(c);
    return code_bridge_observe(c);
}

uint64_t term_code_bridge_run(const uint8_t *name,size_t n,const uint8_t *args,size_t len,
                           const uint8_t *roster,size_t roster_len,uint64_t epoch,
                           uint64_t budget_ms,uint8_t *out,size_t cap) {
    uint64_t started=now_ms();
    if (!started || !name || !args || !out || cap<2*CM_MAX_PACKET ||
        !n || n>32 || memchr(name,0,n) || len>CM_MAX_PACKET) return 0;
    if (!epoch || (bridge_bound ? epoch!=bridge_epoch : epoch<=bridge_epoch))
        return code_bridge_dump(failure("","Stale Code Mode bridge grant"),out,cap);
    bridge_bound=true;
    bridge_epoch=epoch;
    char tool[33]; memcpy(tool,name,n); tool[n]=0;
    json_t *input=json_loadb((const char *)args,len,JSON_REJECT_DUPLICATES,NULL);
    json_t *r=json_is_object(input)?code_bridge_dispatch(tool,input,roster,roster_len,started,budget_ms):
                                   failure("","Expected JSON object");
    json_decref(input);
    return code_bridge_dump(r,out,cap);
}

static struct cell *code_bridge_claimed(const uint8_t *cell_id,size_t len,uint64_t epoch,uint64_t request_id) {
    char id[sizeof bridge_cells[0].id];
    if (!bridge_bound || epoch!=bridge_epoch || !cell_id || !len || len>=sizeof id ||
        memchr(cell_id,0,len)) return NULL;
    memcpy(id,cell_id,len); id[len]=0;
    struct cell *c=code_bridge_find(id);
    return c && c->pid && c->pending && c->claimed && c->calls==request_id?c:NULL;
}

uint64_t term_code_bridge_resolve(const uint8_t *cell_id,size_t len,uint64_t epoch,
                               uint64_t request_id,const uint8_t *reply,size_t reply_len,
                               uint8_t *out,size_t cap) {
    if (!out || cap<2*CM_MAX_PACKET) return 0;
    struct cell *c=code_bridge_claimed(cell_id,len,epoch,request_id);
    if (!c) return code_bridge_dump(failure("","Stale Code Mode callback"),out,cap);
    if (interrupted()) {
        code_bridge_interrupt();
        return code_bridge_dump(code_bridge_receipt(c),out,cap);
    }
    const char *name=json_string_value(json_object_get(c->pending,"name"));
    json_t *valid=cm_rpc_reply((const char *)reply,reply_len,!strcmp(name,CM_RPC_SWARM));
    if (!valid || interrupted() || caller_expired(c->deadline) || code_bridge_peer_closed(c)) {
        json_decref(valid);
        fail_cell(c,callback_unknown);
        return code_bridge_dump(code_bridge_receipt(c),out,cap);
    }
    json_decref(valid);
    json_decref(c->pending); c->pending=NULL;
    c->admitted=false;
    c->claimed=false;
    code_bridge_publish(c,(const char *)reply,reply_len);
    return code_bridge_dump(code_bridge_observe(c),out,cap);
}

uint64_t term_code_bridge_yield(const uint8_t *cell_id,size_t len,uint64_t epoch,
                             uint64_t request_id,uint8_t *out,size_t cap) {
    if (!out || cap<2*CM_MAX_PACKET) return 0;
    struct cell *c=code_bridge_claimed(cell_id,len,epoch,request_id);
    if (!c) return code_bridge_dump(failure("","Stale Code Mode callback"),out,cap);
    const char *name=json_string_value(json_object_get(c->pending,"name"));
    if (strcmp(name,CM_RPC_SWARM)) {
        fail_cell(c,callback_unknown);
        return code_bridge_dump(code_bridge_receipt(c),out,cap);
    }
    c->claimed=false;
    if (interrupted()) code_bridge_interrupt();
    else code_bridge_harvest(c,0);
    return code_bridge_dump(code_bridge_receipt(c),out,cap);
}
