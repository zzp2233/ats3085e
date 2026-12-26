/* Serialized by p4_local_lock and the normal single SPI transaction. */
#define P4_GAP_FILE_BYTES 3393986u
#define P4_GAP_DUMP_COOKIE 0x5047344du
#define P4_GAP_DUMP_ACK 0xd1u

enum gap_host_stage {
    GAP_ACK, GAP_ARM, GAP_COMMIT, GAP_NOR, GAP_PREP, GAP_READY, GAP_DMA, GAP_FIRST,
    GAP_HOST_STAGES
};

struct gap_host_sample {
    uint32_t first, previous_ack, arm_start, arm_end, armed, prep_start, wait_start,
             ready, dma_start, dma_end, nor_us;
    uint16_t valid;
};

static struct {
    struct gap_host_sample current, first, middle, tail, longest;
    uint32_t ticks[GAP_HOST_STAGES], max[GAP_HOST_STAGES];
    uint16_t max_group[GAP_HOST_STAGES], count[GAP_HOST_STAGES];
    /* Same time boundaries as PACK HOST, excluding the first batch of each group. */
    uint32_t later_n, later_nor, later_prep, later_ready, later_dma, later_max;
    uint32_t tid;
    bool enabled, overflow, attempted;
} gap_host;

BUILD_ASSERT(sizeof(gap_host) <= 384u);

/* Command evidence survives teardown until FETCH or the next locked command.
 * Never retain pointers into the job or the heap tail. */
static struct {
    uint32_t attempts, first_failed, success, wait_tid;
    bool retried, incomplete, business_ok;
} p4_put;

static bool gap_host_matches(uint32_t tid)
{
    return gap_host.enabled && gap_host.tid && gap_host.tid == tid;
}

static void gap_host_add(enum gap_host_stage stage, uint32_t first, uint32_t cycles)
{
    if(UINT32_MAX - gap_host.ticks[stage] < cycles || gap_host.count[stage] == UINT16_MAX)
    {
        gap_host.overflow = true;
        return;
    }
    if(!gap_host.count[stage] || cycles > gap_host.max[stage])
    {
        gap_host.max[stage] = cycles;
        gap_host.max_group[stage] = (uint16_t)first;
        if(stage == GAP_READY)
            gap_host.longest = gap_host.current;
    }
    gap_host.ticks[stage] += cycles;
    ++gap_host.count[stage];
}

static void gap_host_batch_done(void)
{
    const struct gap_host_sample *p = &gap_host.current;
    uint32_t prep = p->wait_start - p->prep_start;
    uint32_t nor = p->nor_us * 32u;
    gap_host_add(GAP_NOR, p->first, nor);
    gap_host_add(GAP_PREP, p->first, prep >= nor ? prep - nor : 0u);
    gap_host_add(GAP_READY, p->first, p->ready - p->wait_start);
    gap_host_add(GAP_DMA, p->first, p->dma_end - p->dma_start);
    if(p->valid & 1u)
        gap_host_add(GAP_FIRST, p->first, p->dma_end - p->previous_ack);
    if(!p->first)
        gap_host.first = *p;
    else if(p->first == 3500u)
        gap_host.middle = *p;
    else if(p->first == 7000u)
        gap_host.tail = *p;
}

static void gap_host_print_sample(const struct shell *sh, const char *kind,
                                  const struct gap_host_sample *p)
{
    if(!(p->valid & 2u))
        return;
    shell_print(sh, "P4G4 S tid=%u first=%u batch=0 kind=%s prev_valid=%u prev_ack=%u",
                gap_host.tid, p->first, kind, p->valid & 1u, p->previous_ack);
    shell_print(sh, "P4G4 A tid=%u first=%u batch=0 arm=%u/%u commit_end=%u",
                gap_host.tid, p->first, p->arm_start, p->arm_end, p->armed);
    shell_print(sh, "P4G4 D tid=%u first=%u batch=0 prep=%u nor_us=%u wait=%u ready=%u dma=%u/%u",
                gap_host.tid, p->first, p->prep_start, p->nor_us,
                p->wait_start, p->ready, p->dma_start, p->dma_end);
}

static void gap_host_report(const struct shell *sh)
{
    static const char *const names[] = {"ack", "arm", "commit", "nor", "prep", "ready", "dma", "first"};
    gap_host.enabled = false;
    shell_print(sh, "P4G4 BEGIN tid=%u hz=%u overflow=%u", gap_host.tid,
                (unsigned int)sys_clock_hw_cycles_per_sec(), gap_host.overflow);
    for(unsigned int i = 0; i < GAP_HOST_STAGES; ++i)
        shell_print(sh, "P4G4 M tid=%u stage=%s n=%u sum_cycles=%u max_cycles=%u max_first=%u",
                    gap_host.tid, names[i], gap_host.count[i], gap_host.ticks[i],
                    gap_host.max[i], gap_host.max_group[i]);
    gap_host_print_sample(sh, "first", &gap_host.first);
    gap_host_print_sample(sh, "mid", &gap_host.middle);
    gap_host_print_sample(sh, "tail", &gap_host.tail);
    gap_host_print_sample(sh, "max", &gap_host.longest);
    shell_print(sh, "P4G4 END tid=%u", gap_host.tid);
}
