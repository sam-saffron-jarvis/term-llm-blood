#include "internal/app/proxy/requesthistory/record.h"

#include <event2/buffer.h>
#include <event2/bufferevent.h>

int pr_wait(struct evhttp_request *r) {
    struct evhttp_connection *conn = r ? evhttp_request_get_connection(r) : NULL;
    struct bufferevent *bev = conn ? evhttp_connection_get_bufferevent(conn) : NULL;
    struct evbuffer *out = bev ? bufferevent_get_output(bev) : NULL;

    return out && evbuffer_get_length(out) > 512U * 1024U;
}
