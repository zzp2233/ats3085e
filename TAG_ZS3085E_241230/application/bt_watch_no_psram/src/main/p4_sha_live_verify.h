/* 沿用 AUTHFIX 的三处验源调用和返回约定。 */
/**
 * @brief      把本次 SHA-256 摘要转成小写十六进制并与清单比较。
 * @param   w  [输入输出] 摘要及其文本缓冲区。
 * @param   r  [输入] 含预期 SHA-256 的录音记录。
 * @param   m  [输入输出] 不匹配时保存失败阶段。
 * @retval     0 表示一致，P4_ERR_SOURCE 表示摘要不匹配。
 */
static int p4_live_digest(struct p4_work *w, const struct p4_record *r, struct p4_sha_measure *m)
{
    tohex(w->sign.digest, sizeof(w->sign.digest), w->sign.hash);
    if(!strcmp(w->sign.hash, r->sha256))
        return 0;
    m->failure = "digest";
    return P4_ERR_SOURCE;
}

/* 只保存软件验源需要打印的读盘、散列和失败明细，硬件 DMA 状态另存。 */
struct p4_live_sw {
    uint32_t read, hash;
    unsigned int bytes, reads, tail_read, first_offset;
    int source_rc;
    const char *failure;
};

/**
 * @brief           使用 TinyCrypt 从录音开头重新验源，交回分段计数。
 * @param   w       [输入输出] 复用正文缓冲并写摘要。
 * @param   r       [输入] 录音源和预期 SHA-256。
 * @param   clocks  [输入输出] 本次校验期间的时钟样本。
 * @param   out     [输出] 软件路径的读盘与散列统计。
 * @retval          0 表示一致，失败沿用软件验源的 P4_ERR_SOURCE。
 */
static __attribute__((noinline)) int p4_live_sw_verify(struct p4_work *w, const struct p4_record *r,
                            struct p4_live_clocks *clocks, struct p4_live_sw *out)
{
    struct p4_sha_measure sw = {.clocks = clocks};
    BUILD_ASSERT(sizeof(w->body) == P4_SHA_READ_768);
    int ret = sha_sw_pass(r, (uint8_t *)w->body, w->sign.digest, &sw);
    if(!ret)
        ret = p4_live_digest(w, r, &sw);
    *out = (struct p4_live_sw){sw.read, sw.hash, sw.bytes, sw.reads, sw.tail_read,
                              sw.first_offset, sw.source_rc, sw.failure};
    return ret;
}

/**
 * @brief          在上传过程中验证整份录音 SHA-256，同时记录 NOR、时钟、内存和 SHA/DMA 数据。
 * @param   w      [输入输出] 本轮上传工作区，提供正文暂存与摘要输出。
 * @param   r      [输入] 录音的长度、读回调和清单期望 SHA-256。
 * @param   stage  [输入] 本次核验对应的上传阶段标签。
 * @retval         0 表示摘要与清单一致。P4_ERR_SOURCE 表示读源失败、校验不一致或核验失败。
 * @note           阶段 1 取诊断基线 → 2 尝试硬件 → 3 选择软件或比较摘要 → 4 输出诊断。
 */
static int verify_source(struct p4_work *w, const struct p4_record *r, const char *stage)
{
    /* 阶段 1｜在申请 DMA 缓冲前保存时钟、堆和起始计数，和结束样本按同一阶段对照。 */
    struct p4_live_clocks clocks = {0};
    struct p4_sha_measure hw = {.clocks = &clocks, .dma_channel = -1};
    const struct p4_live_heap before = p4_live_heap_read();
    const uint32_t dvfs_start = live.dvfs;
    const uint64_t start = p4_live_time();
    clocks.first = clocks.last = p4_live_clock_read();
    const uint32_t cpu_start = soc_freq_get_cpu_freq();
    struct p4_live_heap resident = before;
    bool quarantine = false;
    int hw_rc = 0, ret;
    const char *engine = "sw";
    struct p4_live_sw sw = {0};

    /* 阶段 2｜硬件构建尝试分配 DMA 源缓冲。若停机未得到确认，保留该缓冲，防止仍运行的 DMA 访问已回收内存。 */
    if(P4_SHA_LIVE_HW)
    {
        uint8_t *buffer = k_heap_alloc(&sys_mem_pool, P4_SHA_READ_768, K_NO_WAIT);
        resident = p4_live_heap_read();
        if(buffer)
        {
            hw_rc = sha_hw_pass(r, buffer, P4_SHA_READ_768, w->sign.digest, P4_SHA_HW768,
                                NULL, &hw, &quarantine);
            if(!quarantine)
                k_heap_free(&sys_mem_pool, buffer);
        }
        else
        {
            hw_rc = -ENOMEM;
            hw.failure = "dma_buffer";
        }
        engine = hw_rc && hw_rc != P4_ERR_SOURCE ? "fallback" : "hw";
    }

    /* 阶段 3｜硬件资源或状态错误允许用软件从头复验。录音源错误直接上送，不用第二条路径掩盖。 */
    const bool software = !P4_SHA_LIVE_HW || (hw_rc && hw_rc != P4_ERR_SOURCE);
    if(software)
        ret = p4_live_sw_verify(w, r, &clocks, &sw);
    else
        ret = hw_rc ? P4_ERR_SOURCE : p4_live_digest(w, r, &hw);
    p4_live_clock_poll(&clocks);
    const uint32_t cpu_end = soc_freq_get_cpu_freq();
    const uint64_t end = p4_live_time();
    const uint32_t dvfs = live.dvfs - dvfs_start;
    const struct p4_live_heap after = p4_live_heap_read();

    /* 阶段 4｜按实际采用的引擎输出失败点，硬件和软件耗时保留各自的字段。 */
    const char *failure = software ? sw.failure : hw.failure;
    printk("P4LIVE SOURCE stage=%s engine=%s start=%llu end=%llu wall=%llu nor=%u sha=%u dma=%u rc=%d "
           "at=%s read_rc=%d bytes=%u reads=%u dma_n=%u tail_read=%u tail_dma=%u block=768\n",
           stage, engine, (unsigned long long)start, (unsigned long long)end,
           (unsigned long long)(end - start), hw.read + sw.read, hw.hash + sw.hash, hw.dma, ret,
           failure ? failure : ret ? "tinycrypt" : "none", software ? sw.source_rc : hw.source_rc,
           software ? sw.bytes : hw.bytes, software ? sw.reads : hw.reads, hw.submissions,
           software ? sw.tail_read : hw.tail_read, hw.tail_dma);
    printk("P4LIVE CLOCK stage=%s cpu_start=%u cpu_end=%u spi0_start=%u spi0_end=%u changes=%u "
           "dvfs=%u dropped=%u spi0_raw_start=0x%x spi0_raw_end=0x%x\n",
           stage, cpu_start, cpu_end, p4_live_spi0_hz(clocks.first), p4_live_spi0_hz(clocks.last),
           clocks.n, dvfs, (unsigned int)(clocks.n - MIN(clocks.n, ARRAY_SIZE(clocks.changes))),
           clocks.first.spi0, clocks.last.spi0);
    for(unsigned int i = 0; i < MIN(clocks.n, ARRAY_SIZE(clocks.changes)); ++i)
        printk("P4LIVE CLOCK_CHANGE stage=%s tick32=%u cpu=%u spi0=%u spi0_raw=0x%x\n",
               stage, clocks.changes[i].tick, clocks.changes[i].cpu_hz,
               p4_live_spi0_hz(clocks.changes[i].clock), clocks.changes[i].clock.spi0);
    p4_live_heap_print(stage, "before", before);
    p4_live_heap_print(stage, "resident", resident);
    p4_live_heap_print(stage, "after", after);
    if(P4_SHA_LIVE_HW)
    {
        printk("P4LIVE DMA stage=%s requested=%u channel_or_rc=%d released=%u request=%llu reply=%llu "
               "release=%llu lock_start=%llu lock_end=%llu spi2_calls_overlap=%u spi2_uncertain=%u hw_rc=%d where=%s "
               "setup=%u done=%u cleanup=%u max_wait=%u max_block=%u tail_dma=%u quarantine=%u\n",
               stage, hw.dma_requested, hw.dma_channel, hw.dma_released,
               (unsigned long long)hw.dma_request_at, (unsigned long long)hw.dma_grant_at,
               (unsigned long long)hw.dma_release_at, (unsigned long long)hw.lock_start,
               (unsigned long long)hw.lock_end, hw.spi2_overlap, hw.spi2_uncertain,
               hw_rc, hw.failure ? hw.failure : "none",
               hw.setup, hw.done, hw.cleanup, hw.max_wait, hw.max_block, hw.tail_dma, quarantine);
        if(hw_rc && hw.stop_checked)
            printk("P4LIVE STOP stage=%s stop_rc=%d confirmed=%u before_start=0x%x before_remain=%u "
                   "after_start=0x%x after_remain=%u stop_wait=%u reset_wait=%u reset_rc=%d\n",
                   stage, hw.stop_rc, hw.stopped, hw.pre_stop_start, hw.pre_stop_remaining,
                   hw.post_stop_start, hw.post_stop_remaining, hw.stop_wait, hw.reset_wait, hw.reset_rc);
        if(hw_rc && hw_rc != P4_ERR_SOURCE)
            printk("P4LIVE FALLBACK stage=%s why=%s raw_hw_rc=%d timeout_phase=%u hw_reads=%u "
                   "hw_nor=%u hw_sha=%u sw_first=%u sw_reads=%u sw_nor=%u sw_sha=%u rc=%d\n",
                   stage, hw.failure ? hw.failure : "hw", hw_rc, hw.timeout, hw.reads, hw.read,
                   hw.hash, sw.first_offset, sw.reads, sw.read, sw.hash, ret);
    }
    return ret;
}
