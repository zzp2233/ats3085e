#include <kernel.h>
#include <errno.h>
#include <string.h>
#include "adapter.h"
#include "../p4_v216/port.h"

int p4_v217_select(unsigned argc, const char *option)
{
    if (argc == 3) return 0;
    return argc == 4 && option && !strcmp(option, "--ats-tls") ? 1 : -EINVAL;
}

#if !P4_V217_LIVE
__weak const struct p4_v217_profile *p4_v217_profile(void)
{
    return NULL;
}

#endif
static atomic_t busy217;
static bool isolated;
static struct {
    const struct p4_v217_profile *profile;
    struct p4_io original;
    struct p4_tls_client tls;
    struct p4_v216_channel channel;
    struct p4_tls_transport transport;
    struct p4_work *work;
    uint32_t last_utc;
    bool bus, stream, denied;
} job217;

bool p4_v217_allowed(const char *host, unsigned port)
{
    const struct p4_v217_profile *p = job217.profile;
    return p && host && p->host && port == p->port && !strcmp(host, p->host);
}

/* The preceding signed init sampled UTC from DEVICE. Never query SPI from
 * the TLS worker, or keep using that sample after its bounded lifetime. */
static uint32_t utc217(void *ctx)
{
    struct p4_work *w = ctx;
    struct p4_io *io = &job217.original;
    uint32_t age = io->now_ms(io->context) - w->utc_ms;
    if (age >= P4_NETWORK_WINDOW_MS || w->utc < 1735689600u ||
        w->utc > INT32_MAX - 180) return 0;
    uint32_t utc = w->utc + age / 1000u;
    if (utc < job217.last_utc) return 0;
    job217.last_utc = utc;
    return utc;
}

static int open217(void *ctx, const char *host, unsigned port)
{
    /* Fixed local deployment slot, independently enforced by V216. */
    if (!p4_v217_allowed(host, port)) {
        job217.denied = true;
        return -EINVAL;
    }
    if (p4_v217_start()) return -EIO;
    job217.bus = true;
    job217.stream = true;
    return p4_v216_transport.open(ctx, host, port);
}

static int close217(void *ctx, int abort)
{
    int rc = 0;
    if (job217.stream) {
        rc = p4_v216_transport.close(ctx, abort);
        if (!job217.channel.released) isolated = true;
        job217.stream = false;
    }
    if (job217.bus) {
        if (p4_v217_stop()) isolated = true;
        job217.bus = false;
    }
    return isolated ? -EIO : rc;
}

static int request217_route(void *ctx, const char *spec, const uint8_t *body,
                            const struct p4_record *part, uint32_t len, char *response,
                            unsigned capacity, unsigned *received, unsigned *http)
{
    const struct p4_v217_profile *p = job217.profile;
    struct p4_io *io = &job217.original;
    if (isolated || job217.bus || job217.stream) return P4_ERR_QUARANTINE;
    if (io->reconcile_only && (part || !body || !spec || strncmp(spec, "POST\n", 5)))
        return P4_ERR_RECONCILE;
    if (!part || !io->ats_tls)
        return io->request(ctx, spec, body, part, len, response, capacity, received, http);
    if (body || !spec || strncmp(spec, "PUT\nhttps://", 12))
        return P4_ERR_AUTH;
    struct p4_tls_client *tls = &job217.tls;
    job217.channel = (struct p4_v216_channel){
        .selected = 1, .window = 2, .exchange = p4_v217_exchange
    };
    job217.transport = p4_v216_transport;
    job217.transport.open = open217;
    job217.transport.close = close217;
    *tls = (struct p4_tls_client){
        .io = &job217.transport, .channel = &job217.channel,
        .ca_der = p->anchor, .ca_len = p->anchor_size,
        .utc = utc217, .clock = job217.work, .timeout_ms = P4_NETWORK_WINDOW_MS
    };
    int rc = p4_tls_request(tls, spec, NULL, part, len, response, capacity, received, http);
    if (job217.denied) rc = P4_ERR_AUTH;
    io->event(ctx, "PUT_REPLY", tls->reply_status, tls->reply_bytes);
    if (tls->read_rc) {
        io->event(ctx, "PUT_READ", tls->read_rc, tls->read_idle_ms);
        io->event(ctx, "PUT_IO", tls->read_io_rc, tls->read_elapsed_ms);
    }
    io->event(ctx, "PUT_CLOSE_NOTIFY", tls->close_notify_rc, 0);
    io->event(ctx, "PUT_RELEASE", tls->release_rc, job217.channel.released);
    io->event(ctx, "PUT_HTTP", rc ? rc : (int)*http, tls->submitted);
    if (isolated || job217.bus || job217.stream) {
        isolated = true;
        return P4_ERR_QUARANTINE;
    }
#if P4_V220_RECOVERY
    if (rc == P4_ERR_LINK && job217.channel.open_deadline && !tls->body_started &&
        job217.channel.released && !tls->release_rc) return P4_ERR_OPEN_TIMEOUT;
#endif
    if (tls->body_started && (rc || !tls->accepted)) return P4_ERR_RECONCILE;
    return rc;
}

int p4_v217_upload(struct p4_work *work, char *spec, const struct p4_record *record,
                   struct p4_io *io)
{
    if (!io || !io->request || !atomic_cas(&busy217, 0, 1)) return P4_ERR_LOCAL;
    const struct p4_v217_profile *p = p4_v217_profile();
    int rc = isolated ? P4_ERR_QUARANTINE : P4_ERR_LOCAL;
    if (!isolated && p && io->ats_tls <= 1 && p->key && p->key_size && p->key_size <= 128 &&
        (!io->ats_tls || (p->anchor && p->anchor_size && p->anchor_size <= 8192 && p->host && p->port))) {
        job217.work = work;
        job217.original = *io;
        job217.profile = p;
        io->request = request217_route;
        rc = p4_upload_run(work, spec, record, p->key, p->key_size, io);
        io->request = job217.original.request;
        memset(&job217, 0, sizeof job217);
    }
    atomic_clear(&busy217);
    return rc;
}
