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
#if P4_V219_DRAIN_FETCH
/* Keyless paired experiment only. The original request's MISO answer and
 * the read-only FETCH request share one grant. The second MISO answer still
 * requires a separate IDLE grant and V216 compares all 464 bytes. */
static Request pending_fetch;
#if P4_V219_ARM_FETCH
static uint8_t saved_reply[512] __aligned(64);
static int have_saved;
#if P4_V219_RING
#include "../p4_v219/ring.h"
static Request last_arm;
static uint32_t first_seq;
static uint8_t chunk_rx[512] __aligned(64);
#endif
#endif
#endif

int p4_v217_start(void)
{
    rx_mask = broken = 0;
#if P4_V219_DRAIN_FETCH
    memset(&pending_fetch, 0, sizeof pending_fetch);
#if P4_V219_ARM_FETCH
    have_saved = 0;
#if P4_V219_RING
    last_arm.op = 0;
#endif
#endif
#endif
    return p4_v217_bus_begin();
}

int p4_v217_stop(void)
{
#if P4_V219_RING
    if (last_arm.op) broken = 1;
#endif
    return p4_v217_bus_end(broken ? -EIO : 0);
}

#if P4_V219_RING
#if P4_V219_COMPACT
/* A compact FETCH0 carries both complete headers and tails. The omitted
 * bytes are the unused Answer.bytes and the reserved bytes before the witness. */
enum { PREFIX219 = 120, TAIL219 = 504, HALF219 = 128, BOTH219 = 256 };
_Static_assert(16 + offsetof(Answer, bytes) == PREFIX219 &&
               TAIL219 == SFILE_PAIR_WITNESS_OFFSET &&
               PREFIX219 + 512 - TAIL219 == HALF219 && BOTH219 <= RING219_PAYLOAD,
               "compact reply layout");

static int reply219(const uint8_t *frame, const Request *q, int compact)
{
    if (!frame209(frame, SFILE_SLAVE, X_REPLY, q->gen, q->seq, q->id, sizeof(Answer)) ||
        sfile_u32(frame + TAIL219) != SFILE_PAIR_WITNESS) return -1;
    const uint8_t *answer = frame + 16;
    uint32_t n = sfile_u32(answer + offsetof(Answer, rxn));
    return n > PAGE209 || (compact && n) ||
           memcmp(answer, q, offsetof(Answer, taken)) ||
           sfile_u32(answer + offsetof(Answer, remote)) ||
           sfile_u32(answer + offsetof(Answer, ready)) != 1 ||
           sfile_u32(answer + offsetof(Answer, done)) > 1 ||
           sfile_u32(answer + offsetof(Answer, bits)) != 1023u ||
           sfile_u32(answer + offsetof(Answer, error));
}

static void expand219(uint8_t *dst, const uint8_t *src)
{
    memcpy(dst, src, PREFIX219);
    memset(dst + PREFIX219, 0, TAIL219 - PREFIX219);
    memcpy(dst + TAIL219, src + PREFIX219, 512 - TAIL219);
}
#endif

static int chunk219(const Request *q, unsigned index)
{
    if (!frame209(chunk_rx, SFILE_SLAVE, X_TOKEN, q->gen, first_seq, q->id, 4) ||
        sfile_u32(chunk_rx + 16) != (PAIR_ID ^ first_seq ^ q->gen)) return -1;
    const uint8_t *p = chunk_rx + RING219_AT;
    uint8_t header[RING219_HEAD];
    header219(header, q, index);
    unsigned len = RING219_HEAD + bytes219(index);
#if P4_V219_COMPACT
    /* Never use an unchecked wire value as a length. No other stage may shrink. */
    if (index == 0 && sfile_u32(p + 20) == BOTH219) {
        sfile_put32(header + 20, BOTH219);
        len = RING219_HEAD + BOTH219;
    }
#endif
    return memcmp(p, header, sizeof header) || swap_u16(p+len) != swap_crc(p, len);
}

static void compound219(const Request *q)
{
    request217(tx, q, 0);
    pending_fetch = control216(q->run, q->win, X_FETCH, q->seq, 0);
    memcpy(tx + 16 + sizeof *q, &pending_fetch, sizeof pending_fetch);
    sfile_put32(tx + 16 + 2 * sizeof *q, RING219_MAGIC);
    make209(tx, SFILE_MASTER, X_ARM, q->gen, q->seq, q->id, RING219_ARM);
}

static int run219(const Request *q, const uint8_t *data)
{
    if (data) compound219(q);
    if (last_arm.op) {
        if (!data) {
            memset(tx, 0, 512);
            make209(tx, SFILE_MASTER, X_END, last_arm.gen, last_arm.seq, last_arm.id, 0);
        }
        if (p4_v217_grant() || p4_v217_block(tx, chunk_rx) ||
            chunk219(&last_arm, RING219_NEXT)) return -1;
        last_arm.op = 0;
        if (!data) return p4_v217_rate(PAIR_HZ217);
    } else {
        if (!data) return 0;
        first_seq = q->seq;
        if (p4_v217_grant() || p4_v217_block(tx, rx) || p4_v217_block(tx, rx) ||
            p4_v217_rate(FILE_HZ217)) return -1;
    }
    last_arm = *q;
    if (p4_v217_grant()) return -1;
    for (unsigned i = 0; i < 10; ++i) {
        if (p4_v217_block(data + i*512, chunk_rx) || chunk219(q, RING219_TOKEN)) return -1;
    }
#if P4_V219_COMPACT
    int compact = 0;
#if P4_V219_OVERLAP
    /* All ten TX slots are idle, but this ARM is still unacknowledged.
     * No grant consumed, RX remains parked on the same physical channel. */
    if (p4_tls_can_preseal219(q->len)) {
        uint32_t start = k_uptime_get_32();
        if (rx_mask <= 0 || hw.unsafe || hw.grants != hw.releases ||
            p4_v217_lease(true) != rx_mask) return -1;
        p4_tls_preseal219();
        if (hw.unsafe || hw.grants != hw.releases ||
            p4_v217_lease(false) != rx_mask) return -1;
        p4_v219_grant_start(start);
    }
#endif
#endif
    for (unsigned i = 0; i < 3; ++i) {
        memset(tx, 0, 512);
        sfile_put32(tx + 16, i);
        make209(tx, SFILE_MASTER, X_FETCH, q->gen, q->seq, q->id, 4);
        if (p4_v217_grant() || p4_v217_block(tx, chunk_rx) || chunk219(q, i)) return -1;
        const uint8_t *src = chunk_rx + RING219_AT + RING219_HEAD;
#if P4_V219_COMPACT
        if (!i && sfile_u32(chunk_rx + RING219_AT + 20) == BOTH219) {
            expand219(rx, src);
            expand219(saved_reply, src + HALF219);
            compact = 1;
            break;
        }
#endif
        unsigned off = i * RING219_PAYLOAD, n = bytes219(i);
        if (off < 512) {
            unsigned left = small209(n, 512 - off);
            memcpy(rx + off, src, left);
            off += left;
            n -= left;
            src += left;
        }
        if (n) memcpy(saved_reply + off - 512, src, n);
    }
#if P4_V219_COMPACT
    /* Check both CRCs and the full cached reply before granting NEXT.
     * run219 errors latch broken in p4_v217_exchange, including for CANCEL. */
    if (reply219(rx, q, compact) || reply219(saved_reply, q, compact) ||
        memcmp(rx, saved_reply, sizeof rx)) return -1;
#endif
    have_saved = 1;
    return 0;
}
#endif

static int pair217(const Request *q, int drain)
{
    request217(tx, q, drain);
#if P4_V219_ARM_FETCH
    if (!drain && q->op == X_ARM) {
        pending_fetch = control216(q->run, q->win, X_FETCH, q->seq, 0);
        memcpy(tx + 16 + sizeof *q, &pending_fetch, sizeof pending_fetch);
        make209(tx, SFILE_MASTER, X_ARM, q->gen, q->seq, q->id, 2 * sizeof *q);
    }
#endif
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
#if P4_V219_DRAIN_FETCH
    if (pending_fetch.op) {
        if (memcmp(&pending_fetch, q, sizeof pending_fetch)) goto fault;
        pending_fetch.op = 0;
#if P4_V219_ARM_FETCH
        if (have_saved) {
            have_saved = 0;
            memcpy(rx, saved_reply, 512);
            goto check_answer;
        }
#endif
    } else
#if P4_V219_RING
    {
        if (run219(q, data)) goto fault;
        if (data) goto check_answer;
        if (pair217(q, 0)) goto fault;
    }
#else
    if (pair217(q, 0)) goto fault;
#endif
#else
    if (pair217(q, 0)) goto fault;
#endif
    if (data) {
        if (p4_v217_rate(FILE_HZ217) || p4_v217_grant()) goto fault;
        for (unsigned k = 0; k < 10; ++k)
            if (p4_v217_block(data + k * 512, rx)) goto fault;
        if (!valid217(q, X_TOKEN, 4) || sfile_u32(rx + 16) != token217(q) ||
            p4_v217_rate(PAIR_HZ217)) goto fault;
    }
#if P4_V219_DRAIN_FETCH
#if P4_V219_ARM_FETCH
    if (q->op == X_ARM) {
        /* After FILE10 both peer PAIR buffers are rearmed from scratch.
         * The first slot holds the ARM result, the second a real FETCH. */
        request217(tx, q, 1);
        if (p4_v217_grant() || p4_v217_block(tx, rx) ||
            p4_v217_block(tx, saved_reply)) goto fault;
        have_saved = 1;
    } else
#endif
    if (q->op == X_ARM || q->op == X_POLL) {
        pending_fetch = control216(q->run, q->win, X_FETCH, q->seq, 0);
        if (pair217(&pending_fetch, 0)) goto fault;
    } else
#endif
    if (pair217(q, 1)) goto fault;
#if P4_V219_ARM_FETCH
check_answer:
#endif
    if (!valid217(q, X_REPLY, sizeof *a)) goto fault;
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

#if P4_V219_MEMORY
#include "../p4_v219/fixture219.h"
static uint8_t image219[5120] __aligned(64);
static Answer original219, cached219;

int memory219(unsigned run)
{
    unsigned mode = run & 3, total = lengths219[mode], off = 0, seq = 1;
    uint32_t start = k_uptime_get_32();
    Answer *a = &original219;
    Request q = control216(run, 2, X_OPEN, seq, 0);
    int rc = p4_v217_start();
    if (rc) return rc;
    rc = -EBADMSG;
    if (p4_v217_exchange(&q, NULL, a) || memcmp(a,&q,28) || !a->ready || a->taken) goto done;
    while (off < total) {
        q = arm219(run, ++seq, off);
        memset(image219, 0, sizeof image219);
        unsigned at = 0;
        for (unsigned i = 0; i < 10; ++i) {
            uint8_t *p = image219 + i*512;
            unsigned n = small209(480, q.len-at);
            fill209(p+16,n,off+at,0);
            sfile_frame(p,SFILE_MASTER,X_DATA,q.gen,off+at,q.id,n);
            sfile10_stamp(p,off+1,10,i);
            at += n;
        }
        if (p4_v217_exchange(&q,image219,a) || memcmp(a,&q,28) || !a->ready ||
            a->taken != off+at || a->verified != off+at || a->sent || a->rxn) goto done;
        q = control216(run,2,X_FETCH,seq,0);
        if (p4_v217_exchange(&q,NULL,&cached219) || memcmp(a,&cached219,sizeof *a)) goto done;
        off += at;
    }
    if (a->crc != checks219[mode]) goto done;
    q = control216(run,2,X_CLOSE,++seq,0);
    if (p4_v217_exchange(&q,NULL,a) || memcmp(a,&q,28) || !a->done || a->sent ||
        a->verified != total || a->taken != total || a->crc != checks219[mode]) goto done;
    rc = 0;
done:
    if (rc) broken = 1;
    int end = p4_v217_stop();
    printk("V219R ATS run=%08x seq=%u bytes=%u crc=%08x ms=%u rc=%d end=%d\n",
           run,seq,off,a->crc,k_uptime_get_32()-start,rc,end);
    return rc ? rc : end;
}
#endif
