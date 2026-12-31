#pragma once
#include "p27.h"
#include <pthread.h>
typedef struct {
    sqlite3_stmt *begin, *end, *money;
} P28Stmts;
typedef struct P28Op P28Op;
typedef struct P28Box {
    pthread_mutex_t lock;
    int fd;
    struct event *ev;
    P28Op *head, *tail;
} P28Box;
struct P28Op {
    char *text, *wire;
    const char *id, *caller, *route, *method, *path, *outcome;
    long long seq, started;
    int final, ok;
    void *owner;
    void (*ready)(P28Op *);
    P28Box *box;
    P28Op *next;
};
typedef struct {
    uint64_t ops, tx, max_batch, batches, failed, peak;
} P28Stats;
int p28_pair(sqlite3 *, P28Stmts *, P28Op *);
char *p28_money(json_t *);
int p28_event(void);
void p28_notify(int);
void p28_consume(int);
sqlite3 *p28_open(sqlite3 *);
void p28_report(P28Stats *);
int p28_init(sqlite3 *,int);
int p28_box(Proxy *);
void p28_free(Proxy *);
void p28_enqueue(P28Op *);
