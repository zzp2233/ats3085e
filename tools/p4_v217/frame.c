/* One worker holds SPI2 across a PUT. Keep RX running and lend the finite
 * TX channel to AES between complete exchanges, as in V214. */
#include <kernel.h>
#include <errno.h>
#include "adapter.h"
#include "bench.h"
#include "spi_link_block.h"
#include "spi_link_file_protocol.h"
#include "spi_link_file_batch_protocol.h"
#include "../p4_v209/wire.h"
#include "../p4_v216/wire.h"
#include "wire.h"

static uint8_t tx[512] __aligned(64), rx[512] __aligned(64);
static int rx_mask, broken;

int p4_v217_start(void)
{
    rx_mask = broken = 0;
    return p4_v217_bus_begin();
}

int p4_v217_stop(void)
{
    return p4_v217_bus_end(broken ? -EIO : 0);
}

static int pair217(const Request *q, int drain)
{
    request217(tx, q, drain);
    return p4_v217_grant() || p4_v217_block(tx, rx) || p4_v217_block(tx, rx);
}

static int valid217(const Request *q, unsigned op, unsigned size)
{
    return frame209(rx, SFILE_SLAVE, op, q->gen, q->seq, q->id, size) &&
           sfile_u32(rx + SFILE_PAIR_WITNESS_OFFSET) == SFILE_PAIR_WITNESS;
}

int p4_v217_exchange(const void *request, const void *slots, void *answer)
{
    const Request *q = request;
    const uint8_t *data = slots;
    Answer *a = answer;
    if (broken || hw.unsafe || hw.grants != hw.releases ||
        !!slots != (q->op == X_ARM) || q->id != TARGET216 ||
        q->remote || q->ip || q->port) goto fault;
    if (rx_mask ? p4_v217_lease(false) != rx_mask : p4_v217_rate(PAIR_HZ217))
        goto fault;
    if (pair217(q, 0)) goto fault;
    if (data) {
        if (p4_v217_rate(FILE_HZ217) || p4_v217_grant()) goto fault;
        for (unsigned k = 0; k < 10; ++k)
            if (p4_v217_block(data + k * 512, rx)) goto fault;
        if (!valid217(q, X_TOKEN, 4) || sfile_u32(rx + 16) != token217(q) ||
            p4_v217_rate(PAIR_HZ217)) goto fault;
    }
    if (pair217(q, 1) || !valid217(q, X_REPLY, sizeof *a)) goto fault;
    int mask = p4_v217_lease(true);
    if (mask <= 0 || (rx_mask && mask != rx_mask)) goto fault;
    rx_mask = mask;
    memcpy(a, rx + 16, sizeof *a);
    /* V216 checks the original operation and the full cached FETCH reply. */
    if (a->rxn > PAGE209 || a->run != q->run || a->gen != q->gen ||
        a->id != q->id || a->seq != q->seq) goto fault;
    return a->error ? -EIO : 0;
fault:
    broken = 1; /* No clocks, including CANCEL, after losing frame alignment. */
    return -EIO;
}
