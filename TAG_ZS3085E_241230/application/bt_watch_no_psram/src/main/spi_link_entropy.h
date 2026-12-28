/* Leopard 芯片的 SE 硬件随机源，提供 TLS 种子和 P4 签名随机值。沿用 SDK 的振荡器与移位寄存器组合，并为就绪位设置等待上限。
 * sfile_entropy_fill 为 sfile_run_context 和 p4_spi_random 提供字节，sfile_entropy_sample 独占一次寄存器采样。 */
#ifndef ATS_SPI_LINK_ENTROPY_H
#define ATS_SPI_LINK_ENTROPY_H

#include <drivers/se/se.h>    /* 提供 SE/TRNG 的寄存器定义和共享互斥量接口。 */

#define SFILE_TRNG_TIMEOUT_US 2000u    /* 单次关中断采样等待就绪的上限，单位微秒。 */
#ifdef CONFIG_SE
#define SFILE_SE_LOCK se_lock    /* 配有 SE 驱动时与其他 SE 使用者共用一把锁。 */
#elif P4_SHA_OFFLINE
/* 离线 SHA 与 TRNG 使用同一把 SE 锁。CONFIG_SE 未提供 se_lock 时由 SHA 模块定义此锁。 */
extern struct k_mutex p4_sha_se_lock;
#define SFILE_SE_LOCK p4_sha_se_lock
#else
    /* 未配置 SE 公用驱动时，使用此固件内部的独立互斥量串行化采样。
     * 未编入 SE 驱动的固件仍需一把静态互斥保护采样现场。 */
    static K_MUTEX_DEFINE(sfile_entropy_lock);
#define SFILE_SE_LOCK sfile_entropy_lock
#endif

/**
 * @brief        从片上安全引擎取一组 64 位硬件随机样本。
 * @param  low   [输出]低 32 位的非空地址。
 * @param  high  [输出]高 32 位的非空地址。
 * @retval       0 成功，-EBUSY 为 TRNG 已在用，-ETIMEDOUT 为就绪位超时。
 * @note         调用方持 SE 互斥锁。本次采样关中断且限制最长轮询，退出时恢复进入前的中断状态。
 * @note         依据 A：TRNG_CTRL、TRNG_LR、TRNG_MR、SFILE_TRNG_TIMEOUT_US、CLOCK_ID_SE。
 * @note         阶段 1 占用安全引擎 → 2 等待本次采样 → 3 读出并释放引擎。
 */
static int sfile_entropy_sample(uint32_t *low, uint32_t *high)
{
    /* 阶段 1｜占用安全引擎。检查 CMU_DEVCLKEN0 中 CLOCK_ID_SE 的门控位，在关中断期间按所有权开钟
     * 和复位。已有用户占用 TRNG 时恢复中断并返回 -EBUSY。起点使用硬件周期计数，control 保存分两
     * 步写入的控制字。 start 是一次采样的起始周期，control 保存配置后的 TRNG 控制字，用于触发采
     * 样。
     */
    uint32_t start, control;
    unsigned int key = irq_lock();             /* key：保存进入时的中断屏蔽状态，退出时原样恢复。 */

    /* clock_owned：原时钟关闭时，本次代码负责开启并在退出时关闭。 */
    bool clock_owned = !(sys_read32(CMU_DEVCLKEN0) & (1u << CLOCK_ID_SE));
    int ret          = 0;                      /* ret：默认成功，等待就绪超时单独记录。 */

    /* AES/CRC 可共享 SE 锁；旧式 TRNG 访问不一定取锁，因此单次采样暂避抢占。若安全引擎已开钟，只在 TRNG 空闲时使用，不复位其他用户。 */
    if(clock_owned)
    {
        sys_write32(0, CMU_SECCLK);            /* 只有本次取得时钟所有权时才改安全引擎时钟选择。 */

        /* 为本次独占采样打开 SE 外设时钟。 */
        acts_clock_peripheral_enable(CLOCK_ID_SE);
        acts_reset_peripheral(RESET_ID_SE);    /* 原先无人开钟使用时才复位该引擎。 */
    }
    else if(sys_read32(TRNG_CTRL) & ((1u << 3) | 1u))
    {
        /* 对已有时钟的引擎先检查 TRNG 是否正在工作。 */
        irq_unlock(key);                       /* 发现他处正在使用时立即恢复原中断状态。 */
        return -EBUSY;                         /* 不打断已经在运行的 TRNG。 */
    }

    /* 阶段 2｜等待本次采样。写 TRNG_CTRL 后置位 bit0 启动，bit31 置位时数据可读；超过 SFILE_TRNG_TIMEOUT_US 记为 -ETIMEDOUT。 */
    control = (1u << 3) | (1u << 8) | (1u << 9) | (1u << 10) | (2u << 6);
    sys_write32(control, TRNG_CTRL);           /* 先写配置，保留启动位为零。 */
    sys_write32(control | 1u, TRNG_CTRL);      /* 置位启动，开始生成本组随机数。 */
    start = k_cycle_get_32();                  /* 记录启动后的计时起点。 */

    /* 轮询第 31 位的样本就绪状态。 */
    while(!(sys_read32(TRNG_CTRL) & (1u << 31)))
    {
        /* TRNG 就绪位仍未置位且超过微秒预算时停止等待，返回超时并经过关停路径。 */
        if(k_cyc_to_us_floor32((uint32_t)(k_cycle_get_32() - start)) >= SFILE_TRNG_TIMEOUT_US)
        {
            ret = -ETIMEDOUT;                  /* 到达微秒限额时跳出轮询，走共用的关停路径。 */
            break;                             /* 停止轮询，统一执行关闭采样及恢复动作。 */
        }
    }

    /* 阶段 3｜读出并释放引擎。成功时才读 TRNG_LR、TRNG_MR 两个字；停止 TRNG、仅关闭本次取得的时钟后恢复中断。 */
    if(!ret)
    {
        *low = sys_read32(TRNG_LR);            /* 就绪后读取低 32 位实际样本。 */
        *high = sys_read32(TRNG_MR);           /* 同次采样的高 32 位。 */
    }

#if P4_V217
    /* Acknowledge completion with the TRNG clock enabled, as in se_trng_process. */
    sys_write32(sys_read32(TRNG_CTRL) & ~1u, TRNG_CTRL);
#endif
    sys_write32(0, TRNG_CTRL);                 /* 关闭本次 TRNG 操作，在超时路径也执行。 */

    /* 仅当本次自行开启 SE 时钟才关闭，保留其他调用者原有的时钟状态。 */
    if(clock_owned)
    {
        /* 对进入函数前已开启的 SE 时钟不作关闭。 */
        acts_clock_peripheral_disable(CLOCK_ID_SE);
    }

    irq_unlock(key);                           /* 恢复进入本次短采样前保存的中断状态。 */
    return ret;                                /* 就绪时返回零，遇到采样时限则报告超时。 */
}

/**
 * @brief          按八字节一组采集 TLS 种子或签名随机数。
 * @param  out     [输出]至少 length 字节的非空目标。
 * @param  length  [输入]正的八字节倍数。
 * @retval         0 成功，-EINVAL 为参数错误，-EBUSY 为资源占用，-ETIMEDOUT 或 -EIO 为样本异常。
 * @note           互斥保护硬件和前一次样本；读取中途失败会擦除整个目标。
 * @note           依据 A：SFILE_SE_LOCK、sfile_entropy_sample。
 * @note           阶段 1 锁住随机源 → 2 筛查连续样本 → 3 归还锁并擦除残样。
 */
static int sfile_entropy_fill(uint8_t *out, size_t length)
{
    /* previous_low、previous_high 分别保存上一组 64 位样本的低、高半部，用于相邻样本重复检测。 */
    static uint32_t previous_low, previous_high;

    /* previous_valid：首次采样没有历史值，第二组起才做连续重复检测。 */
    static bool previous_valid;
    size_t offset;                /* offset：已装入输出区的字节偏移。 */
    int ret;                      /* ret：保存互斥和单组硬件采样状态。 */

    /* 阶段 1｜锁住随机源。要求长度是 8 字节的倍数，再以 K_NO_WAIT 尝试取得 SFILE_SE_LOCK；被占用时立即返回，避免干扰其他 SE 用户。 */
    if(!out || !length || (length & 7u))
    {
        return -EINVAL;
    }

    /* 获取硬件锁前先将目标清零，互斥失败也不会留下旧数据。 */
    memset(out, 0, length);

    /* 以不等待方式取锁，防止请求准备卡在其他 SE 用户处。 */
    ret = k_mutex_lock(&SFILE_SE_LOCK, K_NO_WAIT);

    /* 非阻塞取得 SE 锁失败时报告繁忙，防止两个客户端同时改动采样寄存器。 */
    if(ret)
    {
        return -EBUSY;
    }

    /* 阶段 2｜筛查连续样本。每组来自 sfile_entropy_sample，拒绝全零、全一或与上一组重复的 64 位值。有效样本按低字在前写入请求缓冲。
     * 以一组 64 位为单位填满指定缓冲。 */
    for(offset = 0; offset < length; offset += 8u)
    {
        /* 分开暂存硬件的低、高 32 位，在确认成功前不写输出。 */
        uint32_t low = 0, high = 0;
        unsigned int i;           /* 将每个硬件字拆成四字节时的索引。 */

        /* 每八字节重新执行一次有限时的硬件采样。 */
        ret = sfile_entropy_sample(&low, &high);

        /* 任一轮随机数采样失败就停止填充，后续收尾归还 SE 锁并处理输出。 */
        if(ret)
        {
            break;
        }

        /* 识别全零、全一及连续相同的 64 位样本，仅用于发现随机源卡死。 相邻两次低位和高位全部相
         * 同即视作可疑卡死。
         */
        if((!low && !high) || (low == UINT32_MAX && high == UINT32_MAX) ||
           (previous_valid && low == previous_low && high == previous_high))
        {
            /* 样本表现为卡死，按 I/O 故障向 TLS 或签名层报告。 */
            ret = -EIO;
            break;                /* 放弃后续样本，统一释放 SE 锁。 */
        }

        /* 记住本次样本作下次连续性检查，并分解为八个可直接使用的字节。 */
        previous_low   = low;     /* 保存本次随机样本的低 32 位，下次与高位一起检查是否整对重复。 */
        previous_high  = high;    /* 保存同一次样本的高 32 位，使重复判定覆盖完整的 64 位。 */
        previous_valid = true;    /* 标记已有历史样本，首次读取时不会拿未初始化的记录来比较。 */

        /* 低、高两字分别从低有效字节起解包。 */
        for(i = 0; i < 4u; ++i)
        {
            /* 把低寄存器从低有效字节起写入前四字节。 */
            out[offset + i]      = (uint8_t)(low >> (8u * i));

            /* 把高寄存器按相同顺序写入后四字节。 */
            out[offset + 4u + i] = (uint8_t)(high >> (8u * i));
        }
    }

    /* 阶段 3｜归还锁并擦除残样。失败时已写入的部分不能继续用于 TLS 或签名，释放互斥锁后用 volatile 指针覆写输出。
     * 采样状态已更新，释放引擎互斥。 */
    k_mutex_unlock(&SFILE_SE_LOCK);

    if(ret)                       /* 只要有一次采样失败，之前的部分随机值就不能使用。 */
    {
        /* 以 volatile 指针执行擦除，保留实际的逐字节写操作。 */
        volatile uint8_t *p = out;

        for(offset = 0; offset < length; ++offset)
        {
            p[offset] = 0;        /* 任一组失败时逐字节擦除本次全部输出。 */
        }
    }

    return ret;                   /* 返回所有样本的最终状态。 */
}

#endif
