#include "internal/memory/memory.h"
#include <stdarg.h>
const char *mm_s(json_t *obj, const char *key) { return js_text(obj, key); }
static sqlite3_stmt *bound(Mem *m, const char *sql, const char *fmt, va_list ap) {
    sqlite3_stmt *q = NULL;
    if (sqlite3_prepare_v2(m->db, sql, -1, &q, NULL) != SQLITE_OK || !q ||
        sqlite3_bind_parameter_count(q) != (int)strlen(fmt))
        goto bad;
    for (int i = 1; *fmt; fmt++, i++) {
        int rc;
        switch (*fmt) {
        case 's':
            rc = sqlite3_bind_text(q, i, va_arg(ap, const char *), -1, SQLITE_TRANSIENT);
            break;
        case 'i':
            rc = sqlite3_bind_int(q, i, va_arg(ap, int));
            break;
        case 'l':
            rc = sqlite3_bind_int64(q, i, va_arg(ap, long long));
            break;
        case 'd':
            rc = sqlite3_bind_double(q, i, va_arg(ap, double));
            break;
        default:
            goto bad;
        }
        if (rc)
            goto bad;
    }
    return q;
bad:
    sqlite3_finalize(q);
    return NULL;
}
int mm_run(Mem *m, const char *sql, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    sqlite3_stmt *q = bound(m, sql, fmt, ap);
    va_end(ap);
    if (!q)
        return -1;
    int rc = sqlite3_step(q);
    return sqlite3_finalize(q) || rc != SQLITE_DONE ? -1 : 0;
}
static json_t *field(sqlite3_stmt *q, int i) {
    switch (sqlite3_column_type(q, i)) {
    case SQLITE_NULL:
        return json_null();
    case SQLITE_INTEGER:
        return json_integer(sqlite3_column_int64(q, i));
    case SQLITE_FLOAT:
        return json_real(sqlite3_column_double(q, i));
    case SQLITE_TEXT: {
        const char *s = (const char *)sqlite3_column_text(q, i);
        if (s && strlen(s) == (size_t)sqlite3_column_bytes(q, i))
            return json_string(s);
    }
    }
    return NULL;
}
json_t *mm_rows(Mem *m, const char *sql, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    sqlite3_stmt *q = bound(m, sql, fmt, ap);
    va_end(ap);
    if (!q)
        return NULL;
    json_t *a = json_array();
    int rc;
    while ((rc = sqlite3_step(q)) == SQLITE_ROW) {
        json_t *o = json_object();
        if (!o || json_array_append_new(a, o))
            goto bad;
        for (int i = 0; i < sqlite3_column_count(q); i++)
            if (json_object_set_new(o, sqlite3_column_name(q, i), field(q, i)))
                goto bad;
    }
    if (rc == SQLITE_DONE) {
        sqlite3_finalize(q);
        return a;
    }
bad:
    sqlite3_finalize(q);
    json_decref(a);
    return NULL;
}
