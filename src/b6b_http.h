#ifndef B6B_HTTP_H
#define B6B_HTTP_H

#include <jansson.h>

struct evhttp_request;

/* Invoked after the web mount, same-origin, bearer and named-agent checks. */
json_t *b6b_http_upload(struct evhttp_request *request, const char *owner, int *status);

#endif
