#include "internal/app/proxy/listener/native.h"
#include <string.h>

json_t *proxy_update_grants(Proxy *p, json_t *body, int *code) {
    json_t *response = NULL;
    *code = 400;
    if (!proxy_keys(body, "id provider_changes revision grants"))
        return NULL;
    json_t *caller = json_object_get(body, "id");
    json_t *changes = json_object_get(body, "provider_changes");
    json_t *explicit_routes = json_object_get(body, "grants");
    json_t *revision = json_object_get(body, "revision");
    const char *id = json_string_value(caller);
    if (!id || !*id || strlen(id) != json_string_length(caller) ||
        (!!changes == !!explicit_routes) || (changes && !json_is_array(changes)) ||
        !json_is_integer(revision))
        return NULL;
    if (json_integer_value(revision) != p->rev) {
        *code = 409;
        return NULL;
    }

    // Provider edits only touch routes explicitly named by the patch. Do not
    // refresh unrelated grants against the current authority snapshot.
    json_t *grants = explicit_routes ? proxy_explicit_grants(p->cfg, explicit_routes) : json_array();
    if (!grants)
        return NULL;
    json_t *touched = json_array();
    if (!touched) {
        json_decref(grants);
        *code = 500;
        return NULL;
    }
    size_t i;
    json_t *change;
    json_array_foreach(changes, i, change) {
        json_t *provider = json_object_get(change, "id"),
               *approved = json_object_get(change, "approved");
        if (!proxy_keys(change, "id approved") || !json_is_string(provider) ||
            !json_is_boolean(approved))
            goto done;
        for (size_t j = 0; j < i; j++)
            if (json_equal(provider, json_object_get(json_array_get(changes, j), "id")))
                goto done;
        json_t *providers = json_pack("[O]", provider);
        json_t *routes = providers ? proxy_grants(p->cfg, providers) : NULL;
        json_decref(providers);
        if (!routes)
            goto done;
        int err = json_array_extend(touched, routes) ||
                  (json_is_true(approved) && json_array_extend(grants, routes));
        json_decref(routes);
        if (err)
            goto done;
    }
    *code = 500;
    sqlite3 *db = p->db;
    sqlite3_stmt *stmt = NULL;
    if (!grants || db_exec(db, "BEGIN IMMEDIATE"))
        goto done;

    // The temp route authorities belong to the loaded configuration revision.
    int64_t stored = db_num(db, "SELECT revision FROM configuration WHERE id=1");
    if (stored <= 0)
        goto rollback;
    if (stored != p->rev) {
        *code = 409;
        goto rollback;
    }

    if (sqlite3_prepare_v2(db, "SELECT 1 FROM callers WHERE id=? AND revoked=0", -1, &stmt, NULL) !=
            SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK)
        goto rollback;
    int step = sqlite3_step(stmt);
    int result = sqlite3_finalize(stmt);
    stmt = NULL;
    if (result != SQLITE_OK)
        goto rollback;
    if (step == SQLITE_DONE) {
        *code = 404;
        goto rollback;
    }
    const char *sql = changes ? "DELETE FROM grants WHERE caller=? AND route=?"
                              : "DELETE FROM grants WHERE caller=?";
    if (step != SQLITE_ROW || sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK)
        goto rollback;
    for (size_t j = 0; j < (changes ? json_array_size(touched) : 1); ++j) {
        if (changes && sqlite3_bind_text(stmt, 2, json_string_value(json_array_get(touched, j)), -1,
                                         SQLITE_STATIC) != SQLITE_OK)
            goto rollback;
        if (sqlite3_step(stmt) != SQLITE_DONE || sqlite3_reset(stmt) != SQLITE_OK)
            goto rollback;
    }
    result = sqlite3_finalize(stmt);
    stmt = NULL;
    if (result != SQLITE_OK || db_grant_insert(db, id, grants))
        goto rollback;

    response = json_pack("{s:b}", "ok", 1);
    if (!response || db_exec(db, "COMMIT"))
        goto rollback;
    *code = 200;
    goto done;

rollback:
    sqlite3_finalize(stmt);
    if (!sqlite3_get_autocommit(db))
        db_exec(db, "ROLLBACK");
    json_decref(response);
    response = NULL;
done:
    json_decref(touched);
    json_decref(grants);
    return response;
}
