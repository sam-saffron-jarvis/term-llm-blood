#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/app/proxy/ledger/writer.h"
#include <unistd.h>
// One process, one ledger, at most one outstanding operation per active relay.
// No borrowed sqlite statements, curl or evhttp pointers cross the queue boundary.
static struct {
    pthread_mutex_t lock;
    pthread_cond_t wake;
    int stop, depth, days;
    struct timespec next;
    ProxyWriteOp *head, *tail, *batch[64];
    sqlite3 *db;
    ProxyWriteStmts sql;
    ProxyWriterStats stats;
} q = {.lock = PTHREAD_MUTEX_INITIALIZER, .wake = PTHREAD_COND_INITIALIZER};
int proxy_writer_init(sqlite3 *db, int days) {
    sqlite3 *writer = proxy_writer_open(db);
    if (!writer)
        return 0;
    pthread_mutex_lock(&q.lock);
    q.db = writer;
    q.days = days;
    clock_gettime(CLOCK_MONOTONIC, &q.next);
    q.next.tv_sec += 60;
    pthread_cond_signal(&q.wake);
    pthread_mutex_unlock(&q.lock);
    return 1;
}
static void collect(evutil_socket_t fd, short flags, void *arg) {
    (void)flags;
    ProxyWriterBox *b = arg;
    proxy_writer_consume(fd);
    pthread_mutex_lock(&b->lock);
    ProxyWriteOp *op = b->head;
    b->head = b->tail = NULL;
    pthread_mutex_unlock(&b->lock);
    while (op) {
        ProxyWriteOp *next = op->next;
        free(op->text);
        free(op->wire);
        op->text = op->wire = NULL;
        op->ready(op);
        op = next;
    }
}
int proxy_writer_box_init(Proxy *p) {
    ProxyWriterBox *b = p->box = calloc(1, sizeof *b);
    if (!b || pthread_mutex_init(&b->lock, NULL) || (b->fd = proxy_writer_event()) < 0)
        return 0;
    b->ev = event_new(p->base, b->fd, EV_READ | EV_PERSIST, collect, b);
    return b->ev && !event_add(b->ev, NULL);
}
void proxy_writer_box_free(Proxy *p) {
    if (p->active)
        return;
    ProxyWriterBox *b = p->box;
    event_free(b->ev);
    close(b->fd);
    pthread_mutex_destroy(&b->lock);
    free(b);
}
void proxy_writer_enqueue(ProxyWriteOp *o) {
    o->next = NULL;
    o->ok = 0;
    pthread_mutex_lock(&q.lock);
    if (q.tail)
        q.tail->next = o;
    else
        q.head = o;
    q.tail = o;
    if ((uint64_t)++q.depth > q.stats.peak)
        q.stats.peak = q.depth;
    if (q.depth == 1)
        pthread_cond_signal(&q.wake);
    pthread_mutex_unlock(&q.lock);
}
static void release_op(ProxyWriteOp *o, int ok) {
    ProxyWriterBox *b = o->box;
    o->next = NULL;
    o->ok = ok;
    if (!ok)
        q.stats.failed++;
    if (!b) {
        o->ready(o);
        return;
    }
    pthread_mutex_lock(&b->lock);
    if (b->tail)
        b->tail->next = o;
    else
        b->head = o;
    b->tail = o;
    if (b->head == o)
        proxy_writer_notify(b->fd);
    pthread_mutex_unlock(&b->lock);
}
uint64_t term_proxy_writer_stop(void) {
    pthread_mutex_lock(&q.lock);
    q.stop = 1;
    pthread_cond_signal(&q.wake);
    pthread_mutex_unlock(&q.lock);
    return 0;
}
// Called on the sole Blood writer thread. Drain only jobs already present.
uint64_t term_proxy_writer_take(uint64_t limit) {
    pthread_mutex_lock(&q.lock);
    // Native mode has no libevent maintenance timer. The DB writer owns pruning.
    while (!q.stop) {
        if (q.days) {
            struct timespec t;
            clock_gettime(CLOCK_MONOTONIC, &t);
            if (t.tv_sec >= q.next.tv_sec) {
                q.next = t;
                q.next.tv_sec += 60;
                pthread_mutex_unlock(&q.lock);
                if (proxy_retain(q.db, (long long)time(NULL) * 1000, q.days) < 0)
                    fputs("proxy history retention deferred\n", stderr);
                if (sqlite3_exec(
                        q.db,
                        "DELETE FROM money_history WHERE request_id IN (SELECT request_id FROM "
                        "money_history m WHERE started<1000*unixepoch('now','-400 days') AND NOT "
                        "EXISTS(SELECT 1 FROM requests r WHERE r.id=m.request_id AND "
                        "r.outcome='unknown') ORDER BY started LIMIT 500)",
                        NULL, NULL, NULL) != SQLITE_OK)
                    fputs("proxy money retention deferred\n", stderr);
                pthread_mutex_lock(&q.lock);
                continue;
            }
        }
        if (q.head)
            break;
        if (q.days)
            pthread_cond_clockwait(&q.wake, &q.lock, CLOCK_MONOTONIC, &q.next);
        else
            pthread_cond_wait(&q.wake, &q.lock);
    }
    unsigned n = 0;
    while (q.head && n < limit && n < 64) {
        q.batch[n++] = q.head;
        q.head = q.head->next;
        --q.depth;
    }
    if (!q.head)
        q.tail = NULL;
    pthread_mutex_unlock(&q.lock);
    if (!n) {
        sqlite3_finalize(q.sql.begin);
        sqlite3_finalize(q.sql.end);
        sqlite3_finalize(q.sql.money);
        if (q.db) {
            sqlite3_close(q.db);
            proxy_writer_report(&q.stats);
        }
    }
    return n;
}
// Only isolate/retry siblings after a *known* rollback during statement execution.
// A failed commit is not replayed. This code never retries upstream requests.
static int txn(ProxyWriteOp **ops, uint64_t *n, int combine) {
    if (sqlite3_exec(q.db, "BEGIN IMMEDIATE", NULL, NULL, NULL))
        return 0;
    for (unsigned i = 0; i < *n; i++) {
        if (!proxy_record_pair(q.db, &q.sql, ops[i])) {
            int rolled = !sqlite3_exec(q.db, "ROLLBACK", NULL, NULL, NULL);
            return rolled ? -1 : 0;
        }
        // Piggyback work queued during writes without delaying an idle caller.
        if (combine && i + 1 == *n && *n < 64) {
            pthread_mutex_lock(&q.lock);
            while (q.head && *n < 64) {
                ops[(*n)++] = q.head;
                q.head = q.head->next;
                --q.depth;
            }
            if (!q.head)
                q.tail = NULL;
            pthread_mutex_unlock(&q.lock);
        }
    }
    if (sqlite3_exec(q.db, "COMMIT", NULL, NULL, NULL)) {
        if (!sqlite3_get_autocommit(q.db))
            sqlite3_exec(q.db, "ROLLBACK", NULL, NULL, NULL);
        return 0;
    }
    q.stats.tx++;
    return 1;
}
uint64_t term_proxy_writer_commit(uint64_t n) {
    if (!n || n > 64)
        return 0;
    int rc = txn(q.batch, &n, 1);
    q.stats.ops += n;
    q.stats.batches++;
    if (n > q.stats.max_batch)
        q.stats.max_batch = n;

    for (unsigned i = 0; i < n; i++) {
        int ok = rc < 0 && n > 1 ? txn(q.batch + i, &(uint64_t){1}, 0) : rc;
        release_op(q.batch[i], ok == 1);
    }
    return 1;
}
