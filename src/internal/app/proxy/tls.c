#define _POSIX_C_SOURCE 200809L
#include "internal/app/proxy/listener/native.h"

#include <arpa/inet.h>
#include <errno.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <signal.h>
#include <string.h>

static _Thread_local SSL *proxy_tls_stream;

enum proxy_tls_op { PROXY_TLS_CONNECT, PROXY_TLS_WRITE, PROXY_TLS_READ };

// The proxy ignores SIGPIPE at startup. Socket timeouts must terminate TLS I/O,
// not restart a WANT_READ loop. Only interrupted syscalls are resumed here.
static uint64_t proxy_tls_io(SSL *ssl, enum proxy_tls_op op, const uint8_t *src, uint8_t *dst,
                           size_t len) {
    for (;;) {
        size_t count = 0;
        ERR_clear_error();
        errno = 0;
        int rc = op == PROXY_TLS_CONNECT ? SSL_connect(ssl)
                 : op == PROXY_TLS_WRITE ? SSL_write_ex(ssl, src, len, &count)
                                   : SSL_read_ex(ssl, dst, len, &count);
        int saved = errno;
        if (rc == 1)
            return op == PROXY_TLS_CONNECT ? 1 : count;
        int err = SSL_get_error(ssl, rc);
        if (err == SSL_ERROR_SYSCALL && saved == EINTR)
            continue;
        if (op == PROXY_TLS_READ && err == SSL_ERROR_ZERO_RETURN)
            return 0;
        return UINT64_MAX;
    }
}

uint64_t term_proxy_tls_free(void) {
    SSL_free(proxy_tls_stream);
    proxy_tls_stream = NULL;
    return 1;
}

uint64_t term_proxy_tls_connect(int32_t fd, const uint8_t *host, size_t len) {
    term_proxy_tls_free();
    char name[255];
    if (fd < 0 || !host || !len || len >= sizeof name || memchr(host, 0, len))
        return 0;
    memcpy(name, host, len);
    name[len] = '\0';
    unsigned char addr[sizeof(struct in6_addr)];
    int ip = inet_pton(AF_INET, name, addr) == 1 || inet_pton(AF_INET6, name, addr) == 1;
    if (!ip && strchr(name, ':'))
        return 0;

    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx)
        return 0;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
#ifdef SSL_OP_IGNORE_UNEXPECTED_EOF
    SSL_CTX_clear_options(ctx, SSL_OP_IGNORE_UNEXPECTED_EOF);
#endif
    SSL *ssl = NULL;
    if (SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) == 1 &&
        SSL_CTX_set_default_verify_paths(ctx) == 1)
        ssl = SSL_new(ctx);
    SSL_CTX_free(ctx);
    if (!ssl)
        return 0;

    X509_VERIFY_PARAM *param = SSL_get0_param(ssl);
    X509_VERIFY_PARAM_set_hostflags(param, X509_CHECK_FLAG_NEVER_CHECK_SUBJECT |
                                               X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS);
    int identity_ok = ip ? X509_VERIFY_PARAM_set1_ip_asc(param, name) == 1
                         : X509_VERIFY_PARAM_set1_host(param, name, 0) == 1 &&
                               SSL_set_tlsext_host_name(ssl, name) == 1;
    if (!identity_ok || SSL_set_fd(ssl, fd) != 1 ||
        proxy_tls_io(ssl, PROXY_TLS_CONNECT, NULL, NULL, 0) != 1 ||
        SSL_get_verify_result(ssl) != X509_V_OK) {
        SSL_free(ssl);
        return 0;
    }
    proxy_tls_stream = ssl;
    return 1;
}

uint64_t term_proxy_tls_send(const uint8_t *data, size_t n) {
    if (!proxy_tls_stream || (!data && n))
        return 0;
    while (n) {
        uint64_t count = proxy_tls_io(proxy_tls_stream, PROXY_TLS_WRITE, data, NULL, n);
        if (!count || count > n)
            return 0;
        data += count;
        n -= count;
    }
    return 1;
}

uint64_t term_proxy_tls_read(uint8_t *dst, size_t n) {
    if (!proxy_tls_stream || !dst || !n)
        return UINT64_MAX;
    return proxy_tls_io(proxy_tls_stream, PROXY_TLS_READ, NULL, dst, n);
}

int proxy_tls_buffered(void) { return proxy_tls_stream && SSL_pending(proxy_tls_stream) > 0; }
