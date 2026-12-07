/* 由 p4_upload.c 在真实上传对照构建中包含。起止、熵源与 SPI2 探针由诊断构建接入。 */
#include "p4_sha_live.h"
#include <dvfs.h>
#include <soc.h>
#include "os/heap.h"

extern struct k_heap sys_mem_pool;

/* 诊断轮次状态在多个执行入口间共享。起止、取熵以及 SPI2 回调通过短临界区记录，可保存最多 16 个熵事件。 */
static struct {
    uint32_t cycle_base, ms_base, generation, dvfs;
    unsigned int entropy_n, dropped, active_attempts;
    unsigned int overlap[P4_LIVE_ENTROPY_COUNT];
    unsigned int busy[P4_LIVE_ENTROPY_COUNT], injected_busy[P4_LIVE_ENTROPY_COUNT];
    bool active, locked;
    struct {
        uint64_t start, end;
        int16_t raw_rc;
        uint8_t kind;
        bool injected, overlap;
    } entropy[16];
} live;
static unsigned int live_spi2_active, live_spi2_overlap;
static unsigned int live_spi2_uncertain;
static uint32_t live_round;
static int live_dvfs_rc;

/* 以系统 uptime 为粗时间，判断硬件周期计数的 2^32 回绕次数。 */
/**
 * @brief     计算相对当前诊断开始时的扩展硬件周期计数。
 * @param     无
 * @retval    相对周期数。
 */
static uint64_t p4_live_time(void)
{
    const uint32_t fine = k_cycle_get_32() - live.cycle_base;

    /* 以本构建周期时钟每毫秒 32000 周期做粗估，结合低 32 位读数选择回绕次数。 */
    const uint64_t coarse = (uint64_t)(k_uptime_get_32() - live.ms_base) * 32000u;
    const uint64_t rounded = coarse + (1ULL << 31);
    return fine + (rounded >= fine ? (rounded - fine) & ~UINT64_C(0xffffffff) : 0);
}

/**
 * @brief          从 DVFS 通知中累计完成的频率切换次数。
 * @param   data   [输入] 通知器上下文，此处忽略。
 * @param   event  [输入] DVFS 阶段事件。
 * @retval         无
 */
static void p4_live_dvfs(void *data, struct dvfs_freqs *event)
{
    ARG_UNUSED(data);
    if(event->state == DVFS_EVENT_POST_CHANGE)
        ++live.dvfs;
}

static struct dvfs_notifier live_notifier = {.dvfs_notify_func_t = p4_live_dvfs};

/**
 * @brief       初始化当前上传诊断并注册 DVFS 频率通知。
 * @param   id  [输入] 录音 ID，用来关联同一上传的日志。
 * @retval      无
 */
void p4_live_begin(const char *id)
{
    const unsigned int key = irq_lock();
    memset(&live, 0, sizeof(live));
    live.cycle_base = k_cycle_get_32();
    live.ms_base = k_uptime_get_32();
    ++live_round;
    live.active = true;
    irq_unlock(key);
    live_dvfs_rc = dvfs_register_notifier(&live_notifier);
    printk("P4LIVE BEGIN id=%s preferred=%s hz=%u cycle_base=%u uptime_ms=%u dvfs_rc=%d\n", id,
           P4_SHA_LIVE_HW ? "hw" : "sw", (unsigned int)sys_clock_hw_cycles_per_sec(),
           live.cycle_base, live.ms_base, live_dvfs_rc);
}

/**
 * @brief       关闭当前诊断、注销通知器并输出熵源样本和汇总。
 * @param   rc  [输入] 上传结果码。
 * @retval      无
 * @note        阶段 1 停止采样 → 2 输出已保存的事件。
 */
void p4_live_end(int rc)
{
    const unsigned int key = irq_lock();

    /* 阶段 1｜先禁止接收新的样本，再在临界区结束后注销通知器。 */
    live.active = false;
    const uint64_t end = p4_live_time();
    irq_unlock(key);
    if(!live_dvfs_rc)
        dvfs_unregister_notifier(&live_notifier);

    /* 阶段 2｜活动标志已清除，再打印已保存的样本，避免在采样临界区内输出串口。 */
    for(unsigned int i = 0; i < live.entropy_n; ++i)
        printk("P4LIVE ENTROPY kind=%s start=%llu end=%llu raw_rc=%d injected=%u sha_overlap=%u\n",
               live.entropy[i].kind == P4_LIVE_NONCE ? "nonce" : "seed",
               (unsigned long long)live.entropy[i].start, (unsigned long long)live.entropy[i].end,
               live.entropy[i].raw_rc, live.entropy[i].injected, live.entropy[i].overlap);
    printk("P4LIVE TOTAL rc=%d end=%llu nonce_busy=%u seed_busy=%u nonce_injected_busy=%u "
           "seed_injected_busy=%u nonce_overlap=%u seed_overlap=%u entropy_logged=%u dropped=%u open=%u\n",
           rc, (unsigned long long)end, live.busy[P4_LIVE_NONCE], live.busy[P4_LIVE_SEED],
           live.injected_busy[P4_LIVE_NONCE], live.injected_busy[P4_LIVE_SEED],
           live.overlap[P4_LIVE_NONCE], live.overlap[P4_LIVE_SEED], live.entropy_n, live.dropped,
           live.active_attempts);
}

/**
 * @brief     在关中断的小临界区内保存取熵开始时的轮次和 SHA 锁状态。
 * @param     无
 * @retval    取熵诊断快照。没有活动上传时返回零初始化快照。
 */
struct p4_live_attempt p4_live_entropy_begin(void)
{
    struct p4_live_attempt attempt = {0};
    const unsigned int key = irq_lock();
    if(live.active)
    {
        attempt = (struct p4_live_attempt){p4_live_time(), live.generation, live_round, true, live.locked};
        ++live.active_attempts;
    }
    irq_unlock(key);
    return attempt;
}

/**
 * @brief             将一次取熵的结果归入对应上传并判断是否与 SHA 持锁重叠。
 * @param   attempt   [输入] 开始时的快照。
 * @param   kind      [输入] nonce 或 seed 类别。
 * @param   raw_rc    [输入] TRNG 原始返回码。
 * @param   injected  [输入] 本次是否由诊断注入。
 * @retval            无
 * @note              阶段 1 按轮次匹配 → 2 累计分类计数并保存有界样本。
 */
void p4_live_entropy_end(struct p4_live_attempt attempt, enum p4_live_entropy kind,
                         int raw_rc, bool injected)
{
    /* 阶段 1｜未开始或跨轮次的事件不归入本次，避免一次取熵跨过结束边界后污染下一轮。 */
    if(!attempt.active)
        return;
    const unsigned int key = irq_lock();
    if(live.active && attempt.round == live_round)
    {
        /* 阶段 2｜以开始时锁状态或代际变化判断重叠。达到数组容量后只记丢弃数。 */
        const bool overlap = attempt.locked || live.generation != attempt.generation;
        live.overlap[kind] += overlap;
        if(raw_rc == -EBUSY)
            ++(injected ? live.injected_busy : live.busy)[kind];
        if(live.entropy_n < ARRAY_SIZE(live.entropy))
        {
            const unsigned int i = live.entropy_n++;
            live.entropy[i].start = attempt.start;
            live.entropy[i].end = p4_live_time();
            live.entropy[i].raw_rc = raw_rc;
            live.entropy[i].kind = kind;
            live.entropy[i].injected = injected;
            live.entropy[i].overlap = overlap;
        }
        else
            ++live.dropped;
        --live.active_attempts;
    }
    irq_unlock(key);
}

/**
 * @brief     记录 SPI2 事务进入，标出开始时 SHA 是否正在占用 SE。
 * @param     无
 * @retval    无
 */
void p4_live_spi2_begin(void)
{
    const unsigned int key = irq_lock();
    ++live_spi2_active;
    live_spi2_overlap += live.locked;
    irq_unlock(key);
}

/**
 * @brief       记录 SPI2 事务退出，并累计与 SHA 持锁重叠的异常。
 * @param   rc  [输入] SPI2 本次事务返回码。
 * @retval      无
 */
void p4_live_spi2_end(int rc)
{
    const unsigned int key = irq_lock();
    --live_spi2_active;
    live_spi2_uncertain += live.locked && rc != 0;
    irq_unlock(key);
}

/**
 * @brief     标记 SHA 已取得 SE 锁，并保存开始时仍在进行的 SPI2 事务数。
 * @param     无
 * @retval    持锁窗口的起始周期。
 */
static uint64_t p4_live_lock_begin(void)
{
    const unsigned int key = irq_lock();
    const uint64_t start = p4_live_time();
    live_spi2_overlap = live_spi2_active;
    live_spi2_uncertain = live_spi2_active;
    ++live.generation;
    live.locked = true;
    irq_unlock(key);
    return start;
}

/**
 * @brief              关闭 SHA 的 SE 持锁诊断窗口并取回 SPI2 重叠统计。
 * @param   spi2       [输出] 已记录的 SPI2 重叠次数。
 * @param   uncertain  [输出] 窗口边界或失败导致的不确定计数。
 * @retval             窗口结束的相对周期。
 */
static uint64_t p4_live_lock_end(unsigned int *spi2, unsigned int *uncertain)
{
    const unsigned int key = irq_lock();
    const uint64_t end = p4_live_time();
    *spi2 = live_spi2_overlap;
    *uncertain = live_spi2_uncertain;
    live.locked = false;
    irq_unlock(key);
    return end;
}

struct p4_live_clock { uint32_t cpu, spi0, pll; };
struct p4_live_clocks {
    struct p4_live_clock first, last;
    struct { uint32_t tick, cpu_hz; struct p4_live_clock clock; } changes[4];
    unsigned int n;
};

/**
 * @brief     获取 CPU、SPI0 与 PLL 的寄存器样本。
 * @param     无
 * @retval    供前后比较和 SPI0 频率换算的寄存器值。
 */
static struct p4_live_clock p4_live_clock_read(void)
{
    return (struct p4_live_clock){
        sys_read32(CMU_SYSCLK) & 0xf7u, sys_read32(CMU_SPI0CLK), sys_read32(COREPLL_CTL) & 0x3fu,
    };
}

/**
 * @brief           采样时钟配置并保留最先出现的四次变化。
 * @param   clocks  [输入输出] 起止样本、变化总数及少量详细记录。
 * @retval          无
 */
static void p4_live_clock_poll(struct p4_live_clocks *clocks)
{
    const struct p4_live_clock now = p4_live_clock_read();
    if(now.cpu == clocks->last.cpu && now.spi0 == clocks->last.spi0 && now.pll == clocks->last.pll)
        return;
    clocks->last = now;
    if(clocks->n < ARRAY_SIZE(clocks->changes))
    {
        clocks->changes[clocks->n].tick = k_cycle_get_32() - live.cycle_base;
        clocks->changes[clocks->n].cpu_hz = soc_freq_get_cpu_freq();
        clocks->changes[clocks->n].clock = now;
    }
    ++clocks->n;
}

/**
 * @brief          把 SPI0 时钟样本换算成频率。
 * @param   clock  [输入] 来自 p4_live_clock_read() 的时钟寄存器样本。
 * @retval         已识别时钟源的 Hz 值，未知来源返回 0。
 */
static unsigned int p4_live_spi0_hz(struct p4_live_clock clock)
{
    /* 按 SoC 时钟驱动的 SPI0 选择字段 [9:8] 和分频字段 [3:0] 解释样本。PLL 的编码 14 单独换算。 */
    const unsigned int source = (clock.spi0 >> 8) & 3u;
    const unsigned int div = clock.spi0 & 15u;
    if(source == 0)
        return CONFIG_HOSC_CLK_MHZ * 1000000u / (div + 1u);
    if(source == 1)
        return div == 14u ? clock.pll * 16000000u / 3u : clock.pll * 8000000u / (div + 1u);
    return 0;
}

struct p4_live_heap { unsigned int free, low, largest; };

/**
 * @brief     采样系统堆的可用字节、启动后最低余量和最大空闲块。
 * @param     无
 * @retval    本次堆统计快照，长度单位为字节。
 */
static struct p4_live_heap p4_live_heap_read(void)
{
    const k_spinlock_key_t key = k_spin_lock(&sys_mem_pool.lock);
    struct z_heap *heap = sys_mem_pool.heap.heap;
    const struct z_heap_stats stats = *heap_get_stats(heap);
    const size_t total = heap->end_chunk * CHUNK_UNIT + chunk_header_bytes(heap);
    size_t largest = 0;

    /* 在堆锁内从最大的桶向下找首个非空桶，再遍历该桶计算最大空闲块。 */
    for(int i = bucket_idx(heap, heap->end_chunk); i >= 0; --i)
    {
        const chunkid_t first = heap->buckets[i].next;
        if(!first)
            continue;
        chunkid_t chunk = first;
        do {
            largest = MAX(largest, chunksz_to_bytes(heap, chunk_size(heap, chunk)));
            chunk = next_free_chunk(heap, chunk);
        } while(chunk != first);
        break;
    }
    k_spin_unlock(&sys_mem_pool.lock, key);
    return (struct p4_live_heap){total - stats.used_chunks * CHUNK_UNIT,
                                 total - stats.peak_chunks * CHUNK_UNIT, largest};
}

/**
 * @brief          输出一份堆统计，便于对照硬件缓冲分配前后。
 * @param   stage  [输入] 上传验源阶段。
 * @param   point  [输入] 采样时点。
 * @param   heap   [输入] 堆统计快照。
 * @retval         无
 */
static void p4_live_heap_print(const char *stage, const char *point, struct p4_live_heap heap)
{
    printk("P4LIVE HEAP stage=%s point=%s free=%u low_since_boot=%u largest=%u\n", stage, point,
           heap.free, heap.low, heap.largest);
}
