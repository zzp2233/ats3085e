/* Logical bridge above SPI. The existing L25 implementation owns FILE10,
 * page buffering, prefix ACKs and credit. Only UMA may own a socket. */
#include <kernel.h>
#include <errno.h>
#include <string.h>
#include <mbedtls/platform_util.h>
#include "port.h"
#include "spi_link_block.h"
#include "spi_link_file_protocol.h"
#include "spi_link_file_batch_protocol.h"
#include "../p4_v209/wire.h"
#include "wire.h"
#if P4_V217
#include "../p4_v217/adapter.h"
#if P4_V217_LIVE
#include "../p4_v217/live217.h"
_Static_assert(TARGET216 == P4_LIVE217_SLOT && P4_LIVE217_PORT == 443u, "PUT slot");
#endif
#endif

static atomic_t claimed;
static unsigned last_run;
static struct {
    struct p4_v216_channel *owner;
    struct p4_l25_port port;
    Answer reply;
    unsigned opening, failed, taken, sent;
} bridge;

static int stopped(void)
{
    if (!bridge.failed && bridge.owner->cancelled && bridge.owner->cancelled())
        bridge.failed = 1;
    return bridge.failed;
}

static int matches(const Request *q, const Answer *a)
{
    return !a->error && a->pair == q->pair && a->version == q->version &&
           a->run == q->run && a->gen == q->gen && a->id == q->id &&
           a->seq == q->seq && a->op == q->op && !a->remote;
}

static int control(unsigned op, unsigned seq, unsigned ack)
{
    struct p4_v216_channel *c = bridge.owner;
    Request q = control216(c->run, c->window, op, seq, ack);
    Answer *a = &bridge.reply;
    memset(a, 0, sizeof *a);
    if (c->exchange(&q, NULL, a) || !matches(&q, a) || a->verified != CAP216)
        return -EIO;
    return 0;
}

static int begin(void *ctx, const char *host, unsigned port, struct p4_l25_port *p)
{
    struct p4_v216_channel *c = ctx;
    if (stopped() || control(X_CAP, 0, 0) || bridge.reply.ready != 1)
        return -ENOTSUP;
#if P4_V217
    /* UMA's asynchronous DNS and connect share a 12 s deadline. */
    uint32_t started = k_uptime_get_32();
    while (k_uptime_get_32() - started < 12000u) {
#else
    for (unsigned i = 0; i < 128; ++i) {
#endif
        if (stopped()) return -ECANCELED;
        bridge.opening = 1; /* even an unanswered OPEN may own a resource */
        if (control(X_OPEN, 1, 0) || bridge.reply.ready > 1 ||
            bridge.reply.credit != bridge.reply.ready * c->window * UP209) return -EIO;
        if (bridge.reply.ready) {
            p->run = c->run;
            p->gen = gen209(c->run, TARGET216);
            p->id = TARGET216;
            p->seq = 1;
            p->win = c->window;
            return 0;
        }
#if P4_V217
        k_msleep(10);
#else
        k_msleep(1);
#endif
    }
#if P4_V220_RECOVERY
    c->open_deadline = true; /* Only valid CAP and OPEN/pending replies reached this deadline. */
#endif
    return -ETIMEDOUT;
}

static int exchange(void *ctx, const void *request, const void *slots, void *answer)
{
    struct p4_v216_channel *c = ctx;
    const Request *q = request;
    Answer *a = answer;
    Answer *copy = &bridge.reply;
    if (stopped() || q->seq == UINT32_MAX) goto fail;
    /* Set before submission, even if the return or the first ACK is lost.
     * Conservatively includes handshake bytes for an opaque TLS stream. */
    if (slots) c->reconcile = 1;
    if (c->exchange(q, slots, a) || !matches(q, a) || a->ready != 1 ||
        a->done > 1 || a->bits != (slots ? 1023u : 0u)) goto fail;

    /* FETCH is read-only. Never resend ARM or POLL after a lost response. */
    Request fetch = control216(c->run, c->window, X_FETCH, q->seq, 0);
    memset(copy, 0, sizeof *copy);
    if (c->exchange(&fetch, NULL, copy) || memcmp(a, copy, sizeof *a)) goto fail;
    bridge.taken = a->taken;
    bridge.sent = a->sent;
    return 0;
fail:
    bridge.failed = 1;
    return -EIO; /* including any negative SDK/bridge value equal to -EAGAIN */
}

static int finish(void *ctx, unsigned ack, int abort)
{
    struct p4_v216_channel *c = ctx;
    if (!bridge.opening) {
        c->released = 1;
        return 0;
    }
    if (!abort && !stopped() && bridge.port.seq != UINT32_MAX &&
        !control(X_CLOSE, bridge.port.seq + 1, ack) &&
        bridge.reply.taken == bridge.taken && bridge.reply.sent == bridge.taken &&
        bridge.reply.rx == ack &&
        bridge.reply.stamp == (bridge.taken ? V216_DRAINED : V216_EMPTY)) {
        c->released = 1;
        return 0;
    }
    /* CANCEL has no data sequence and is explicitly idempotent. */
    for (unsigned i = 0; i < 2; ++i) {
        if (!control(X_CANCEL, 0, 0) && bridge.reply.stamp <= V216_DRAINED) {
            c->released = 1;
            break;
        }
    }
    return abort && c->released ? 0 : -EIO;
}

static int close216(void *ctx, int abort)
{
    if (!ctx || ctx != bridge.owner) return -EINVAL;
    int rc = 0;
    if (!abort) {
        rc = -ETIMEDOUT;
        for (unsigned i = 0; i < 64 && !stopped(); ++i) {
            int state = p4_l25_transport.probe(&bridge.port);
            if (!state || (state == 2 && bridge.sent == bridge.taken)) {
                rc = 0;
                break;
            }
            if (state != -EAGAIN) {
                rc = -EIO;
                break;
            }
            k_msleep(1);
        }
    }
    int result = p4_l25_transport.close(&bridge.port, abort || rc);
    mbedtls_platform_zeroize(&bridge, sizeof bridge);
    atomic_clear(&claimed);
    return rc ? rc : result;
}

static int open216(void *ctx, const char *host, unsigned port)
{
    struct p4_v216_channel *c = ctx;
    if (!c || c->selected != 1 || !c->exchange || (c->window != 1 && c->window != 2) ||
#if P4_V217
        !p4_v217_allowed(host, port)) return -EINVAL;
#else
        !host || strcmp(host, "offline.invalid") || port != 8443) return -EINVAL;
#endif
    if (!atomic_cas(&claimed, 0, 1)) return -EBUSY;
    if (last_run >= INT32_MAX) {
        atomic_clear(&claimed);
        return -EOVERFLOW;
    }
    c->run = ++last_run;
    c->reconcile = c->released = 0;
    bridge.owner = c;
    bridge.port = (struct p4_l25_port){ .ctx = c, .begin = begin, .exchange = exchange, .finish = finish };
    int rc = p4_l25_transport.open(&bridge.port, host, port);
    if (rc) bridge.failed = 1;
    return rc;
}

static int check(void *ctx)
{
    return ctx && ctx == bridge.owner && !stopped();
}

static int result216(int rc)
{
    if (rc < 0 && rc != -EAGAIN) bridge.failed = 1;
    return rc;
}

static int send216(void *ctx, const unsigned char *src, size_t n)
{
    if (!check(ctx) || !src || !n) return -EINVAL;
#if P4_V227_CREDIT_POLL
    unsigned credit = bridge.port.win * UP209 - (bridge.taken - bridge.sent);
    /* A small partial ARM costs ten DATA slots. Spend at most one POLL
     * for this offer, then let the existing transport send what fits. */
    if (credit && credit < 2048u && credit < n && p4_tls_can_preseal219(n)) {
        int rc = p4_l25_transport.probe(&bridge.port);
        if (rc < 0 && rc != -EAGAIN) return result216(rc);
        /* The staged record advanced TLS TX. Leave it unsent and let the
         * existing abort and reconciliation path handle a pending reply. */
        if (rc > 0) return result216(-EPIPE);
        if (!check(ctx)) return -ECANCELED;
    }
#endif
#if P4_V219_COALESCE
    /* L25 checked these totals and credit on the preceding exchange. A tiny
     * partial send still occupies all ten slots. Give the peer one chance to
     * drain queued bytes first, without sleeping on each small credit update.
     * Never defer a fitting tail, zero-credit backpressure or an ACK retry. */
    unsigned credit = bridge.port.win * UP209 - (bridge.taken - bridge.sent);
    if (credit && credit < 2048u && credit < n) {
        int rc = p4_l25_transport.probe(&bridge.port);
        if (rc < 0 && rc != -EAGAIN) return result216(rc);
        if (!check(ctx)) return -ECANCELED;
    }
#endif
    return result216(p4_l25_transport.send(&bridge.port, src, n));
}

static int recv216(void *ctx, unsigned char *dst, size_t n)
{
    if (!check(ctx) || !dst || !n) return -EINVAL;
    return result216(p4_l25_transport.recv(&bridge.port, dst, n));
}

static int pending216(void *ctx)
{
    return check(ctx) ? p4_l25_transport.pending(&bridge.port) : -EIO;
}

static int probe216(void *ctx)
{
    return check(ctx) ? result216(p4_l25_transport.probe(&bridge.port)) : -EIO;
}

const struct p4_tls_transport p4_v216_transport = {
    open216, send216, recv216, pending216, close216, probe216
};
