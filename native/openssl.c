#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>

// OpenSSL's socket BIO uses write(2), unlike Blood's MSG_NOSIGNAL sends.
int vesper_ssl_init(void) {
    return signal(SIGPIPE, SIG_IGN) != SIG_ERR && OPENSSL_init_ssl(0, NULL);
}

int vesper_ssl_equal(const void *a, size_t n, const void *b, size_t m) {
    return n == m && (!n || CRYPTO_memcmp(a, b, n) == 0);
}

int vesper_ssl_digest(uint32_t kind, const void *key, size_t k, const unsigned char *data,
                      size_t n, unsigned char *out, size_t cap) {
    size_t written = 0;
    if (kind > 2 || cap != (kind == 1 ? 20 : 32)) return 0;
    if (!kind) return EVP_Q_digest(NULL, "SHA256", NULL, data, n, out, &written) && written == cap;
    return EVP_Q_mac(NULL, "HMAC", NULL, kind == 1 ? "SHA1" : "SHA256", NULL,
                     k ? key : "", k, data, n, out, cap, &written) && written == cap;
}

// The caller owns the pinned, nonblocking fd. Each session has its own
// verification store so a private CA never leaks into another check.
struct session {
    SSL *ssl;
    int fd;
    int fatal;
    uint64_t deadline;
};

static uint64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) return UINT64_MAX;
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static int retry(struct session *s, int rc) {
    int error = SSL_get_error(s->ssl, rc);
    if (error == SSL_ERROR_ZERO_RETURN) return 0;
    if (error != SSL_ERROR_WANT_READ && error != SSL_ERROR_WANT_WRITE) {
        s->fatal = 1;
        return -1;
    }
    struct pollfd p = {s->fd, error == SSL_ERROR_WANT_READ ? POLLIN : POLLOUT, 0};
    for (;;) {
        uint64_t now = now_ns();
        if (now >= s->deadline) return -1;
        uint64_t ms = (s->deadline - now + 999999) / 1000000;
        int ready = poll(&p, 1, ms > INT_MAX ? INT_MAX : (int)ms);
        if (ready < 0 && errno == EINTR) continue;
        return ready > 0 ? 1 : -1;
    }
}

static int add_roots(SSL_CTX *ctx, const char *pem, size_t n) {
    static const char begin[] = "-----BEGIN CERTIFICATE-----";
    if (!n) return 1;
    if (n > INT_MAX || memchr(pem, 0, n)) return 0;
    BIO *bio = BIO_new_mem_buf(pem, (int)n);
    if (!bio) return 0;
    int count = 0;
    while (BIO_ctrl_pending(bio)) {
        char *p;
        long left = BIO_get_mem_data(bio, &p);
        while (left > 0 && strchr(" \r\n\t", *p)) { ++p; --left; }
        if (!left) break;
        if (left < (long)sizeof(begin) || memcmp(p, begin, sizeof(begin)-1)) { count = 0; break; }
        X509 *cert = PEM_read_bio_X509(bio, NULL, NULL, NULL);
        int ok = cert && X509_STORE_add_cert(SSL_CTX_get_cert_store(ctx), cert);
        X509_free(cert);
        if (!ok) { count = 0; break; }
        ++count;
    }
    BIO_free(bio);
    return count > 0;
}

void vesper_ssl_finish(uint64_t handle) {
    struct session *s = (struct session *)(uintptr_t)handle;
    if (s->ssl && !s->fatal && SSL_is_init_finished(s->ssl) && now_ns() < s->deadline)
        SSL_shutdown(s->ssl);
    SSL_free(s->ssl);
    free(s);
    ERR_clear_error();
}

uint64_t vesper_ssl_start(int fd, const char *host, size_t n, const char *pem, size_t len, uint64_t remaining) {
    char name[256];
    unsigned char ip[16];
    if (!n || n >= sizeof(name) || host[0] == '.' || memchr(host, 0, n) || !remaining) return 0;
    memcpy(name, host, n);
    name[n] = 0;
    struct session *s = calloc(1, sizeof(*s));
    if (!s) return 0;
    s->fd = fd;
    s->deadline = now_ns() + remaining;
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx || !SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) ||
        !SSL_CTX_set_default_verify_paths(ctx) || !add_roots(ctx, pem, len)) goto fail;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    s->ssl = SSL_new(ctx);
    if (!s->ssl || !SSL_set_fd(s->ssl, fd)) goto fail;
    X509_VERIFY_PARAM *param = SSL_get0_param(s->ssl);
    X509_VERIFY_PARAM_set_hostflags(param, X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS | X509_CHECK_FLAG_NEVER_CHECK_SUBJECT);
    if (inet_pton(AF_INET, name, ip) || inet_pton(AF_INET6, name, ip)) {
        if (!X509_VERIFY_PARAM_set1_ip_asc(param, name)) goto fail;
    } else if (!SSL_set_tlsext_host_name(s->ssl, name) || !SSL_set1_host(s->ssl, name)) goto fail;
    for (;;) {
        if (now_ns() >= s->deadline) goto fail;
        ERR_clear_error();
        int rc = SSL_connect(s->ssl);
        if (rc == 1) break;
        if (retry(s, rc) != 1) goto fail;
    }
    SSL_CTX_free(ctx);
    return (uintptr_t)s;
fail:
    SSL_CTX_free(ctx);
    vesper_ssl_finish((uintptr_t)s);
    return 0;
}

int vesper_ssl_read(uint64_t handle, unsigned char *dst, size_t n) {
    struct session *s = (struct session *)(uintptr_t)handle;
    while (n && n <= INT_MAX && now_ns() < s->deadline) {
        ERR_clear_error();
        int rc = SSL_read(s->ssl, dst, (int)n);
        if (rc > 0) return rc;
        int action = retry(s, rc);
        if (action != 1) return action;
    }
    return -1;
}

int vesper_ssl_write(uint64_t handle, const unsigned char *data, size_t n) {
    struct session *s = (struct session *)(uintptr_t)handle;
    while (n && n <= INT_MAX && now_ns() < s->deadline) {
        ERR_clear_error();
        int rc = SSL_write(s->ssl, data, (int)n);
        if (rc > 0) { data += rc; n -= rc; }
        else if (retry(s, rc) != 1) return 0;
    }
    return n == 0;
}
