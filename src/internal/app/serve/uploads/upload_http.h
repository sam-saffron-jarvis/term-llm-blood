#ifndef WEB_UPLOAD_HTTP_H
#define WEB_UPLOAD_HTTP_H

#include <jansson.h>

struct evhttp_request;

/* Invoked after the web mount, same-origin, bearer and named-agent checks. */
json_t *web_upload_http_handle(struct evhttp_request *request, const char *owner, int *status);

#endif
