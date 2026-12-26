#include "p4pp_wire.h"

struct p4pp_move {
    uint32_t nor, prep, ready, dma, span, batches;
};

struct __attribute__((may_alias)) p4pp_host {
    struct p4pp_move total, current, sample[5];
};

/* Ten 512 B frames occupy the front of the idle HTTP response. Trace uses
 * its remaining bytes until the last GROUP_END succeeds or the body fails. */
static struct p4pp_host *p4pp_host(struct sfile_sender *x)
{
    if(!x->pp_flags)
        return NULL;
    return (void *)((uint8_t *)x->file10_frames + SFILE10_SLOTS * SWAP_BLOCK_SIZE);
}

static void p4pp_host_save(struct p4pp_host *stats, unsigned group, unsigned last)
{
    if(!stats)
        return;
    struct p4pp_move *total = &stats->total, *current = &stats->current;
    total->nor += current->nor;
    total->prep += current->prep;
    total->ready += current->ready;
    total->dma += current->dma;
    total->span += current->span;
    total->batches += current->batches;
    const unsigned selected[] = {0, 1, last / 2u, last ? last - 1u : 0, last};
    for(unsigned i = 0; i < 5u; ++i)
        if(group == selected[i])
            stats->sample[i] = *current;
    memset(current, 0, sizeof(*current));
}

static void p4pp_host_report(const struct sfile_sender *x, const struct p4pp_host *s, int result)
{
    const struct p4pp_move *m = &s->total;
    shell_print(x->shell, "P4PP TX tid=%u on=%u groups=%u batches=%u nor_us=%u prep_us=%u ready_us=%u dma_us=%u group_us=%u ret=%d",
                x->tid, !!(x->pp_flags & P4PP_ON), x->groups, m->batches, m->nor, m->prep,
                m->ready, m->dma, m->span, result);
    for(unsigned i = 0; i < 5u; ++i)
    {
        m = &s->sample[i];
        if(m->span)
            shell_print(x->shell, "P4PP H tid=%u sample=%u batches=%u nor_us=%u prep_us=%u ready_us=%u dma_us=%u group_us=%u",
                        x->tid, i, m->batches, m->nor, m->prep, m->ready, m->dma, m->span);
    }
}
