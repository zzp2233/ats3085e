/* 由 p4_upload.c 在硬件 SHA 与软件回退两种发布构建中包含。 */
extern struct k_heap sys_mem_pool;

/**
 * @brief          按发布配置完成整份录音的 SHA-256 验源。
 * @param   w      [输入输出] 本轮上传工作区，提供正文暂存与摘要输出。
 * @param   r      [输入] 录音的长度、读回调和清单期望 SHA-256。
 * @param   stage  [输入] 本次核验对应的上传阶段标签。
 * @retval         0 表示摘要与清单一致。P4_ERR_SOURCE 表示读源失败、校验不一致或核验失败。
 * @note           阶段 1 尝试硬件并处理资源 → 2 按错误类别选软件回退 → 3 比较摘要和报告。
 */
static int verify_source(struct p4_work *w, const struct p4_record *r, const char *stage)
{
    const uint32_t start = k_uptime_get_32();
    struct p4_sha_measure m = {.dma_channel = -1};
    const char *engine = "sw";
    int ret = 0;

    /* 阶段 1｜硬件构建用 768 字节 SRAM 缓冲驱动 SHA DMA。尚不能确认 DMA 停止时保留缓冲，避免堆被继续读取。 */
    if(P4_SHA_RELEASE_HW)
    {
        uint8_t *buffer = k_heap_alloc(&sys_mem_pool, P4_SHA_READ_768, K_NO_WAIT);
        bool quarantine = false;
        if(buffer)
        {
            ret = sha_hw_pass(r, buffer, P4_SHA_READ_768, w->sign.digest, P4_SHA_HW768,
                              NULL, &m, &quarantine);
            if(!quarantine)
                k_heap_free(&sys_mem_pool, buffer);
        }
        else
        {
            ret = -ENOMEM;
            m.failure = "dma_buffer";
        }
        engine = "hw";
        if(ret)
        {
            printk("P4SHA ERROR stage=%s engine=hw rc=%d at=%s read_rc=%d off=%u dma_n=%u "
                   "channel=%d released=%u timeout=%u quarantine=%u\n",
                   stage, ret, m.failure ? m.failure : "unavailable", m.source_rc, m.bytes,
                   m.submissions, m.dma_channel, m.dma_released, m.timeout, quarantine);
            if(m.timeout == SHA_PHASE_DMA_WAIT || m.timeout == SHA_PHASE_DONE)
                printk("P4SHA TIMEOUT stage=%s phase=%u start=0x%x remain=%u sha_ctrl=0x%x\n",
                       stage, m.timeout, m.wait_start, m.wait_remaining, m.wait_sha_ctrl);
            if(m.stop_checked)
                printk("P4SHA STOP stage=%s rc=%d confirmed=%u start=0x%x remain=%u reset_rc=%d\n",
                       stage, m.stop_rc, m.stopped, m.post_stop_start, m.post_stop_remaining, m.reset_rc);
            if(ret != P4_ERR_SOURCE)
            {
                engine = "fallback";
                m = (struct p4_sha_measure){.dma_channel = -1};
            }
        }
    }

    /* 阶段 2｜软件构建直接用 TinyCrypt。硬件执行失败时允许回退，源数据失败直接返回。 */
    if(!P4_SHA_RELEASE_HW || (ret && ret != P4_ERR_SOURCE))
    {
        BUILD_ASSERT(sizeof(w->body) == P4_SHA_READ_768);
        ret = sha_sw_pass(r, (uint8_t *)w->body, w->sign.digest, &m);
    }

    /* 阶段 3｜成功才把摘要转换成清单使用的文本格式。不匹配返回 P4_ERR_SOURCE，阻止后续业务请求。 */
    if(!ret)
    {
        tohex(w->sign.digest, sizeof(w->sign.digest), w->sign.hash);
        if(strcmp(w->sign.hash, r->sha256))
        {
            m.failure = "digest";
            ret = P4_ERR_SOURCE;
        }
    }
    printk("P4SHA VERIFY stage=%s engine=%s rc=%d at=%s ms=%u bytes=%u reads=%u "
           "read_rc=%d dma_n=%u tail=%u tail_dma=%u channel=%d\n",
           stage, engine, ret, m.failure ? m.failure : ret ? "tinycrypt" : "none",
           k_uptime_get_32() - start, m.bytes, m.reads, m.source_rc, m.submissions,
           m.tail_read, m.tail_dma, m.dma_channel);
    return ret;
}
