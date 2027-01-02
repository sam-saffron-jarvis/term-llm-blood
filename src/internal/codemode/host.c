#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/codemode/receipt.h"
#include "internal/tools/local_tools.h"
#include "internal/codemode/bridge_rpc.h"
#include "internal/codemode/darwin_worker.h"
#include "internal/codemode/images.h"
#include "internal/tools/media.h"
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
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
#define BRIDGE_SLOTS (2 * CELL_SLOTS)
#define OBSERVATION_SLICE_MS 50
#define OUTPUT_SETTLE_MS 20

struct cm_callback {
    json_t *request;
    struct cm_shell_job *shell;
    bool admitted;
    uint64_t next_poll;
};

struct observation {
    uint64_t deadline;
    unsigned max_tokens;
    unsigned max_wait;
    bool poll;
    char tool_call_id[CM_PROVIDER_CALL_ID + 1];
};

// One CLI session owns the table; never entered concurrently. The child only
// has the private snapshot, its result socket and (if admitted) its RO reply.
struct cell {
    char id[CM_CELL_ID_SIZE];
    char label[CM_LABEL_SIZE];
    uint64_t started_ms;
    size_t output_read;
    char *live_output;
    size_t live_size;
    uint64_t live_written_ms;
    struct cm_audit audit;
    struct cm_images images;
    pid_t pid;
    int fd;
    uint64_t deadline;
    uint64_t rpc_deadline;
    json_t *receipt;
    struct cm_reply *reply;
    bool can_call;
    uint32_t read_mask;
    uint32_t calls;
    size_t reply_bytes;
    bool limited;

    // At most one callback is handed to the UI pump at a time. Detached
    // work belongs to its own (epoch, cell, request ID) until settlement.
    json_t *roster;
    json_t *modules;
    uint32_t module_calls;
    struct cm_callback pending[CM_MAX_BRIDGE_CALLS];
    uint32_t claimed;
    uint32_t poll_cursor;
    bool observed;
    bool suspended;
    uint64_t started_order;
    uint64_t finished_order;
    struct observation observation;
};
static struct cell cells[CELL_SLOTS];
static struct cell bridge_cells[BRIDGE_SLOTS];
static json_t *state;
static json_t *bridge_state;
static uint64_t bridge_epoch;
static bool bridge_bound;
static bool bridge_sliced;
static uint64_t bridge_order;
static _Thread_local bool bridge_shell_allowed;

void cm_bridge_shell_allow(bool allow) {
    bridge_shell_allowed=allow;
}

static struct cm_shell_job **code_bridge_claimed_shell(void) {
    for (size_t i=0;i<BRIDGE_SLOTS;++i) {
        struct cell *c=&bridge_cells[i];
        if (!c->pid || !c->claimed) continue;
        struct cm_callback *call=&c->pending[c->claimed-1];
        const char *name=json_string_value(json_object_get(call->request,"name"));
        return name && !strcmp(name,"shell")?&call->shell:NULL;
    }
    return NULL;
}

struct cm_shell_job **cm_bridge_shell_slot(void) {
    return bridge_shell_allowed && cm_local_deadline_ms()?code_bridge_claimed_shell():NULL;
}

bool cm_bridge_shell_pending(void) {
    struct cm_shell_job **slot=code_bridge_claimed_shell();
    return slot && *slot;
}

static bool code_bridge_shell_capacity(void) {
    unsigned running=0;
    for (size_t i=0;i<BRIDGE_SLOTS;++i) {
        const struct cell *c=&bridge_cells[i];
        if (!c->pid) continue;
        for (uint32_t j=0;j<c->calls;++j) {
            const struct cm_shell_job *job=c->pending[j].shell;
            if (job && !cm_shell_ready(job) && ++running>=4) return false;
        }
    }
    return true;
}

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
    // Signal every job before joining any of them, so cancellation itself
    // cannot become serialized behind another running command.
    for (uint32_t i=0;i<c->calls && i<CM_MAX_BRIDGE_CALLS;++i)
        cm_shell_cancel(c->pending[i].shell);
    for (uint32_t i=0;i<c->calls && i<CM_MAX_BRIDGE_CALLS;++i) {
        cm_shell_close(c->pending[i].shell);
        c->pending[i].shell=NULL;
    }
    cm_images_close(&c->images);
    json_decref(c->modules); c->modules=NULL;
    if (c->pid > 0) {
        kill(c->pid,SIGKILL);
        while (waitpid(c->pid,NULL,0)<0 && errno==EINTR) {}
        close(c->fd);
        c->pid=0;
        if (c->started_order) c->finished_order=++bridge_order;
    }
    if (c->reply) {
        munmap(c->reply,sizeof *c->reply);
        c->reply=NULL;
    }
}

static void forget(struct cell *c) {
    finish(c);
    cm_images_clear(&c->images);
    json_decref(c->receipt);
    json_decref(c->roster);
    for (size_t i=0;i<CM_MAX_BRIDGE_CALLS;++i) json_decref(c->pending[i].request);
    cm_audit_clear(&c->audit);
    free(c->live_output);
    memset(c,0,sizeof *c);
}

uint64_t term_code_reset(void) {
    for (size_t i=0;i<CELL_SLOTS;i++) forget(&cells[i]);
    json_decref(state); state=NULL;
    return 0;
}

static json_t *failure(const char *id,const char *reason) {
    json_t *r=cm_receipt("failed",id,"",reason,10000);
    if (reason && strstr(reason,"outcome_unknown")) json_object_set_new(r,"error_code",json_string("outcome_unknown"));
    return r;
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

static const char *script_error_code(const char *error) {
    if (!error || !strncmp(error,"script_error:",13)) return "script_error";
    if (strstr(error,"memory_limit")) return "memory_limit";
    if (strstr(error,"state_total_limit") || strstr(error,"state_value_limit") ||
        strstr(error,"state_limit") || strstr(error,"state_image_handle") || strstr(error,"invalid_state")) return "state_limit";
    if (strstr(error,"image")) return "image_error";
    if (strstr(error,"call_limit") || strstr(error,"arguments_limit")) return "call_limit";
    if (strstr(error,"output_limit") || strstr(error,"text_limit") || strstr(error,"queue_limit")) return "output_limit";
    if (strstr(error,"unawaited_calls")) return "unawaited_calls";
    return "script_error";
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
    if (ok && c->roster) {
        for (uint32_t i=0;i<c->calls;++i) {
            if (!c->pending[i].request) continue;
            ok=false;
            error="unawaited_calls: external effects may still be running";
            break;
        }
    }
    if (ok && c->started_order && (strlen(out)!=c->live_size ||
        (c->live_size && memcmp(out,c->live_output,c->live_size)))) {
        json_decref(pkt);
        c->receipt=failure(c->id,"Invalid Code Mode terminal output");
        return;
    }
    json_t *next=NULL;
    const char *code=NULL;
    if (ok) {
        // Prepare against a private reference; don't publish if interrupted
        // during packet validation or the potentially allocating state merge.
        next=json_incref(*session_state);
        if (cm_commit(&next,json_object_get(pkt,"writes"))) {
            json_decref(next); next=NULL;
            ok=false; error="state_total_limit: merged state exceeds limit"; code="state_commit_failed";
        }
    }
    c->receipt=cm_receipt(ok?"completed":"failed",c->id,out,error,10000);
    if (!ok) json_object_set_new(c->receipt,"error_code",json_string(code?code:script_error_code(error)));
    // A buffered terminal packet may have finished before the cell deadline
    // even if collected later; the child enforced its own evaluator budget.
    if (interrupted() || caller_expired(caller_end)) {
        json_decref(c->receipt);
        c->receipt=failure(c->id,"Script interrupted or timed out");
    } else if (next && c->receipt) {
        size_t bytes=json_dumpb(next,NULL,0,JSON_COMPACT);
        if (bytes && !json_object_set_new(c->receipt,"state_bytes",json_integer((json_int_t)bytes)) &&
            !json_object_set_new(c->receipt,"state_committed",json_true())) {
            json_decref(*session_state);
            *session_state=next;
            next=NULL;
        } else {
            json_decref(c->receipt);
            c->receipt=failure(c->id,"Cannot record state commit");
        }
    }
    if (json_string_length(json_object_get(c->receipt,"output"))>=c->live_size) {
        free(c->live_output);
        c->live_output=NULL;
        c->live_size=0;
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

static int publish(struct cell *c, uint32_t id, const char *wire, size_t size) {
#ifdef __APPLE__
    if (!c->roster) return cm_darwin_send(c->fd,wire,size,true);
    char frame[CM_REPLY_HEADER+CM_MAX_REPLY];
    if (size>CM_MAX_REPLY) return -1;
    frame[0]='R';
    memcpy(frame+1,&id,sizeof id);
    memcpy(frame+CM_REPLY_HEADER,wire,size);
    return cm_darwin_send(c->fd,frame,CM_REPLY_HEADER+size,true);
#else
    return cm_reply_publish(c->reply,id,wire,size);
#endif
}

static ssize_t peek_packet(int fd, char *tag) {
#ifdef __APPLE__
    return cm_darwin_peek(fd,tag);
#else
    return recv(fd,tag,1,MSG_DONTWAIT|MSG_PEEK|MSG_TRUNC);
#endif
}

static ssize_t take_packet(int fd, char *data, size_t capacity) {
#ifdef __APPLE__
    return cm_darwin_take(fd,data,capacity);
#else
    return recv(fd,data,capacity,MSG_DONTWAIT|MSG_TRUNC);
#endif
}

// Accept only bounded UTF-8 text. Output is not a callback and never grants
// any authority to handle requests or commit a terminal packet.
static void collect_output(struct cell *c, ssize_t length) {
    if (length<2 || (size_t)(length-1)>CM_MAX_OUT-c->live_size) {
        fail_cell(c,"Invalid Code Mode output frame size");
        return;
    }
    char frame[CM_MAX_OUT+1];
    ssize_t got=take_packet(c->fd,frame,(size_t)length);
    if (got<0 && errno==EINTR) return;
    size_t size=(size_t)(length-1);
    json_t *checked=got==length && frame[0]=='O' && !memchr(frame+1,0,size)?json_stringn(frame+1,size):NULL;
    if (!checked) {
        fail_cell(c,"Invalid Code Mode output frame");
        return;
    }
    json_decref(checked);
    char *next=realloc(c->live_output,c->live_size+size+1);
    if (!next) {
        fail_cell(c,"Cannot retain Code Mode output");
        return;
    }
    memcpy(next+c->live_size,frame+1,size);
    c->live_size+=size;
    next[c->live_size]=0;
    c->live_output=next;
    c->live_written_ms=now_ms();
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
    if (cm_audit_begin(&c->audit,id,name)) {
        json_decref(request);
        fail_cell(c,"Cannot record Code Mode broker request");
        return;
    }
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
            json_t *reply=json_loadb(wire,used,JSON_REJECT_DUPLICATES,NULL);
            if (reply) cm_audit_reply(&c->audit,id,reply);
            json_decref(reply);
            c->reply_bytes+=used;
            if (publish(c,id,wire,used))
                fail_cell(c,"Code Mode broker reply transport failed");
        }
    }
    free(encoded);
}

// Peek the seqpacket tag without draining a queued Q during passive or
// unrelated harvesting. Only dispatch()'s positive selected wait sets end.
static void harvest(struct cell *c,uint32_t authority,uint64_t end,uint64_t caller_end) {
    if (!c->pid || interrupted() || caller_expired(caller_end)) return;
    char tag;
    ssize_t n=peek_packet(c->fd,&tag);
    if (n<0 && (errno==EAGAIN || errno==EINTR) && now_ms()<c->deadline) return;
    if (n<=0) {
        fail_cell(c,"Script timed out, exhausted limits or failed to start");
        return;
    }
    if (tag=='Q') {
        if (!c->can_call || n>CM_MAX_REQUEST) {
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
        ssize_t got=take_packet(c->fd,data,sizeof data);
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
    ssize_t got=take_packet(c->fd,data,sizeof data);
    if (got==n) collect_final(c,data,(size_t)got,caller_end,&state);
    else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode terminal packet");
}

static const char *input_code(json_t *args) {
    const char *code=json_string_value(json_object_get(args,"code"));
    return code?code:"";
}

static json_t *start_failure(int rc, const char *label) {
    const char *reason=rc==-2?"script cell ID unavailable after eight draws":
        CM_ISOLATION_AVAILABLE?"Cannot start code cell":CM_ISOLATION_ERROR;
    json_t *r=failure("",reason);
    json_object_set_new(r,"error_code",json_string(rc==-2?"cell_id_unavailable":"start_failed"));
    if (label && *label) json_object_set_new(r,"label",json_string(label));
    return r;
}

static int start(struct cell *c,const char *code,uint32_t offered,uint64_t caller_end,
                 json_t *snapshot_state,json_t *bridge_roster) {
    bool bridged=bridge_roster!=NULL;
    char *snapshot=json_dumps(snapshot_state,JSON_COMPACT), *roster_wire=NULL;
    uint32_t mask=0;
    struct cm_reply *rw=NULL;
    int rc=-1;
    if (!snapshot || !CM_ISOLATION_AVAILABLE) goto done;
    bool can_call=false;
    if (bridged) {
        roster_wire=json_dumps(bridge_roster,JSON_COMPACT);
        if (!roster_wire) goto done;
        can_call=json_array_size(bridge_roster)!=0;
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
        if (mask && !roster_wire) goto done;
        can_call=mask!=0;
    }
    if (interrupted() || now_ms()>=caller_end) goto done;
    char id[CM_CELL_ID_SIZE];
    if (cm_cell_id(id)) { rc=-2; goto done; }
    uint64_t fork_ms=now_ms();
    pid_t pid;
    int fd;
#ifdef __APPLE__
    if (cm_darwin_start(&pid,&fd,code,snapshot,roster_wire,bridged)) goto done;
#elif defined(__linux__)
    int reply_fd=-1;
    if ((can_call || bridged) && cm_reply_open(&rw,&reply_fd)) goto done;
    int started=cm_linux_start(&pid,&fd,code,snapshot,roster_wire,reply_fd,bridged);
    if (reply_fd>=0) close(reply_fd);
    if (started) goto done;
#else
    goto done;
#endif
    c->pid=pid; c->fd=fd; c->deadline=fork_ms+(bridged ? CODE_BRIDGE_WALL_MS : CELL_MS);
    c->rpc_deadline=fork_ms+EVAL_MS;
    c->read_mask=mask; c->reply=rw; c->can_call=can_call; rw=NULL;
    c->roster=json_incref(bridge_roster);
    if (bridged) c->modules=cm_modules_capture(bridge_epoch);
    memcpy(c->id,id,sizeof c->id);
    c->started_ms=fork_ms;
    rc=0;
 done:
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

static json_t *observe_receipt(struct cell *c, bool poll) {
    uint64_t now=now_ms();
    uint64_t elapsed=now>c->started_ms?now-c->started_ms:0;
    bool unread=c->output_read<c->live_size || c->images.read<c->images.count;
    json_t *source=c->pid?cm_receipt(poll||unread?"running":"yielded",c->id,c->live_output,"",10000):json_copy(c->receipt);
    if (!c->pid && c->live_size>json_string_length(json_object_get(source,"output")) &&
        json_object_set_new(source,"output",json_stringn(c->live_output,c->live_size))) {
        json_decref(source);
        source=NULL;
    }
    size_t offset=c->output_read;
    json_t *r=cm_observe_receipt(source,&offset,c->observation.max_tokens,c->observation.max_wait,elapsed,c->label);
    json_decref(source);
    if (!r) return failure(c->id,"Cannot encode cell observation");
    if (!cm_audit_page(&c->audit,r,!c->pid)) {
        json_decref(r);
        return failure(c->id,"Cannot encode cell audit");
    }
    cm_images_observe(&c->images,r,offset,c->observation.tool_call_id);
    c->output_read=offset;
    c->observed=!c->pid;
    return r;
}

static json_t *unknown_cell(const char *id) {
    json_t *r=cm_receipt("unknown",id,"","unknown or expired cell_id; up to eight live and eight recent terminal cells per session are retained",10000);
    json_object_set_new(r,"error_code",json_string("unknown_cell"));
    return r;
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
    if (!c) return spawn?failure(id,"Eight pending cells; collect or cancel one"):unknown_cell(id);
    unsigned seconds=0;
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
        seconds=json_is_integer(w)?(unsigned)json_integer_value(w):60;
        uint64_t wait_ms=1000U*seconds;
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
        if (spawn) {
            char label[CM_LABEL_SIZE];
            cm_label(json_object_get(args,"label"),label);
            int rc=start(c,input_code(args),authority,caller_end,state,NULL);
            if (rc) return interrupted()?interrupt_cells():start_failure(rc,label);
            memcpy(c->label,label,strlen(label)+1);
        }
        if (wait_ms) wait_selected(c,authority,end,caller_end);
        else if (!spawn) harvest(c,0,0,caller_end);
    }
    if (interrupted()) return interrupt_cells();
    c->observation=(struct observation){.max_wait=seconds,
        .max_tokens=(unsigned)json_integer_value(json_object_get(args,"max_output_tokens"))};
    json_t *r=observe_receipt(c,!seconds);
    if (c->observed && r && !json_is_true(json_object_get(r,"has_more_output"))) forget(c);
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
    for (size_t i=0;i<BRIDGE_SLOTS;i++) forget(&bridge_cells[i]);
    cm_modules_reset();
    bridge_sliced=false;
    json_decref(bridge_state); bridge_state=NULL;
    bridge_bound=false;
    return bridge_epoch==UINT64_MAX ? 0 : bridge_epoch+1;
}

static struct cell *code_bridge_find(const char *id) {
    if (!id || !*id) return NULL;
    for (size_t i=0;i<BRIDGE_SLOTS;i++)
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

static size_t code_bridge_unsettled(const struct cell *c) {
    size_t count=0;
    for (uint32_t i=0;i<c->calls && i<CM_MAX_BRIDGE_CALLS;++i)
        if (c->pending[i].request && c->pending[i].admitted) count++;
    return count;
}

static uint32_t code_bridge_ready(const struct cell *c,uint64_t now) {
    // Start fresh requests before polling previously admitted work, so a
    // wait on a child can never hold up another request to start a child.
    for (uint32_t i=0;i<c->calls;++i) {
        const struct cm_callback *call=&c->pending[i];
        if (!call->request || call->admitted) continue;
        const char *name=json_string_value(json_object_get(call->request,"name"));
        if (strcmp(name,"shell") || code_bridge_shell_capacity()) return i+1;
    }
    for (uint32_t n=0;n<c->calls;++n) {
        uint32_t i=(c->poll_cursor+n)%c->calls;
        const struct cm_callback *call=&c->pending[i];
        if (call->request && call->admitted && call->next_poll<=now &&
            (!call->shell || cm_shell_ready(call->shell))) return i+1;
    }
    return 0;
}

static void code_bridge_interrupt(void) {
    for (size_t i=0;i<BRIDGE_SLOTS;i++) {
        struct cell *c=&bridge_cells[i];
        if (!c->pid) continue;
        finish(c);
        c->receipt=cm_receipt("cancelled",c->id,"",code_bridge_unsettled(c)?callback_unknown:"Interrupted",10000);
    }
}

static bool code_bridge_peer_closed(const struct cell *c) {
    struct pollfd p={c->fd,POLLIN,0};
    int rc=poll(&p,1,0);
    return (rc<0 && errno!=EINTR) ||
           (rc>0 && (p.revents & (POLLHUP|POLLERR|POLLNVAL)));
}

static void code_bridge_publish(struct cell *c,uint32_t id,const char *wire,size_t bytes) {
    if (!bytes || bytes>CM_MAX_REPLY || bytes>CM_MAX_REPLY_TOTAL-c->reply_bytes) {
        fail_cell(c,"Cannot encode Code Mode broker reply");
        return;
    }
    c->reply_bytes+=bytes;
    if (publish(c,id,wire,bytes))
        fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Code Mode broker reply transport failed");
}

// The JS method is synthetic, but the host invocation is the admitted native
// spawn_agent tool (pinned Go nestedCell.CallSwarm).
static const char *code_bridge_audit_name(const char *name) {
    return !strcmp(name,CM_RPC_SWARM)?"spawn_agent":name;
}

static void collect_image(struct cell *c, ssize_t length) {
    char frame[CM_IMAGE_FRAME];
    const char *error = "invalid image frame";
    if (length > 0 && (size_t)length <= sizeof frame) {
        ssize_t got = take_packet(c->fd, frame, sizeof frame);
        if (got < 0 && errno == EINTR) return;
        if (got == length && frame[0] == 'I') {
            error = cm_images_frame(&c->images,frame,(size_t)got,c->live_size);
            if (!error && frame[1] == '.') c->live_written_ms=now_ms();
        }
    }
    if (error) {
        char message[256];
        snprintf(message,sizeof message,"image emission: %s",error);
        fail_cell(c,message);
        json_object_set_new(c->receipt,"error_code",json_string("image_error"));
    }
}

// Reads only immutable source snapshots and checks their live policy.
// This tag cannot admit a callback, grant a tool, or read a guest path.
static void code_bridge_module(struct cell *c, ssize_t n) {
    char request[CM_MODULE_REQUEST], response[CM_MODULE_CHUNK + CM_REPLY_HEADER];
    if (n <= 0 || n > (ssize_t)sizeof request || c->module_calls >= CM_MODULE_CALLS) goto invalid;
    ssize_t got=take_packet(c->fd,request,sizeof request);
    if (got<0 && errno==EINTR) return;
    if (got!=n) goto invalid;
    uint32_t id=++c->module_calls;
    char *wire=response+CM_REPLY_HEADER;
    size_t len=cm_modules_lookup(bridge_epoch,c->modules,c->roster,request,(size_t)got,wire);
    if (!len || len>CM_MODULE_CHUNK) goto invalid;
#ifdef __APPLE__
    response[0]='M';
    memcpy(response+1,&id,sizeof id);
    if (cm_darwin_send(c->fd,response,len+CM_REPLY_HEADER,true)) goto invalid;
#elif defined(__linux__)
    if (!c->reply) goto invalid;
    memcpy(c->reply->module_data,wire,len);
    c->reply->module_len=(uint32_t)len;
    atomic_store_explicit(&c->reply->module_id,id,memory_order_release);
#else
    goto invalid;
#endif
    return;
invalid:
    fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Code Mode module transport failed");
}

// Passive harvesting never admits callbacks. Only the selected positive
// observation may consume a queued request.
static void code_bridge_harvest(struct cell *c,uint64_t admit_until) {
    if (!c->pid || interrupted()) return;
    if (caller_expired(c->deadline)) {
        fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Code Mode cell wall limit exceeded");
        return;
    }
    char tag;
    ssize_t n=peek_packet(c->fd,&tag);
    if (n<0 && (errno==EAGAIN || errno==EINTR)) return;
    if (n<=0) {
        fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Script timed out, exhausted limits or failed to start");
        return;
    }
    if (tag=='I') {
        collect_image(c,n);
        return;
    }
    if (c->images.size) {
        fail_cell(c,"Incomplete Code Mode image frame");
        return;
    }
    if (tag=='O') {
        collect_output(c,n);
        return;
    }
    if (tag=='M') {
        code_bridge_module(c,n);
        return;
    }
    if (tag=='Q') {
        if (!c->can_call || n>CM_MAX_REQUEST || c->limited) {
            fail_cell(c,"Invalid Code Mode broker request");
            return;
        }
        if (!admit_until || caller_expired(admit_until) || interrupted()) return;
        char data[CM_MAX_REQUEST];
        ssize_t got=take_packet(c->fd,data,sizeof data);
        if (got<0 && errno==EINTR) return;
        uint32_t id=c->calls+1;
        json_t *request=got==n?cm_bridge_request(data,(size_t)got,id):NULL;
        if (!request) {
            fail_cell(c,"Invalid Code Mode broker request");
            return;
        }
        c->calls=id;
        const char *name=json_string_value(json_object_get(request,"name"));
        if (CM_MAX_REPLY_TOTAL-c->reply_bytes<CM_MAX_REPLY+CM_MAX_BRIDGE_CALLS*sizeof limit_reply) {
            if (!cm_audit_begin(&c->audit,id,code_bridge_audit_name(name))) cm_audit_finish(&c->audit,id,"not_dispatched","limit_exceeded",false);
            code_bridge_publish(c,id,limit_reply,sizeof limit_reply-1);
        } else if (!code_bridge_roster_has(c->roster,name)) {
            const char *wire=rejection("unknown_tool");
            if (!cm_audit_begin(&c->audit,id,code_bridge_audit_name(name))) cm_audit_finish(&c->audit,id,"not_dispatched","unknown_tool",false);
            code_bridge_publish(c,id,wire,strlen(wire));
        } else {
            c->pending[id-1].request=request;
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
    ssize_t got=take_packet(c->fd,data,sizeof data);
    if (got==n) collect_final(c,data,(size_t)got,c->deadline,&bridge_state);
    else if (got>=0 || errno!=EINTR) fail_cell(c,"Invalid Code Mode terminal packet");
}

static json_t *code_bridge_callback(struct cell *c,uint32_t id) {
    struct cm_callback *call=&c->pending[id-1];
    const struct observation *o=&c->observation;
    uint64_t deadline=earlier(o->deadline,c->deadline);
    if (interrupted() || caller_expired(deadline)) return NULL;
    if (code_bridge_peer_closed(c)) {
        fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Code Mode callback peer closed");
        return NULL;
    }
    json_t *r=json_pack("{s:s,s:s,s:s,s:s,s:I,s:O,s:O,s:I,s:I,s:b}",
        "status","callback","cell_id",c->id,"output","","error","",
        "request_id",(json_int_t)id,
        "name",json_object_get(call->request,"name"),"arguments",json_object_get(call->request,"arguments"),
        "deadline_ms",(json_int_t)deadline,
        "wall_ms",(json_int_t)c->deadline,"resumed",(int)call->admitted);
    if (r) {
        if (interrupted() || caller_expired(deadline)) {
            json_decref(r);
            return NULL;
        }
        if (!call->admitted && cm_audit_begin(&c->audit,id,code_bridge_audit_name(json_string_value(json_object_get(call->request,"name"))))) {
            json_decref(r);
            fail_cell(c,"Cannot record Code Mode callback");
            return NULL;
        }
        json_t *key=json_object_get(c->audit.rows[id-1],"call_id");
        if (!json_is_string(key) || json_object_set(r,"call_id",key) ||
            (call->shell && json_object_set_new(r,"host_reply",json_string(cm_shell_reply(call->shell))))) {
            json_decref(r);
            fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Cannot report Code Mode callback identity");
            return NULL;
        }
        c->claimed=id;
        call->admitted=true;
        c->poll_cursor=id;
    } else {
        fail_cell(c,code_bridge_unsettled(c)?callback_unknown:"Cannot allocate Code Mode callback receipt");
    }
    return r;
}

static const char *code_bridge_unread(const struct cell *c) {
    json_t *text=json_object_get(c->receipt,"output");
    const char *output=c->live_size>json_string_length(text)?c->live_output:json_string_value(text);
    return output ? output+c->output_read : "";
}

// Go retains eight live and eight terminal cells independently. When a
// terminal receipt must expire, prefer an observed, fully drained one.
static void code_bridge_prune(void) {
    for (;;) {
        size_t count=0;
        struct cell *oldest=NULL,*drained=NULL;
        for (size_t i=0;i<BRIDGE_SLOTS;i++) {
            struct cell *c=&bridge_cells[i];
            if (!c->id[0] || c->pid || c->suspended) continue;
            count++;
            if (!oldest || c->finished_order<oldest->finished_order) oldest=c;
            if (c->observed && !*code_bridge_unread(c) && c->images.read==c->images.count &&
                (!drained || c->finished_order<drained->finished_order)) drained=c;
        }
        if (count<=CELL_SLOTS) break;
        forget(drained ? drained : oldest);
    }
}

static json_t *code_bridge_receipt(struct cell *c) {
    c->suspended=false;
    json_t *r=observe_receipt(c,c->observation.poll);
    code_bridge_prune();
    return r;
}

static json_t *code_bridge_observe(struct cell *c) {
    c->suspended=false;
    uint64_t phase_start=now_ms();
    uint64_t slice_end=phase_start+OBSERVATION_SLICE_MS;
    while (c->pid && !interrupted()) {
        uint64_t end=earlier(c->deadline,c->observation.deadline);
        code_bridge_harvest(c,end);
        uint64_t now=now_ms();
        if (!c->pid || !now || now>=end || interrupted()) break;
        if (c->output_read<c->live_size || c->images.read<c->images.count) {
            // Returning from a broker (possibly a human prompt) starts a
            // fresh observation phase. Let its reply reach the worker before
            // deciding that the earlier text burst is all that is available.
            uint64_t written=c->live_written_ms>phase_start?c->live_written_ms:phase_start;
            uint64_t settle=written+OUTPUT_SETTLE_MS;
            if (now>=settle) break;
            end=earlier(end,settle);
        }
        uint32_t ready=code_bridge_ready(c,now);
        if (ready) {
            json_t *r=code_bridge_callback(c,ready);
            if (r) return r;
            break;
        }
        if (bridge_sliced) {
            if (now>=slice_end) {
                json_t *r=cm_receipt("observing",c->id,"","",10000);
                if (r) c->suspended=true;
                return r;
            }
            end=earlier(end,slice_end);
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
                            uint64_t started,uint64_t budget_ms,const char *tool_call_id) {
    const char *invalid=cm_validate(name,args);
    if (invalid) return failure("",invalid);
    if (interrupted()) {
        code_bridge_interrupt();
        return failure("","Interrupted");
    }
    bool spawn=!strcmp(name,"spawn_script");
    bool cancel=!strcmp(name,"cancel_script");
    const char *id=spawn?"":json_string_value(json_object_get(args,"cell_id"));
    struct cell *c=NULL;
    for (size_t i=0;i<BRIDGE_SLOTS;i++)
        if (!cancel || strcmp(bridge_cells[i].id,id)) code_bridge_harvest(&bridge_cells[i],0);
    code_bridge_prune();
    if (interrupted()) {
        code_bridge_interrupt();
        return failure(id,"Interrupted");
    }
    if (spawn) {
        size_t live=0;
        for (size_t i=0;i<BRIDGE_SLOTS;i++) {
            if (bridge_cells[i].pid) live++;
            else if (!bridge_cells[i].id[0] && !c) c=&bridge_cells[i];
        }
        if (live>=CELL_SLOTS || !c) {
            json_t *busy=cm_receipt("busy","","","eight live cells already admitted; wait or cancel a live cell",10000);
            json_t *ids=json_array();
            for (size_t i=0;ids && i<BRIDGE_SLOTS;i++)
                if (bridge_cells[i].pid) json_array_append_new(ids,json_string(bridge_cells[i].id));
            json_object_set_new(busy,"error_code",json_string("session_cell_limit"));
            json_object_set_new(busy,"live_cell_ids",ids);
            return busy;
        }
    } else {
        c=code_bridge_find(id);
        if (!c) return unknown_cell(id);
    }
    if (cancel) {
        // Drain only already-emitted text: a cancel cannot admit a request
        // or consume a terminal packet containing staged state writes.
        while (c->pid && !interrupted()) {
            char tag;
            ssize_t n=peek_packet(c->fd,&tag);
            if (n<=0 || (tag!='O' && tag!='I')) break;
            if (tag=='O') collect_output(c,n);
            else collect_image(c,n);
        }
        if (c->pid) {
            finish(c);
            c->receipt=cm_receipt("cancelled",c->id,"",code_bridge_unsettled(c)?callback_unknown:"",10000);
        }
        c->observation=(struct observation){.max_tokens=10000};
        strcpy(c->observation.tool_call_id,tool_call_id);
        return code_bridge_receipt(c);
    }
    if (c->pid && c->claimed) return failure(id,"Code Mode callback is already claimed");
    json_t *wait=json_object_get(args,"max_wait");
    json_t *tokens=json_object_get(args,"max_output_tokens");
    uint64_t wait_ms=1000*(json_is_integer(wait)?(uint64_t)json_integer_value(wait):60);
    uint64_t caller_end=started+earlier(budget_ms,CODE_BRIDGE_WALL_MS);
    if (spawn) {
        if (!bridge_state) bridge_state=json_object();
        if (!bridge_state) return failure("","Cannot allocate cell state");
        json_t *parsed=code_bridge_roster(roster,roster_len);
        if (!parsed) return failure("","Invalid Code Mode bridge roster");
        char label[CM_LABEL_SIZE];
        cm_label(json_object_get(args,"label"),label);
        int rc=start(c,input_code(args),0,caller_end,bridge_state,parsed);
        json_decref(parsed);
        if (rc) return start_failure(rc,label);
        memcpy(c->label,label,strlen(label)+1);
        c->started_order=++bridge_order;
    }
    c->observation=(struct observation){
        .deadline=earlier(started+wait_ms,caller_end),
        .max_tokens=json_integer_value(tokens)>0?(unsigned)json_integer_value(tokens):10000,
        .max_wait=(unsigned)(wait_ms/1000),
        .poll=!wait_ms,
    };
    strcpy(c->observation.tool_call_id,tool_call_id);
    if (!wait_ms && spawn) return code_bridge_receipt(c);
    return code_bridge_observe(c);
}

uint64_t term_code_bridge_run(const uint8_t *name,size_t n,const uint8_t *args,size_t len,
                           const uint8_t *roster,size_t roster_len,const uint8_t *call_id,size_t call_len,uint64_t epoch,
                           uint64_t budget_ms,uint8_t *out,size_t cap) {
    uint64_t started=now_ms();
    if (!started || !name || !args || !out || cap<2*CM_MAX_PACKET ||
        !n || n>32 || memchr(name,0,n) || len>CM_MAX_PACKET || call_len>CM_PROVIDER_CALL_ID ||
        (call_len && (!call_id || memchr(call_id,0,call_len)))) return 0;
    if (!epoch || (bridge_bound ? epoch!=bridge_epoch : epoch<=bridge_epoch))
        return code_bridge_dump(failure("","Stale Code Mode bridge grant"),out,cap);
    bridge_bound=true;
    bridge_epoch=epoch;
    char tool[33]; memcpy(tool,name,n); tool[n]=0;
    json_t *input=json_loadb((const char *)args,len,JSON_REJECT_DUPLICATES,NULL);
    char call[CM_PROVIDER_CALL_ID+1]={0};
    if (call_len) {
        memcpy(call,call_id,call_len);
        // A provider reusing an ID must never cause previously emitted bytes
        // to attach to an unrelated observation under the same ID.
        json_decref(tool_media_take(call));
    }
    json_t *r=json_is_object(input)?code_bridge_dispatch(tool,input,roster,roster_len,started,budget_ms,call):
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
    return c && c->pid && c->claimed && c->claimed==request_id?c:NULL;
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
    struct cm_callback *call=&c->pending[request_id-1];
    const char *name=json_string_value(json_object_get(call->request,"name"));
    bool typed=cm_rpc_swarm_op(name,strlen(name));
    json_t *valid=cm_rpc_host_reply((const char *)reply,reply_len,typed);
    if (!valid || interrupted() || caller_expired(c->deadline) || code_bridge_peer_closed(c)) {
        json_decref(valid);
        fail_cell(c,callback_unknown);
        return code_bridge_dump(code_bridge_receipt(c),out,cap);
    }
    if (typed && strcmp(name,CM_RPC_SWARM) && json_object_get(valid,"value")) {
        json_t *args=json_object_get(call->request,"arguments");
        char *wire=json_dumps(args,JSON_COMPACT);
        json_t *row=c->audit.rows[request_id-1];
        if (wire && strlen(wire)<=4096) json_object_set(row,"arguments",args);
        else json_object_set_new(row,"arguments_omitted",json_true());
        free(wire);
    }
    const char *image_error=NULL;
    char *projected=NULL;
    const char *nested_id=!strcmp(name,"view_image")?json_string_value(
        json_object_get(c->audit.rows[request_id-1],"call_id")):NULL;
    if (nested_id || json_object_get(valid,"content")) {
        image_error=cm_images_project(&c->images,valid,nested_id);
        if (image_error) {
            json_decref(valid);
            valid=json_pack("{s:s}","error",image_error);
        }
        projected=json_dumps(valid,JSON_COMPACT);
        reply=(const uint8_t *)projected;
        reply_len=projected?strlen(projected):0;
    }
    static const char result_limit[]="{\"error\":\"result_limit\"}";
    size_t remaining=CM_MAX_REPLY_TOTAL-c->reply_bytes;
    size_t reserve=CM_MAX_BRIDGE_CALLS*sizeof limit_reply;
    if (!reply_len || reply_len>CM_MAX_REPLY || remaining<=reserve || reply_len>remaining-reserve) {
        reply=(const uint8_t *)result_limit;
        reply_len=sizeof result_limit-1;
        if (json_object_get(valid,"error") || json_is_true(json_object_get(valid,"timedOut")))
            cm_audit_reply(&c->audit,(uint32_t)request_id,valid);
        else
            cm_audit_finish(&c->audit,(uint32_t)request_id,"completed","result_limit",false);
    } else if (image_error) {
        // Tool effects already completed. A bad artifact rejects only its JS projection.
        cm_audit_finish(&c->audit,(uint32_t)request_id,"completed","image_error",false);
    } else {
        cm_audit_reply(&c->audit,(uint32_t)request_id,valid);
    }
    json_decref(valid);
    code_bridge_publish(c,(uint32_t)request_id,(const char *)reply,reply_len);
    free(projected);
    if (!c->pid) return code_bridge_dump(code_bridge_receipt(c),out,cap);
    json_decref(call->request);
    cm_shell_close(call->shell);
    *call=(struct cm_callback){0};
    c->claimed=0;
    return code_bridge_dump(code_bridge_observe(c),out,cap);
}

uint64_t term_code_bridge_yield(const uint8_t *cell_id,size_t len,uint64_t epoch,
                             uint64_t request_id,uint8_t *out,size_t cap) {
    if (!out || cap<2*CM_MAX_PACKET) return 0;
    struct cell *c=code_bridge_claimed(cell_id,len,epoch,request_id);
    if (!c) return code_bridge_dump(failure("","Stale Code Mode callback"),out,cap);
    c->pending[request_id-1].next_poll=now_ms()+POLL_MS;
    c->claimed=0;
    return code_bridge_dump(code_bridge_observe(c),out,cap);
}

static uint64_t code_bridge_notice(uint64_t epoch,bool tell_empty,uint8_t *out,size_t cap) {
    if (!out || !cap || !epoch) return 0;
    if (bridge_bound && epoch!=bridge_epoch) return 0;
    for (size_t i=0;i<BRIDGE_SLOTS;i++) code_bridge_harvest(&bridge_cells[i],0);
    code_bridge_prune();
    size_t used=0;
    uint64_t after=0;
    int n=snprintf((char *)out,cap,"<live_code_cells>\n");
    if (n<0 || (size_t)n>=cap) return 0;
    used=(size_t)n;
    for (;;) {
        struct cell *c=NULL;
        for (size_t i=0;i<BRIDGE_SLOTS;i++) {
            struct cell *candidate=&bridge_cells[i];
            if (candidate->started_order>after && (!c || candidate->started_order<c->started_order)) c=candidate;
        }
        if (!c) break;
        after=c->started_order;
        const char *status=json_string_value(json_object_get(c->receipt,"status"));
        if (c->pid) {
            char tag=0;
            bool waiting=code_bridge_ready(c,0) || (peek_packet(c->fd,&tag)>0 && tag=='Q');
            status=waiting && !code_bridge_unsettled(c) ? "waiting_calls" : "running";
        }
        n=snprintf((char *)out+used,cap-used,"%s %s live=%s more_output=%s unsettled=%zu\n", c->id,
            status ? status : "failed", c->pid ? "true" : "false", (*code_bridge_unread(c) || c->images.read<c->images.count) ? "true" : "false",
            code_bridge_unsettled(c));
        if (n<0 || (size_t)n>=cap-used) return 0;
        used+=(size_t)n;
    }
    if (!after && !tell_empty) return 0;
    n=snprintf((char *)out+used,cap-used,"%s</live_code_cells>\n"
        "Status as of the next message; later script results and lists replace it. Up to eight live scripts per session. "
        "Use wait_script/cancel_script with these handles. Collect session recall output this turn. Other cells survive turn end; "
        "human Stop cancels all. Never replay uncertain effects.", after ? "" : "none\n");
    return n>=0 && (size_t)n<cap-used ? used+(size_t)n : 0;
}

// These operations are for the trusted request/UI pump only, never admitted
// to the guest's roster. A slice resumes the same observation, not a new
// script or wait, and cannot re-admit a claimed callback.
uint64_t term_code_lifecycle(uint64_t op,uint64_t epoch,const uint8_t *id,size_t len,uint8_t *out,size_t cap) {
    switch (op) {
        case 0: case 1:
            return code_bridge_notice(epoch,op==1,out,cap);
        case 2:
            code_bridge_interrupt();
            code_bridge_prune();
            json_decref(interrupt_cells());
            return 0;
        case 3: case 4:
            bridge_sliced=op==3;
            if (!bridge_sliced) {
                for (size_t i=0;i<BRIDGE_SLOTS;i++) bridge_cells[i].suspended=false;
                code_bridge_prune();
            }
            return 0;
        case 5: {
            char key[sizeof bridge_cells[0].id];
            if (!out || cap<2*CM_MAX_PACKET || !id || !len || len>=sizeof key || memchr(id,0,len) ||
                !bridge_sliced || !bridge_bound || epoch!=bridge_epoch) return 0;
            memcpy(key,id,len); key[len]=0;
            struct cell *c=code_bridge_find(key);
            if (!c || c->claimed || !c->suspended) return 0;
            return code_bridge_dump(code_bridge_observe(c),out,cap);
        }
        default:
            return 0;
    }
}
