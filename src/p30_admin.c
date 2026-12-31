#include "p30.h"
#include <string.h>

static json_t *admin_state(Proxy *p) {
    json_t *callers = d22_callers(p->db);
    if (!callers)
        return NULL;
    json_t *config = p27_state(p->cfg);
    json_t *totals = p27_aggregate(p->db);
    json_t *state = config && totals ? json_pack("{s:I,s:O,s:b,s:O,s:O}", "revision",
                                                 (json_int_t)p->rev, "callers", callers, "bearer",
                                                 1, "config", config, "totals", totals)
                                     : NULL;
    json_decref(totals);
    json_decref(config);
    json_decref(callers);
    return state;
}

json_t *p30_admin(Proxy *p, const char *method, const char *path, json_t *body, int *status) {
    json_t *response = NULL;
    *status = 404;
    if (!strcmp(method, "GET") && !strcmp(path, "/_proxy/api/state")) {
        response = admin_state(p);
        *status = response ? 200 : 500;
    } else if (!strcmp(method, "GET")) {
        return p31_history(p, path, status);
    } else if (!strcmp(path, "/_proxy/api/callers")) {
        *status = 400;
        if (!strcmp(method, "POST"))
            response = px_issue(p, body, status);
        else if (!strcmp(method, "PUT"))
            response = p31_update(p, body, status);
        else if (!strcmp(method, "DELETE") && px_keys(body, "id")) {
            *status = px_revoke(p, js_text(body, "id"));
            if (*status == 200) {
                response = json_pack("{s:b}", "ok", 1);
                if (!response)
                    *status = 500;
            }
        }
    }
    return response;
}
