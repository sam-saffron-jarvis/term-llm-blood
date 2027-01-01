#include "internal/app/proxy/listener/native.h"
#include <string.h>

json_t *proxy_admin_history(Proxy *p, const char *path, int *code) {
    static const char requests[] = "/_proxy/api/requests";
    static const char export[] = "/_proxy/api/requests/export";
    size_t len = strcspn(path, "?");
    int download = len == sizeof(export) - 1 && !strncmp(path, export, len);
    if (!download && (len != sizeof(requests) - 1 || strncmp(path, requests, len))) {
        *code = 404;
        return NULL;
    }

    json_t *filters = pr_filters(path[len] ? path + len + 1 : "");
    if (!filters) {
        *code = 400;
        return NULL;
    }
    json_t *page = pr_history(p->db, filters, download ? 1000 : 50);
    json_decref(filters);
    *code = page ? 200 : 500;
    return page;
}
