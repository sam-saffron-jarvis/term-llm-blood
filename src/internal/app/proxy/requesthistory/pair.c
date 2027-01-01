#include "internal/app/proxy/ledger/writer.h"

static sqlite3_stmt *cached(sqlite3 *db, sqlite3_stmt **slot, const char *sql) {
    if (!*slot && sqlite3_prepare_v2(db, sql, -1, slot, NULL) != SQLITE_OK)
        return NULL;
    return *slot;
}

static int bind_text(sqlite3_stmt *s, int index, const char *text) {
    return sqlite3_bind_text(s, index, text, -1, SQLITE_STATIC) == SQLITE_OK;
}

static int write_row(sqlite3 *db, sqlite3_stmt *s, int bound) {
    int wrote = bound && sqlite3_step(s) == SQLITE_DONE && sqlite3_changes(db) == 1;
    sqlite3_reset(s);
    sqlite3_clear_bindings(s);
    return wrote;
}

int proxy_record_pair(sqlite3 *db, ProxyWriteStmts *s, ProxyWriteOp *o) {
    if (sqlite3_get_autocommit(db) || !o->text || !o->wire)
        return 0;

    sqlite3_stmt *row;
    int bound;
    if (o->final) {
        row = cached(
            db, &s->end,
            "UPDATE requests SET data=?,outcome=? WHERE seq=? AND id=? AND outcome='unknown'");
        if (!row)
            return 0;
        bound = bind_text(row, 1, o->text) && bind_text(row, 2, o->outcome) &&
                sqlite3_bind_int64(row, 3, o->seq) == SQLITE_OK && bind_text(row, 4, o->id);
    } else {
        row = cached(
            db, &s->begin,
            "INSERT INTO requests(id,started,caller,route,method,path,outcome,data) "
            "SELECT ?,?,?,?,?,?,'unknown',? WHERE EXISTS (SELECT 1 FROM callers WHERE "
            "id=?3 AND revoked=0) AND EXISTS (SELECT 1 FROM grants WHERE caller=?3 AND route=?4)");
        if (!row)
            return 0;
        bound = bind_text(row, 1, o->id) && sqlite3_bind_int64(row, 2, o->started) == SQLITE_OK &&
                bind_text(row, 3, o->caller) && bind_text(row, 4, o->route) &&
                bind_text(row, 5, o->method) && bind_text(row, 6, o->path) &&
                bind_text(row, 7, o->text);
    }
    if (!write_row(db, row, bound))
        return 0;
    if (!o->final)
        o->seq = sqlite3_last_insert_rowid(db);

    row = cached(
        db, &s->money,
        "INSERT INTO money_history(request_id,started,caller,route,data) VALUES(?,?,?,?,?) ON "
        "CONFLICT(request_id) DO UPDATE SET data=excluded.data");
    if (!row)
        return 0;
    bound = bind_text(row, 1, o->id) && sqlite3_bind_int64(row, 2, o->started) == SQLITE_OK &&
            bind_text(row, 3, o->caller) && bind_text(row, 4, o->route) &&
            bind_text(row, 5, o->wire);
    return write_row(db, row, bound);
}
