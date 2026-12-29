#include <kernel.h>
#include <string.h>
#include <errno.h>
#include <mbedtls/ssl.h>
#include <mbedtls/sha256.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/memory_buffer_alloc.h>
#include <mbedtls/platform_util.h>
#include "http.h"
#if P4_V218_MEASURE
#include "p4_v218/stamps.h"
#endif

extern int p4_tls_seed(void *, unsigned char *, size_t);
extern int p4_tls_hw_clear(void);

/* One owner for the SDK's global allocator, SE buffers and L25 window. */
static atomic_t owned;
static struct k_thread worker;
static K_THREAD_STACK_DEFINE(put_stack, 10240);
static struct {
    uint32_t first;
#if P4_ECHO_BENCH
    unsigned char pool[81920]; /* Includes the independent diagnostic server. */
#else
    unsigned char pool[49152];
#endif
    uint32_t last;
} arena __aligned(8);

#if P4_ECHO_BENCH
/* Exclusive diagnostic worker, before the first request. Reuse the empty
 * pool for ephemeral key generation, then erase it before activating TLS. */
int p214_issue(int (*generate)(void))
{
    if (!atomic_cas(&owned, 0, 1)) return -1;
    arena.first = arena.last = 0xa53ca53c;
    mbedtls_memory_buffer_alloc_init(arena.pool, sizeof arena.pool);
    int rc = generate();
    size_t used, headers;
    mbedtls_memory_buffer_alloc_cur_get(&used, &headers);
    if (used || headers || arena.first != 0xa53ca53c || arena.last != 0xa53ca53c ||
        mbedtls_memory_buffer_alloc_verify()) rc = -1;
    mbedtls_memory_buffer_alloc_free();
    mbedtls_platform_zeroize(&arena, sizeof arena);
    atomic_clear(&owned);
    return rc;
}
#endif

struct connection {
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config config;
    mbedtls_x509_crt trust;
    mbedtls_ctr_drbg_context rng;
    struct p4_tls_client *client;
    uint32_t started, last_io, epoch;
    int failure;
#if P4_V217
    int io_rc;
#endif
};

/* The live connection and the saved session are mutually exclusive between
 * calls. The SDK allocator is global. No other client may borrow it. */
static struct {
    struct connection conn;
    mbedtls_ssl_session saved;
    const struct p4_tls_transport *io;
    void *channel;
    struct p4_tls_session *owner;
    uint32_t (*utc)(void *);
    void *clock;
    unsigned identity, credentials, policy, mode, port;
    char host[254];
    unsigned char anchor[32];
    uint32_t born, epoch, idle, last_utc;
    mbedtls_x509_time until[MBEDTLS_X509_MAX_VERIFY_CHAIN_SIZE];
    unsigned chain;
    bool active, live, cached, verified;
} batch;

static struct {
    struct p4_target target;
    struct p4_reply reply;
    unsigned char block[MBEDTLS_SSL_OUT_CONTENT_LEN];
    const struct p4_record *record;
    const char *spec;
    struct p4_tls_client *client;
    bool release;
    int result;
} job;

static uint32_t now(void) { return k_uptime_get_32(); }

/* The bundled platform fallback calls non-reentrant gmtime and grows newlib heap. */
extern struct tm *gmtime_r(const time_t *, struct tm *);
struct tm *mbedtls_platform_gmtime_r(const mbedtls_time_t *tt, struct tm *buf)
{
    return gmtime_r(tt, buf);
}

time_t p4_tls_time(time_t *out)
{
    struct connection *c = &batch.conn;
    time_t t = (time_t)c->epoch + (uint32_t)(now() - c->started) / 1000;
    if (out) *out = t;
    return t;
}

static int expired(struct connection *c)
{
    uint32_t t = now();
    if (t - c->started >= c->client->timeout_ms || t - c->last_io >= 15000)
        c->failure = P4_ERR_LIMIT;
    return c->failure;
}

static int progress(struct connection *c, int rc, size_t n, int want)
{
    if (rc == -EAGAIN) return want;
    if (rc <= 0 || (size_t)rc > n) {
#if P4_V217
        c->io_rc = rc;
#endif
        c->failure = P4_ERR_LINK;
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    }
    c->last_io = now();
    return rc;
}

static int send_bytes(void *ctx, const unsigned char *src, size_t n)
{
    struct connection *c = ctx;
    struct p4_tls_client *t = c->client;
    if (expired(c)) return MBEDTLS_ERR_SSL_TIMEOUT;
    return progress(c, t->io->send(t->channel, src, n), n, MBEDTLS_ERR_SSL_WANT_WRITE);
}

static int recv_bytes(void *ctx, unsigned char *dst, size_t n)
{
    struct connection *c = ctx;
    struct p4_tls_client *t = c->client;
    if (expired(c)) return MBEDTLS_ERR_SSL_TIMEOUT;
    return progress(c, t->io->recv(t->channel, dst, n), n, MBEDTLS_ERR_SSL_WANT_READ);
}

/* Resume the same mbed TLS operation and buffer only on WANT. */
static bool again(struct connection *c, int rc)
{
    if (rc != MBEDTLS_ERR_SSL_WANT_WRITE && rc != MBEDTLS_ERR_SSL_WANT_READ) return false;
    if (expired(c)) return false;
    k_msleep(1);
    return true;
}

/* Observe the verified chain without changing any library flags. A resumed
 * session may retain only the leaf. Keep the original chain's date limits. */
static int observe(void *ctx, mbedtls_x509_crt *crt, int depth, uint32_t *flags)
{
    if ((unsigned)depth >= ARRAY_SIZE(batch.until)) return MBEDTLS_ERR_X509_FATAL_ERROR;
    if (!batch.verified) {
        batch.chain = 0;
        batch.verified = true;
    }
    batch.until[depth] = crt->valid_to;
    batch.chain = MAX(batch.chain, (unsigned)depth + 1);
    return 0;
}

static bool valid_chain(void)
{
    for (unsigned i = 0; i < batch.chain; ++i)
        if (mbedtls_x509_time_is_past(&batch.until[i])) return false;
    return batch.chain != 0;
}

#define IDLE_MS 10000u
#define LIFETIME_MS 120000u

static bool sane(uint32_t epoch, uint32_t start, uint32_t utc)
{
    /* UTC is second resolution. Permit only the quantization difference. */
    uint32_t elapsed = (now() - start) / 1000;
    return utc && utc >= epoch && utc - epoch <= elapsed + 1 &&
           elapsed <= utc - epoch + 1;
}

static bool within_lifetime(void)
{
    return now() - batch.born < LIFETIME_MS && valid_chain();
}

/* Recheck time after a possibly slow open or poll, before offering a
 * session. Keep the full handshake available if only the lifetime ran out. */
static int check_time(struct connection *c)
{
    uint32_t utc = c->client->utc(c->client->clock);
    if (utc < batch.last_utc || !sane(c->epoch, c->started, utc)) return P4_ERR_AUTH;
    batch.last_utc = utc;
    return 0;
}

static int connect_tls(struct connection *c)
{
    static const int suites[] = {MBEDTLS_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,
                                 MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256, 0};
    struct p4_tls_client *t = c->client;
    mbedtls_ssl_init(&c->ssl);
    mbedtls_ssl_config_init(&c->config);
    mbedtls_x509_crt_init(&c->trust);
    mbedtls_ctr_drbg_init(&c->rng);
    if (mbedtls_ctr_drbg_seed(&c->rng, p4_tls_seed, NULL, NULL, 0) ||
        mbedtls_x509_crt_parse_der(&c->trust, t->ca_der, t->ca_len) ||
        mbedtls_ssl_config_defaults(&c->config, MBEDTLS_SSL_IS_CLIENT,
                                    MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT))
        return P4_ERR_LOCAL;
    mbedtls_ssl_conf_authmode(&c->config, MBEDTLS_SSL_VERIFY_REQUIRED);
    mbedtls_ssl_conf_verify(&c->config, observe, NULL);
    mbedtls_ssl_conf_ca_chain(&c->config, &c->trust, NULL);
    mbedtls_ssl_conf_rng(&c->config, mbedtls_ctr_drbg_random, &c->rng);
    mbedtls_ssl_conf_ciphersuites(&c->config, suites);
    if (mbedtls_ssl_setup(&c->ssl, &c->config) ||
        mbedtls_ssl_set_hostname(&c->ssl, job.target.host)) return P4_ERR_LOCAL;
    mbedtls_ssl_set_bio(&c->ssl, c, send_bytes, recv_bytes, NULL);
    batch.verified = false;
    if (batch.cached) {
        if (check_time(c)) return P4_ERR_AUTH;
        if (within_lifetime()) {
            if (mbedtls_ssl_set_session(&c->ssl, &batch.saved)) return P4_ERR_LOCAL;
            t->session->offered = 1;
        }
        mbedtls_ssl_session_free(&batch.saved);
        batch.cached = false;
    }
    int rc;
#if P4_V218_MEASURE
    p218_stamp(P218_TLS0);
#endif
    do { rc = mbedtls_ssl_handshake(&c->ssl); } while (again(c, rc));
#if P4_V218_MEASURE
    if (!rc) p218_stamp(P218_TLS1);
#endif
    t->verify_flags = mbedtls_ssl_get_verify_result(&c->ssl);
    if (expired(c)) return c->failure;
    if (t->verify_flags) return P4_ERR_AUTH;
    if (rc) return P4_ERR_LINK;
    if (batch.verified) {
        batch.born = c->started;
        batch.epoch = c->epoch;
    } else if (!t->session || !t->session->offered) return P4_ERR_AUTH;
    if (!valid_chain()) return P4_ERR_AUTH;
    if (t->session) t->session->path = batch.verified ? P4_TLS_FULL : P4_TLS_RESUMED;
    return 0;
}

static int write_all(struct connection *c, const unsigned char *p, unsigned n)
{
    while (n) {
        if (expired(c)) return c->failure;
        int rc = mbedtls_ssl_write(&c->ssl, p, n);
        if (again(c, rc)) continue;
        if (rc <= 0 || (unsigned)rc > n) return c->failure ? c->failure : P4_ERR_LINK;
        p += rc;
        n -= rc;
    }
    return 0;
}

#if P4_V219_OVERLAP
#include "p4_v216/port.h"
#include "p4_v217/adapter.h"

/* One owner, one sealed record. Only the non-session V217 body uses this BIO.
 * A normal mbedtls_ssl_write has fully returned before entering transport.
 * Never send a speculative record, or advance submitted, until both answers
 * for the preceding ARM and the L25 window checks have succeeded. */
static struct {
    unsigned char wire[MBEDTLS_SSL_OUT_CONTENT_LEN + 29];
    unsigned used, expected, next, offer, staged;
    int failure;
} pipe219;

static int capture219(void *ctx, const unsigned char *src, size_t n)
{
    if (ctx != &batch.conn || !src || !n || pipe219.used || n != pipe219.expected ||
        n > sizeof pipe219.wire || expired(ctx)) return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    memcpy(pipe219.wire, src, n);
    pipe219.used = n;
    return (int)n;
}

static int reject_read219(void *ctx, unsigned char *dst, size_t n)
{
    return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
}

static int seal219(unsigned offset)
{
    struct connection *c = &batch.conn;
    const struct p4_record *record = job.record;
    if (expired(c)) return c->failure;
    if (offset >= record->size) return P4_ERR_LOCAL;
    unsigned n = MIN(record->size - offset, sizeof job.block);
    if (record->read(record->source, offset, job.block, n)) return P4_ERR_SOURCE;
    if (check_time(c) || !valid_chain()) return P4_ERR_AUTH;
    if (expired(c)) return c->failure;
    if (!offset) {
        c->client->body_started = 1;
        p218_stamp(P218_BODY0);
    }
    /* The negotiated TLS 1.2 AES-GCM record has 5+8+16 overhead.
     * A split, unexpected output or WANT is fatal. Do not replay SSL writes. */
    pipe219.used = 0;
    pipe219.expected = n + 29;
    mbedtls_ssl_set_bio(&c->ssl, c, capture219, reject_read219, NULL);
    int rc = mbedtls_ssl_write(&c->ssl, job.block, n);
    mbedtls_ssl_set_bio(&c->ssl, c, send_bytes, recv_bytes, NULL);
    if (rc != (int)n || pipe219.used != pipe219.expected)
        return c->failure ? c->failure : P4_ERR_LINK;
    pipe219.next = offset + n;
    return 0;
}

bool p4_tls_can_preseal219(unsigned length)
{
    /* A short-credit ARM must leave the unsent suffix intact. */
    return length && pipe219.offer == length && pipe219.next < job.record->size;
}

void p4_tls_preseal219(void)
{
    pipe219.offer = 0;
    ++pipe219.staged;
    pipe219.failure = seal219(pipe219.next);
}

static int body219(struct connection *c)
{
    struct p4_tls_client *t = c->client;
    const struct p4_record *record = job.record;
    while (t->submitted < record->size) {
        if (expired(c)) return c->failure;
        int pending = t->io->pending(t->channel);
        if (pending < 0) return P4_ERR_LINK;
        if (pending || mbedtls_ssl_check_pending(&c->ssl)) {
            /* A sealed, unsent record advanced TLS TX. Drop the stream without
             * close_notify or another send. The owner must reconcile the PUT. */
            return pipe219.next == t->submitted ? 0 : P4_ERR_LINK;
        }
        if (pipe219.next == t->submitted) {
            int rc = seal219(t->submitted);
            if (rc) return rc;
        }
        if (check_time(c) || !valid_chain()) return P4_ERR_AUTH;
        unsigned end = pipe219.next;
        unsigned size = pipe219.used;
        if (end <= t->submitted || end > record->size ||
            size != end - t->submitted + 29) return P4_ERR_LOCAL;
        for (unsigned at = 0; at < size;) {
            if (expired(c)) return c->failure;
            unsigned left = size - at;
            /* L25 copies the entire offered prefix into its own ten slots
             * before the hook can recycle wire. Never run SSL from its BIO. */
            pipe219.offer = left;
            int sent = t->io->send(t->channel, pipe219.wire + at, left);
            pipe219.offer = 0;
            int rc = progress(c, sent, left, MBEDTLS_ERR_SSL_WANT_WRITE);
            if (rc != (int)left && (pipe219.failure || pipe219.next != end))
                return P4_ERR_LINK;
            if (again(c, rc)) continue;
            if (rc <= 0) return c->failure ? c->failure : P4_ERR_LINK;
            at += rc;
        }
        t->submitted = end;
        if (pipe219.failure) return pipe219.failure;
        if (end == record->size) p218_stamp(P218_BODY1);
    }
    return 0;
}
#endif

static int put(struct connection *c)
{
    const struct p4_record *record = job.record;
    struct p4_tls_client *t = c->client;
    int rc = write_all(c, job.target.head, job.target.size);
    if (rc) return rc;
#if P4_V219_OVERLAP
    if (!t->session && t->io->send == p4_v216_transport.send) {
        rc = body219(c);
        printk("V219 overlap staged=%u rc=%d\n", pipe219.staged, rc);
        mbedtls_platform_zeroize(&pipe219, sizeof pipe219);
        if (rc) return rc;
    } else
#endif
    while (t->submitted < record->size) {
        if (expired(c)) return c->failure;
        int pending = t->io->pending(t->channel);
        if (pending < 0) return P4_ERR_LINK;
        if (pending || mbedtls_ssl_check_pending(&c->ssl)) break;
        unsigned n = MIN(record->size - t->submitted, sizeof job.block);
        if (record->read(record->source, t->submitted, job.block, n)) return P4_ERR_SOURCE;
#if P4_V217
        if (check_time(c) || !valid_chain()) return P4_ERR_AUTH;
        /* The first TLS write may consume data before reporting failure. */
        t->body_started = 1;
#endif
#if P4_V218_MEASURE
        if (!t->submitted) p218_stamp(P218_BODY0);
#endif
        rc = write_all(c, job.block, n);
        if (rc) return rc;
        t->submitted += n;
#if P4_V218_MEASURE
        if (t->submitted == record->size) p218_stamp(P218_BODY1);
#endif
    }
    for (;;) {
        if (expired(c)) return c->failure;
        rc = mbedtls_ssl_read(&c->ssl, job.block, sizeof job.block);
        if (again(c, rc)) continue;
#if P4_V217
        if (rc <= 0 && rc != MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) {
            uint32_t tnow = now();
            t->read_rc = rc;
            t->read_io_rc = c->io_rc;
            t->read_idle_ms = tnow - c->last_io;
            t->read_elapsed_ms = tnow - c->started;
        }
#endif
        if (rc == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) rc = p4_reply_eof(&job.reply);
        else if (rc <= 0) return c->failure ? c->failure : P4_ERR_LINK;
        else rc = p4_parse_reply(&job.reply, job.block, rc);
        if (rc < 0) return P4_ERR_PROTOCOL;
        if (rc) break;
    }
    if (mbedtls_ssl_get_bytes_avail(&c->ssl) ||
        (job.reply.status < 300 && t->submitted != record->size)) return P4_ERR_PROTOCOL;
#if P4_V218_MEASURE
    p218_stamp(P218_REPLY);
#endif
    return expired(c);
}

static int check_pool(struct p4_tls_client *t)
{
    size_t peak, headers;
    mbedtls_memory_buffer_alloc_max_get(&peak, &headers);
    t->heap_peak = MAX(t->heap_peak, peak);
    t->heap_headers = MAX(t->heap_headers, headers);
    if (arena.first != 0xa53ca53c || arena.last != 0xa53ca53c ||
        mbedtls_memory_buffer_alloc_verify()) return P4_ERR_LOCAL;
    return 0;
}

/* Always use the original channel for teardown, even if the caller switched
 * routing or policy. Never replay a PUT, including after a failed close. */
static int disconnect(bool notify, bool save, bool drain)
{
    struct connection *c = &batch.conn;
    int rc = 0;
    if (notify) {
        do { rc = mbedtls_ssl_close_notify(&c->ssl); } while (again(c, rc));
#if P4_V217
        c->client->close_notify_rc = rc;
#endif
        if (rc) rc = c->failure ? c->failure : P4_ERR_LINK;
    }
    int released = batch.io->close(batch.channel, !drain || rc);
#if P4_V217
    c->client->release_rc = released;
#endif
    if (released && !rc) rc = P4_ERR_LINK;
    batch.live = false;
    if (!rc && save) {
        const mbedtls_ssl_session *s = mbedtls_ssl_get_session_pointer(&c->ssl);
        if (s && s->id_len >= 16 && s->id_len <= 32) {
            if (mbedtls_ssl_get_session(&c->ssl, &batch.saved)) rc = P4_ERR_LOCAL;
            else batch.cached = true;
        }
    }
    mbedtls_ssl_free(&c->ssl);
    mbedtls_ssl_config_free(&c->config);
    mbedtls_x509_crt_free(&c->trust);
    mbedtls_ctr_drbg_free(&c->rng);
    return rc;
}

static int discard(void)
{
    if (!batch.active) return 0;
    int rc = batch.live ? disconnect(false, false, false) : 0;
    mbedtls_ssl_session_free(&batch.saved);
    size_t used, headers;
    mbedtls_memory_buffer_alloc_cur_get(&used, &headers);
    if (check_pool(batch.conn.client) || used || headers) rc = P4_ERR_LOCAL;
    mbedtls_memory_buffer_alloc_free();
    mbedtls_platform_zeroize(&arena, sizeof arena);
    mbedtls_platform_zeroize(&batch, sizeof batch);
    return rc;
}

static bool same_scope(struct p4_tls_client *t, const unsigned char *anchor)
{
    const struct p4_tls_session *s = t->session;
    return s && s == batch.owner && s->identity == batch.identity &&
           s->credentials == batch.credentials && s->policy == batch.policy &&
           s->mode == batch.mode && batch.utc == t->utc && batch.clock == t->clock &&
           batch.io == t->io && batch.channel == t->channel &&
           batch.port == job.target.port && !strcmp(batch.host, job.target.host) &&
           !memcmp(batch.anchor, anchor, sizeof batch.anchor);
}

/* Poll before any new request, and again after its last decoded byte.
 * A TLS close alert can arrive as a separate record. Other unsolicited
 * plaintext, partial alerts and uncertain I/O invalidate the entire batch. */
static int probe(struct connection *c)
{
    int rc;
    do {
        if (expired(c)) return c->failure;
        rc = batch.io->probe(batch.channel);
        if (rc == -EAGAIN) k_msleep(1);
    } while (rc == -EAGAIN);
    if (expired(c)) return c->failure;
    if (rc < 0 || rc > 2) return P4_ERR_LINK;
    if (rc == 1 || mbedtls_ssl_check_pending(&c->ssl)) {
        do { rc = mbedtls_ssl_read(&c->ssl, job.block, sizeof job.block); } while (again(c, rc));
        if (rc != MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY)
            return c->failure ? c->failure : P4_ERR_PROTOCOL;
        return 1;
    }
    return rc;
}

static void activate(struct p4_tls_client *t, const unsigned char *anchor)
{
    struct p4_tls_session *s = t->session;
    batch.active = true;
    batch.conn.client = t;
    batch.io = t->io;
    batch.channel = t->channel;
    batch.owner = s;
    if (s) {
        batch.identity = s->identity;
        batch.credentials = s->credentials;
        batch.policy = s->policy;
        batch.mode = s->mode;
        batch.utc = t->utc;
        batch.clock = t->clock;
        batch.port = job.target.port;
        strcpy(batch.host, job.target.host);
        memcpy(batch.anchor, anchor, sizeof batch.anchor);
    }
    arena.first = arena.last = 0xa53ca53c;
    mbedtls_memory_buffer_alloc_init(arena.pool, sizeof arena.pool);
    mbedtls_ssl_session_init(&batch.saved);
}

static int transaction(struct p4_tls_client *t)
{
    struct connection *c = &batch.conn;
    struct p4_tls_session *s = t->session;
    bool keep = s && s->mode == P4_TLS_KEEP;
    if (keep ? p4_build_put(&job.target, job.spec, job.record->size, true) :
               p4_make_put(&job.target, job.spec, job.record->size)) return P4_ERR_PROTOCOL;
    uint32_t start = now(), utc = t->utc(t->clock);
    if (!utc || (time_t)utc <= 0 ||
        (sizeof(time_t) == 4 && utc > INT32_MAX - 180)) return P4_ERR_AUTH;
    if (p4_tls_hw_clear()) return P4_ERR_LOCAL;
    unsigned char anchor[32];
    if (s && mbedtls_sha256_ret(t->ca_der, t->ca_len, anchor, 0)) return P4_ERR_LOCAL;
    c->started = c->last_io = start;
    c->epoch = utc;
    if (batch.active) {
        if (utc < batch.last_utc || !sane(batch.epoch, batch.born, utc)) return P4_ERR_AUTH;
        if (!same_scope(t, anchor) || start - batch.born >= LIFETIME_MS || !valid_chain()) {
            int rc = discard();
            if (rc) return rc;
        }
    }
    if (!batch.active) {
        activate(t, anchor);
        c->started = c->last_io = start;
        c->epoch = utc;
    }
    int rc;
    if (batch.live) {
        rc = probe(c);
        if (rc < 0) return rc;
        if (rc || now() - batch.idle >= IDLE_MS) {
            rc = disconnect(rc != 2, true, rc != 2);
            if (rc) return rc;
        }
    }
    if (!batch.live) {
        if (expired(c)) return c->failure;
        batch.live = true; /* close even a partially opened stream */
        if (batch.io->open(batch.channel, job.target.host, job.target.port)) return P4_ERR_LINK;
        rc = connect_tls(c);
        if (rc) return rc;
    } else {
        t->verify_flags = mbedtls_ssl_get_verify_result(&c->ssl);
        if (t->verify_flags) return P4_ERR_AUTH;
        s->path = P4_TLS_REUSED;
    }
#if P4_V217
    if (!valid_chain() || check_time(c)) return P4_ERR_AUTH;
#else
    if (!valid_chain() || (s && check_time(c))) return P4_ERR_AUTH;
#endif
    if (s && s->path != P4_TLS_FULL && now() - batch.born >= LIFETIME_MS)
        return P4_ERR_AUTH;

    rc = put(c);
    if (rc) return rc;
#if P4_V217
    /* Keep the validated receipt even if subsequent teardown fails. */
    t->reply_status = job.reply.status;
    t->reply_bytes = job.reply.used;
#endif
    bool eligible = s && job.reply.status < 300 && t->submitted == job.record->size &&
                    within_lifetime();
    bool framed = job.reply.fixed || job.reply.chunked || job.reply.status == 204;
    int state = 0;
    if ((eligible
#if P4_V217
         || (!s && t->reply_status < 300 && t->submitted == job.record->size)
#endif
         ) && framed && batch.io->probe) {
        state = probe(c);
        if (state < 0) return state;
    }
    if (eligible && keep && framed && !job.reply.close && !state && within_lifetime()) {
        batch.idle = now();
    } else {
        bool drain = state != 2;
#if P4_V217
        /* TCP EOF after a complete framed receipt still permits a bridge drain. */
        if (!s && state == 2) drain = true;
#endif
        rc = disconnect(state != 2, eligible && within_lifetime(), drain);
        if (rc) return rc;
    }
#if P4_V217
    if (check_time(c) || !valid_chain()) return P4_ERR_AUTH;
#else
    if (s && check_time(c)) return P4_ERR_AUTH;
#endif
    return expired(c);
}

static void put_worker(void *p1, void *p2, void *p3)
{
    struct p4_tls_client *t = job.client;
    int rc;
    if (job.release) {
        batch.conn.started = batch.conn.last_io = now();
        rc = batch.live ? disconnect(true, false, true) : 0;
    } else rc = transaction(t);
    if (p4_tls_hw_clear() || (batch.active && check_pool(t))) rc = P4_ERR_LOCAL;
    if (rc || job.release || (!batch.live && !batch.cached) || !within_lifetime()) {
        int cleanup = discard();
        if (cleanup) rc = cleanup;
    }
    job.result = rc;
}

static void outputs(struct p4_tls_client *t)
{
    if (t->session) {
        t->session->live = batch.live;
        t->session->cached = batch.cached;
    }
}

static int run_worker(struct p4_tls_client *t)
{
    job.client = t;
    job.result = P4_ERR_LOCAL;
    k_thread_create(&worker, put_stack, K_THREAD_STACK_SIZEOF(put_stack), put_worker,
                    NULL, NULL, NULL, K_PRIO_PREEMPT(5), 0, K_NO_WAIT);
    int joined;
    do { joined = k_thread_join(&worker, K_FOREVER); } while (joined == -EAGAIN);
    if (joined) return -1; /* quarantine until reset, buffers still borrowed */
    if (k_thread_stack_space_get(&worker, &t->stack_spare) || t->stack_spare < 1024) {
        discard();
        job.result = P4_ERR_LOCAL;
    }
    outputs(t);
    mbedtls_platform_zeroize(put_stack, sizeof put_stack);
    return 0;
}

static void unlock(void)
{
    mbedtls_platform_zeroize(&job, sizeof job);
    atomic_clear(&owned);
}

int p4_tls_release(struct p4_tls_client *t)
{
    if (!t || !atomic_cas(&owned, 0, 1)) return P4_ERR_LOCAL;
    int rc = 0;
    if (batch.active && batch.conn.client != t) rc = P4_ERR_LOCAL;
    else if (batch.active && (batch.channel != t->channel || batch.io != t->io)) {
        rc = discard();
        outputs(t);
    } else if (batch.active) {
        job.release = true;
        if (run_worker(t)) return P4_ERR_LOCAL;
        rc = job.result;
    } else outputs(t);
    unlock();
    return rc;
}

int p4_tls_request(void *ctx, const char *spec, const uint8_t *body,
                   const struct p4_record *record, uint32_t length, char *response,
                   unsigned capacity, unsigned *received, unsigned *http)
{
    struct p4_tls_client *t = ctx;
    if (!t || !atomic_cas(&owned, 0, 1)) return P4_ERR_LOCAL;
    if (batch.active && batch.conn.client != t) {
        atomic_clear(&owned);
        return P4_ERR_LOCAL;
    }
    struct p4_tls_session *s = t->session;
    if (s) s->path = s->offered = s->live = s->cached = 0;
    t->submitted = t->accepted = t->heap_peak = t->heap_headers = t->stack_spare = 0;
#if P4_V217
    t->body_started = 0;
    t->reply_status = t->reply_bytes = t->read_idle_ms = t->read_elapsed_ms = 0;
    t->read_rc = t->read_io_rc = t->close_notify_rc = t->release_rc = 0;
#endif
    t->verify_flags = UINT32_MAX;
    if (received) *received = 0;
    if (http) *http = 0;
    if (response) response[0] = 0;
    if (!received || !http || !response || capacity > P4_RESPONSE_MAX ||
        !t->io || !t->io->open || !t->io->send || !t->io->recv ||
        !t->io->pending || !t->io->close || !t->utc || !t->timeout_ms ||
        t->timeout_ms > P4_NETWORK_WINDOW_MS || !t->ca_der || !t->ca_len ||
        t->ca_len > 8192 || !record || !record->read || record->size != length ||
        !length || body || (s && (!s->identity || !s->credentials || !s->policy ||
        (s->mode != P4_TLS_RESUME && s->mode != P4_TLS_KEEP) ||
        (s->mode == P4_TLS_KEEP && !t->io->probe)))) {
        discard();
        unlock();
        return P4_ERR_LOCAL;
    }
    job.record = record;
    job.spec = spec;
    job.reply.body = response;
    job.reply.capacity = capacity;
    if (run_worker(t)) return P4_ERR_LOCAL;
    int rc = job.result;
    if (!rc) {
        *http = job.reply.status;
        *received = job.reply.used;
        response[*received] = 0;
        t->accepted = *http >= 200 && *http < 300;
    } else {
        mbedtls_platform_zeroize(response, capacity + 1);
    }
    unlock();
    return rc;
}
