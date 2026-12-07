/* ATS3085E 录音验源共用的 SHA DMA 和 TinyCrypt 实现。 */
#include <zephyr.h>
#include <soc.h>
#include <board_cfg.h>
#include <drivers/dma.h>
#include <drivers/se/se.h>
#include <sys/byteorder.h>
#include "p4_sha_offline.h"

#ifdef CONFIG_SE
#define SHA_LOCK se_lock
#else
K_MUTEX_DEFINE(p4_sha_se_lock);
#define SHA_LOCK p4_sha_se_lock
#endif

/* SHA-256 压缩块为 64 字节。SHA_REQUEST 对应本次 DMA 配置使用的硬件请求。 */
enum { SHA_BLOCK = 64, SHA_REQUEST = 17, SHA_TIMEOUT_US = 20000 };

/* 本实现按 SHA_INFIFOCTL bit 3 检查 FIFO 错误。只有等待摘要完成时将它与长度错误一起判定。 */
enum { SHA_FIFO_ERROR = BIT(3) };

/* 通道状态和余量偏移沿用当前 ATS DMA 寄存器布局。START bit 0 归零后再核对余量。 */
enum { DMA_START_REG = 4, DMA_REMAIN_REG = 0x1c, DMA_START_BIT = BIT(0) };
enum sha_phase { SHA_PHASE_NONE, SHA_PHASE_SETUP, SHA_PHASE_DMA_WAIT, SHA_PHASE_DONE };

/* 停机或清理无法确认时锁存隔离标志，后续请求直接拒绝同一硬件路径。 */
static bool sha_dma_quarantined;

#if P4_SHA_RELEASE
#define SHA_MEASURE_CYCLE() 0u
#else
#define SHA_MEASURE_CYCLE() k_cycle_get_32()
#endif

/* 仅保存本次借用的硬件状态。clock_owned 表示由本次开启的时钟才由本次关回。 */
struct p4_sha_hw {
    const struct device *dma;
    int channel;
    uint32_t saved_clock, saved_fifo;
    bool clock_owned, configured;
};

/* 记录阶段周期数、已读字节、DMA 提交次数及失败现场。发布构建裁掉部分采样。 */
struct p4_sha_measure {
    uint32_t wall, read, hash, setup, dma, done, cleanup;
    uint32_t max_wait, stop_wait, reset_wait;
    unsigned int max_block, reads, bytes, submissions, tail_read, tail_dma, first_offset;
    enum sha_phase timeout;
    uint32_t wait_start, wait_remaining, wait_sha_ctrl;
    uint32_t pre_stop_start, pre_stop_remaining, post_stop_start, post_stop_remaining;
    int stop_rc, reset_rc;
    bool injected, stop_checked, stopped;
#if P4_SHA_LIVE || P4_SHA_RELEASE
    int dma_channel;
    bool dma_requested, dma_released;
    int source_rc;
    const char *failure;
#endif
#if P4_SHA_LIVE
    struct p4_live_clocks *clocks;
    uint64_t lock_start, lock_end, dma_request_at, dma_grant_at, dma_release_at;
    unsigned int spi2_overlap, spi2_uncertain;
#endif
};

/**
 * @brief        从 DMA 通道号换算该通道内寄存器的物理地址。
 * @param   hw   [输入] 已取得有效 DMA 通道的 SHA 硬件上下文。
 * @param   reg  [输入] 该寄存器相对通道窗口的字节偏移。
 * @retval       寄存器地址。
 */
static uintptr_t sha_dma_reg(const struct p4_sha_hw *hw, unsigned int reg)
{
    return DMA_REG_BASE + ((unsigned int)hw->channel + 1u) * 0x100u + reg;
}

/**
 * @brief          判断本次 SHA 或 DMA 轮询是否超过统一等待期限。
 * @param   start  [输入] 开始等待时的 32 位硬件周期计数。
 * @retval         true 表示达到 20,000 µs。
 * @note           无符号减法覆盖一次计数回绕。
 */
static bool sha_elapsed(uint32_t start)
{
    return k_cyc_to_us_floor32(k_cycle_get_32() - start) >= SHA_TIMEOUT_US;
}

/**
 * @brief             轮询 SHA 控制寄存器，等待重置完成或 SHA 结束。
 * @param   mask      [输入] 要观察的控制位掩码。
 * @param   expected  [输入] 掩码范围内的预期值。
 * @param   inject    [输入] 为 true 时屏蔽完成判据，模拟等待超时。
 * @param   observed  [输出] 可空，保存最后读到的控制寄存器值。
 * @retval            0 表示目标位匹配，-EIO 表示长度或 FIFO 错误，-ETIMEDOUT 表示超时。
 */
static int sha_wait(uint32_t mask, uint32_t expected, bool inject, uint32_t *observed)
{
    const uint32_t start = k_cycle_get_32();
    for(;;)
    {
        const uint32_t ctrl = sys_read32(SHA_CTRL);
        if(observed)
            *observed = ctrl;
        if(mask == (uint32_t)SHA_CTRL_END &&
           ((ctrl & (uint32_t)SHA_CTRL_LEN_ERR) || (sys_read32(SHA_INFIFOCTL) & SHA_FIFO_ERROR)))
            return -EIO;
        if(!inject && (ctrl & mask) == expected)
            return 0;
        if(sha_elapsed(start))
            return -ETIMEDOUT;
    }
}

/**
 * @brief           等待本段 SHA 输入 DMA 停止，并核对余量为零。
 * @param   hw      [输入] 当前 DMA 通道。
 * @param   inject  [输入] 为 true 时忽略完成判据。
 * @param   m       [输入输出] 保存超时快照和最长等待样本。
 * @retval          0 表示已停止且传完，-ETIMEDOUT 表示未按期完成，-EIO 表示停止时还有待传字节。
 */
static int sha_dma_wait(const struct p4_sha_hw *hw, bool inject, struct p4_sha_measure *m)
{
    const uint32_t start = k_cycle_get_32();
    uint32_t raw;
    do {
        raw = sys_read32(sha_dma_reg(hw, DMA_START_REG));
        if(!inject && !(raw & DMA_START_BIT))
            break;
        if(sha_elapsed(start)) {
            m->timeout = SHA_PHASE_DMA_WAIT;
            m->injected = inject;
            m->wait_start = raw;
            m->wait_remaining = sys_read32(sha_dma_reg(hw, DMA_REMAIN_REG));
            return -ETIMEDOUT;
        }
    } while(true);
    if(sys_read32(sha_dma_reg(hw, DMA_REMAIN_REG)))
        return -EIO;
#if !P4_SHA_RELEASE
    const uint32_t waited = k_cycle_get_32() - start;
    if(!m->max_block || waited > m->max_wait) {
        m->max_wait = waited;
        m->max_block = m->submissions;
    }
#endif
    return 0;
}

/**
 * @brief               在持有 SE 锁期间分配 DMA，并启动一笔完整 SHA-256 请求。
 * @param   hw          [输入输出] 记录通道、时钟和 FIFO 所有权，供清理。
 * @param   buffer      [输入] 4 字节对齐且在 SRAM 内的 DMA 源缓冲。
 * @param   block_size  [输入] 缓冲容量，单位为字节。
 * @param   total       [输入] 填充后的输入长度，单位为字节。
 * @param   mode        [输入] 工作模式，支持模拟缺少通道。
 * @param   m           [输入输出] 记录通道申请及时间。
 * @retval              0 表示可送数据。-ENOTSUP 表示缓冲、长度或隔离状态不符合要求。其他错误由设备、通道或 SHA 初始化步骤返回。
 * @note                阶段 1 校验缓冲 → 2 请求通道和时钟 → 3 配置 SHA 与 DMA。失败由 sha_hw_stop() 回收已取得的资源。
 */
static int sha_hw_start(struct p4_sha_hw *hw, uint8_t *buffer, unsigned int block_size, uint32_t total,
                        enum p4_sha_mode mode, struct p4_sha_measure *m)
{
    ARG_UNUSED(m);

    /* 阶段 1｜核对 SRAM 地址、对齐、隔离状态及 SHA_LEN 可容纳的总长度，未通过时不碰 DMA。 */
    const uintptr_t start = (uintptr_t)buffer;
    const uintptr_t sram_end = CONFIG_SRAM_BASE_ADDRESS + CONFIG_SRAM_SIZE * 1024u;
    if(sha_dma_quarantined || (start & 3u) || start < CONFIG_SRAM_BASE_ADDRESS ||
       start > sram_end - block_size || total > 0x00ffffffu)
        return -ENOTSUP;

    /* 阶段 2｜从设备模型取得 DMA 通道。SE 原已开启时检查 SHA/TRNG/AES/CRC 的使用状态，避免重置其他用户。 */
    hw->dma = device_get_binding(CONFIG_DMA_0_NAME);
    if(!hw->dma)
        return -ENODEV;
#if P4_SHA_LIVE || P4_SHA_RELEASE
    m->dma_requested = true;
#endif
#if P4_SHA_LIVE
    m->dma_request_at = p4_live_time();
#endif
    hw->channel = mode == P4_SHA_NO_CHANNEL ? -ENOSPC : dma_request(hw->dma, 0xff);
#if P4_SHA_LIVE || P4_SHA_RELEASE
    m->dma_channel = hw->channel;
#endif
#if P4_SHA_LIVE
    m->dma_grant_at = p4_live_time();
#endif
    if(hw->channel < 0)
        return hw->channel;
    hw->clock_owned = !(sys_read32(CMU_DEVCLKEN0) & BIT(CLOCK_ID_SE));
    if(hw->clock_owned)
    {
        hw->saved_clock = sys_read32(CMU_SECCLK);
        sys_write32(0, CMU_SECCLK);
        acts_clock_peripheral_enable(CLOCK_ID_SE);
        acts_reset_peripheral(RESET_ID_SE);
    }
    else if((sys_read32(SHA_CTRL) & (SHA_CTRL_CLK_EN | SHA_CTRL_EN)) ||
            (sys_read32(TRNG_CTRL) & TRNG_CTRL_CLK_EN) ||
            (sys_read32(AES_CTRL) & AES_CTRL_CLK_EN) ||
            (sys_read32(CRC_CTRL) & CRC_CTRL_CLK_EN))
    {
        return -EBUSY;
    }

    /* 阶段 3｜保存 FIFO 选择并把它接到 SHA，请求通过 DMA 写 SHA_INFIFO。配置失败沿硬件清理路径退出。 */
    hw->saved_fifo = sys_read32(SE_FIFOCTRL);
    hw->configured = true;
    sys_write32(SE_FIFOCTRL_SHA, SE_FIFOCTRL);
    sys_write32(0, SHA_INFIFOCTL);
    sys_write32(SHA_CTRL_CLK_EN | SHA_CTRL_RESET, SHA_CTRL);
    int ret = sha_wait(SHA_CTRL_RESET, 0, false, NULL);
    if(ret)
        return ret;

    /* 沿用 Bootloader 的一次 SHA 请求配多个 DMA 分段。输入由完整 SHA 块及标准填充组成。 */
    sys_write32(0, SHA_LEN);
    sys_write32(SHA_MODE_FIRST | SHA_MODE_TYPE_256, SHA_MODE);
    sys_write32(total, SHA_LEN);
    struct dma_block_config block = {
        .source_address = start, .dest_address = SHA_INFIFO, .block_size = SHA_BLOCK,
    };
    struct dma_config cfg = {
        .dma_slot = SHA_REQUEST, .channel_direction = MEMORY_TO_PERIPHERAL,
        .source_data_size = 4, .dest_data_size = 4, .block_count = 1, .head_block = &block,
    };
    ret = dma_config(hw->dma, hw->channel, &cfg);
    if(ret)
        return ret;
    sys_write32(SHA_INFIFOCTL_DE, SHA_INFIFOCTL);
    sys_write32(SHA_CTRL_CLK_EN | SHA_CTRL_EN, SHA_CTRL);
    return 0;
}

/**
 * @brief           把一段 SHA 输入提交给已配置的 DMA，等待该缓冲可重用。
 * @param   hw      [输入] 已配置的 SHA DMA 通道。
 * @param   buffer  [输入] 本段 DMA 源。
 * @param   length  [输入] 搬运长度，单位为字节。
 * @param   mode    [输入] 诊断模式可在第二次提交模拟超时。
 * @param   m       [输入输出] 保存提交次数、尾段长度和等待诊断。
 * @retval          0 表示本段搬运完成。其他值由装载、启动或等待步骤返回。
 */
static int sha_feed(const struct p4_sha_hw *hw, uint8_t *buffer, unsigned int length,
                    enum p4_sha_mode mode, struct p4_sha_measure *m)
{
    const uint32_t start = SHA_MEASURE_CYCLE();
    int ret = dma_reload(hw->dma, hw->channel, (uintptr_t)buffer, SHA_INFIFO, length);
    if(!ret)
    {
        __asm__ volatile("dmb sy" ::: "memory");
        ret = dma_start(hw->dma, hw->channel);
        if(!ret)
        {
            ++m->submissions;
            m->tail_dma = length;
            const bool inject = mode == P4_SHA_DMA_TIMEOUT && m->submissions == 2u;
            ret = sha_dma_wait(hw, inject, m);
        }
    }
    m->dma += SHA_MEASURE_CYCLE() - start;
    return ret;
}

/**
 * @brief               停止 DMA 和 SHA，按本次所有权恢复共享硬件状态。
 * @param   hw          [输入] 已取得的 DMA、时钟和 FIFO 状态。
 * @param   m           [输入输出] 记录停机前后寄存器、等待时间与恢复结果。
 * @param   quarantine  [输出] true 表示 DMA 停机未确认，调用方不得释放源缓冲。
 * @retval              true 表示 DMA 已停止、SHA 已复位并关闭。
 * @note                阶段 1 停请求和 DMA → 2 复位 SHA 并恢复 FIFO、时钟 → 3 按停机结果释放或隔离。
 */
static bool sha_hw_stop(struct p4_sha_hw *hw, struct p4_sha_measure *m, bool *quarantine)
{
    /* 阶段 1｜先关 SHA FIFO 的 DMA 请求，再请求通道停止并回读 START。仅 API 返回成功还不足以归还源缓冲。 */
    if(hw->configured)
        sys_write32(0, SHA_INFIFOCTL);
    bool stopped = true;
    if(hw->channel >= 0)
    {
        const uintptr_t start_reg = sha_dma_reg(hw, DMA_START_REG);
        const uintptr_t remain_reg = sha_dma_reg(hw, DMA_REMAIN_REG);
        m->stop_checked = true;
        m->pre_stop_start = sys_read32(start_reg);
        m->pre_stop_remaining = sys_read32(remain_reg);
        m->stop_rc = dma_stop(hw->dma, hw->channel);
        const uint32_t start = k_cycle_get_32();
        do {
            m->post_stop_start = sys_read32(start_reg);
        } while((m->post_stop_start & DMA_START_BIT) && !sha_elapsed(start));
        m->post_stop_remaining = sys_read32(remain_reg);
        m->stop_wait = k_cycle_get_32() - start;
        stopped = !m->stop_rc && !(m->post_stop_start & DMA_START_BIT);
        m->stopped = stopped;
    }

    /* 阶段 2｜复位 SHA 并恢复原 FIFO。由本次取得的 SE 时钟随后按保存状态恢复。 */
    bool sha_disabled = true;
    if(hw->configured)
    {
        sys_write32(SHA_CTRL_CLK_EN | SHA_CTRL_RESET, SHA_CTRL);
        const uint32_t start = k_cycle_get_32();
        m->reset_rc = sha_wait(SHA_CTRL_RESET, 0, false, NULL);
        m->reset_wait = k_cycle_get_32() - start;
        sys_write32(0, SHA_CTRL);
        sha_disabled = !(sys_read32(SHA_CTRL) & (SHA_CTRL_EN | SHA_CTRL_CLK_EN));
        sys_write32(hw->saved_fifo, SE_FIFOCTRL);
    }
    if(hw->clock_owned)
    {
        acts_clock_peripheral_disable(CLOCK_ID_SE);
        sys_write32(hw->saved_clock, CMU_SECCLK);
    }

    /* 阶段 3｜确认通道停止后才解除 DMA 占用。否则通知上层隔离源缓冲。 */
    if(stopped && hw->channel >= 0)
    {
        dma_free(hw->dma, hw->channel);
#if P4_SHA_LIVE || P4_SHA_RELEASE
        m->dma_released = true;
#endif
#if P4_SHA_LIVE
        m->dma_release_at = p4_live_time();
#endif
    }
    *quarantine = !stopped;
    return stopped && sha_disabled && !m->reset_rc;
}

/**
 * @brief           用 TinyCrypt 按偏移逐段读取录音并算 SHA-256。
 * @param   r       [输入] 录音长度及可从偏移 0 重新读取的源。
 * @param   buf     [输入输出] 至少 768 字节的 CPU 暂存区。
 * @param   digest  [输出] 32 字节摘要。
 * @param   m       [输入输出] 保存读盘时间、散列时间、长度及错误。
 * @retval          0 表示生成摘要，P4_ERR_SOURCE 表示读取或计算失败。
 * @note            阶段 1 初始化 → 2 读取和更新 → 3 取摘要。与清单的比较由调用方负责。
 */
static int sha_sw_pass(const struct p4_record *r, uint8_t *buf, uint8_t digest[32],
                        struct p4_sha_measure *m)
{
    /* 阶段 1｜创建 TinyCrypt 上下文。状态只在本次软件验源中存活。 */
    struct tc_sha256_state_struct sha;
    uint32_t start = SHA_MEASURE_CYCLE();
    if(!tc_sha256_init(&sha))
        return P4_ERR_SOURCE;
    m->hash = SHA_MEASURE_CYCLE() - start;

    /* 阶段 2｜按源回调从偏移 0 逐段读入，只有完整读取才加入摘要。读错立即上送。 */
    for(uint32_t offset = 0; offset < r->size;)
    {
        const unsigned int length = MIN(P4_SHA_READ_768, r->size - offset);
#if P4_SHA_LIVE
        p4_live_clock_poll(m->clocks);
#endif
        start = SHA_MEASURE_CYCLE();
        int ret = r->read(r->source, offset, buf, length);
        m->read += SHA_MEASURE_CYCLE() - start;
        ++m->reads;
        if(ret)
        {
#if P4_SHA_LIVE || P4_SHA_RELEASE
            m->source_rc = ret;
            m->failure = "nor_read";
#endif
            return P4_ERR_SOURCE;
        }
        if(m->reads == 1u)
            m->first_offset = offset;
        m->tail_read = length;
        start = SHA_MEASURE_CYCLE();
        if(!tc_sha256_update(&sha, buf, length))
            return P4_ERR_SOURCE;
        m->hash += SHA_MEASURE_CYCLE() - start;
        offset += length;
        m->bytes = offset;
    }
    start = SHA_MEASURE_CYCLE();

    /* 阶段 3｜TinyCrypt 负责末块填充并输出摘要，调用方再与清单比较。 */
    const int ok = tc_sha256_final(digest, &sha);
    m->hash += SHA_MEASURE_CYCLE() - start;
    return ok ? 0 : P4_ERR_SOURCE;
}

/**
 * @brief               从录音开头向 SHA FIFO 分段送入完整 SHA-256 数据，并统一回收硬件。
 * @param   r           [输入] 录音长度与数据读取回调。
 * @param   buf         [输入输出] 能供 DMA 读取的 SRAM 缓冲区。
 * @param   block_size  [输入] 每段缓冲容量，单位为字节。
 * @param   digest      [输出] 32 字节摘要。
 * @param   mode        [输入] 硬件运行或注入模式。
 * @param   contend     [输入] 可空，首段完成后执行的争用探针。
 * @param   m           [输入输出] 记录分阶段耗时与故障现场。
 * @param   quarantine  [输出] true 时缓冲不得回收。
 * @retval              0 表示得到摘要。P4_ERR_SOURCE 表示源读取或清理问题，其他负值为硬件或诊断步骤错误。
 * @note                阶段 1 计算填充长度并拿锁 → 2 读源和送 DMA → 3 取摘要 → 4 停机及放锁。
 */
static int sha_hw_pass(const struct p4_record *r, uint8_t *buf, unsigned int block_size, uint8_t digest[32],
                       enum p4_sha_mode mode, int (*contend)(void),
                       struct p4_sha_measure *m, bool *quarantine)
{
    /* 阶段 1｜按 SHA-256 的 64 字节块及 9 字节最小填充计算总输入。无等待占用 SE，繁忙时交回调用方处理。 */
    const uint64_t padded = ((uint64_t)r->size + 72u) & ~(uint64_t)(SHA_BLOCK - 1u);
    const uint32_t setup = SHA_MEASURE_CYCLE();
    if(padded > UINT32_MAX)
        return -ENOTSUP;
    if(k_mutex_lock(&SHA_LOCK, K_NO_WAIT))
    {
#if P4_SHA_LIVE || P4_SHA_RELEASE
        m->failure = "se_lock";
#endif
        return -EBUSY;
    }
    struct p4_sha_hw hw = {.channel = -1};
#if P4_SHA_LIVE
    m->lock_start = p4_live_lock_begin();
#endif
    int ret = sha_hw_start(&hw, buf, block_size, (uint32_t)padded, mode, m);
#if P4_SHA_LIVE || P4_SHA_RELEASE
    if(ret)
        m->failure = m->dma_requested && hw.channel < 0 ? "dma_request" : "sha_setup";
#endif
    if(ret == -ETIMEDOUT)
        m->timeout = SHA_PHASE_SETUP;
    m->setup = SHA_MEASURE_CYCLE() - setup;

    /* 阶段 2｜从文件读到 SRAM 再分段送 FIFO，DMA 完成后才覆盖缓冲。读源或送数错误直接进入清理。 */
    for(uint32_t offset = 0; !ret && offset < r->size;)
    {
        unsigned int length = MIN(block_size, r->size - offset);
#if P4_SHA_LIVE
        p4_live_clock_poll(m->clocks);
#endif
        const uint32_t start = SHA_MEASURE_CYCLE();
        const int read_rc = r->read(r->source, offset, buf, length);
        m->read += SHA_MEASURE_CYCLE() - start;
        ++m->reads;
        if(read_rc)
        {
#if P4_SHA_LIVE || P4_SHA_RELEASE
            m->source_rc = read_rc;
            m->failure = "nor_read";
#endif
            ret = P4_ERR_SOURCE;
            break;
        }
        if(m->reads == 1u)
            m->first_offset = offset;
        m->tail_read = length;
        offset += length;
        m->bytes = offset;
        if(offset == r->size)
        {
            /* 最后一段加入 0x80、零填充和 64 位大端消息位数。缓冲放不下填充时，先提交完整块。 */
            unsigned int capacity = ROUND_UP(length + 9u, SHA_BLOCK);
            if(capacity > block_size)
            {
                const unsigned int aligned = ROUND_DOWN(length, SHA_BLOCK);
                ret = sha_feed(&hw, buf, aligned, mode, m);
                if(ret)
                {
#if P4_SHA_LIVE || P4_SHA_RELEASE
                    m->failure = "dma_feed";
#endif
                    break;
                }
                length -= aligned;
                memmove(buf, buf + aligned, length);
                capacity = ROUND_UP(length + 9u, SHA_BLOCK);
            }
            memset(buf + length, 0, capacity - length);
            buf[length] = 0x80;
            sys_put_be64((uint64_t)r->size * 8u, buf + capacity - 8u);
            length = capacity;
        }
        ret = sha_feed(&hw, buf, length, mode, m);
#if P4_SHA_LIVE || P4_SHA_RELEASE
        if(ret)
            m->failure = "dma_feed";
#endif
        if(!ret && contend && m->reads == 1u)
            ret = contend() ? -ECANCELED : 0;
    }
    if(!ret)
    {
        const uint32_t start = SHA_MEASURE_CYCLE();

        /* 阶段 3｜等待 SHA_CTRL_END 后读取八个结果字。完成位或 FIFO 校验失败时不交付摘要。 */
        const bool inject = mode == P4_SHA_DONE_TIMEOUT;
        ret = sha_wait((uint32_t)SHA_CTRL_END, (uint32_t)SHA_CTRL_END, inject,
                       inject || IS_ENABLED(P4_SHA_RELEASE) ? &m->wait_sha_ctrl : NULL);
#if P4_SHA_LIVE || P4_SHA_RELEASE
        if(ret)
            m->failure = "sha_done";
#endif
        if(ret == -ETIMEDOUT) {
            m->timeout = SHA_PHASE_DONE;
            m->injected = inject;
        }
        if(!ret)
            for(unsigned int i = 0; i < 32u; i += 4u)
                sys_put_le32(sys_read32(SHA_DATAOUT), digest + i);
        m->done = SHA_MEASURE_CYCLE() - start;
    }
    const uint32_t start = SHA_MEASURE_CYCLE();

    /* 阶段 4｜无论前面哪步失败，都关 SHA/DMA 并归还 SE 锁。停机失败时隔离资源。 */
    if(!sha_hw_stop(&hw, m, quarantine))
    {
        /* 未确认 STOP 时保留通道和源缓冲，避免后续传输或堆分配重用仍在被 DMA 访问的资源。 */
        sha_dma_quarantined = true;
        ret = P4_ERR_SOURCE;
#if P4_SHA_LIVE || P4_SHA_RELEASE
        m->failure = *quarantine ? "dma_stop" : "sha_cleanup";
#endif
    }
#if P4_SHA_LIVE
    m->lock_end = p4_live_lock_end(&m->spi2_overlap, &m->spi2_uncertain);
#endif
    k_mutex_unlock(&SHA_LOCK);
    m->cleanup = SHA_MEASURE_CYCLE() - start;
    m->hash = m->setup + m->dma + m->done + m->cleanup;
    return ret;
}

#if !P4_SHA_LIVE && !P4_SHA_RELEASE
/**
 * @brief               打印离线 SHA 一轮的阶段数据、超时和停机证据。
 * @param   mode        [输入] 试验模式。
 * @param   block_size  [输入] 分段长度，单位为字节。
 * @param   pass        [输入] 诊断轮次。
 * @param   engine      [输入] 硬件或软件回退标签。
 * @param   ret         [输入] 本轮状态码。
 * @param   m           [输入] 已结束的分阶段计数和错误快照。
 * @retval              无
 */
static void sha_report(enum p4_sha_mode mode, unsigned int block_size, unsigned int pass,
                       const char *engine, int ret, const struct p4_sha_measure *m)
{
    static const char *const phases[] = {"none", "sha_setup", "dma_wait", "sha_done"};
    printk("P4SHA mode=%u block=%u pass=%u engine=%s rc=%d bytes=%u reads=%u dma_n=%u hz=%u "
           "wall=%u nor=%u sha=%u other=%u setup=%u dma=%u done=%u cleanup=%u\n",
           mode, block_size, pass, engine, ret, m->bytes, m->reads, m->submissions,
           (unsigned int)sys_clock_hw_cycles_per_sec(), m->wall, m->read, m->hash,
           m->wall - m->read - m->hash, m->setup, m->dma, m->done, m->cleanup);
    printk("P4SHA DETAIL pass=%u engine=%s stage=%s first_off=%u tail_read=%u tail_dma=%u "
           "dma_wait_max=%u dma_wait_block=%u dma_stop_wait=%u sha_reset_wait=%u sha_reset_rc=%d\n",
           pass, engine, phases[m->timeout], m->first_offset, m->tail_read, m->tail_dma,
           m->max_wait, m->max_block, m->stop_wait, m->reset_wait, m->reset_rc);
    if(m->timeout != SHA_PHASE_NONE)
        printk("P4SHA TIMEOUT stage=%s inject=%s dma_start=0x%x dma_remain=%u sha_ctrl=0x%x\n",
               phases[m->timeout], m->injected ? "software_mask_ready" : "none",
               m->wait_start, m->wait_remaining, m->wait_sha_ctrl);
    if(ret && m->stop_checked)
        printk("P4SHA STOP rc=%d confirmed=%u before_start=0x%x before_remain=%u "
               "after_start=0x%x after_remain=%u\n", m->stop_rc, m->stopped,
               m->pre_stop_start, m->pre_stop_remaining, m->post_stop_start, m->post_stop_remaining);
}

/**
 * @brief               执行一轮离线 SHA，并区分正常硬件测量、注入验收与软件回退。
 * @param   r           [输入] 录音源、长度及预期摘要。
 * @param   buf         [输入输出] SRAM DMA 源缓冲。
 * @param   mode        [输入] 分块或故障注入模式。
 * @param   pass        [输入] 日志轮次。
 * @param   contend     [输入] 可空的争用探针。
 * @param   quarantine  [输出] true 时调用方保留 DMA 源缓冲。
 * @retval              0 表示满足对应模式判据。源错误、底层失败和注入未生效直接报告。
 * @note                阶段 1 跑硬件 → 2 判断注入与摘要 → 3 按条件软件复验。由 app p4sha 的 Shell 入口调用。
 */
int p4_sha_offline_run(const struct p4_record *r, uint8_t *buf, enum p4_sha_mode mode,
                        unsigned int pass, int (*contend)(void),
                       bool *quarantine)
{
    /* 阶段 1｜校验源长度并运行所选硬件模式。第二次 DMA 提交的注入需要足够多的源字节。 */
    if(!r->size || (mode == P4_SHA_DMA_TIMEOUT && r->size <= P4_SHA_READ_768))
        return P4_ERR_SOURCE;
    const unsigned int block_size = mode == P4_SHA_HW4096 ? P4_SHA_READ_4096 : P4_SHA_READ_768;
    struct p4_sha_measure m = {0};
    uint8_t digest[32];
    char hash[65];
    uint32_t start = k_cycle_get_32();
    int ret = sha_hw_pass(r, buf, block_size, digest, mode, contend, &m, quarantine);
    if(*quarantine)
        ret = P4_ERR_SOURCE;
    if(!ret)
    {
        tohex(digest, sizeof(digest), hash);
        ret = strcmp(hash, r->sha256) ? P4_ERR_SOURCE : 0;
    }

    /* 阶段 2｜用返回码、提交次数和停机状态共同证实注入。意外成功或错在其他阶段不能算通过。 */
    const bool fault_mode = mode == P4_SHA_NO_CHANNEL || mode == P4_SHA_DMA_TIMEOUT ||
                            mode == P4_SHA_DONE_TIMEOUT;
    if(!ret && fault_mode)
        ret = -ECANCELED;
    m.wall = k_cycle_get_32() - start;
    sha_report(mode, block_size, pass, "hw", ret, &m);
    const bool expected_fault =
        (mode == P4_SHA_NO_CHANNEL && ret == -ENOSPC && !m.reads && !m.submissions) ||
        (mode == P4_SHA_DMA_TIMEOUT && ret == -ETIMEDOUT && m.injected &&
         m.timeout == SHA_PHASE_DMA_WAIT && m.reads == 2u && m.submissions == 2u && !m.done && m.stopped) ||
        (mode == P4_SHA_DONE_TIMEOUT && ret == -ETIMEDOUT && m.injected &&
         m.timeout == SHA_PHASE_DONE && m.bytes == r->size && m.stopped);
    if(!ret || ret == P4_ERR_SOURCE || ret == -ECANCELED || (fault_mode && !expected_fault))
        return ret;

    /* 软件回退首次读取偏移 0，由同一个源回调重新定位到文件开头。 */
    /* 阶段 3｜只对允许回退的结果从偏移 0 软件复验，保留硬件测速轮原来的失败语义。 */
    const int hw_rc = ret;
    memset(&m, 0, sizeof(m));
    start = k_cycle_get_32();
    ret = sha_sw_pass(r, buf, digest, &m);
    if(!ret)
    {
        tohex(digest, sizeof(digest), hash);
        ret = strcmp(hash, r->sha256) ? P4_ERR_SOURCE : 0;
    }
    m.wall = k_cycle_get_32() - start;
    sha_report(mode, P4_SHA_READ_768, pass, "fallback", ret, &m);
    /* 硬件测速轮保留原硬件失败。指定注入达到预期时，才以软件复验结果判定。 */
    return ret || expected_fault ? ret : hw_rc;
}

/**
 * @brief            按字节偏移生成离线摘要对照用的固定图案。
 * @param   context  [输入] 保留给读接口，当前忽略。
 * @param   offset   [输入] 数据源字节偏移。
 * @param   dst      [输出] 至少可写 size 字节的缓冲区。
 * @param   size     [输入] 生成的字节数。
 * @retval           0 表示写完全部字节。
 */
static int sha_kat_read(void *context, uint32_t offset, uint8_t *dst, unsigned int size)
{
    (void)context;
    for(unsigned int i = 0; i < size; ++i)
        dst[i] = (uint8_t)((offset + i) * 31u + 19u);
    return 0;
}

/**
 * @brief               按指定读盘分块遍历已知数据长度，比较硬件与 TinyCrypt 摘要。
 * @param   buffer      [输入输出] SRAM 暂存区。
 * @param   block_size  [输入] 每段容量，单位为字节。
 * @param   quarantine  [输出] true 表示不得释放 DMA 缓冲。
 * @retval              0 表示所有长度一致，负值表示执行失败或出现差异。
 * @note                区分源分块边界与 SHA 填充边界，遇到首个错误立即停止。
 */
static int sha_kat_block(uint8_t *buffer, unsigned int block_size, bool *quarantine)
{
    static const uint16_t sizes[] = {
        1, 55, 56, 63, 64, 65, 194, 759, 760, 767, 768, 769, 1536,
        4087, 4088, 4095, 4096, 4097, 6594, 8192,
    };
    for(unsigned int i = 0; i < ARRAY_SIZE(sizes); ++i)
    {
        struct p4_sha_measure m = {0};
        struct p4_record r = {.read = sha_kat_read, .size = sizes[i]};
        struct tc_sha256_state_struct sw;
        uint8_t actual[32], expected[32];
        int ret = sha_hw_pass(&r, buffer, block_size, actual, P4_SHA_KAT, NULL, &m, quarantine);
        if(ret || *quarantine)
        {
            printk("P4SHA KAT block=%u bytes=%u rc=%d quarantine=%u\n", block_size, r.size, ret, *quarantine);
            return ret ? ret : -EIO;
        }
        tc_sha256_init(&sw);
        for(unsigned int offset = 0; offset < r.size;)
        {
            const unsigned int len = MIN(block_size, r.size - offset);
            sha_kat_read(NULL, offset, buffer, len);
            tc_sha256_update(&sw, buffer, len);
            offset += len;
        }
        tc_sha256_final(expected, &sw);
        if(memcmp(actual, expected, sizeof(actual)))
        {
            printk("P4SHA KAT block=%u bytes=%u mismatch\n", block_size, r.size);
            return -EIO;
        }
    }
    printk("P4SHA KAT block=%u count=%u PASS\n", block_size, (unsigned int)ARRAY_SIZE(sizes));
    return 0;
}

/**
 * @brief               依次验证 768 字节和 4096 字节两种分段长度。
 * @param   buffer      [输入输出] 至少 4096 字节的 SRAM 暂存区。
 * @param   quarantine  [输出] 停机未确认时置位。
 * @retval              0 表示两套用例均通过，否则返回首个失败。
 */
int p4_sha_offline_kat(uint8_t *buffer, bool *quarantine)
{
    int ret = sha_kat_block(buffer, P4_SHA_READ_768, quarantine);
    return ret ? ret : sha_kat_block(buffer, P4_SHA_READ_4096, quarantine);
}
#endif

#undef SHA_MEASURE_CYCLE
