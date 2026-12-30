/* L25 ABI above physical ARM/DATA/FETCH. No diagnostic OPEN or socket header. */
#include "client.h"
#include <errno.h>
#include <string.h>
#include "spi_link_block.h"
#include "spi_link_file_protocol.h"
#include "spi_link_file_batch_protocol.h"
#include "wire.h"
#include <mbedtls/platform_util.h>

static struct {
    unsigned taken, sent, credit, ack, buffered, eof;
    unsigned char page[PAGE209];
    Answer answer;
    unsigned char slots[10][512] __attribute__((aligned(64)));
} link25;

static int start(void *ctx, const char *host, unsigned port)
{
    struct p4_l25_port *p = ctx;
    memset(&link25, 0, sizeof link25);
    if (!p || !p->begin || !p->exchange || !p->finish) return -EINVAL;
    int rc = p->begin(p->ctx, host, port, p);
    if (rc) return rc;
    if (!p->run || !p->id || p->id > CASE_COUNT || p->gen != gen209(p->run, p->id) ||
        (p->win != 1 && p->win != 2) || p->remote > 1) return -EPROTO;
    link25.credit = p->win * UP209;
    return 0;
}

/* The transport callback verifies the outer frame, CRC, READY and FETCH token.
 * The byte stream only advances on a matching atomic Answer. No blind resend. */
static int step(struct p4_l25_port *p, const unsigned char *src, unsigned n)
{
    if (p->seq == UINT32_MAX || n > UINT32_MAX - link25.taken || n > UP209) return -EOVERFLOW;
    Request q = {PAIR_ID, PROTO, p->run, p->gen, p->id, p->seq + 1, n ? X_ARM : X_POLL,
                 link25.ack, n ? link25.taken : 0, n, p->win, p->remote, p->ip, p->port, 0};
    if (n) {
        for (unsigned k = 0; k < 10; k++) {
            unsigned off = small209(n, k * 480), len = small209(n - off, 480);
            unsigned char *slot = link25.slots[k];
            if (len < 480) memset(slot + 16 + len, 0, 480 - len);
            memcpy(slot + 16, src + off, len);
            sfile_frame(slot, SFILE_MASTER, X_DATA, p->gen, q.off + off, p->id, len);
            sfile10_stamp(slot, q.off + 1, 10, k);
        }
    }
    Answer *a = &link25.answer;
    memset(a, 0, sizeof *a);
    int rc = p->exchange(p->ctx, &q, n ? link25.slots : NULL, a);
    if (rc) return rc == -EAGAIN ? rc : -EIO;
    if (a->error || a->pair != q.pair || a->version != q.version || a->run != q.run ||
        a->gen != q.gen || a->id != q.id || a->seq != q.seq || a->op != q.op ||
        a->remote != q.remote || a->taken != link25.taken + n || (n && a->bits != 1023) ||
        a->sent < link25.sent || a->sent > a->taken || a->verified > a->sent ||
        a->taken - a->sent > p->win * UP209 ||
        a->credit != p->win * UP209 - (a->taken - a->sent) ||
        a->rx != q.ack || a->available > RX209 || a->rxn != small209(PAGE209, a->available) ||
        a->available > UINT32_MAX - q.ack || a->rxn < link25.buffered ||
        memcmp(link25.page, a->bytes, link25.buffered)) return -EPROTO;
    p->seq = q.seq;
    link25.taken = a->taken;
    link25.sent = a->sent;
    link25.credit = a->credit;
    link25.buffered = a->rxn;
    memcpy(link25.page, a->bytes, a->rxn);
    link25.eof = a->done && a->available == a->rxn;
    return 0;
}

static int send25(void *ctx, const unsigned char *src, size_t n)
{
    if (link25.eof) return -EPIPE;
    n = small209(small209(n, UP209), link25.credit);
    int rc = step(ctx, src, n);
    if (rc) return rc;
    return n ? (int)n : -EAGAIN;
}

static int recv25(void *ctx, unsigned char *dst, size_t n)
{
    if (!link25.buffered && !link25.eof) {
        int rc = step(ctx, NULL, 0);
        if (rc) return rc;
    }
    if (!link25.buffered) return link25.eof ? 0 : -EAGAIN;
    n = small209(n, link25.buffered);
    memcpy(dst, link25.page, n);
    link25.ack += n;
    link25.buffered -= n;
    memmove(link25.page, link25.page + n, link25.buffered);
    return n;
}

static int pending25(void *ctx) { return link25.buffered || link25.eof; }

static int probe25(void *ctx)
{
    if (link25.buffered) return 1;
    if (link25.eof) return 2;
    int rc = step(ctx, NULL, 0);
    if (rc) return rc;
    if (link25.buffered) return 1;
    if (link25.eof) return 2;
    return link25.sent == link25.taken ? 0 : -EAGAIN;
}

static int finish25(void *ctx, int abort)
{
    struct p4_l25_port *p = ctx;
    int rc = p && p->finish ? p->finish(p->ctx, link25.ack, abort) : -EINVAL;
    mbedtls_platform_zeroize(&link25, sizeof link25);
    return rc;
}

const struct p4_tls_transport p4_l25_transport = { start, send25, recv25, pending25, finish25, probe25 };
