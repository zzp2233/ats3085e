/* Only the locked offline command uses this member. Upload owns spec instead. */
#include "r11_frame.h"
#include "p4_upload.h"
BUILD_ASSERT(CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC == 32000000);
BUILD_ASSERT(SFILE10_SLOTS == 10u);
struct r11_metric {
    uint32_t n, cycles, peak, peak_frame, slow, slow_cycles;
};
#include "r12_types.h"
struct r11_trace {
    struct r11_frame frames[10];
    struct r11_metric m[10];
    uint32_t batches, overflow, cost, overhead;
    struct r12_data sched;
};
BUILD_ASSERT(sizeof(struct r11_trace) <= P4_SPEC_MAX + 1);
static union {
    char spec[P4_SPEC_MAX + 1];
    struct r11_trace trace;
} r11_storage;

#include "r12_hooks.h"

static inline void r11_add(struct r11_trace *d, unsigned int k, uint32_t frame, uint32_t cycles)
{
    struct r11_metric *m = &d->m[k];
    ++m->n;
    if(cycles > UINT32_MAX - m->cycles) {
        d->overflow = 1;
        return;
    }
    m->cycles += cycles;
    if(cycles > m->peak) {
        m->peak = cycles;
        m->peak_frame = frame;
    }
    if(cycles > 32000u) {
        ++m->slow;
        m->slow_cycles += cycles;
    }
}

/* Cycle deltas wrap modulo 2^32. No aggregation during a CS window. */
static __attribute__((noinline)) void r11_batch(uint32_t base, uint32_t begin, uint32_t end)
{
    struct r11_trace *d = &r11_storage.trace;
    uint32_t prev = begin;
    ++d->batches;
    for(unsigned int s = 0; s < 10u; ++s) {
        const struct r11_frame *f = &d->frames[s];
        for(unsigned int k = 0; k < 8u; ++k) {
            r12_match(d, k, f->t[k] - prev, &d->sched.slots[s]);
            r11_add(d, k, base + s, f->t[k] - prev);
            prev = f->t[k];
        }
        /* A nested measure inside m[5]. Never add it to the DMA total. */
        r12_match(d, 9, f->longest_poll, &d->sched.slots[s]);
        r11_add(d, 9, base + s, f->longest_poll);
    }
    r12_match(d, 8, end - prev, &d->sched.slots[9]);
    memset(d->sched.slots, 0, sizeof(d->sched.slots));
    r11_add(d, 8, base + 9u, end - prev);
    uint32_t extra = k_cycle_get_32() - end;
    if(extra > UINT32_MAX - d->overhead)
        d->overflow = 1;
    else
        d->overhead += extra;
}

static void r11_init(void)
{
    struct r11_trace *d = &r11_storage.trace;
    memset(d, 0, sizeof(*d));
    d->sched.owner = k_current_get();
    uint32_t start = k_cycle_get_32();
    for(unsigned int i = 0; i < 64; ++i)
        (void)k_cycle_get_32();
    d->cost = k_cycle_get_32() - start;
}
