#pragma once
#include "internal/app/proxy/relay.h"
#include <pthread.h>
typedef struct {
    sqlite3_stmt *begin, *end, *money;
} ProxyWriteStmts;
typedef struct ProxyWriteOp ProxyWriteOp;
typedef struct ProxyWriterBox {
    pthread_mutex_t lock;
    int fd;
    struct event *ev;
    ProxyWriteOp *head, *tail;
} ProxyWriterBox;
struct ProxyWriteOp {
    char *text, *wire;
    const char *id, *caller, *route, *method, *path, *outcome;
    long long seq, started;
    int final, ok;
    void *owner;
    void (*ready)(ProxyWriteOp *);
    ProxyWriterBox *box;
    ProxyWriteOp *next;
};
typedef struct {
    uint64_t ops, tx, max_batch, batches, failed, peak;
} ProxyWriterStats;
int proxy_record_pair(sqlite3 *, ProxyWriteStmts *, ProxyWriteOp *);
char *proxy_charge_record(json_t *);
int proxy_writer_event(void);
void proxy_writer_notify(int);
void proxy_writer_consume(int);
sqlite3 *proxy_writer_open(sqlite3 *);
void proxy_writer_report(ProxyWriterStats *);
int proxy_writer_init(sqlite3 *,int);
int proxy_writer_box_init(Proxy *);
void proxy_writer_box_free(Proxy *);
void proxy_writer_enqueue(ProxyWriteOp *);
