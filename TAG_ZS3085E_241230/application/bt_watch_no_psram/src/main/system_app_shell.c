/* 应用 Shell 命令集合。主机压测可经 SPI2 硬件、专用 DMA 或低速 GPIO 产生时钟；V11 和文件传输通过环形驱动。旧 16 字节从机诊断仅在对应配置下编入。传输运行于 Shell 线程，在占用引脚期间持完整唤醒锁。 */
/*
 * Copyright (c) 2019 Actions Semi Co., Inc.
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file
 * @brief 应用Shell命令及SPI/UART链路诊断。
 */
#include <os_common_api.h>
#include <mem_manager.h>
#include <msg_manager.h>
#include <stdio.h>
#include <string.h>
#include <shell/shell.h>
#include <stdlib.h>
#include "system_app.h"
#include <drivers/uart.h>
#include <drivers/i2c.h>
#if IS_ENABLED(CONFIG_SPI_2)
#include <drivers/spi.h>       /* 提供普通硬件传输路径的设备配置和同步收发接口。 */
#include "spi_link_block.h"    /* 新主机测试使用独立的延迟确认协议。 */

/* 独立于从机测试编译开关的主机入口检查。 */
#include <drivers/spi_acts_entry.h>
#include <sys_wakelock.h>      /* 检查期间禁止休眠覆盖 SPI2 引脚复用。 */
#include <drivers/gpio.h>      /* 读取 READY 的 GPIOB 输入，双边沿中断唤醒 Shell 线程。 */
#include "spi_link_ready.h"    /* 跨命令保存电平期望值和故障锁，供普通压测和文件传输复用。 */
#endif

/* 只为启用 SPI2 从机的固件编译测试命令。 */
#if defined(CONFIG_SPI_SLAVE) && IS_ENABLED(CONFIG_SPI_2)
#include <drivers/spi.h>           /* Zephyr SPI 配置、缓冲区及传输接口。 */
#include "spi_link_stress_v6.h"    /* 两端一致的帧格式、序号和 CRC 工具函数。 */
#include <sys_wakelock.h>          /* 测试期间保持系统唤醒，避免休眠改变引脚状态。 */
#endif                             /* 结束当前条件编译分支。 */
#include <sensor_hal.h>
#ifdef CONFIG_PROPERTY
#include <property_manager.h>
#endif

#ifdef CONFIG_PLAYTTS
#include "tts_manager.h"
#endif

#ifdef CONFIG_BT_MANAGER
#include "bt_manager.h"
#endif

#ifdef CONFIG_MONKEY_TEST
#include<system_monkey_test.h>
#endif

#ifdef CONFIG_SHELL

#if IS_ENABLED(CONFIG_SPI_2)

    /* 主机应用共用的 512 字节发送区。文件路径把帧头和本块正文装进这里，再由驱动复制到 spi2_dma_tx。 */
    static uint8_t s_swap_tx[SWAP_BLOCK_SIZE];

    /* 本次事务的 512 字节 MISO 副本。后续 QUERY 或补发 DATA 都会覆盖它，位图要先取走。 */
    static uint8_t s_swap_rx[SWAP_BLOCK_SIZE];

    /* 环形流水一旦使用，不能切回少一块确认延迟的旧压测入口。 */
    static bool s_swap_circular_used;

/**
 * @brief                按命令选定的硬件 DMA、GPIO、分段或普通 SPI 路径同步收发。
 * @param  dev           [输入]已绑定的 SPI2 设备。
 * @param  config        [输入]方向、模式、字宽及请求频率。
 * @param  tx            [输入]仅一段的可读发送缓冲集合。
 * @param  rx            [输出]仅一段的可写接收缓冲集合。
 * @param  gpio_clock    [输入]true 选择 GPIO 模拟时钟。
 * @param  dma_mode      [输入]true 优先选择硬件 DMA 路径。
 * @param  burst_gap_us  [输入]非 DMA 硬件分段间隔，单位微秒，零表示连续。
 * @param  burst_bytes   [输入]硬件分段长度，单位字节。
 * @retval               0 成功，负值为所选驱动的参数、资源或传输错误。
 * @note                 首发和重发共用同一时钟与段间节拍。
 */
static int spi2swap_transfer(const struct device *dev, const struct spi_config *config,
                             const struct spi_buf_set *tx, const struct spi_buf_set *rx, bool gpio_clock,
                             bool dma_mode, unsigned int burst_gap_us, unsigned int burst_bytes)
{
    /* 上层提供单段等长收发缓冲，DMA/READY 双帧模式使用实际缓冲长度。 */
    if(dma_mode)
    {
        /* 专用 DMA 能处理单帧及双帧，用描述符中的真实字节数。 */
        return spi_acts_spi2_transceive_dma(
            dev, config, tx->buffers[0].buf, rx->buffers[0].buf,
            tx->buffers[0].len);
    }

    if(gpio_clock)      /* 选择 GPIO 时钟时交给逐位交换入口，沿用单帧长度与本次请求频率。 */
    {
        /* GPIO 时钟入口只支持单个 256 字节帧。 */
        return spi_acts_spi2_gpio_transceive(dev, tx->buffers[0].buf, rx->buffers[0].buf, SWAP_SIZE,
                                             config->frequency);
    }

    if(burst_gap_us)    /* 指定非零段间等待时改走 paced 入口；未指定时继续使用普通 SPI 事务。 */
    {
        /* 硬件提供时钟，指定段长内连续发送，段与段之间按微秒暂停。 */
        return spi_acts_spi2_transceive_paced(dev, config, tx, rx, burst_gap_us, burst_bytes);
    }

    /* 未请求上述特殊路径时，通过设备 SPI API 表执行同步收发。 */
    return spi_transceive(dev, config, tx, rx);
}
/**
 * @brief              作为主机执行有界的整帧双向测试，最后额外发一帧取回末帧确认。
 * @param  sh          [输入]有效 Shell 对象，不可为空。
 * @param  argc        [输入]命令参数数量，硬件命令支持可选的段间停顿和段长。
 * @param  argv        [输入]帧数、帧间隔 ms、时钟上限 Hz、可选硬件段间停顿 µs 和段长字节数。
 * @param  gpio_clock  [输入]true 用 GPIO 产生低速时钟，false 使用硬件 SPI2。
 * @param  dma_mode    [输入]是否用专用 DMA 路径，首次校验失败就结束。
 * @param  ready_mode  [输入]是否按 GPIO61 的期望电平授予发送权限。
 * @param  block2      [输入]是否以两帧组成一个 512 字节块，仅供 READY DMA 路径。
 * @retval             0：所有请求均收到正确确认；-EINVAL：参数错误；-ENODEV：设备不存在；-ERANGE：硬件分频不可达；-EIO：校验或时钟回读失败。
 * @note               须配套对应物理帧长、授权方式和确认延迟的 UMA503 固件。
 *                     占用 Shell 线程并持唤醒锁。非 DMA 模式最多重建两次流水；DMA 校验失败或驱动错误立即退出。
 * @note               阶段 1 核验压测参数 → 2 申请设备与 READY → 3 交换并核对延迟应答 → 4 限制错帧恢复
 *                     → 5 等待对端收尾 → 6 汇总吞吐并释放。
 */
static int spi2swap_run(const struct shell *sh, size_t argc, char *argv[], bool gpio_clock, bool dma_mode,
                        bool ready_mode, bool block2)
{
    static uint16_t sid;            /* sid：每次命令产生新的非零会话号，拒绝上一轮残留确认。 */

    /* config：频率改为每次调用可覆盖，便于在同一次烧录里扫不同时钟，不必反复重编。 */
    struct spi_config config = {
        /* READY 测试缺省 4 MHz，GPIO 模拟 200 kHz，普通硬件入口请求 2.3 MHz。 */
        .frequency =
            ready_mode
                ? 4000000u
                : (gpio_clock
                       ? 200000u
                       : 2300000u),

        /* 由 ATS 产生时钟，空闲高电平、第二个边沿采样，对应 SPI 模式 3。 */
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA |
                     SPI_WORD_SET(8),
    };
    const struct device *dev;       /* dev：注册的 SPI2 实例。 */
    uint8_t *tx = s_swap_tx;        /* tx：最大 512 字节缓冲放静态区，避免增加 shell 线程栈负担。 */
    uint8_t *rx = s_swap_rx;        /* rx：接收缓冲同理。 */

    /* wire_bytes：一次片选覆盖 256 或 512 字节，必须与从机 DMA 长度匹配。 */
    const unsigned int wire_bytes = block2 ? SWAP_BLOCK_SIZE : SWAP_SIZE;

    /* payload_bytes：有效吞吐量只计算图案载荷，扣除每槽的头和尾。 */
    const unsigned int payload_bytes = block2 ? SWAP_BLOCK_PAYLOAD : SWAP_SIZE - SWAP_HDR - SWAP_TAIL;

    /* 整帧长度直接用宏：tx 已是指针，不能再取 sizeof。 tb：tx 是本帧的发送起点，wire_bytes 是驱
     * 动可从这里读取的字节数。
     */
    struct spi_buf tb = {.buf = tx, .len = wire_bytes};

    /* rb：rx 接收同样多的字节，使全双工收发共用一次片选。 */
    struct spi_buf rb = {.buf = rx, .len = wire_bytes};

    /* ts：本次发送只有一个连续内存段，驱动无须切换描述符。
     * buffers 指向单段发送描述符 tb，由同步交换借用。 */
    const struct spi_buf_set ts = {.buffers = &tb,
                                   .count = 1};

    /* rs：buffers 指向接收描述符 rb，count 为 1 表示整帧接收到同一段。 */
    const struct spi_buf_set rs = {.buffers = &rb, .count = 1};

    /* count：默认仅确认一个有效请求。 */
    unsigned long count         = 1;

    /* burst_gap_us：缺省连续送时钟，非零才启用硬件分段。 */
    unsigned long burst_gap_us  = 0;

    /* burst_bytes：延续已验证的 8 字节档。 */
    unsigned long burst_bytes   = SPI_ACTS_SPI2_BURST_DEFAULT;

    /* gap_ms：READY 按电平放行；无 READY 的 DMA 默认等待 10 ms，其他路径沿用保守间隔。 */
    unsigned long gap_ms = ready_mode ? 0u : (dma_mode ? 10u : SWAP_GAP_MS);

    /* freq：命令可用第四个参数覆盖请求频率。 */
    unsigned long freq   = config.frequency;
    unsigned int i, good = 0;       /* i 是当前交换轮次，good 只计依序通过 CRC 与会话核对的应答。 */

    /* attempts：实际调用收发驱动的次数，包含同步、重发及失败调用。 */
    unsigned int attempts = 0;

    /* retries：确认错误后重建流水的次数；每次可能增加两次实际事务。 */
    unsigned int retries  = 0;
    uint32_t run_start_ms;          /* run_start_ms：统计窗起点，包含帧间隔及组帧、校验耗时。 */

    /* elapsed_ms 统计整个命令的毫秒数，xfer_max_us 保存一次交换的最长微秒数。 */
    uint32_t elapsed_ms, xfer_max_us = 0u;

    /* xfer_total_us 累计实际交换耗时（微秒），不包含 READY 等待。 */
    uint64_t xfer_total_us  = 0u;

    /* ready_total_us：包含末帧后等待对端再装载的 READY 时间。 */
    uint64_t ready_total_us = 0u;

    /* ready_max_us 记录单次 READY 等待的最长微秒数，与累计等待分别报告。 */
    uint32_t ready_max_us   = 0u;
    char *end;                      /* end：检查数值转换是否完整。 */
    int ret = 0;                    /* ret：首个故障决定整轮结果。 */

    /* ready_wire_bytes：跨命令保留当前 READY 协议的物理块长。 */
    static unsigned int ready_wire_bytes;

    /* 本轮上电已使用环形会话就拒绝混入另一套时序，保持对端槽边界一致。 */
    if(s_swap_circular_used)
    {
        return -EPERM;
    }

    /* READY 电平跨命令保留，因此同一链路期间不能切换物理块长。 */
    if(block2 && (!ready_mode || !dma_mode || gpio_clock))
    {
        /* 双帧块要求硬件 DMA 与 READY 同时启用。 */
        return -EINVAL;
    }

    /* 已在 READY 模式交换过时，后续若改变线上块长就阻止启动，避免两端槽位移位。 */
    if(ready_mode && s_ready_used && ready_wire_bytes != wire_bytes)
    {
        shell_error(sh, "SPI transport size mixing blocked; reboot BOTH boards");
        return -EPERM;
    }

    /* 阶段 1｜核验压测参数。Shell 给出的块数、间隔和时钟决定 SPI 事务长度与节拍。先核查旧模式使用记录；输入冲突时退出，不改变对端槽序。 */
    if(argc > ((gpio_clock || dma_mode) ? 4u : 6u))
    {
        return -EINVAL;
    }

    /* 从 Shell 的字符串参数读取本次压测规模和节拍，拒绝超限或尾随字符，再在后面绑定设备。 */
    if(argc >= 2)
    {
        count = strtoul(argv[1], &end, 10);

        /* 块数非空、须完整解析且至少为一；DMA 上限一万，其他模式一千，违反即退出。 */
        if(!argv[1][0] || *end || count < 1 || count > (dma_mode ? 10000u : 1000u))
        {
            /* DMA 减少逐字节搬运开销，命令允许的压测上限更高。 */
            return -EINVAL;
        }
    }

    if(argc >= 3)                   /* 第三个参数项指定包间毫秒数；缺省沿用初始 gap_ms。 */
    {
        gap_ms = strtoul(argv[2], &end, 10);

        /* 间隔为空、有尾随内容或大于 1000 ms 时拒绝启动。 */
        if(!argv[2][0] || *end || gap_ms > 1000)
        {
            return -EINVAL;
        }
    }

    if(argc >= 4)                   /* 第四个参数项覆盖 SCK 的 Hz 请求；未给则沿用模式初始时钟。 */
    {
        freq = strtoul(argv[3], &end, 10);

        /* 频率为空、有尾随内容或不在 100 kHz～26 MHz 范围内都拒绝。 */
        if(!argv[3][0] || *end || freq < 100000 || freq > 26000000)
        {
            return -EINVAL;
        }

        /* 由驱动选择可达分频，日志区分请求和回读频率。 */
        config.frequency = (uint32_t)freq;
    }

    /* 第五个参数项给出突发段间的微秒间隔；未给时使用默认分段策略。 */
    if(argc >= 5u)
    {
        burst_gap_us = strtoul(argv[4], &end, 10);

        /* 段间等待为空、未解析完整或超过 1000 µs 时拒绝启动。 */
        if(!argv[4][0] || *end || burst_gap_us > 1000u)
        {
            return -EINVAL;
        }
    }

    if(argc == 6u)                  /* 参数项总数为六才覆盖每段字节数，否则沿用本次模式的初值。 */
    {
        burst_bytes = strtoul(argv[5], &end, 10);

        /* 段长非空且须读完整，有非零段间等待，长度为 2 到 SPI_ACTS_SPI2_BURST_MAX 之间的偶数；
         * 任一不符即退出。
         */
        if(!argv[5][0] || *end || !burst_gap_us || burst_bytes < 2u || burst_bytes > SPI_ACTS_SPI2_BURST_MAX ||
           (burst_bytes & 1u))
        {
            return -EINVAL;
        }
    }

    /* GPIO 软件时钟仅作低速对照，限制请求到 400 kHz。 */
    if(gpio_clock && config.frequency > 400000u)
    {
        return -EINVAL;
    }

    /* 无 READY 的 DMA 兼容路径采用至少 10 ms 的帧间间隔，留给对端任务重新装载；READY 路径按授权发送。 */
    if(dma_mode && ((!ready_mode && gap_ms < 10u) || config.frequency > 8000000u))
    {
        return -EINVAL;
    }

    /* 电平授权跨命令有效。混入未计数的旧模式事务会使两端的期望电平失配。 */
    if((!ready_mode && s_ready_used) || (ready_mode && s_ready_legacy_used))
    {
        shell_error(sh, "SPI READY/legacy mixing blocked; reboot BOTH boards");
        return -EPERM;
    }

    /* 阶段 2｜申请设备与 READY。绑定 CONFIG_SPI_2_NAME 并持唤醒锁；需要 READY 的模式先装好输入，否则不能发时钟。 */
    dev = device_get_binding(CONFIG_SPI_2_NAME);
    if(!dev)                        /* SPI2 未绑定时返回 -ENODEV，此时还未取得唤醒锁。 */
    {
        return -ENODEV;
    }

    /* 在占用引脚和驱动期间禁止进入可能重配外设的深睡状态。 */
    sys_wake_lock(FULL_WAKE_LOCK);

    if(ready_mode)                  /* READY 模式先配置引脚与中断，旧式模式跳过这个同步步骤。 */
    {
        ret = swap_ready_begin();
        if(ret)                     /* READY 建立失败时释放本轮唤醒锁并退出，不向从机发送时钟。 */
        {
            shell_error(sh,
                        "SPI READY init ret=%d gpio=61; check pin ownership or reboot BOTH boards after fault",
                        ret);
            sys_wake_unlock(FULL_WAKE_LOCK);
            return ret;
        }
    }

    if(ready_mode)                  /* READY 模式记住本轮字节数，用于拒绝下次混用不同线上帧长。 */
    {
        /* 一旦 READY 初始化成功，后续同类命令沿用本次块长。 */
        ready_wire_bytes = wire_bytes;
    }

    if(++sid == 0)                  /* 会话号递增回绕至零时再递增一次，避免与初始回包混淆。 */
    {
        ++sid;                      /* 零为上电历史会话保留，溢出时再前进一步。 */
    }

    shell_print(sh, "SPI SWAP start sid=%u count=%u gap_ms=%u freq=%u clock=%s burst_gap_us=%u burst_bytes=%u",
                sid, (unsigned int)count, (unsigned int)gap_ms, (unsigned int)config.frequency,
                gpio_clock ? "GPIO" : "SPI2", (unsigned int)burst_gap_us,
                burst_gap_us ? (unsigned int)burst_bytes : 0u);

    /* 启动日志按模式标明物理块长、逻辑帧数和 READY 初始电平，便于核对两端固件。 */
    if(dma_mode)
    {
        shell_print(sh, "SPI SPEED v%u path=DMA bytes=%u payload=%u retries=disabled",
                    block2 ? 10u : (ready_mode ? 9u : 5u), wire_bytes, payload_bytes);
    }

    if(block2)                      /* 双帧块模式额外打印逻辑帧目标，每个物理块承载两帧。 */
    {
        shell_print(sh, "SPI10 BLOCK sid=%u target_blocks=%u logical_target=%u frames_per_block=2", sid,
                    (unsigned int)count, (unsigned int)(count * 2u));
    }

    if(ready_mode)                  /* READY 模式才打印引脚、期望电平、超时及等待间隔。 */
    {
        shell_print(sh, "SPI READY gpio=61 toggle=1 wake=both_edge_irq expected=%u timeout_ms=200 gap_ms=%u",
                    (unsigned int)s_ready_expected, (unsigned int)gap_ms);
    }

    /* 阶段 3｜交换并核对延迟应答。当前事务送出新请求，同时读回上一笔确认。用 swap_check 或 swap_block_check 对照方向、会话和序号，首帧仅填充流水。 */
    if(gap_ms)
    {
        k_msleep(gap_ms);
    }

    run_start_ms   = k_uptime_get_32();
    uint8_t *s_exp = tx;            /* 诊断只在收发返回后复用 TX 来构造期望数据。 */

    /* 仅在收到错误确认后覆盖 TX 生成期望数据，不另占一份静态缓冲。 */
    for(i = 0; i <= count; ++i)
    {
        unsigned int tries = 0u;    /* 当前缺失确认已发起的恢复次数。 */
        int frame_ok       = 0;     /* 本帧最终是否拿到有效确认。 */

        for(;;)
        {
            int chk;                /* 从机应答的完整帧校验结果。 */
            uint32_t xfer_start_ms, xfer_start_cycles, xfer_us;

            /* 事务 i 返回的是请求 i-1 的确认。若 i 已被从机正确接收，
             * 直接再发 i 只能读到 i 的确认。先重放 i-1，重新装入要等的确认。 */
            if(tries)
            {
                k_msleep(gap_ms);

                /* 回放前一个非 DMA 请求，使下一次读回的 ACK 对应缺失序号。 */
                swap_frame(tx, SWAP_MASTER, sid, (uint16_t)(i - 1u));
                ++retries;
                ++attempts;
                ret = spi2swap_transfer(dev, &config, &ts, &rs, gpio_clock, dma_mode,
                                        (unsigned int)burst_gap_us, (unsigned int)burst_bytes);
                if(ret < 0)         /* 预备交换返回负错则结束本轮，不能将该次接收视为有效回包。 */
                {
                    break;
                }

                k_msleep(gap_ms);
            }

            if(block2)              /* 双帧模式用一个块构造两帧，单帧路径按原来的交换帧格式发送。 */
            {
                /* 两槽物理块需同时填好两个独立逻辑帧。 */
                swap_block_frame(tx, SWAP_MASTER, sid, (uint16_t)i);
            }
            else
            {
                swap_frame(tx, SWAP_MASTER, sid, (uint16_t)i);
            }

            /* 用宏而不是 sizeof(rx)：rx 是指针。 */
            memset(rx, 0xa5, wire_bytes);

            if(ready_mode)          /* READY 模式必须先等对端授权，其他模式直接进入传输。 */
            {
                uint32_t waited = 0u;

                /* 先等待授权再计入驱动尝试数，超时不产生本次时钟。 */
                ret = swap_ready_wait(&waited);

                /* 将本次等 READY 的微秒数加入整轮总等待，包括发生在发送前的背压。 */
                ready_total_us += waited;

                /* 本次等待长于已有峰值才更新 ready_max_us。 */
                if(waited > ready_max_us)
                {
                    ready_max_us = waited;
                }

                if(ret)             /* READY 失败时本笔不产生时钟，留给统一收尾处理故障。 */
                {
                    shell_error(
                        sh,
                        "SPI READY wait fail transfer=%u expected=%u ret=%d; NO clocks issued for this transfer",
                        i, (unsigned int)s_ready_expected, ret);
                    break;
                }

                /* 发时钟之前先把下一次期望电平翻转。 */
                swap_ready_consume();
            }
            else
            {
                /* 无 READY 模式也要登记使用史，拒绝以后悄悄切换授权语义。 */
                s_ready_legacy_used = true;
            }

            /* 只测驱动调用耗时，排除组帧、CRC 与串口输出。 记下本块调用驱动前的毫秒时间，供较长
             * 耗时或诊断输出使用。
             */
            xfer_start_ms     = k_uptime_get_32();

            /* 另取硬件周期起点，微秒耗时由周期差换算，避免受毫秒粒度限制。 */
            xfer_start_cycles = k_cycle_get_32();
            ++attempts;
            ret = spi2swap_transfer(dev, &config, &ts, &rs, gpio_clock, dma_mode, (unsigned int)burst_gap_us,
                                    (unsigned int)burst_bytes);

            /* 单次 CPU 周期差折算为微秒，便于观察小于一个系统 tick 的传输。 从周期差得到这一块的
             * 实际驱动耗时，单位微秒。
             */
            xfer_us = k_cyc_to_us_floor32(k_cycle_get_32() - xfer_start_cycles);

            /* 累加各块的驱动时间，与 READY 等待耗时分别统计。 */
            xfer_total_us += xfer_us;

            /* 此次交换耗时刷新最大值时登记峰值，累计时长已另行保存。 */
            if(xfer_us > xfer_max_us)
            {
                xfer_max_us = xfer_us;
            }

            /* 非 DMA 模式仅在前三帧的首次尝试打印耗时，重试和后续帧略过。 */
            if(!dma_mode && tries == 0u && i < 3u)
            {
                shell_print(sh, "SPI SWAP xfer=%u ms at transfer=%u",
                            (unsigned int)(k_uptime_get_32() - xfer_start_ms), i);
            }

            if(ret < 0)             /* 硬件交换返回负数时立即退出本帧尝试，不校验残留缓冲。 */
            {
                break;
            }

            chk = block2 ? swap_block_check(rx, SWAP_SLAVE) : swap_check(rx, SWAP_SLAVE);

            /* 帧校验须通过；首帧可接受流水线初态，其余还须匹配本次会话和上一帧的序号。 */
            if(chk == 0 && (!i || (swap_u16(rx + 2) == sid &&
                                   (block2 ? swap_block_sequence(rx) : swap_u16(rx + 4)) == (uint16_t)(i - 1))))
            {
                /* 通过本次所需的帧校验；首笔为流水历史，其余还要核对会话和前一序号。 */
                frame_ok = 1;
                break;
            }

            /* 第 0 帧发送本轮首个请求，收到的预装数据不属于本轮的确认。 */
            if(i == 0u && !dma_mode)
            {
                /* 仅非 DMA 同步首帧可忽略预装回复，DMA 仍须通过校验。 */
                break;
            }

            /* 检验失败时报告实际与期望的头字段，区分 CRC 损坏与正确帧的序号错位。 */
            {
                unsigned int d, ndiff = 0u, first = wire_bytes;

                if(block2)          /* 双帧模式按整块构造期望图样，供逐字节比对错误现场。 */
                {
                    swap_block_frame(s_exp, SWAP_SLAVE, i ? sid : 0u, (uint16_t)(i - 1));
                }
                else
                {
                    swap_frame(s_exp, SWAP_SLAVE, i ? sid : 0u, (uint16_t)(i - 1));
                }

                for(d = 0u; d < wire_bytes; ++d)
                {
                    /* 只统计与预期不同的字节，用位置和数量区分零散差错与整帧错位。 */
                    if(rx[d] != s_exp[d])
                    {
                        /* 遇到第一处差异才保存 first，后续差异只增加总数。 */
                        if(ndiff == 0u)
                        {
                            /* 第一个不符的字节用于和分析仪波形定位错位起点。 */
                            first = d;
                        }

                        ++ndiff;
                    }
                }
                shell_error(
                    sh,
                    "SPI SWAP bad transfer=%u chk=%d ack_sid=%u ack_seq=%u expected=%u ndiff=%u/%u first=%u", i,
                    chk, (unsigned int)swap_u16(rx + 2), (unsigned int)swap_u16(rx + 4),
                    (unsigned int)(uint16_t)(i - 1u), ndiff, wire_bytes, first);

                /* 首部包含魔数、会话及序号，方便确认预装是否对齐。 */
                shell_hexdump(sh, rx, 16);

                /* 尾部 16 字节，用于定位截断。 */
                shell_hexdump(sh, rx + wire_bytes - 16u, 16);

                /* 同一位置的应有内容，直接对照。 */
                shell_hexdump(sh, s_exp + wire_bytes - 16u, 16);
            }
            if(dma_mode)            /* DMA 诊断遇坏帧就直接报 -EIO 并停止，保留第一次差错现场。 */
            {
                ret = -EIO;
                break;              /* DMA 路径立即结束，保留最初的错误现场。 */
            }

            /* 阶段 4｜限制错帧恢复。坏确认进入有界恢复并保留错误统计；重复失步时退出，不能用下一帧覆盖这次错误。 */
            if(tries >= 2u)
            {
                shell_error(sh, "SPI SWAP invalid reply at transfer=%u after %u retries", i, tries);
                ret = -EIO;
                break;
            }

            ++tries;
        }

        if(ret < 0)                 /* 已存在传输错误时结束外层发送循环，避免继续时钟。 */
        {
            break;
        }

        if(i == 0u)                 /* 首次交换只填充应答流水线，不计入有效确认帧数。 */
        {
            /* 首帧之后还有数据且设有 gap_ms 时才休眠，末帧无需插入间隔。 */
            if(i < count && gap_ms)
            {
                k_msleep(gap_ms);
            }
            continue;
        }

        /* 在允许的尝试后仍未得到有效回包就终止，不能把这一帧计为成功。 */
        if(!frame_ok)
        {
            ret = -EIO;
            break;
        }

        ++good;                     /* 只统计真正对应本轮请求的有效确认。 */

        if(i < count && gap_ms)     /* 只有尚需发送下一帧且间隔非零时才睡眠，完成后立即收尾。 */
        {
            k_msleep(gap_ms);
        }
    }

    /* 阶段 5｜等待对端收尾。最后一个块也要等待对端下一次 READY，以发现重装失败。无 READY 的模式保留约定的间隔。 */
    if(ready_mode && !ret)
    {
        uint32_t waited = 0u;

        /* 末次只观察下一次授权，避免吞掉下一条命令需要的电平。 等从机交付 READY 才能尝试本块，
         * waited 接收本次等待微秒数。
         */
        ret = swap_ready_wait(&waited);

        /* 累计对端背压占用的时间，区分等待慢和总线交换慢。 */
        ready_total_us += waited;

        /* 收尾重新等待 READY 也纳入峰值统计，超过旧记录才更新。 */
        if(waited > ready_max_us)
        {
            ready_max_us = waited;
        }

        if(ret)                     /* 最后的 READY 重新授权失败时报告期望电平和错误码。 */
        {
            shell_error(sh, "SPI READY final rearm fail expected=%u ret=%d", (unsigned int)s_ready_expected, ret);
        }
    }

    /* 计划事务含一次流水填充，attempts 记录调用次数，即使提前退出也不会误报。 */
    elapsed_ms = k_uptime_get_32() - run_start_ms;
    shell_print(sh, "SPI SWAP total=%u ms target=%u planned=%u attempts=%u confirmed=%u retries=%u",
                (unsigned int)elapsed_ms, (unsigned int)count, (unsigned int)(count + 1u), attempts, good,
                retries);

    /* 阶段 6｜汇总吞吐并释放。区分尝试数、协议确认数和有效载荷，避免提前退出虚增吞吐；结束时解除唤醒锁并交回结果。 */
    if(dma_mode)
    {
        /* 按有效载荷字节计算吞吐，和含帧头尾的线速数据区分。 */
        shell_print(sh, "SPI SPEED v%u xfer_avg_us=%u xfer_max_us=%u confirmed_Bps=%u payload_Bps=%u",
                    block2 ? 10u : (ready_mode ? 9u : 5u),
                    attempts ? (unsigned int)(xfer_total_us / attempts) : 0u, (unsigned int)xfer_max_us,
                    elapsed_ms ? (unsigned int)((uint64_t)good * wire_bytes * 1000u / elapsed_ms) : 0u,
                    elapsed_ms ? (unsigned int)((uint64_t)good * payload_bytes * 1000u / elapsed_ms)
                               : 0u);
    }

    if(block2)                      /* 双帧块模式按物理块和逻辑帧分别报告已确认的数量。 */
    {
        shell_print(sh, "SPI10 RESULT sid=%u ack_blocks=%u ack_logical=%u tx_blocks=%u", sid, good, good * 2u,
                    attempts);
    }

    if(ready_mode)                  /* READY 模式额外报告等待总时长、最长等待及最后授权状态。 */
    {
        shell_print(sh, "SPI READY total_wait_us=%llu max_wait_us=%u pending_token=%u final_rearm=%s",
                    (unsigned long long)ready_total_us, (unsigned int)ready_max_us,
                    (unsigned int)s_ready_expected, ret ? "FAIL" : "OK");
    }

    if(ready_mode)                  /* 只有 READY 路径才输出中断唤醒和阻塞统计。 */
    {
        shell_print(sh, "SPI WAKE v9 irq=%u blocks=%u blocked_us=%llu", (unsigned int)s_ready_irq_count,
                    (unsigned int)s_ready_block_count, (unsigned long long)s_ready_block_us);
    }

    /* 可配对的单边沿样本分为阻塞至中断及中断至恢复两段，另报一直保持目标电平和无法匹配的次数。 */
    if(ready_mode)
    {
        shell_print(sh, "SPI9 A sid=%u n=%u pre_us=%llu pre_max=%u", sid, (unsigned int)s_ready_diag.n,
                    (unsigned long long)s_ready_diag.pre_us, (unsigned int)s_ready_diag.pre_max);
        shell_print(sh, "SPI9 B sid=%u n=%u post_us=%llu post_max=%u", sid, (unsigned int)s_ready_diag.n,
                    (unsigned long long)s_ready_diag.post_us, (unsigned int)s_ready_diag.post_max);
        shell_print(sh, "SPI9 E sid=%u held=%u unpaired=%u", sid, (unsigned int)s_ready_diag.held,
                    (unsigned int)s_ready_diag.unpaired);
    }

    /* 保留最后一帧的重新武装时间，便于随后再次执行命令。 */
    if(ready_mode)
    {
        /* 错误时锁存 READY 故障，同时恢复原引脚配置。 */
        ret = swap_ready_end(ret);
    }
    else if(gap_ms)                 /* 请求了非零帧间隔时在收尾保留这段等待时间。 */
    {
        k_msleep(gap_ms);
    }

    sys_wake_unlock(FULL_WAKE_LOCK);
    shell_print(sh, "SPI SWAP %s sid=%u good=%u/%u ret=%d", ret ? "FAIL" : "PASS", sid, good,
                (unsigned int)count, ret);
    return ret;
}

/**
 * @brief        以硬件 SPI2 主机执行非 DMA 的 V3 帧压测，可设硬件段间停顿。
 * @param  sh    [输入]有效 Shell 对象。
 * @param  argc  [输入]参数数量，最多 6 项（含命令名）。
 * @param  argv  [输入]参数数组，格式见 spi2swap_run。
 * @retval       0：确认全部通过；负数：参数、驱动或帧校验错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2swap, ...) 分派。
 */
static int shell_spi2swap(const struct shell *sh, size_t argc, char *argv[])
{
    /* 复用共用会话入口，由其持有唤醒锁。 普通硬件可按命令参数选择连续或分段收发。 */
    return spi2swap_run(sh, argc, argv, false, false, false, false);
}

/**
 * @brief        执行固定帧间隔的 256 字节硬件 DMA 压测。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]可选目标帧数、间隔毫秒、请求时钟 Hz。
 * @retval       0 全部确认，负值为参数、驱动或校验错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2swapdma, ...) 分派。
 */
static int shell_spi2swapdma(const struct shell *sh, size_t argc, char *argv[])
{
    /* 不采样 READY，最小帧间隔 10 ms，确认出错立即停止。
     * 专用 DMA、固定间隔，不启用 READY 和双帧。 */
    return spi2swap_run(sh, argc, argv, false, true, false, false);
}

/**
 * @brief        在每帧前等待 UMA503 的 READY 翻转后执行 DMA 压测。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]可选目标帧数、间隔毫秒、请求时钟 Hz。
 * @retval       0 全部确认，负值为模式、GPIO、超时、驱动或校验错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2swapready, ...) 分派。
 */
static int shell_spi2swapready(const struct shell *sh, size_t argc, char *argv[])
{
    /* 一次电平授权对应一帧 256 字节，末尾再等从机重新装载。
     * 每次 READY 推送一个 256 字节块，用 DMA 搬运。 */
    return spi2swap_run(sh, argc, argv, false, true, true, false);
}

/**
 * @brief        执行 100～400 kHz GPIO 主机诊断，复用原协议。
 * @param  sh    [输入]有效 Shell 对象。
 * @param  argc  [输入]参数数量，最多 4 项（含命令名）。
 * @param  argv  [输入]参数数组，格式见 spi2swap_run。
 * @retval       0：确认全部通过；负数：参数、驱动或帧校验错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2swapgpio, ...) 分派。
 */
static int shell_spi2swapgpio(const struct shell *sh, size_t argc, char *argv[])
{
    /* 接线沿用 SPI2，每帧结束后恢复硬件 SPI2 复用。 GPIO 低速时钟复用同一组压测帧及确认校验。 */
    return spi2swap_run(sh, argc, argv, true, false, false, false);
}

/**
 * @brief        在一次片选和 READY 授权内发送两个 V3 逻辑帧。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]可选目标块数、间隔毫秒、请求时钟 Hz。
 * @retval       0 全部目标块确认，负值为模式、超时、驱动或校验错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2swapblock2, ...) 分派。
 */
static int shell_spi2swapblock2(const struct shell *sh, size_t argc, char *argv[])
{
    /* 与对端的 512 字节固件配套，两个 256 字节槽都通过才确认一块。
     * 一次 READY、一次 DMA、一次片选，发送两个完整逻辑帧。 */
    return spi2swap_run(sh, argc, argv, false, true, true, true);
}

#include "spi_link_circular.h"    /* V11 双槽环形模式采用两块确认延迟，独立于前述单级流水。 */
#if IS_ENABLED(CONFIG_FILE_SYSTEM)

/* 在当前编译单元展开静态处理函数，命令表可直接保存 shell_spi2ram 的地址；map 中该函数归入 system_app_shell.c.obj。 */
#include "spi_link_file_host.h"
#ifdef SPI_LINK_FILE_BATCH
#include "spi_link_file_batch_host.h"
#endif
#ifdef SPI_LINK_BATCH_PROBE
#include "spi_link_batch_probe.h"
#endif
#include "spi_link_p4.h"    /* 诊断资源构建从这里接入板端录音上传状态机。 */
/* 仅离线 SHA 诊断构建引入验源和熵源命令。实际入口按下方 Shell 表注册。 */
#if P4_SHA_OFFLINE && !P4_READER
#include "p4_sha_shell.h"
#endif
#endif

/**
 * @brief        手动检查 SPI2 主机空闲配置，不产生数据事务。
 * @param  sh    [输入]有效 Shell 对象，用于输出诊断结果，不可为空。
 * @param  argc  [输入]命令参数数量，仅接受命令本身。
 * @param  argv  [输入]Shell 参数数组，本函数不读取其内容。
 * @retval       0：配置回读通过；-EINVAL：参数多余；-ENODEV：设备未绑定；其他负值来自驱动检查。
 * @note         先烧录并启动 UMA503 从机检查固件再执行；无需 READY，不证明收发成功。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2entry, ...) 分派。
 */
static int shell_spi2entry(const struct shell *sh, size_t argc, char *argv[])
{
    const struct device *dev;    /* dev：保存系统注册的 SPI2 设备，不创建新设备。 */
    int ret;                     /* ret：保存配置检查结果。 */

    /* 本命令不接受数据或循环次数，避免误认为连续传输入口。 */
    ARG_UNUSED(argv);

    if(argc != 1)                /* 自检命令只接受命令名，多余参数在触碰控制器前返回 -EINVAL。 */
    {
        return -EINVAL;
    }

    dev = device_get_binding(CONFIG_SPI_2_NAME);
    if(!dev)                     /* 设备模型找不到 SPI2 实例时返回 -ENODEV，不进入驱动自检。 */
    {
        return -ENODEV;
    }

    /* 唤醒锁覆盖寄存器配置与诊断，结束后仍恢复原电源管理策略。 */
    sys_wake_lock(FULL_WAKE_LOCK);
    ret = spi_acts_spi2_entry_check(dev);
    sys_wake_unlock(FULL_WAKE_LOCK);
    shell_print(sh, "SPI2 ENTRY ret=%d; configuration only, no transfer", ret);
    return ret;
}
#endif

/* 只为启用 SPI2 从机的固件编译测试命令。 */
#if defined(CONFIG_SPI_SLAVE) && IS_ENABLED(CONFIG_SPI_2)

/**
 * @brief                以Mode3从机同步执行旧固定图案收发并核对主机图案。
 * @param  sh            [输入] 有效Shell实例，用于打印及十六进制输出。
 * @param  send_pattern  [输入] true发送B0～BF，false发送16个零字节。
 * @retval               0：收到完整A0～AF；-ENODEV：未绑定SPI2；底层负值：传输失败；-EIO：字节不匹配。
 * @note                 使用栈上16字节收发空间，同步调用完成后才离开作用域；此旧诊断把 ATS 配为从机，持唤醒锁等待外部主机给时钟，收发超时由驱动返回。
 * @note                 阶段 1 准备旧版帧图案 → 2 同步收发固定帧 → 3 核查从机接收方向。
 */
static int spi2test_run(const struct shell *sh, bool send_pattern)
{
    /* config 规定从机 Mode 3、每字 8 位及默认时钟，供 spi2test 发起交换。 */
    static const struct spi_config config = {
        /* 固定配置对象供同步 SPI 请求使用。
         * 配置 SPI2 内部时钟；从机实际移位由外部时钟控制。 */
        .frequency = 2300000,

        /* 选择从机、CPOL=1、CPHA=1，即 SPI Mode 3。
         * 每个 SPI 数据字为 8 位。 */
        .operation = SPI_OP_MODE_SLAVE | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8),
    };

    /* dev：按板级名称取得 SPI2 设备实例。 */
    const struct device *dev = device_get_binding(CONFIG_SPI_2_NAME);

    /* tx 是待发送的 16 字节数据（初值全零），rx 单独接收从对端同时返回的字节。 */
    uint8_t tx[16]           = {0}, rx[16] = {0};

    /* tx_buf：描述单块发送缓冲区及其字节数。 */
    struct spi_buf tx_buf    = {.buf = tx, .len = sizeof(tx)};

    /* rx_buf：描述单块接收缓冲区及其字节数。 */
    struct spi_buf rx_buf    = {.buf = rx, .len = sizeof(rx)};

    /* tx_set：发送数据全部在一个连续内存段内。
     * 发送集合借用 tx_buf，交换时由驱动从 tx 取数。 */
    const struct spi_buf_set tx_set = {.buffers = &tx_buf,
                                       .count = 1};

    /* rx_set：接收缓冲只有一段，长度在 rx_buf.len 中给出。
     * 接收集合借用 rx_buf，每次交换把结果写回 rx。 */
    const struct spi_buf_set rx_set = {.buffers = &rx_buf,
                                       .count = 1};

    /* ret：保存底层传输返回值，非零或负值按调用接口判错。 */
    int ret;

    /* 阶段 1｜准备旧版帧图案。设备缺失直接返回 -ENODEV；发端按命令选择全零或 B0 至 BF，接收仍须符合主机 A0 至 AF 图案。 */
    if(!dev)                                      /* 设备未注册时提前退出，禁止解引用空设备指针。 */
    {
        /* 告知用户 SPI2 没有绑定到有效设备。 */
        shell_error(sh, "SPI_2 is unavailable");
        return -ENODEV;                           /* 返回设备不存在错误。 */
    }

    if(send_pattern)                              /* 旧版图案测试选择递增字节序列。 */
    {
        for(size_t i = 0; i < sizeof(tx); i++)    /* 逐字节填充固定长度的测试发送缓冲区。 */
        {
            tx[i] = 0xb0 + i;                     /* 构造 B0、B1、…、BF 的固定图案。 */
        }
    }

    /* 阶段 2｜同步收发固定帧。持 FULL_WAKE_LOCK 调用 spi_transceive，完成或失败都先解锁。驱动负值直接传回 Shell。
     * 提示单次测试的发送图案和等待时限。
     * 根据参数选择图案说明文本。 */
    shell_print(sh, "SPI2 diag-v2 Mode 3 TX=%s waiting for UMA503 (1 second)",
        send_pattern ? "B0..BF" : "16x00");
    sys_wake_lock(FULL_WAKE_LOCK);                /* 锁定完整唤醒状态，覆盖整个测试过程。 */

    /* 预装从机发送数据，并等待主机时钟完成同步收发。 */
    ret = spi_transceive(dev, &config, &tx_set, &rx_set);
    sys_wake_unlock(FULL_WAKE_LOCK);              /* 成对释放本次测试持有的唤醒锁。 */

    if(ret < 0)                                   /* 底层同步传输失败时不继续按有效帧处理。 */
    {
        /* 输出具体驱动错误码，便于区分超时与设备错误。 */
        shell_error(sh, "SPI2 transfer failed: %d", ret);
        return ret;                               /* 将底层错误返回调用者。 */
    }

    /* 阶段 3｜核查从机接收方向。逐字节验证 MOSI 送达的 16 字节，首个不符返回 -EIO；成功只代表此端已收到约定图案。 */
    shell_hexdump(sh, rx, sizeof(rx));            /* 打印完整接收帧，定位字节错位或数据损坏。 */
    for(size_t i = 0; i < sizeof(rx); i++)        /* 逐字节检查旧版主机发送的固定图案。 */
    {
        if(rx[i] != 0xa0 + i)                     /* 旧版配套主机应发送 A0～AF。 */
        {
            /* 输出第一个不匹配字节的位置。 */
            shell_error(sh, "SPI2 mismatch at byte %u", (unsigned int)i);
            return -EIO;                          /* 以 I/O 错误表示数据检查失败。 */
        }
    }

    /* 固定图案逐字节核对成功。 */
    shell_print(sh, "SPI2 PASS: received A0..AF");
    return 0;                                     /* 当前函数或检查路径成功完成。 */
}

/**
 * @brief        执行16字节全零发送的旧版SPI2单帧测试。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       0：固定图案核对成功；-ENODEV：无SPI2设备；驱动负错误或-EIO：收发失败。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2test0, ...) 分派。
 */
static int shell_spi2test0(const struct shell *sh, size_t argc, char *argv[])
{
    /* argc/argv未使用；同步占用Shell线程，旧主机应发送A0～AF。 */
    return spi2test_run(sh, false);    /* 复用单次收发函数，选择全零发送图案。 */
}

/**
 * @brief        执行B0～BF发送的旧版SPI2单帧测试。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       0：固定图案核对成功；-ENODEV：无设备；其他负值：传输或图案错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2test1, ...) 分派。
 */
static int shell_spi2test1(const struct shell *sh, size_t argc, char *argv[])
{
    /* argc/argv未使用；只能配合旧固定图案主机。 */
    return spi2test_run(sh, true);    /* 复用单次收发函数，选择 B0～BF 图案。 */
}

/**
 * @brief        执行SPI2从机连续帧测试并重复发送最终统计。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       0：本地完成目标帧、无坏帧/缺口/IO错误且至少一次END发送成功；-EINVAL：参数错误；-ENODEV：无设备；-EIO：测试判据失败。
 * @note         argv[1]可选十进制帧数1～1000，默认 100。该旧命令使用 ATS 从机方式同步等待外部主机时钟，持唤醒锁直至测试结束；PASS 反映本地接收结果。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2stress, ...) 分派。
 * @note         阶段 1 检查帧数与设备 → 2 交换并核对 DATA 帧 → 3 重发最终统计 → 4 解除唤醒并判定。
 * @note         SRAM已接近容量上限，连续测试在Shell线程中有界运行，不再创建额外任务和栈。
 */
static int shell_spi2stress(const struct shell *sh, size_t argc, char *argv[])
{
    static uint16_t session;             /* session：跨多次 Shell 命令保留递增会话编号。 */

    /* config 保存压力命令使用的 SPI 从机配置，供连续事务复用。 */
    static const struct spi_config config = {
        /* 固定配置对象供同步 SPI 请求使用。 */
        .frequency = 2300000,            /* 配置 SPI2 内部时钟；从机实际移位由外部时钟控制。 */

        /* 选择从机、CPOL=1、CPHA=1，即 SPI Mode 3。
         * 每个 SPI 数据字为 8 位。 */
        .operation = SPI_OP_MODE_SLAVE | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8),
    };

    /* dev：按板级名称取得 SPI2 设备实例。 */
    const struct device *dev = device_get_binding(CONFIG_SPI_2_NAME);
    unsigned long requested  = 100;      /* requested：未提供数量参数时默认测试 100 帧。 */
    char *end;                           /* end：保存十进制转换结束位置，用于拒绝尾随非法字符。 */

    /* tx 存放本次发出的压力帧，rx 接收对端同时返回的帧，两者均为 LINK_FRAME_SIZE。 */
    uint8_t tx[LINK_FRAME_SIZE], rx[LINK_FRAME_SIZE];

    /* tx_buf：描述单块发送缓冲区及其字节数。 */
    struct spi_buf tx_buf = {.buf = tx, .len = sizeof(tx)};

    /* rx_buf：描述单块接收缓冲区及其字节数。 */
    struct spi_buf rx_buf = {.buf = rx, .len = sizeof(rx)};

    /* tx_set：这一帧只含一个发送描述符。
     * 发送集合指向当前帧的 tx_buf，期望从机从该段取数。 */
    const struct spi_buf_set tx_set = {.buffers = &tx_buf,
                                       .count = 1};

    /* rx_set：这一帧只提供一个接收描述符。
     * 接收集合指向 rx_buf，驱动把收到的帧写回 rx。 */
    const struct spi_buf_set rx_set = {.buffers = &rx_buf,
                                       .count = 1};

    /* completed 统计完成数，bad 统计坏帧，gaps 统计序号缺口，io_errors 统计传输错误，
     * tail_ok 计数有效 END。
     */
    unsigned int completed = 0, bad = 0, gaps = 0, io_errors = 0, tail_ok = 0;
    uint16_t previous      = 0;          /* previous：记录上一个有效主机帧的序号。 */
    bool have_previous     = false;      /* have_previous：首帧没有比较基准，首次有效接收后置位。 */
    int ret                = 0;          /* ret：保存底层传输返回值，非零或负值按调用接口判错。 */

    /* 阶段 1｜检查帧数与设备。次数限制为 LINK_MAX_FRAMES，绑定失败不进入事务；选择非零 session 避免与预装数据混淆。 */
    if(argc > 2)                         /* 命令最多接受一个可选的帧数参数。 */
    {
        /* 提示正确命令格式。 */
        shell_error(sh, "usage: app spi2stress [1..1000] (default 100)");
        return -EINVAL;                  /* 参数或缓冲区格式不满足要求，拒绝执行。 */
    }

    if(argc == 2)                        /* 用户提供了自定义帧数。 */
    {
        /* 按十进制解析帧数并保留结束指针。 */
        requested = strtoul(argv[1], &end, 10);

        /* 拒绝空串、非法尾字符及超出 1～1000 的数量。 */
        if(!argv[1][0] || *end || requested < 1 || requested > LINK_MAX_FRAMES)
        {
            /* 告知有效测试帧数范围。 */
            shell_error(sh, "count must be 1..1000");
            return -EINVAL;              /* 参数或缓冲区格式不满足要求，拒绝执行。 */
        }
    }

    if(!dev)                             /* 绑定不到 SPI2 时返回 -ENODEV，不开始压力传输。 */
    {
        return -ENODEV;
    }

    /* 压力会话号若回绕为零就跳到下一个非零号，避免与初始化状态混淆。 */
    if(++session == 0)
    {
        ++session;                       /* 递增会话并跳过保留编号 0。 */
    }

    /* 输出本轮会话编号和目标帧数。
     * 打印本端版本及要求的配套主机协议。 */
    shell_print(sh,
        "SPI STRESS v7 start session=%u target=%u; UMA503 must run stress-v6",
        (unsigned int)session, (unsigned int)requested);

    /* 阶段 2｜交换并核对 DATA 帧。spi_transceive 同时上报此前统计并读本帧，link_check 校验内容，序号差区分重复、倒退和缺帧。驱动出错终止 DATA 循环。 */
    sys_wake_lock(FULL_WAKE_LOCK);       /* 锁定完整唤醒状态，覆盖整个测试过程。 */

    /* 执行用户请求数量的 DATA 传输。 */
    for(unsigned int i = 0; i < requested; ++i)
    {
        /* 构造带本地会话和从机序号的 DATA 帧。
         * 携带截至上一帧的接收错误、目标数量和序号缺口。 */
        link_frame(tx, LINK_SLAVE_MAGIC, LINK_DATA, session,
                   (uint16_t)i,
                   (uint16_t)bad, (uint16_t)requested,
                   (uint16_t)gaps);
        memset(rx, 0xa5, sizeof(rx));    /* 先填入 A5，便于发现接收缓冲区未被有效写入。 */

        /* 预装从机发送数据，并等待主机时钟完成同步收发。 */
        ret = spi_transceive(dev, &config, &tx_set, &rx_set);
        if(ret < 0)                      /* 底层同步传输失败时不继续按有效帧处理。 */
        {
            ++io_errors;                 /* 累计底层传输失败次数。 */

            /* 记录失败发生的帧号和驱动返回码。 */
            shell_error(sh, "SPI STRESS IO_ERROR frame=%u ret=%d", i, ret);
            break;                       /* 结束当前循环或消息分支，不继续处理后续项。 */
        }

        ++completed;                     /* 仅在底层传输成功后增加完成数量。 */

        /* 主机帧的从机目标数和缺口字段必须为 0。
         * 校验主机帧 CRC、方向、测试数据及 DATA 类型。
         * 主机帧的会话和从机错误字段必须为 0。 */
        if(link_check(rx, LINK_MASTER_MAGIC) ||
           rx[1] != LINK_DATA ||
           link_u16(rx + 2) || link_u16(rx + 6) ||
           link_u16(rx + 8) || link_u16(rx + 10))
        {
            ++bad;                       /* 累计本地接收到的错误帧。 */

            if(bad <= 3)                 /* 限制坏帧详情输出，避免持续错误刷屏。 */
            {
                /* 指出当前坏帧位置，随后输出原始字节。 */
                shell_error(sh, "SPI STRESS BAD_RX frame=%u", i);

                /* 打印完整接收帧，定位字节错位或数据损坏。 */
                shell_hexdump(sh, rx, sizeof(rx));
            }
        }
        else                             /* 进入另一处理分支。 */
        {
            /* 读取当前有效帧的 16 位序号。 */
            uint16_t seq = link_u16(rx + 4);

            if(have_previous)            /* 已有有效前帧时才检查序号差值。 */
            {
                /* 按 16 位差值计算，允许主机序号从 FFFF 回绕到 0000。 */
                uint16_t delta = (uint16_t)(seq - previous);

                /* 差值为零表示重复；过大的反向差值按倒序处理。 */
                if(delta == 0 || delta >= 0x8000u)
                {
                    ++bad;               /* 重复或倒序的主机序号也计为坏帧。 */
                }
                else if(delta > 1)       /* 正向差值大于 1，说明中间未收到部分主机序号。 */
                {
                    /* 把本次序号缺口累加到统计值。 */
                    unsigned int total = gaps + delta - 1u;

                    /* 缺口字段只有 16 位，采用饱和计数避免回绕。 */
                    gaps = total > 65535u ? 65535u : total;
                }
            }

            previous      = seq;         /* 保存当前序号作为下一帧比较基准。 */
            have_previous = true;        /* 从此以后启用相邻有效帧序号检查。 */
        }

        if(completed % 25 == 0)          /* 每累计 25 帧打印一次进度。 */
        {
            /* 输出完成数、目标数、坏帧数及主机序号缺口。
             * 输出从机当前完成数量和错误概况。 */
            shell_print(sh, "SPI STRESS progress %u/%u bad=%u master_gap=%u",
                completed, (unsigned int)requested, bad, gaps);
        }

        /* 请求休眠 2 ms 后准备下一帧；UMA 主机当前每轮休眠 1 tick，约 5 ms，实际间隔还含传输和调度。 */
        k_msleep(2);
    }

    /* 阶段 3｜重发最终统计。LINK_END 携带完成数和错误数，有限次数重复发送以便主机读回；本地验收还要求至少一笔 END 成功。
     * 最后一个 DATA 已校验，构造包含最终计数的 END。
     * END 同时上报数据错误、传输错误和序号缺口。 */
    link_frame(tx, LINK_SLAVE_MAGIC, LINK_END, session,
               (uint16_t)completed,
               (uint16_t)(bad + io_errors), (uint16_t)requested,
               (uint16_t)gaps);

    /* 最多重复发送 3 个 END，提高结束汇总被接收的机会。 */
    for(unsigned int i = 0; i < 3; ++i)
    {
        /* 预装从机发送数据，并等待主机时钟完成同步收发。 */
        ret = spi_transceive(dev, &config, &tx_set, &rx_set);

        /* 任一同步 SPI 交换失败都中止本轮，不继续使用未更新的 RX 数据。 */
        if(ret < 0)
        {
            break;
        }

        ++tail_ok;                       /* 记录已完成的 END 发送次数。 */

        /* 请求休眠 2 ms 后准备下一帧；UMA 主机当前每轮休眠 1 tick，约 5 ms，实际间隔还含传输和调度。 */
        k_msleep(2);
    }

    /* 阶段 4｜解除唤醒并判定。释放 FULL_WAKE_LOCK 后汇报。请求帧未收齐或出现序号、内容、总线错误时返回 -EIO，远端仍需独立验证 MISO。 */
    sys_wake_unlock(FULL_WAKE_LOCK);     /* 成对释放本次测试持有的唤醒锁。 */

    /* 输出本地最终统计；对端仍需独立给出 PASS。
     * 输出当前会话编号。
     * 全部目标帧完成、各错误为零且 END 发出，才判本地 PASS。
     * 输出有效帧、目标数和各类错误及结束发送统计。 */
    shell_print(sh,
        "SPI STRESS DONE session=%u local=%s good=%u/%u bad=%u master_gap=%u io=%u end_sent=%u",
        (unsigned int)session,
        completed == requested && !bad && !gaps && !io_errors && tail_ok
            ? "PASS"
            : "FAIL",
        completed - bad, (unsigned int)requested, bad, gaps, io_errors,
        tail_ok);

    /* 本地PASS只核实MOSI接收；UMA503的最终DONE还需核实全部MISO数据及从机统计。
     * 将本地测试判定作为 Shell 命令返回值。 */
    return completed == requested && !bad && !gaps && !io_errors && tail_ok ? 0 : -EIO;
}

#endif    /* 结束当前条件编译分支。 */

/**
 * @brief         把数值键事件送入系统输入事件流程。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0；未将事件投递状态返回。
 * @note          由 system_app_shell.c 的 SHELL_CMD(input, ...) 分派。
 */
static int shell_input_key_event(const struct shell *shell, size_t argc, char *argv[])
{
    /* argv[1]存在时按基数0解析事件值；argc/shell未使用，依赖Shell提供安全的参数数组。
     * 首个参数指针存在时才解析，但原实现没有先检查argc。 */
    if(argv[1] != NULL)
    {
        uint32_t key_event;                   /* 保存用户输入的按键事件位编码。 */

        /* 按0基数自动识别十进制或前缀进制，未检查转换错误。 */
        key_event = strtoul(argv[1], (char **)NULL, 0);
        sys_event_report_input(key_event);    /* 把事件交给系统输入分发流程。 */
    }

    return 0;
}
#ifdef CONFIG_MONKEY_TEST

/**
 * @brief         启动或停止随机按键测试。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0。
 * @note          由 system_app_shell.c 的 SHELL_CMD(monkey, ...) 分派。
 */
static int shell_monkey_event(const struct shell *shell, size_t argc, char *argv[])
{
    /* argv[1]须存在，start可带argv[2]数值参数，未给时使用100；使用输入长度前缀比较，不严格验证完整单词。
     * 按用户输入长度做前缀匹配，空串/短前缀也可能匹配。
     * len 由首个参数长度得到，供逐字符解析此命令的输入。 */
    int len = strlen(argv[1]);

    /* 按输入长度比较start前缀，符合时启动随机测试。 */
    if(!strncmp(argv[1], "start", len))
    {
        if(argv[2] != NULL)                    /* 第二参数存在时采用用户提供的测试配置值。 */
        {
            /* 解析配置数值后交给随机测试模块。 */
            system_monkey_test_start(strtoul(argv[2], (char **)NULL, 0));
        }
        else
        {
            system_monkey_test_start(100);     /* 未给配置时使用原默认值100。 */
        }
    }
    else if(!strncmp(argv[1], "stop", len))    /* 按输入长度匹配stop前缀。 */
    {
        system_monkey_test_stop();             /* 停止随机按键测试。 */
    }

    return 0;
}
#endif

/**
 * @brief         写入属性配置并尝试刷新持久存储。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0，即使property_set失败也不返回错误。
 * @note          原参数数量判断存在疑点：argc<2仍引用argv[1]，否则引用argv[2]；本次仅记录，不修正。
 * @note          由 system_app_shell.c 的 SHELL_CMD(set_config, ...) 分派。
 */
static int shell_set_config(const struct shell *shell, size_t argc, char *argv[])
{
#ifdef CONFIG_PROPERTY
    int ret = 0;                 /* ret：保存属性操作的局部结果；函数末尾仍固定返回0。 */

    /* 少于两个参数项仍引用 argv[1]，另一分支还读取 argv[2]；当前分支没有完整保护这些索引。 */
    if(argc < 2)
    {
        /* 原少参数分支以0长度写属性；argv[1]安全性未充分检查。 */
        ret = property_set(argv[1], argv[1], 0);
    }
    else
    {
        /* 以第二参数长度写属性值，不包含终止符。 */
        ret = property_set(argv[1], argv[2], strlen(argv[2]));
    }

    if(ret < 0)                  /* 属性写入返回负错误时不执行刷新。 */
    {
        ret = -1;                /* 本地归一错误值，但未传回Shell调用者。 */
    }
    else
    {
        property_flush(NULL);    /* 成功后请求刷新属性存储。 */
    }
#endif

    /* 输出原有配置操作日志；该日志不保证属性写入成功。 */
    SYS_LOG_INF("set config %s : %s ok\n", argv[1], argv[2]);
    return 0;
}

/**
 * @brief         输出蓝牙管理器诊断信息。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0。
 * @note          仅CONFIG_BT_MANAGER分支执行输出；参数均未参与处理。
 * @note          由 system_app_shell.c 的 SHELL_CMD(btinfo, ...) 分派。
 */
static int shell_dump_bt_info(const struct shell *shell, size_t argc, char *argv[])
{
    /* 编入 CONFIG_BT_MANAGER 时由管理器打印自身状态；关闭该选项时命令直接报告完成。 */
#ifdef CONFIG_BT_MANAGER
    bt_manager_dump_info();    /* 由蓝牙管理模块输出当前诊断状态。 */
#endif

    return 0;
}

#ifdef CONFIG_RECORD_APP

    /**
     * @brief                  声明录音模块采样率设置入口。
     * @param  sample_rate_kh  [输入] 采样率，按原接口以kHz编码，范围由录音模块限定。
     * @retval                 无。
     */
    extern void recorder_sample_rate_set(uint8_t sample_rate_kh);

/**
 * @brief         根据字符串参数设置录音采样率。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0。
 */
static int shell_set_record_sample_rate(const struct shell *shell, size_t argc, char *argv[])
{
    /* 仅CONFIG_RECORD_APP分支编译；atoi结果传入uint8_t采样率接口，未做范围校验。
     * 首个参数指针存在时才解析，但原实现没有先检查argc。 */
    if(argv[1] != NULL)
    {
        /* 将字符串转换结果传给kHz编码接口，未验证合法范围。 */
        recorder_sample_rate_set(atoi(argv[1]));
    }

    return 0;
}
#endif

#ifdef CONFIG_UI_MANAGER

/**
 * @brief         打印应用UI栈信息。
 * @param  shell  [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc   [输入] 命令参数个数，包含当前命令名。
 * @param  argv   [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval        固定0。
 * @note          由 system_app_shell.c 的 SHELL_CMD(uistack, ...) 分派。
 */
static int shell_dump_uistack(const struct shell *shell, size_t argc, char *argv[])
{
    /* 仅CONFIG_UI_MANAGER分支编译，命令参数未使用。 */
    app_ui_stack_dump();    /* 输出当前UI栈以定位页面导航状态。 */
    return 0;
}
#endif    /* 仅配置界面管理器时编译其 Shell 回调。 */

#ifdef CONFIG_UART_2
/**
 * @brief       检查接收尾部16字节中是否存在连续OK字符。
 * @param  buf  [输入] 非空可读接收区，至少len字节，不要求零结尾。
 * @param  len  [输入] 已接收字节数，须非负。
 * @retval      1：找到连续OK；0：未找到。
 * @note        函数功能：扫描已收到的 RX 字节，判断模组是否已经把最终结果码送完了
执行流程：
1. 只看缓冲区最后16个字节，假定最终结果码靠近尾部；并不保证完整语法识别
2. 找连续的 "OK" 两字符，找到即认为本条指令应答结束
说明：不能用"末尾是换行就收尾"来判，因为模组应答以 "\r\nOK\r\n" 开头，
"\r\n" 末尾就是换行，那样会在 "OK" 还没到时提前退出
返回：1 = 已收到 OK，0 = 还没
 * @note        UART2 用于外接 4G 模组（UMA503-V7）的 AT 指令口。
本段提供一个 shell 命令，做最小收发验证。
 */
static int at2_rx_has_ok(const unsigned char *buf, int len)
{

    int i;                             /* i 是串口缓冲的扫描位置，用于在有效长度内搜索结束标志。 */

    /* from：只扫描末尾最多16字节，短缓冲从0开始。 */
    int from = (len > 16) ? (len - 16) : 0;

    for(i = from; i + 1 < len; i++)    /* 每次保证还剩两个字节再检查OK。 */
    {
        /* 检测连续O、K，不验证前后CR/LF。 */
        if(buf[i] == 'O' && buf[i + 1] == 'K')
        {
            return 1;                  /* 本函数满足命中或容量上限判据，返回其约定的1。 */
        }
    }
    return 0;
}

/**
 * @brief       从接收区末尾向前搜索区分大小写的关键字。
 * @param  buf  [输入] 非空可读接收区，至少len字节。
 * @param  len  [输入] 有效接收长度，单位字节，非负。
 * @param  tok  [输入] 非空、零结尾的可读关键字字符串。
 * @retval      0：找到；-1：关键字空、接收长度不足或未找到。
 * @note        函数功能：在已收到的数据里查找任意关键字（区分大小写）
执行流程：
1. 算出关键字长度，确定倒扫的最靠右起点
2. 每个起点逐字符比对，全中即认为命中
说明：at2_rx_has_ok 只会找 "OK"，这里要认 "CONNECT"、"+HTTPGET:"
这类更长的标记，所以单独做一个通用版
返回：0 = 找到了，-1 = 没有
 */
static int at2_rx_has_tok(const unsigned char *buf, int len, const char *tok)
{
    /* 按字节比较，不依赖buf零终止，也不解析响应行边界。 */
    int toklen = (int)strlen(tok);     /* toklen：计算关键字字节数，不包括零终止。 */
    int pos;                           /* pos：关键字候选起点，从最右可匹配位置向前移动。 */

    if(toklen <= 0 || len < toklen)    /* 空关键字或缓冲过短时不尝试比较。 */
    {
        return -1;
    }

    /* 从最后可能起点倒序搜索，不访问有效长度之外。 */
    for(pos = len - toklen; pos >= 0; pos--)
    {
        int k;
        int hit = 1;                   /* 该候选起点先假设匹配，遇首个不同字节即清零。 */

        for(k = 0; k < toklen; k++)    /* 检查关键字每个字节，全部相等才命中。 */
        {
            /* 当前字节不同，拒绝该候选起点。 */
            if(buf[pos + k] != (unsigned char)tok[k])
            {
                hit = 0;               /* 标记本候选不匹配。 */
                break;
            }
        }

        if(hit)                        /* 所有字节均一致，结束搜索。 */
        {
            return 0;
        }
    }

    return -1;
}

/**
 * @brief        在给定毫秒窗口中把UART FIFO数据追加到接收缓冲。
 * @param  dev   [输入] 已初始化的UART设备对象，不可为空。
 * @param  rx    [输出] 可写接收缓冲，容量至少cap字节，不在此补零终止。
 * @param  cap   [输入] 缓冲容量，单位字节，至少3。
 * @param  lenp  [输入输出] 非空可写长度对象，初值范围0～cap-2，追加后更新。
 * @param  tok   [输入] 可选零结尾关键字；为空时只收满窗口。
 * @param  ms    [输入] 等待窗口，单位毫秒，须在有符号差值安全范围内。
 * @retval       0：检测到关键字；1：缓冲达到保留2字节后的上限；-1：窗口结束且未检测到关键字。
 * @note         读取采用RX就绪/FIFO接口；空闲忙等100微秒，不主动让出线程；tok为空时正常窗口结束也返回-1。
 * @note         阶段 1 检查接收窗口 → 2 收取字节并匹配标记 → 3 结算窗口结果。
 * @note         函数功能：把 UART2 上收到的字节持续攒进 rx，直到出现关键字、缓冲满或超时
执行流程：
1. 记下起点毫秒数
2. 每轮先看 FIFO 有没有数据，有就一次读走追加到 *lenp
3. 没数据时按序判断：关键字出现没 / 缓冲满没 / 空转 100us 再轮询
4. 出循环后再复核一次关键字，防止最后一刻才到
参数：tok 传 NULL 表示不等关键字，纯收一个窗口
返回：0 = 关键字已出现，1 = 缓冲满，-1 = 超时
 */
static int at2_pump(const struct device *dev, unsigned char *rx, int cap, int *lenp, const char *tok, int ms)
{
    unsigned int start = k_uptime_get_32();    /* start：记录开机毫秒计数作为超时基准。 */

    /* 阶段 1｜检查接收窗口。按毫秒差持续采集，直到窗口到期；调用者须限制ms范围。 */
    while((int)(k_uptime_get_32() - start) < ms)
    {
        /*
         * 缓冲留两个字节余量就提前退出，别再进 FIFO 读。
         * 否则读满后 cap - *lenp - 1 变成 0，uart_fifo_read 读 0 字节，
         * 一路空转到超时，显示 TIMEOUT 其实是已经收满了。
         */
        if(*lenp >= cap - 2)                   /* 保留两字节空间，避免后续零长度FIFO读空转。 */
        {
            return 1;                          /* 本函数满足命中或容量上限判据，返回其约定的1。 */
        }

        /* 阶段 2｜收取字节并匹配标记。按 FIFO 的可读状态追加字节，空闲时从已有数据匹配目标；持续占满缓冲会提前结束。 */
        if(uart_irq_rx_ready(dev))             /* 仅在硬件报告RX可读时从FIFO批量取字节。 */
        {
            /* 将可用FIFO字节追加到尾部，最多写剩余容量减2。 */
            int n = uart_fifo_read(dev, &rx[*lenp], cap - *lenp - 2);
            if(n > 0)                          /* 实际读到正数字节才推进有效长度。 */
            {
                *lenp += n;                    /* 累计接收区已填充字节数。 */
            }
        }
        else
        {
            /* 指定关键字且已收数据时检查是否满足提前结束条件。 */
            if(tok && *lenp > 0 && at2_rx_has_tok(rx, *lenp, tok) == 0)
            {
                return 0;
            }

            /* 空闲时忙等100微秒，避免无间隔读取状态；不等同于线程休眠。 */
            k_busy_wait(100);
        }
    }

    /* 阶段 3｜结算窗口结果。对最后一次读入的数据再检查目标，未命中时向上层报告本轮未找到。 指定
     * 关键字且已收数据时检查是否满足提前结束条件。
     */
    if(tok && *lenp > 0 && at2_rx_has_tok(rx, *lenp, tok) == 0)
    {
        return 0;
    }

    return -1;
}

/**
 * @brief        把Shell参数拼为AT命令并轮询收取UART2应答。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       -1：UART2绑定失败；0：显示用法或完成收发，不代表模组命令成功。
 * @note         argv[1..]为空格拼接，#替换为?；静态缓冲不可并发复用，最长等待500 ms，OK匹配只是连续字符检测。
 * @note         由 system_app_shell.c 的 SHELL_CMD(at2tx, ...) 分派。
 * @note         阶段 1 丢弃旧接收数据 → 2 拼接并发送 AT 命令 → 3 等待串口应答 → 4 展示接收现场。
 * @note         函数功能：把 shell 输入的任意字符串发给 UART2，并把模组回复原样打印出来
执行流程：
1. 取 UART_2 设备句柄，失败直接报错返回
2. 发送前先清掉 RX FIFO 里可能残留的旧字节，避免把上一条指令的尾巴算进来
3. 把 argv 用空格拼成一条命令，末尾补 '\r'，逐字节 uart_poll_out 送出
4. 开 500ms 接收窗口：轮询 uart_irq_rx_ready，有数据就 fifo_read 下来
不用 uart_poll_in，acts 驱动里它是死等，无数据会把 shell 线程卡住
5. 按 hex + ASCII 双列打印每个字节，模组回显和 OK / ERROR 都能看全
用途：接上 UMA503-V7 之后直接敲 app at2tx AT / AT+CSQ / AT+CGATT? 等真指令
注意：本轮不做内部回环，也不假设 53/54 短接，是专门对模组的透传口
 */
static int shell_at2tx(const struct shell *sh, size_t argc, char *argv[])
{
    const struct device *dev;            /* dev：保存UART2设备对象，绑定失败则不可继续操作。 */
    static unsigned char txbuf[200];     /* txbuf：命令拼接空间，静态生命周期但不支持同命令并发。 */
    static unsigned char rxbuf[512];     /* rxbuf：单次AT应答缓冲，不动态分配。 */
    int txlen = 0;                       /* txlen：当前拼接的发送字节数，从空命令开始。 */
    int rxlen = 0;                       /* rxlen：当前有效接收字节数，初始为空。 */

    /* i 遍历 Shell 给出的 AT 命令文本，为 UART 发送重建各字符。 */
    int i;
    unsigned int start;                  /* start：保存500 ms窗口起始毫秒计数。 */

    dev = device_get_binding("UART_2");
    if(!dev)                             /* UART2未注册或不可用时终止命令。 */
    {
        shell_error(sh, "device UART_2 not found");
        return -1;
    }

    if(argc < 2)                         /* 缺少 AT 命令文本时只显示用法，不向模块发送命令。 */
    {
        shell_print(sh, "usage: app at2tx <at-command>   e.g. app at2tx AT+CSQ");
        shell_print(sh, "       shell 会把 '?' 当通配符吃掉，查询命令改用 '#' 代写：");
        shell_print(sh, "       app at2tx AT+CPIN#   ->  实际发送 AT+CPIN?");
        return 0;
    }

    /* 阶段 1｜丢弃旧接收数据。先清上次命令的接收尾部，降低旧 OK 被本次误认的可能；UART2 只传输本次准备的文本。
     * 丢弃FIFO里本次命令之前残留的应答。 */
    (void)uart_fifo_read(dev, rxbuf, sizeof(rxbuf));
    (void)uart_err_check(dev);           /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */

    /* 阶段 2｜拼接并发送 AT 命令。argv 之间补空格，把查询占位符还原，最后补 CR。按 txbuf 容量裁止，uart_poll_out 将字节逐个送到模组。 */
    for(i = 1; i < argc; i++)            /* 逐项拼接命令参数，参数之间补一个空格。 */
    {
        int n = strlen(argv[i]);         /* 取得当前参数的字节长度，用于容量检查。 */

        if(i > 1)                        /* 后续参数前插入空格，第一个参数不加前导空格。 */
        {
            /* 剩余空间不足以追加分隔符及命令终止时停止拼接。 */
            if(txlen >= (int)sizeof(txbuf) - 2)
            {
                break;
            }

            txbuf[txlen++] = ' ';        /* 追加参数分隔空格并增加发送长度。 */
        }

        /* 当前参数放不下则停止，保留回车所需空间。 */
        if(txlen + n >= (int)sizeof(txbuf) - 2)
        {
            break;
        }

        /* 按长度复制参数，不复制其零终止符。 */
        memcpy(&txbuf[txlen], argv[i], n);

        /*
         * Zephyr shell 把 '?' 当 glob 通配符吞掉（引号也拦不住），
         * AT 查询命令一律改用 '#' 代写，这里转回 '?' 再发给模组。
         */
        {
            int j;                       /* 数字字段扫描位置或替换字符索引。 */

            for(j = 0; j < n; j++)       /* 只扫描刚复制的当前参数。 */
            {
                /* 找到Shell问号代写字符。 */
                if(txbuf[txlen + j] == '#')
                {
                    /* 恢复模组AT查询需要的问号。 */
                    txbuf[txlen + j] = '?';
                }
            }
        }
        txlen += n;                      /* 将本参数字节数计入待发送总长。 */
    }
    txbuf[txlen++] = '\r';               /* 附加AT命令结束回车，并计入发送长度。 */

    /* 打印即将发出的命令长度。 */
    shell_print(sh, "TX %d byte(s) -> UART2", txlen);
    for(i = 0; i < txlen; i++)
    {
        uart_poll_out(dev, txbuf[i]);    /* 同步交给UART驱动发送当前命令字节。 */
    }

    /* 阶段 3｜等待串口应答。500 毫秒内反复读硬件 FIFO，识别 OK 可以提前退出。超时仍保留本次实际收到的字节供定位。 */
    rxlen = 0;                           /* 开始新接收阶段，旧缓冲内容不再计为有效。 */
    start = k_uptime_get_32();           /* 记录本接收阶段的开机毫秒基准。 */

    /* 以无符号差计算500 ms上限，允许短时间计数回绕。 */
    while((k_uptime_get_32() - start) < 500)
    {
        if(uart_irq_rx_ready(dev))       /* 仅在硬件报告RX可读时从FIFO批量取字节。 */
        {
            /* 最多读取剩余容量减1；此路径未专门处理满缓冲后0长度读。 */
            int n = uart_fifo_read(dev, &rxbuf[rxlen], (int)sizeof(rxbuf) - rxlen - 1);
            if(n > 0)                    /* 实际读到正数字节才推进有效长度。 */
            {
                rxlen += n;              /* 累计本次实际读取的字节数。 */
            }
        }
        else
        {
            /* 收到 OK 说明本轮应答已完整，可以提前收尾；否则继续等到 500ms RX暂时无新字节且尾部
             * 已有OK时结束此接收窗口。
             */
            if(rxlen > 0 && at2_rx_has_ok(rxbuf, rxlen))
            {
                break;
            }

            /* 空闲时忙等100微秒，避免无间隔读取状态；不等同于线程休眠。 */
            k_busy_wait(100);
        }
    }

    /* 阶段 4｜展示接收现场。以十六进制和可打印字符双重显示；零字节单独提示接线和上电，诊断命令不把零字节改写为模组成功应答。
     * 报告本次接收总长度。 */
    shell_print(sh, "RX %d byte(s):", rxlen);
    for(i = 0; i < rxlen; i++)           /* 按有效长度逐字节输出接收结果，不依赖零结尾。 */
    {
        shell_print(sh, "  [%03d] 0x%02X  %c", i, rxbuf[i],
                    (rxbuf[i] >= 0x20 && rxbuf[i] < 0x7F) ? rxbuf[i] : '.');
    }

    if(rxlen == 0)                       /* 窗口内没有收到字节时输出接线排查提示。 */
    {
        shell_print(sh, "-> nothing received. check: module powered up?");
        shell_print(sh, "   53(TX) -> module UART_RXD(pin17), 54(RX) <- module UART_TXD(pin18), GND common");
    }

    return 0;
}

/**
 * @brief        经UART2配置HTTP会话并执行一次GET及正文读取。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       -1：设备、关键步骤或等待失败；0：显示用法或流程结束，不保证HTTP状态成功。
 * @note         argv[1..]组成URL；阻塞多个秒级窗口，接收缓冲600字节，HTTP状态在日志中报告。
 * @note         由 system_app_shell.c 的 SHELL_CMD(at2http, ...) 分派。
 * @note         阶段 1 拼接诊断 URL → 2 配置模组 HTTP 输出 → 3 交付 URL 字节
 *               → 4 读取 GET 结果 → 5 解析模组结果行 → 6 读取并展示正文。
 * @note         函数功能：用 AT 指令完整跑一次 HTTP GET，把服务器响应头打出来
执行流程：
1. 拼 URL：argv 里 '#' 换回 '?'（shell 会把 '?' 当通配符吃掉）
2. 清掉残留，发 AT+HTTPCFG="requestheader",0      等 OK
3. 发 AT+HTTPCFG="rspout/auto",0                   等 OK
（手册印的是 rsppout/auto，实测模组认 rspout/auto，以实测为准）
4. 发 AT+HTTPURL=<URL字节数>,60                    等 CONNECT
5. 把 URL 原文原样灌进去，末尾补 0x1A（Ctrl+Z）     等 OK
6. 发 AT+HTTPGET=10                                等 +HTTPGET:
7. 发 AT+HTTPREAD=10                               等 CONNECT 后收响应体
缓冲只有 600 字节，收满即停（记为 BUF-FULL），要收全文须补 RX DMA
关键约束：第 4~5 步和第 7 步是"透传"，模组回 CONNECT 后不再认 AT，
直到收到 0x1A 才切回命令模式
用法：app at2http http://www.baidu.com
判读：+HTTPGET 报 "0,200,<len>" 且第 7 步收到正文，即 MCU 真的从服务器拿到了数据
 */
static int shell_at2http(const struct shell *sh, size_t argc, char *argv[])
{
    const struct device *dev;         /* dev：保存UART2设备对象，绑定失败则不可继续操作。 */
    static unsigned char url[200];    /* url：URL拼接空间，须为后续终止符或控制字符预留容量。 */
    static unsigned char rx[600];     /* rx：HTTP接收工作区，包含应答头、正文及可能的尾部结果码。 */

    /* url_len 累计拼接的 URL 字节数，用于确定发给模块的实际长度。 */
    int url_len = 0;
    int txlen;                        /* txlen 保存待发 AT 文本的长度，限定本轮 UART 写出量。 */
    int rxlen;                        /* rxlen 保存当前收取的 AT 回复字节数，限定解析范围。 */

    int rc;                           /* rc：保存at2_pump结果，区分关键字命中、满缓冲和超时。 */
    int i;                            /* i 是构造 URL 和扫描串口数据时使用的字节索引。 */

    int http_err  = -1;               /* http_err：+HTTPGET 第 1 个字段：错误码，0 = 无错误 */

    /* http_code：+HTTPGET 第 2 个字段：HTTP 状态码，200 = 成功 */
    int http_code = -1;
    int http_blen = -1;               /* http_blen：+HTTPGET 第 3 个字段：服务器声明的正文长度 */

    if(argc < 2)                      /* 没有 URL 参数时打印示例并退出，不开启 HTTP 会话。 */
    {
        shell_print(sh, "usage: app at2http <url>   e.g. app at2http http://www.baidu.com");
        shell_print(sh, "       URL 里的 '?' 请写成 '#'，shell 会吃掉问号");
        return 0;
    }

    dev = device_get_binding("UART_2");
    if(!dev)                          /* UART2未注册或不可用时终止命令。 */
    {
        shell_error(sh, "device UART_2 not found");
        return -1;
    }

    /* 阶段 1｜拼接诊断 URL。UART2 命令从 Shell 参数重建地址并把占位符还原为问号。URL 受本地缓冲
     * 约束，设备未绑定时直接退出。 拼接多个URL参数，保持两字节余量。
     */
    for(i = 1; i < argc && url_len < (int)sizeof(url) - 2; i++)
    {
        /* 取得本段URL参数长度，用于容量检查。 */
        int n = (int)strlen(argv[i]);
        int k;

        if(i > 1)                     /* 后续参数前插入空格，第一个参数不加前导空格。 */
        {
            url[url_len++] = ' ';     /* URL后续参数之间插入空格。 */
        }

        /* 当前参数会占用终止符空间时停止拼接。 */
        if(url_len + n >= (int)sizeof(url) - 1)
        {
            break;
        }

        /* 复制URL参数原始字节，随后恢复问号。 */
        memcpy(&url[url_len], argv[i], n);
        for(k = 0; k < n; k++)        /* 逐个检查本URL参数中的代写字符。 */
        {
            /* 定位URL中的问号代写字符。 */
            if(url[url_len + k] == '#')
            {
                /* 恢复实际查询串问号。 */
                url[url_len + k] = '?';
            }
        }
        url_len += n;                 /* 累计已拼接URL字节数。 */
    }
    url[url_len] = '\0';              /* 补零终止，保证后续字符串打印可控。 */

    shell_print(sh, "-> URL %d byte(s): %s", url_len, url);

    /* 局部步骤宏：先清RX残留与错误，重置rxlen，按strlen逐字节发送cmd_str，调用at2_pump等待wait_tok最多wait_ms毫秒；依赖当前函数局部变量。 */
#define AT2HTTP_STEP(cmd_str, wait_tok, wait_ms, tag_str)                          \
    do {                                                                       \
        (void)uart_fifo_read(dev, rx, sizeof(rx));                         \
        (void)uart_err_check(dev);                                         \
        rxlen = 0;    /* 清空本次 AT 应答的有效长度，避免后续匹配到上一条命令的文本。 */ \
        /* 取得当前命令的发送字节数，UART 逐字节循环以此为上界。 */ \
        txlen = (int)strlen(cmd_str); \
        for (i = 0; i < txlen; i++) {                                      \
            uart_poll_out(dev, (unsigned char)(cmd_str)[i]);           \
        }                                                                  \
        rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, wait_tok, wait_ms); \
        shell_print(sh, "  %-17s TX%3d RX%3d  %s", tag_str, txlen, rxlen,   \
                (rc == 0) ? "GOT" : (rc == 1) ? "BUF-FULL" : "TIMEOUT"); \
    } while (0)

        /* 阶段 2｜配置模组 HTTP 输出。先设置 requestheader，再选 rspout/auto；局部 AT2HTTP_STEP 用 at2_pump 等待响应。首项不回 OK 时停止，不能把后续应答错配给本步。 */
        AT2HTTP_STEP("AT+HTTPCFG=\"requestheader\",0\r", "OK", 2000, "1/6 requestheader");
        if(rc == -1)    /* 此阶段仅超时判失败，缓冲满是否接受沿用原逻辑。 */
        {
            shell_print(sh, "-> 第 1 步就超时，先跑 app at2tx AT+HTTPCFG# 确认模组在");
            return -1;
        }

        AT2HTTP_STEP("AT+HTTPCFG=\"rspout/auto\",0\r", "OK", 2000, "2/6 rspout/auto");

        /* 阶段 3｜交付 URL 字节。先报长度并等 CONNECT，再发送 URL 与 0x1A 结束符。模组没有确认时退出，避免将 GET 当成 URL 内容。 */
        {
            char buf[64];    /* 保存包含URL字节数的动态AT命令。 */

            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 编码URL长度及模组URL输入等待参数，命令末尾含回车。 */
            snprintk(buf, sizeof(buf), "AT+HTTPURL=%d,60\r", url_len);
            txlen = (int)strlen(buf);    /* 计算动态命令实际发送字节数。 */
            for(i = 0; i < txlen; i++)
            {
                /* 发送动态URL长度命令的当前字节。 */
                uart_poll_out(dev, (unsigned char)buf[i]);
            }

            /* 等待最多3000 ms，确认模组进入URL透传接收。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "CONNECT", 3000);
            shell_print(sh, "  3/6 url-length    TX%3d RX%3d  %s", txlen, rxlen,
                        (rc == 0)   ? "CONNECT"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
            {
                shell_print(sh, "-> 没等到 CONNECT，URL 长度不对或参数格式不对");
                return -1;
            }
        }

        /* 第 4 步：URL 原文灌进去 + 0x1A 收尾 */
        {
            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 按报告给模组的精确字节数发送URL。 */
            for(i = 0; i < url_len; i++)
            {
                uart_poll_out(dev, url[i]);    /* 发送URL原文当前字节。 */
            }
            uart_poll_out(dev, 0x1A);    /* 发送Ctrl+Z结束透传输入，返回AT命令阶段。 */

            /* 最多等待4000 ms收取URL提交结果。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "OK", 4000);
            shell_print(sh, "  4/6 url-body      TX%3d RX%3d  %s", url_len + 1, rxlen,
                        (rc == 0)   ? "OK"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            if(rc == -1)    /* 此阶段仅超时判失败，缓冲满是否接受沿用原逻辑。 */
            {
                shell_print(sh, "-> URL 灌进去后没回 OK，多半是长度和实际字节数对不上");
                return -1;
            }
        }

        /* 阶段 4｜读取 GET 结果。先收到 OK 仅表示命令被接受，继续等 +HTTPGET 并收齐后续字段；未等到标记时停止诊断。 */
        {
            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 取得GET命令字节数，10为模组命令参数。 */
            txlen = (int)strlen("AT+HTTPGET=10\r");
            for(i = 0; i < txlen; i++)
            {
                /* 发送GET命令当前字节。 */
                uart_poll_out(dev, "AT+HTTPGET=10\r"[i]);
            }

            /* 最多等待12000 ms，寻找异步HTTP结果前缀。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "+HTTPGET:", 12000);

            /* 关键字只说明结果码开始上报，再多收 300ms 把 0,200,xxxx 收全 */
            if(rc == 0)    /* 结果前缀已出现，继续采集余下字段。 */
            {
                /* 追加300 ms接收窗口以收全结果字段，忽略无关键字时的-1。 */
                (void)at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 300);
            }
            shell_print(sh, "  5/6 http-get      TX%3d RX%3d  %s", txlen, rxlen,
                        (rc == 0)   ? "GOT +HTTPGET"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            for(i = 0; i < rxlen; i++)    /* 按有效长度逐字节输出接收结果，不依赖零结尾。 */
            {
                shell_print(sh, "  [%03d] 0x%02X  %c", i, rx[i], (rx[i] >= 0x20 && rx[i] < 0x7F) ? rx[i] : '.');
            }
            if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
            {
                shell_print(sh, "-> 没等到 +HTTPGET，先确认 AT+CGPADDR 已经有 IP");
                return -1;
            }

            /*
             * 解析 +HTTPGET: <err>,<httpcode>[,<body_len>]
             * 注意 responseheader 默认 0，模组不会回 "HTTP/1.1 200 OK" 这种响应头行，
             * 状态码只在这条 +HTTPGET 上报里出现，所以必须把它抠出来，不能靠找头行判断。
             * 手工解析不用 sscanf，Zephyr 的 libc 不一定带浮点/%d 的完整实现。
             */
            {
                int k;

                for(k = 0; k + 9 <= rxlen; k++)    /* 在有效接收区中查找9字节HTTPGET前缀。 */
                {
                    int j;                     /* 数字字段扫描位置或替换字符索引。 */
                    int idx    = 0;            /* 当前正在解析的字段序号，最多三个。 */
                    int v[3]   = {0, 0, 0};    /* 三个十进制字段的累加值，初始0。 */
                    int had[3] = {0, 0, 0};    /* 每字段是否至少读到一个数字，区分缺失与数值0。 */

                    /* 阶段 5｜解析模组结果行。从实际接收区定位 +HTTPGET，再读错误值、HTTP 状态和
                     * 字节数；缓冲截断或格式不符时不能把打印的字段作为完整结果。 逐字节匹配HTTP
                     * 结果标记；未命中即换下一个候选起点。
                     */
                    if(!(rx[k] == '+' && rx[k + 1] == 'H' && rx[k + 2] == 'T' && rx[k + 3] == 'T' &&
                         rx[k + 4] == 'P' && rx[k + 5] == 'G' && rx[k + 6] == 'E' && rx[k + 7] == 'T' &&
                         rx[k + 8] == ':'))
                    {
                        continue;    /* 当前候选不是完整结果标记，继续搜索下一个位置。 */
                    }

                    /* 标记后面按 数字 , 数字 , 数字 的方式读，遇到 \r\n 就停 */
                    j = k + 9;    /* 跳过9字节HTTPGET标记，开始解析字段。 */

                    /* 在接收范围内读取最多三个字段，非数字/分隔符时停止。 */
                    while(j < rxlen && idx < 3)
                    {
                        unsigned char c = rx[j];    /* 读取当前响应解析字节，避免字符串函数越界。 */

                        if(c >= '0' && c <= '9')    /* 十进制数字累加到当前字段。 */
                        {
                            /* 按十进制扩展字段值，原实现未检查整数溢出。 */
                            v[idx]   = v[idx] * 10 + (int)(c - '0');
                            had[idx] = 1;    /* 标记该字段已有数值内容。 */
                            j++;
                        }
                        else if(c == ',')    /* 逗号结束当前字段，切换到下一项。 */
                        {
                            idx++;    /* 推进错误码、HTTP状态码、长度三字段索引。 */
                            j++;
                        }
                        else
                        {
                            break;
                        }
                    }

                    http_err  = had[0] ? v[0] : -1;    /* 缺少错误码时保留-1，否则保存解析值。 */
                    http_code = had[1] ? v[1] : -1;    /* 缺少HTTP状态码时用-1表示未知。 */
                    http_blen = had[2] ? v[2] : -1;    /* 保存模组报告的正文长度，未出现则为-1。 */
                    break;
                }

                if(http_code < 0)    /* 结果前缀存在但状态字段缺失，报告可能截断。 */
                {
                    shell_print(sh, "-> 收到 +HTTPGET 但没解析出状态码，报文可能被截断");
                }
                else
                {
                    shell_print(sh, "  => err=%d  http=%d  body=%d byte(s)", http_err, http_code, http_blen);
                }
            }
        }

        /* 阶段 6｜读取并展示正文。AT+HTTPREAD 返回的 CONNECT 后是字节流；接收窗口及容量决定实际看到的正文。空结果输出诊断提示，命令不额外落盘。 */
        {
            char text[220];    /* 正文可打印摘要空间，最多219个字符。 */
            int tlen = 0;      /* 摘要当前有效字符数。 */

            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 取得读取正文命令的字节数。 */
            txlen = (int)strlen("AT+HTTPREAD=10\r");
            for(i = 0; i < txlen; i++)
            {
                /* 发送读取正文命令当前字节。 */
                uart_poll_out(dev, "AT+HTTPREAD=10\r"[i]);
            }

            /* 接收最长4000 ms或直到缓冲满，不按正文内容匹配关键字。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 4000);
            shell_print(sh, "  6/6 http-read     TX%3d RX%3d  %s", txlen, rxlen,
                        (rc == 0)   ? "END"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");

            for(i = 0; i < rxlen; i++)    /* 按有效长度逐字节输出接收结果，不依赖零结尾。 */
            {
                shell_print(sh, "  [%03d] 0x%02X  %c", i, rx[i], (rx[i] >= 0x20 && rx[i] < 0x7F) ? rx[i] : '.');
            }

            /* 把可读字节连成一行，肉眼扫一眼就能看到正文开头是什么
             * 只从有效接收区抽取摘要，始终预留零终止。 */
            for(i = 0; i < rxlen && tlen < (int)sizeof(text) - 1; i++)
            {
                unsigned char c = rx[i];    /* 读取当前正文或应答字符。 */

                if(c >= 0x20 && c < 0x7F)    /* ASCII可打印字符原样加入摘要。 */
                {
                    text[tlen++] = (char)c;    /* 追加可显示字符并推进摘要长度。 */
                }
                else if(c == '\r' || c == '\n')    /* 换行符在单行摘要中转换为空格。 */
                {
                    text[tlen++] = ' ';    /* 用空格保留原换行的大致分隔。 */
                }
            }
            text[tlen] = '\0';                      /* 补零终止后可用%s打印。 */
            shell_print(sh, "  TEXT: %s", text);    /* 显示过滤后的正文开头摘要。 */

            /*
             * 判据用第 5 步抠出来的状态码，不再找 HTTP/1.x。
             * responseheader=0 时模组 CONNECT 后直接吐 body，压根没有响应头行，
             * 以前按"有没有 HTTP/1."判断永远为假，会把成功当成失败。
             * HTTP状态200且收到字节时报告本地成功判据，并未精确剥离正文。 */
            if(http_code == 200 && rxlen > 0)
            {
                shell_print(sh, "-> HTTP 200 通过：服务器返回 %d 字节正文，本次收下 %d 字节", http_blen, rxlen);
                shell_print(sh, "-> 缓冲只有 600 字节，收满即停；要收全文需补 UART2 RX DMA");
            }
            else if(http_code >= 0)    /* 已有非200状态码时报告服务器返回状态。 */
            {
                shell_print(sh, "-> 服务器回的是 HTTP %d（err=%d），不是 200，查 URL 或源站", http_code, http_err);
            }
            else if(rxlen > 0)    /* 收到了内容但未解析出状态码，保留诊断信息。 */
            {
                shell_print(sh, "-> 收到 %d 字节但没解析到状态码，先看上面 5/6 的 hex", rxlen);
            }
            else
            {
                shell_print(sh, "-> 一个字节都没收到，检查 AT+HTTPREAD 的 rsptime");
            }
        }

#undef AT2HTTP_STEP

        return 0;
    }

/**
 * @brief        执行一次HTTP范围请求以诊断服务器的Range支持。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       -1：设备或前置等待失败；0：显示用法或报告请求结果。
 * @note         argv[1]为URL，argv[2]/[3]可选起点/长度，单位字节，长度默认598并限缓冲范围；数值解析未检查溢出或尾随字符。
 * @note         由 system_app_shell.c 的 SHELL_CMD(at2gex, ...) 分派。
 * @note         阶段 1 解析地址与范围 → 2 设置范围请求模式 → 3 交付带长度的 URL → 4 发出范围请求
 *               → 5 解析范围结果 → 6 取回正文现场 → 7 判定范围能力。
 * @note         函数功能：用 AT+HTTPGETEX 做一次范围 GET，判定服务器是否支持 Range 分段
执行流程：
1. 拼 URL（'#' 换回 '?'，Zephyr shell 会把问号当 glob 通配符吃掉）
2. 发 AT+HTTPCFG="requestheader",0        等 OK
3. 发 AT+HTTPCFG="rspout/auto",0          等 OK
4. 发 AT+HTTPURL=<URL字节数>,60           等 CONNECT
5. 灌 URL 原文 + 0x1A                     等 OK
6. 立刻发 AT+HTTPGETEX=10,<start>,<len>   等 +HTTPGETEX:
← 必须紧跟第 5 步。实测：先跑一遍 AT+HTTPGET + AT+HTTPREAD 再发 GETEX，
模组回 "+HTTPGETEX: -1,0,0"（手册第 5 章：-1 = 客户端错误），
随后 AT+HTTPREAD 直接回 ERROR。说明 HTTP 客户端被上一次请求周期消费掉了。
7. 补收 300ms 把三字段收全，手工解析（err 可能是负数 -1，必须支持前导 '-'）
8. 发 AT+HTTPREAD=10 收数据，单独识别 ERROR 应答（它只有 9 字节，别当数据）
9. 按 httpcode 给结论：206=分段可用 / 200=服务器忽略 Range / 416=start 越界
用法：app at2gex <url> [start] [len]
例：app at2gex http://www.baidu.com/ 0 600
app at2gex http://www.baidu.com/ 600 600
前提：requestheader 必须是 0，本命令自己会配
 */
static int shell_at2gex(const struct shell *sh, size_t argc, char *argv[])
{
    const struct device *dev;         /* dev：保存UART2设备对象，绑定失败则不可继续操作。 */
    static unsigned char url[200];    /* url：URL拼接空间，须为后续终止符或控制字符预留容量。 */
    static unsigned char rx[600];     /* rx：HTTP接收工作区，包含应答头、正文及可能的尾部结果码。 */
    int url_len = 0;                  /* url_len 是组装后的 URL 字节长度，供模块接收地址使用。 */
    int txlen;                        /* txlen 记录本轮 UART 待发送的命令字节数。 */
    int rxlen;                        /* rxlen 记录本轮 UART 实收字节数，用作应答解析的边界。 */

    int rc;                           /* rc：保存at2_pump结果，区分关键字命中、满缓冲和超时。 */
    int i;                            /* i 遍历 URL、命令或回复中的字节，供拼接与解析复用。 */

    int start_pos = 0;                /* start_pos：从正文第几字节开始读，默认 0 */
    int read_len  = 598;              /* read_len：本次要读多少字节，默认填满缓冲 */
    int gx_err    = 99;               /* gx_err：+HTTPGETEX 第 1 字段：错误码，0 = 成功 */
    int gx_code   = -1;               /* gx_code：+HTTPGETEX 第 2 字段：HTTP 状态码 */
    int gx_len    = -1;               /* gx_len：+HTTPGETEX 第 3 字段：服务器声明总长度 */
    int rd_len    = 0;                /* rd_len：READ 实际收到多少字节 */
    int rd_error  = 0;                /* rd_error：READ 回的是 ERROR 而不是数据 */

    if(argc < 2)                      /* 缺少 URL 时无法发起范围请求，输出用法后返回。 */
    {
        shell_print(sh, "usage: app at2gex <url> [start] [len]");
        shell_print(sh, "   e.g. app at2gex http://www.baidu.com/ 0 600");
        shell_print(sh, "        app at2gex http://www.baidu.com/ 600 600");
        shell_print(sh, "       URL 里的 '?' 请写成 '#'");
        return 0;
    }

    dev = device_get_binding("UART_2");
    if(!dev)                          /* UART2未注册或不可用时终止命令。 */
    {
        shell_error(sh, "device UART_2 not found");
        return -1;
    }

    /* 阶段 1｜解析地址与范围。恢复 URL 中的问号并读取十进制 start、len，供单次 HTTPGETEX 使用；
     * 绑定不到 UART2 时不会进入模组命令序列。 从单个URL参数逐字节复制，保留尾部余量。
     */
    for(i = 0; argv[1][i] != '\0' && url_len < (int)sizeof(url) - 2; i++)
    {
        url[url_len] = argv[1][i];    /* 复制当前URL字符。 */
        if(url[url_len] == '#')       /* 识别Shell查询字符代写。 */
        {
            url[url_len] = '?';       /* 恢复URL实际问号。 */
        }

        url_len++;                    /* 推进URL有效字节数。 */
    }
    url[url_len] = '\0';              /* 补零终止，保证后续字符串打印可控。 */

    /* 转 start / len 两个整数参数：只认 0~9 */
    if(argc >= 3)                     /* 提供了可选起点或分段长度参数才解析。 */
    {
        int v = 0;                    /* 十进制参数累加值，初始0。 */
        int k;

        /* 仅接受第二参数开头的连续数字，遇非数字停止。 */
        for(k = 0; argv[2][k] >= '0' && argv[2][k] <= '9'; k++)
        {
            /* 累加十进制参数，未检查溢出或尾部字符。 */
            v = v * 10 + (argv[2][k] - '0');
        }
        start_pos = v;                /* 记录Range起始字节偏移。 */
    }

    if(argc >= 4)                     /* 仅在提供长度参数时覆盖默认请求长度。 */
    {
        int v = 0;                    /* 十进制参数累加值，初始0。 */
        int k;

        /* 解析长度参数的十进制前缀。 */
        for(k = 0; argv[3][k] >= '0' && argv[3][k] <= '9'; k++)
        {
            /* 累加请求字节数，未检查溢出。 */
            v = v * 10 + (argv[3][k] - '0');
        }
        read_len = v;                 /* 采用输入的请求分段字节数。 */
    }

    /* 非法或过大长度改为接收缓冲可用上限。 */
    if(read_len <= 0 || read_len > (int)sizeof(rx) - 2)
    {
        /* 请求上限为598字节，仍可能受到响应头占用影响。 */
        read_len = (int)sizeof(rx) - 2;
    }

    shell_print(sh, "-> URL %d byte(s): %s   start=%d  len=%d", url_len, url, start_pos, read_len);

    /*
     * 第 2~5 步：配 HTTPCFG 和 URL。
     * 用局部宏把"清残留 → 发命令 → 等关键字"三件事压成一行。
     */
    /* 局部步骤宏：先清RX残留与错误，重置rxlen，按strlen逐字节发送cmd_str，调用at2_pump等待wait_tok最多wait_ms毫秒；依赖当前函数局部变量。 */
#define AT2GEX_STEP(cmd_str, wait_tok, wait_ms, tag_str)                           \
    do {                                                                       \
        (void)uart_fifo_read(dev, rx, sizeof(rx));                         \
        (void)uart_err_check(dev);                                         \
        rxlen = 0;                       /* 从空响应开始接收本条 AT 命令的回显与状态。 */ \
        txlen = (int)strlen(cmd_str);    /* 保存本条命令字节数，发送循环不会把结尾零写入 UART。 */ \
        for (i = 0; i < txlen; i++) {                                      \
            uart_poll_out(dev, (unsigned char)(cmd_str)[i]);           \
        }                                                                  \
        rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, wait_tok, wait_ms); \
        shell_print(sh, "  %-14s TX%3d RX%3d  %s", tag_str, txlen, rxlen,   \
                (rc == 0) ? "GOT" : (rc == 1) ? "BUF-FULL" : "TIMEOUT"); \
    } while (0)

        /* 阶段 2｜设置范围请求模式。requestheader 和 rspout/auto 配置本次模组会话，先检查回执，避免在错误的 HTTP 模式下发送范围命令。 */
        AT2GEX_STEP("AT+HTTPCFG=\"requestheader\",0\r", "OK", 2000, "1/6 cfg-hdr");
        if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
        {
            shell_print(sh, "-> 第 1 步失败，先跑 app at2tx AT 确认模组在线");
            return -1;
        }

        AT2GEX_STEP("AT+HTTPCFG=\"rspout/auto\",0\r", "OK", 2000, "2/6 cfg-rsp");

        /* 阶段 3｜交付带长度的 URL。HTTPURL 先等 CONNECT，再送 URL 和 0x1A。前一阶段缺失预期响应时返回错误，不继续发 GETEX。 */
        {
            char buf[64];    /* 保存包含URL字节数的动态AT命令。 */

            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 编码URL长度及模组URL输入等待参数，命令末尾含回车。 */
            snprintk(buf, sizeof(buf), "AT+HTTPURL=%d,60\r", url_len);
            txlen = (int)strlen(buf);    /* 计算动态命令实际发送字节数。 */
            for(i = 0; i < txlen; i++)
            {
                /* 发送动态URL长度命令的当前字节。 */
                uart_poll_out(dev, (unsigned char)buf[i]);
            }

            /* 等待最多3000 ms，确认模组进入URL透传接收。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "CONNECT", 3000);
            shell_print(sh, "  3/6 url-length TX%3d RX%3d  %s", txlen, rxlen,
                        (rc == 0)   ? "CONNECT"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
            {
                shell_print(sh, "-> 没等到 CONNECT，URL 长度与实际字节数可能差一个");
                return -1;
            }
        }

        /* 第 5 步：灌 URL 原文 + 0x1A 收尾 */
        {
            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 按报告给模组的精确字节数发送URL。 */
            for(i = 0; i < url_len; i++)
            {
                uart_poll_out(dev, url[i]);    /* 发送URL原文当前字节。 */
            }
            uart_poll_out(dev, 0x1A);    /* 发送Ctrl+Z结束透传输入，返回AT命令阶段。 */

            /* 最多等待4000 ms收取URL提交结果。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "OK", 4000);
            shell_print(sh, "  4/6 url-body   TX%3d RX%3d  %s", url_len + 1, rxlen,
                        (rc == 0)   ? "OK"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            if(rc == -1)    /* 此阶段仅超时判失败，缓冲满是否接受沿用原逻辑。 */
            {
                shell_print(sh, "-> URL 灌完没回 OK，长度可能和实际字节数对不上");
                return -1;
            }
        }

        /* 阶段 4｜发出范围请求。GETEX 紧跟设置好的 URL，先取模组异步结果行，再判断 HTTP 范围是否得到支持。缺失结果标记便停止。 */
        {
            char cmd[48];    /* 保存包含起点和段长的GETEX命令。 */

            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 将范围起点及请求长度编码进GETEX命令。 */
            snprintk(cmd, sizeof(cmd), "AT+HTTPGETEX=10,%d,%d\r", start_pos, read_len);
            txlen = (int)strlen(cmd);    /* 取得动态范围命令实际长度。 */
            for(i = 0; i < txlen; i++)
            {
                /* 发送GETEX动态命令当前字节。 */
                uart_poll_out(dev, (unsigned char)cmd[i]);
            }

            /* 最多等待12秒寻找范围请求异步结果。 */
            rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "+HTTPGETEX:", 12000);
            if(rc == 0)    /* 结果前缀已出现，继续采集余下字段。 */
            {
                /* 关键字只说明上报开始，再补 300ms 把 0,206,xxxx 收全
                 * 追加300 ms接收窗口以收全结果字段，忽略无关键字时的-1。 */
                (void)at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 300);
            }
            shell_print(sh, "  5/6 getex      TX%3d RX%3d  %s", txlen, rxlen,
                        (rc == 0)   ? "GOT +HTTPGETEX"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            for(i = 0; i < rxlen; i++)    /* 按有效长度逐字节输出接收结果，不依赖零结尾。 */
            {
                shell_print(sh, "  [%03d] 0x%02X  %c", i, rx[i], (rx[i] >= 0x20 && rx[i] < 0x7F) ? rx[i] : '.');
            }

            if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
            {
                shell_print(sh, "-> 没等到 +HTTPGETEX 上报");
                return -1;
            }

            /*
             * 解析 +HTTPGETEX: <err>,<httpcode>,<content_length>
             * 标记 11 字节（比 +HTTPGET: 多 "EX" 两个字符，别照抄那个 9 字节匹配）。
             * err 可能是负数（-1 = 客户端错误），必须支持前导 '-'，
             * 否则 -1 会被当成"没解析出来"。
             */
            {
                int k;

                for(k = 0; k + 11 <= rxlen; k++)    /* 保证11字节标记可完整访问后逐位置匹配。 */
                {
                    int j;                     /* 数字字段扫描位置或替换字符索引。 */
                    int idx    = 0;            /* 当前正在解析的字段序号，最多三个。 */
                    int v[3]   = {0, 0, 0};    /* 三个十进制字段的累加值，初始0。 */
                    int neg[3] = {0, 0, 0};    /* 每字段负号标志，用于GETEX错误码解析。 */
                    int had[3] = {0, 0, 0};    /* 每字段是否至少读到一个数字，区分缺失与数值0。 */

                    /* 阶段 5｜解析范围结果。从接收缓冲提取 +HTTPGETEX 的错误、状态和长度；部分行不能证明远端支持 Range。 */
                    if(!(rx[k] == '+' && rx[k + 1] == 'H' && rx[k + 2] == 'T' && rx[k + 3] == 'T' &&
                         rx[k + 4] == 'P' && rx[k + 5] == 'G' && rx[k + 6] == 'E' && rx[k + 7] == 'T' &&
                         rx[k + 8] == 'E' && rx[k + 9] == 'X' && rx[k + 10] == ':'))
                    {
                        continue;    /* 当前候选不是完整结果标记，继续搜索下一个位置。 */
                    }

                    /* 跳过11字节HTTPGETEX标记，开始解析字段。 */
                    j = k + 11;

                    /* 在接收范围内读取最多三个字段，非数字/分隔符时停止。 */
                    while(j < rxlen && idx < 3)
                    {
                        unsigned char c = rx[j];    /* 读取当前响应解析字节，避免字符串函数越界。 */

                        if(c == '-')    /* 识别当前字段的负号，主要供客户端错误码使用。 */
                        {
                            neg[idx] = 1;    /* 记录当前字段需要取负值。 */
                            j++;
                        }
                        else if(c >= '0' && c <= '9')    /* 负号检查之后处理十进制数字。 */
                        {
                            /* 按十进制扩展字段值，原实现未检查整数溢出。 */
                            v[idx]   = v[idx] * 10 + (int)(c - '0');
                            had[idx] = 1;    /* 标记该字段已有数值内容。 */
                            j++;
                        }
                        else if(c == ',')    /* 逗号结束当前字段，切换到下一项。 */
                        {
                            idx++;    /* 推进错误码、HTTP状态码、长度三字段索引。 */
                            j++;
                        }
                        else
                        {
                            break;
                        }
                    }

                    /* 恢复错误码符号，缺失时保留哨兵99。 */
                    gx_err  = had[0] ? (neg[0] ? -v[0] : v[0]) : 99;
                    gx_code = had[1] ? v[1] : -1;    /* 保存HTTP状态码，缺失时为-1。 */
                    gx_len  = had[2] ? v[2] : -1;    /* 保存结果长度，未报告时为-1。 */
                    break;
                }

                shell_print(sh, "  => err=%d  http=%d  len=%d", gx_err, gx_code, gx_len);
            }
        }

        /* 阶段 6｜取回正文现场。用 HTTPREAD 观察 CONNECT 或短 ERROR，把实际收到的字节留给诊断。区分非常短的错误应答与正文中的同名文本。 */
        {
            /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
            (void)uart_fifo_read(dev, rx, sizeof(rx));
            (void)uart_err_check(dev);    /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
            rxlen = 0;                    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

            /* 取得读取正文命令的字节数。 */
            txlen = (int)strlen("AT+HTTPREAD=10\r");
            for(i = 0; i < txlen; i++)
            {
                /* 发送读取正文命令当前字节。 */
                uart_poll_out(dev, "AT+HTTPREAD=10\r"[i]);
            }

            /* 接收最长4000 ms或直到缓冲满，不按正文内容匹配关键字。 */
            rc     = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 4000);
            rd_len = rxlen;    /* 先把当前接收总量作为读取长度。 */

            /* ERROR 应答只有 9 字节，加上长度上限才敢判，避免正文里正好有 ERROR 字样
             * 短响应含ERROR时按模组拒绝读取处理；避免大正文中的同名字符串误判。 */
            if(rxlen > 0 && rxlen <= 16 && at2_rx_has_tok(rx, rxlen, "ERROR") == 0)
            {
                rd_error = 1;    /* 记录读取阶段返回了ERROR。 */
                rd_len   = 0;    /* 模组错误响应不计作正文。 */
            }
            shell_print(sh, "  6/6 http-read  TX%3d RX%3d  %s", txlen, rxlen,
                        rd_error    ? "ERROR"
                        : (rc == 0) ? "END"
                        : (rc == 1) ? "BUF-FULL"
                                    : "TIMEOUT");
            if(!rd_error)    /* 正常接收才逐字节输出数据。 */
            {
                for(i = 0; i < rxlen; i++)    /* 按有效长度逐字节输出接收结果，不依赖零结尾。 */
                {
                    shell_print(sh, "  [%03d] 0x%02X  %c", i, rx[i], (rx[i] >= 0x20 && rx[i] < 0x7F) ? rx[i] : '.');
                }
            }
        }

        /* 阶段 7｜判定范围能力。206、200 和 416 分别表示分段响应、整份响应及范围越界。命令打印证据，诊断结果与 Shell 的正常退出码分别查看。 */
        {
            shell_print(sh, "");    /* 在阶段或结果之间输出空行。 */
            if(gx_err == -1)        /* 客户端错误优先报告会话不可用。 */
            {
                shell_print(sh, "-> err=-1（客户端错误）：这条 HTTP 客户端已经不可用了");
                shell_print(sh, "   本命令已改成 URL 之后紧跟 GETEX、中间不夹任何请求；");
                shell_print(sh, "   若仍报 -1，说明 GETEX 对同一 URL 只能配合一次请求周期");
                shell_print(sh, "   VERDICT: 分段这条路不通，回去做 UART2 RX DMA");
            }
            else if(gx_code == 206)    /* 206表示服务器按Range返回部分内容。 */
            {
                shell_print(sh, "-> 206 Partial Content：服务器认 Range，分段可行");
                shell_print(sh, "   本次 READ 吐出 %d 字节（缓冲上限 %d）", rd_len, (int)sizeof(rx) - 2);
                if(gx_len > 0)    /* 长度有效时估算分段次数。 */
                {
                    shell_print(sh, "   声明总长 %d，按 %d 一段循环约 %d 次", gx_len, read_len,
                                (gx_len + read_len - 1) / read_len);
                }
                shell_print(sh, "   VERDICT: 分段可用，不必补 UART2 RX DMA");
            }
            else if(gx_code == 200)
            {
                /* 200表示服务器返回完整资源，本诊断据此判断Range被忽略。 */
                shell_print(sh, "-> 200 OK：服务器忽略了 Range，仍回全文");
                shell_print(sh, "   本次 READ 吐出 %d 字节（被缓冲截断），声明总长 %d", rd_len, gx_len);
                shell_print(sh, "   VERDICT: 分段不可用，只能补 UART2 RX DMA");
            }
            else if(gx_code == 416)    /* 416表示请求范围超出可用资源。 */
            {
                shell_print(sh, "-> 416 Range Not Satisfiable：start=%d 超出资源总长 %d", start_pos, gx_len);
                shell_print(sh, "   VERDICT: Range 已生效，只是 start 越界，调小重试");
            }
            else if(rd_error)    /* 没有前述状态时，读取ERROR作为失败依据。 */
            {
                shell_print(sh, "-> GETEX 报 err=%d http=%d，随后 READ 回 ERROR", gx_err, gx_code);
                shell_print(sh, "   VERDICT: 请求没成立，换 URL 或换接口再试");
            }
            else
            {
                shell_print(sh, "-> GETEX err=%d http=%d len=%d，READ 收到 %d 字节", gx_err, gx_code, gx_len, rd_len);
                shell_print(sh, "   VERDICT: 数据不明确，看上面 hex 自己判");
            }
        }

#undef AT2GEX_STEP

        return 0;
    }

/**
 * @brief        循环重建HTTP会话并分段输出资源十六进制数据。
 * @param  sh    [输入] Shell框架提供的有效实例，用于同步输出。
 * @param  argc  [输入] 命令参数个数，包含当前命令名。
 * @param  argv  [输入] Shell参数字符串数组；处理期间有效，由框架持有，不释放。
 * @retval       -1：UART2不存在；0：显示用法或循环退出，包括中途错误。
 * @note         argv[1]为URL，argv[2]可选段长；当前默认580字节、最大584，最多200段。每段接收与打印同步阻塞，返回0不是全文完整性保证。
 * @note         由 system_app_shell.c 的 SHELL_CMD(at2get, ...) 分派。
 * @note         阶段 1 读取 URL 与分段大小 → 2 建立本段会话 → 3 请求当前字节范围 → 4 核实范围状态
 *               → 5 提取有效正文 → 6 导出本段并推进偏移。
 * @note         函数功能：循环调用 AT+HTTPGETEX 分段拉取整个资源，逐段从串口吐出
执行流程：
1. 外层 for 循环：start 从 0 起，每轮 += seg_len
2. 每轮都完整重配一次会话（这是硬前提，不能省）：
2.1 AT+HTTPCFG="requestheader",0   等 OK
2.2 AT+HTTPCFG="rspout/auto",0     等 OK
2.3 AT+HTTPURL=<URL字节数>,60       等 CONNECT
2.4 灌 URL 原文 + 0x1A             等 OK
2.5 立刻 AT+HTTPGETEX=10,start,seg 等 +HTTPGETEX:（中间不夹任何请求）
3. 解析 +HTTPGETEX 的三字段 err,httpcode,content_length
4. 按 httpcode 分支：
206 → 继续读；416 → 读完，跳出；其它 → 报错并跳出
5. AT+HTTPREAD=10 取数据，剥离 "CONNECT" 应答头，只留正文
6. 正文按 16 字节一行打 hex（带全局偏移），可校验、可还原
7. 每段结束打印进度；短段、416或异常等条件均可能结束循环，末尾打印已处理统计
用法：app at2get <url> [seg_len]
例：app at2get http://www.baidu.com/
app at2get http://www.baidu.com/ 598
注意：
- URL 里的 '?' 请写成 '#'（Zephyr shell 会把问号当 glob 通配符吞掉）
- seg_len上限584（预留应答头等16字节）；不给则默认580
- 输出是 hex，不是原文。用配套的 Python 脚本还原成文件
- 全程约 60~90 秒（每段都要重新建一次连接）
 */
static int shell_at2get(const struct shell *sh, size_t argc, char *argv[])
{
    const struct device *dev;         /* dev：保存UART2设备对象，绑定失败则不可继续操作。 */
    static unsigned char url[200];    /* url：URL拼接空间，须为后续终止符或控制字符预留容量。 */
    static unsigned char rx[600];     /* rx：HTTP接收工作区，包含应答头、正文及可能的尾部结果码。 */
    int url_len = 0;                  /* url_len 保存整理后的 URL 长度，将按该长度下发给模块。 */

    int seg_len = 580;                /* seg_len：每段读多少。不能取 598，因为 READ 回来的 */

    /* 数据前面有 "\r\n\r\nCONNECT\r\n" 共 13 字节 应答头，正文上限 = rx[600] - 13 - 余量。 取
     * 580 时回 593 字节，留 7 字节余量。当前段的起始偏移

     * start_pos 是下一 HTTP 范围请求的起始字节偏移，首段从零读取。 */
    int start_pos = 0;
    int total     = 0;                /* total：已累计吐出的正文字节数 */
    int seg_idx   = 0;                /* seg_idx：for 循环变量（从 0 开始） */
    int done_seg  = 0;                /* done_seg：真正处理完并吐出数据的段数 */
    int txlen;                        /* txlen 保存实际构造的 AT 命令长度，用于本次串口发送。 */
    int rxlen;                        /* rxlen 保存本次 AT 回复的有效字节数，避免扫描上次数据。 */

    int rc;                           /* rc：保存at2_pump结果，区分关键字命中、满缓冲和超时。 */
    int i;                            /* i 是构造命令和复制接收字节时的循环索引。 */

    int gx_err   = 99;                /* gx_err：+HTTPGETEX 第 1 字段：错误码，0 = 成功 */
    int gx_code  = -1;                /* gx_code：+HTTPGETEX 第 2 字段：HTTP 状态码 */
    int gx_len   = -1;                /* gx_len：+HTTPGETEX 第 3 字段：本段响应体长度 */
    int body_off = 0;                 /* body_off：READ 数据里正文的起始偏移 */
    int body_len = 0;                 /* body_len：本段正文实际字节数 */
    int rd_error = 0;                 /* rd_error：READ 回的是 ERROR 而不是数据 */

    if(argc < 2)                      /* 没有 URL 就无法启动分段 GET，提示参数格式后返回。 */
    {
        shell_print(sh, "usage: app at2get <url> [seg_len]");
        shell_print(sh, "   e.g. app at2get http://www.baidu.com/");
        shell_print(sh, "        app at2get http://www.baidu.com/ 580");
        shell_print(sh, "       URL 里的 '?' 请写成 '#'");
        shell_print(sh, "       seg_len 默认 580，上限 584（READ 的 13 字节应答头占位置）");
        shell_print(sh, "       输出是 hex，用 restore_at2get.py 转回文件");
        return 0;
    }

    dev = device_get_binding("UART_2");
    if(!dev)                          /* UART2未注册或不可用时终止命令。 */
    {
        shell_error(sh, "device UART_2 not found");
        return -1;
    }

    /* 阶段 1｜读取 URL 与分段大小。恢复实际 URL，限制每段大小以容纳 UART2 应答头和结果码。没有可
     * 用串口或有效参数时结束命令。 从单个URL参数逐字节复制，保留尾部余量。
     */
    for(i = 0; argv[1][i] != '\0' && url_len < (int)sizeof(url) - 2; i++)
    {
        url[url_len] = argv[1][i];    /* 复制当前URL字符。 */
        if(url[url_len] == '#')       /* 识别Shell查询字符代写。 */
        {
            url[url_len] = '?';       /* 恢复URL实际问号。 */
        }

        url_len++;                    /* 推进URL有效字节数。 */
    }
    url[url_len] = '\0';              /* 补零终止，保证后续字符串打印可控。 */

    /* 读取seg_len的十进制前缀；无正值保留580，超过上限则钳位584 */
    if(argc >= 3)                     /* 提供了可选起点或分段长度参数才解析。 */
    {
        int v = 0;                    /* 十进制参数累加值，初始0。 */
        int k;

        /* 仅接受第二参数开头的连续数字，遇非数字停止。 */
        for(k = 0; argv[2][k] >= '0' && argv[2][k] <= '9'; k++)
        {
            /* 累加十进制参数，未检查溢出或尾部字符。 */
            v = v * 10 + (argv[2][k] - '0');
        }

        if(v > 0)                     /* 正的输入段长才覆盖默认580。 */
        {
            seg_len = v;              /* 保存用户请求的段长，随后再限制上界。 */
        }
    }

    /* 为应答头和控制字节保留16字节空间。 */
    if(seg_len > (int)sizeof(rx) - 16)
    {
        /* 当前rx600字节，对应最大段长584。 */
        seg_len = (int)sizeof(rx) - 16;
    }

    shell_print(sh, "-> URL %d byte(s): %s", url_len, url);
    shell_print(sh, "-> seg_len=%d  每段都要重配一次 URL 连接，全程约 60~90 秒", seg_len);

    /*
     * 第 2~4 步的复用宏：清残留 → 发命令 → 等关键字 → 打印一行进度。
     * 注意：这个宏在 for 循环里每段都要跑一遍，这是 GETEX 的硬前提。
     */
    /* 局部步骤宏：先清RX残留与错误，重置rxlen，按strlen逐字节发送cmd_str，调用at2_pump等待wait_tok最多wait_ms毫秒；依赖当前函数局部变量。 */
#define AT2GET_STEP(cmd_str, wait_tok, wait_ms, tag_str)                           \
    do {                                                                       \
        (void)uart_fifo_read(dev, rx, sizeof(rx));                         \
        (void)uart_err_check(dev);                                         \
        rxlen = 0;    /* 丢弃此前回显的有效长度，本条命令重新累计收到的字节。 */ \
        /* 取当前 AT 命令长度，限定逐字节发送的次数。 */ \
        txlen = (int)strlen(cmd_str); \
        for (i = 0; i < txlen; i++) {                                      \
            uart_poll_out(dev, (unsigned char)(cmd_str)[i]);           \
        }                                                                  \
        rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, wait_tok, wait_ms); \
    } while (0)

        /* 阶段 2｜建立本段会话。循环至多 200 次，每段重新设置模组模式、报告 URL 长度、传 URL。必需回执丢失则停止，以免后续数据与本段偏移错位。
         * 每轮重建HTTP会话，最多执行200段，内部遇短段或错误可提前结束。 */
        for(seg_idx = 0; seg_idx < 200; seg_idx++)
        {
            shell_print(sh, "");    /* 在阶段或结果之间输出空行。 */
            shell_print(sh, "=== SEG %d  start=%d ===", seg_idx + 1, start_pos);

            /* 2.1 requestheader 必须 0，这是 GETEX 能用的前提 */
            AT2GET_STEP("AT+HTTPCFG=\"requestheader\",0\r", "OK", 2000, NULL);
            shell_print(sh, "  1/6 cfg-hdr    TX%3d RX%3d  %s", txlen, rxlen, (rc == 0) ? "GOT" : "FAIL");
            if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
            {
                shell_print(sh, "-> 第 1 步失败，先跑 app at2tx AT 确认模组在线");
                break;
            }

            /* 2.2 rspout/auto 也配 0，让模组直接把正文吐出来 */
            AT2GET_STEP("AT+HTTPCFG=\"rspout/auto\",0\r", "OK", 2000, NULL);
            shell_print(sh, "  2/6 cfg-rsp    TX%3d RX%3d  %s", txlen, rxlen, (rc == 0) ? "GOT" : "FAIL");

            /* 2.3 URL 长度是变量，单独拼 */
            {
                char buf[64];    /* 保存包含URL字节数的动态AT命令。 */

                /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
                (void)uart_fifo_read(dev, rx, sizeof(rx));

                /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
                (void)uart_err_check(dev);
                rxlen = 0;    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

                /* 编码URL长度及模组URL输入等待参数，命令末尾含回车。 */
                snprintk(buf, sizeof(buf), "AT+HTTPURL=%d,60\r", url_len);
                txlen = (int)strlen(buf);    /* 计算动态命令实际发送字节数。 */
                for(i = 0; i < txlen; i++)
                {
                    /* 发送动态URL长度命令的当前字节。 */
                    uart_poll_out(dev, (unsigned char)buf[i]);
                }

                /* 等待最多3000 ms，确认模组进入URL透传接收。 */
                rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "CONNECT", 3000);
                shell_print(sh, "  3/6 url-length TX%3d RX%3d  %s", txlen, rxlen, (rc == 0) ? "CONNECT" : "FAIL");
                if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
                {
                    shell_print(sh, "-> 没等到 CONNECT，URL 长度与实际字节数可能差一个");
                    break;
                }
            }

            /* 2.4 灌 URL 原文 + 0x1A 收尾 */
            {
                /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
                (void)uart_fifo_read(dev, rx, sizeof(rx));

                /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
                (void)uart_err_check(dev);
                rxlen = 0;                      /* 开始新接收阶段，旧缓冲内容不再计为有效。 */
                for(i = 0; i < url_len; i++)    /* 按报告给模组的精确字节数发送URL。 */
                {
                    uart_poll_out(dev, url[i]);    /* 发送URL原文当前字节。 */
                }
                uart_poll_out(dev, 0x1A);    /* 发送Ctrl+Z结束透传输入，返回AT命令阶段。 */

                /* 最多等待4000 ms收取URL提交结果。 */
                rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "OK", 4000);
                shell_print(sh, "  4/6 url-body   TX%3d RX%3d  %s", url_len + 1, rxlen, (rc == 0) ? "OK" : "FAIL");
                if(rc == -1)    /* 此阶段仅超时判失败，缓冲满是否接受沿用原逻辑。 */
                {
                    shell_print(sh, "-> URL 灌完没回 OK，长度可能和实际字节数对不上");
                    break;
                }
            }

            /* 阶段 3｜请求当前字节范围。HTTPGETEX 紧跟本段 URL，等到结果标记后追加接收，避免只收到了行首便解析截断字段。 */
            {
                char cmd[48];    /* 保存包含起点和段长的GETEX命令。 */

                /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
                (void)uart_fifo_read(dev, rx, sizeof(rx));

                /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
                (void)uart_err_check(dev);
                rxlen = 0;    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

                /* 把当前Range起点和段长写入有界命令缓冲。 */
                snprintk(cmd, sizeof(cmd), "AT+HTTPGETEX=10,%d,%d\r",
                         start_pos, seg_len);
                txlen = (int)strlen(cmd);    /* 取得动态范围命令实际长度。 */
                for(i = 0; i < txlen; i++)
                {
                    /* 发送GETEX动态命令当前字节。 */
                    uart_poll_out(dev, (unsigned char)cmd[i]);
                }

                /* 最多等待12秒寻找范围请求异步结果。 */
                rc = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, "+HTTPGETEX:", 12000);
                if(rc == 0)    /* 结果前缀已出现，继续采集余下字段。 */
                {
                    /* 关键字只说明上报开始，再补 300ms 把三字段收全
                     * 追加300 ms接收窗口以收全结果字段，忽略无关键字时的-1。 */
                    (void)at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 300);
                }
                shell_print(sh, "  5/6 getex      TX%3d RX%3d  %s", txlen, rxlen, (rc == 0) ? "GOT" : "TIMEOUT");
                if(rc != 0)    /* 关键字未命中或缓冲已满时按本阶段失败处理。 */
                {
                    shell_print(sh, "-> 没等到 +HTTPGETEX 上报");
                    break;
                }

                /*
                 * 解析 +HTTPGETEX: <err>,<httpcode>,<len>
                 * 标记 11 字节；err 可能是负数（-1 = 客户端错误），支持前导 '-'
                 */
                gx_err  = 99;    /* 新段先把模组错误码标为尚未解析。 */
                gx_code = -1;    /* 清除上一段HTTP状态码，防止误用旧结果。 */
                gx_len  = -1;    /* 清除上一段长度，未知时不据其截断。 */
                {
                    int k;

                    for(k = 0; k + 11 <= rxlen; k++)    /* 保证11字节标记可完整访问后逐位置匹配。 */
                    {
                        int j;                     /* 数字字段扫描位置或替换字符索引。 */
                        int idx    = 0;            /* 当前正在解析的字段序号，最多三个。 */
                        int v[3]   = {0, 0, 0};    /* 三个十进制字段的累加值，初始0。 */
                        int neg[3] = {0, 0, 0};    /* 每字段负号标志，用于GETEX错误码解析。 */

                        /* 每字段是否至少读到一个数字，区分缺失与数值0。 */
                        int had[3] = {0, 0, 0};

                        /* 阶段 4｜核实范围状态。从 +HTTPGETEX 结果中读取状态。416 终止读到的范围，非 206 时停止，防止将返回整份文件的 200 当作分段重复输出。 */
                        if(!(rx[k] == '+' && rx[k + 1] == 'H' && rx[k + 2] == 'T' && rx[k + 3] == 'T' &&
                             rx[k + 4] == 'P' && rx[k + 5] == 'G' && rx[k + 6] == 'E' && rx[k + 7] == 'T' &&
                             rx[k + 8] == 'E' && rx[k + 9] == 'X' && rx[k + 10] == ':'))
                        {
                            continue;    /* 当前候选不是完整结果标记，继续搜索下一个位置。 */
                        }

                        /* 跳过11字节HTTPGETEX标记，开始解析字段。 */
                        j = k + 11;

                        /* 在接收范围内读取最多三个字段，非数字/分隔符时停止。 */
                        while(j < rxlen && idx < 3)
                        {
                            /* 读取当前响应解析字节，避免字符串函数越界。 */
                            unsigned char c = rx[j];

                            if(c == '-')    /* 识别当前字段的负号，主要供客户端错误码使用。 */
                            {
                                neg[idx] = 1;    /* 记录当前字段需要取负值。 */
                                j++;
                            }
                            else if(c >= '0' && c <= '9')
                            {
                                /* 负号检查之后处理十进制数字。
                                 * 按十进制扩展字段值，原实现未检查整数溢出。 */
                                v[idx]   = v[idx] * 10 + (int)(c - '0');
                                had[idx] = 1;    /* 标记该字段已有数值内容。 */
                                j++;
                            }
                            else if(c == ',')    /* 逗号结束当前字段，切换到下一项。 */
                            {
                                idx++;    /* 推进错误码、HTTP状态码、长度三字段索引。 */
                                j++;
                            }
                            else
                            {
                                break;
                            }
                        }

                        /* 恢复错误码符号，缺失时保留哨兵99。 */
                        gx_err  = had[0] ? (neg[0] ? -v[0] : v[0]) : 99;
                        gx_code = had[1] ? v[1] : -1;    /* 保存HTTP状态码，缺失时为-1。 */
                        gx_len  = had[2] ? v[2] : -1;    /* 保存结果长度，未报告时为-1。 */
                        break;
                    }
                }
                shell_print(sh, "  => err=%d  http=%d  len=%d", gx_err, gx_code, gx_len);
            }

            /* 416表示请求偏移越界，按本命令判据结束；后续短段、错误及200段上限也会终止 */
            if(gx_code == 416)    /* Range起点越界，按本命令规则认为资源结束。 */
            {
                shell_print(sh, "-> 416：start=%d 超出资源末尾，全文已取完", start_pos);
                break;
            }

            /* 只接受 206。200 说明服务器忽略了 Range，继续循环会重复取全文
             * 仅接受部分内容206，其他状态停止分段以免重复下载全文。 */
            if(gx_code != 206)
            {
                shell_print(sh, "-> http=%d 不是 206，服务器没按 Range 返回，停止", gx_code);
                shell_print(sh, "   若这里是 200，说明该服务器不支持 Range");
                break;
            }

            /* 阶段 5｜提取有效正文。HTTPREAD 的前缀、模组公布的字节数和尾部结果码共同决定可用区间；正文里的 CR、LF 或 OK 字节不能无条件裁剪。 */
            {
                /* 清理上一阶段残留RX字节，避免误匹配旧关键字。 */
                (void)uart_fifo_read(dev, rx, sizeof(rx));

                /* 读取并处理驱动暴露的UART错误状态，原流程忽略返回值。 */
                (void)uart_err_check(dev);
                rxlen = 0;    /* 开始新接收阶段，旧缓冲内容不再计为有效。 */

                /* 取得读取正文命令的字节数。 */
                txlen = (int)strlen("AT+HTTPREAD=10\r");
                for(i = 0; i < txlen; i++)
                {
                    /* 发送读取正文命令当前字节。 */
                    uart_poll_out(dev, "AT+HTTPREAD=10\r"[i]);
                }

                /* 接收最长4000 ms或直到缓冲满，不按正文内容匹配关键字。 */
                rc       = at2_pump(dev, rx, (int)sizeof(rx), &rxlen, NULL, 4000);
                rd_error = 0;    /* 每段读正文前清除上次ERROR标志。 */

                /* 短响应含ERROR时按模组拒绝读取处理；避免大正文中的同名字符串误判。 */
                if(rxlen > 0 && rxlen <= 16 && at2_rx_has_tok(rx, rxlen, "ERROR") == 0)
                {
                    rd_error = 1;    /* 记录读取阶段返回了ERROR。 */
                }
                shell_print(sh, "  6/6 http-read  TX%3d RX%3d  %s", txlen, rxlen,
                            rd_error    ? "ERROR"
                            : (rc == 0) ? "END"
                            : (rc == 1) ? "BUF-FULL"
                                        : "TIMEOUT");
                if(rd_error || rxlen <= 0)    /* 模组拒绝或没有数据时放弃本段。 */
                {
                    shell_print(sh, "-> READ 没拿到数据，本段放弃");
                    break;
                }
            }

            /*
             * 剥离应答头：READ 的数据形如
             *   \r\n\r\nCONNECT\r\n<正文>
             * 找 "CONNECT" 七字节，再跳过它后面的 \r 和 \n，剩下就是正文。
             * 正文里也可能出现 CONNECT，所以只取第一个。
             * 默认从接收区起点算正文，找到CONNECT后再后移。 */
            body_off = 0;
            for(i = 0; i + 7 <= rxlen; i++)    /* 搜索首个完整7字节CONNECT标记。 */
            {
                /* 七个连续字节逐一匹配 CONNECT 才将正文起点移到标记后并结束搜索，否则继续检查下一位置。 */
                if(rx[i] == 'C' && rx[i + 1] == 'O' && rx[i + 2] == 'N' && rx[i + 3] == 'N' && rx[i + 4] == 'E' &&
                   rx[i + 5] == 'C' && rx[i + 6] == 'T')
                {
                    body_off = i + 7;    /* 正文候选起点先跳过CONNECT七字节。 */
                    break;
                }
            }

            /* 跳过候选起点处连续CR/LF，也可能跳过正文开头同类字节。 */
            while(body_off < rxlen && (rx[body_off] == '\r' || rx[body_off] == '\n'))
            {
                body_off++;    /* 推进正文起点，始终不超过已接收长度。 */
            }
            body_len = rxlen - body_off;    /* 剩余字节暂计为正文，后续剥离长度之外的应答尾。 */

            /*
             * 用服务器声明的 gx_len 截断正文 —— 这是最权威的长度。
             *
             * 实测：请求 read_len=580，模组实际回 RX=598，剥掉 13 字节 CONNECT 头
             * 后 body_len=585，多出来的 5 字节是模组追加的应答残片 "\r\nOK\r"
             * （完整时是 6 字节 "\r\nOK\r\n"，被 rx[600] 截断时只剩 5 字节）。
             * 而 gx_len 稳定报 580，正是真实正文字节数。
             *
             * 必须切掉：否则 start_pos 会按 585 推进，每段跳过 5 字节真实内容，
             * 30 段累计丢约 142 字节（已实测确认）。
             */
            if(gx_len >= 0 && gx_len < body_len)    /* 报告长度更短时丢弃多收的响应尾部。 */
            {
                shell_print(sh, "   (按服务器声明截断 %d -> %d，切掉应答残片)", body_len, gx_len);
                body_len = gx_len;    /* 将正文限制到模组报告的本段长度。 */
            }

            /* 随后仍检查尾部模式（并非只在gx_len不可用时）：剥除完整的 "\r\nOK\r\n" 若尾部六字节
             * 正好是结果码结束串则剥除；正文同样字节也可能被误判。
             */
            if(body_len >= 6 && rx[body_off + body_len - 6] == '\r' && rx[body_off + body_len - 5] == '\n' &&
               rx[body_off + body_len - 4] == 'O' && rx[body_off + body_len - 3] == 'K' &&
               rx[body_off + body_len - 2] == '\r' && rx[body_off + body_len - 1] == '\n')
            {
                /* 匹配完整CR/LF OK CR/LF后剥除这6字节；当前代码即使gx_len有效也执行。 */
                body_len -= 6;
                shell_print(sh, "   (剥掉尾部 6 字节 \\r\\nOK\\r\\n)");
            }

            if(body_len <= 0)    /* 剥头尾后无正文则终止循环。 */
            {
                shell_print(sh, "-> 剥完应答头没有正文，本段为空，停止");
                break;
            }

            /* 阶段 6｜导出本段并推进偏移。打印带偏移和结束标记的十六进制数据，便于 PC 端检查串口是否丢行；短段或已到上限时结束，再次迭代使用实际进度。
             * 输出段起点和本段有效字节数作为还原边界。 */
            shell_print(sh, "--- DATA start=%d len=%d ---", start_pos, body_len);
            {
                int p;    /* 当前段内十六进制输出行起点。 */

                for(p = 0; p < body_len; p += 16)    /* 每行最多16字节，段尾不足16字节也输出。 */
                {
                    char line[120];    /* 构造单行十六进制文本，包含偏移与完整性标记。 */
                    int n = 0;         /* 当前文本行已写入长度，供后续有界追加。 */
                    int q;             /* 当前输出行中的字节索引。 */

                    /* 输出相对已接收正文总量的全局偏移。 */
                    n += snprintk(line + n, sizeof(line) - n, "[%06d]", total + p);

                    /* 限制一行16字节且不越过本段正文。 */
                    for(q = 0; q < 16 && p + q < body_len; q++)
                    {
                        /* 追加当前正文字节的两位十六进制编码，并更新行长度。 */
                        n += snprintk(line + n, sizeof(line) - n, " %02X", rx[body_off + p + q]);
                    }

                    /* 行尾加 '|' 作完整性标记：串口丢字节会把 '|' 一起丢掉，
                     * 还原脚本看到没有 '|' 结尾就知道这一行不完整。
                     * 实测 SEG 14 丢 2 字节、SEG 18 丢 1 字节，偏移却没跳，
                     * 靠偏移查不出来。
                     * 追加行尾标记，供脚本检查串口日志是否完整。 */
                    n += snprintk(line + n, sizeof(line) - n, " |");
                    shell_print(sh, "%s", line);    /* 提交完整十六进制行。 */
                }
            }

            /* 输出段结束标记，与段头配对。 */
            shell_print(sh, "--- END start=%d len=%d ---", start_pos, body_len);

            total += body_len;    /* 累计已打印正文字节数，不包含剥除的应答头尾。 */
            done_seg++;           /* 仅已处理并输出正文的段计为完成。 */

            /*
             * 判"到末尾"必须看服务器声明的段长度 gx_len，不能看本地收到的
             * body_len。原因：body_len = rxlen - body_off，而 rxlen 被 rx[600]
             * 截断，那 13 字节应答头也占位置，所以 body_len 天然比 seg_len 少
             * 13 左右。用 body_len 判断会把每一段都当成末尾（已实测踩过）。
             */
            if(gx_len >= 0 && gx_len < seg_len)    /* 模组报告本段短于请求时判断最后一段。 */
            {
                shell_print(sh, "-> 服务器只给了 %d 字节（请求 %d），已到资源末尾", gx_len, seg_len);

                /* 按实际保留正文长度推进下一次Range偏移，丢字节时无法自动补齐。 */
                start_pos += body_len;
                break;
            }

            /* 按实际保留正文长度推进下一次Range偏移，丢字节时无法自动补齐。 */
            start_pos += body_len;

            /* 段间留一点时间给 printk 的 DMA 排空，防止 2048 字节缓冲丢数据 */
            k_busy_wait(8000);    /* 忙等8000微秒给串口输出排空时间，不是8秒。 */
        }

        shell_print(sh, "");    /* 在阶段或结果之间输出空行。 */
        shell_print(sh, "=== 总计 %d 段，%d 字节 ===", done_seg, total);
        shell_print(sh, "   用还原脚本把这批 hex 转回文件；缺段时偏移会跳变");

#undef AT2GET_STEP

        return 0;
    }

#endif    /* UART2 的旧 AT 和 HTTP 诊断分支结束。 */

    /* 创建静态子命令表，SPI、UART及其他诊断共用app根入口。 */
    SHELL_STATIC_SUBCMD_SET_CREATE(acts_app_cmds,
#if IS_ENABLED(CONFIG_SPI_2)

        /* 普通硬件分段或连续时钟，用 V3 帧验证双向数据。 */
        SHELL_CMD(spi2swap, NULL, "SPI2 [count] [gap_ms] [Hz] [burst_gap_us] [burst_bytes]", shell_spi2swap),

        /* 固定间隔的 256 字节 DMA 模式，适用于不使用 READY 的配套从机。 */
        SHELL_CMD(spi2swapdma, NULL, "V5 DMA [1..10000 count] [10..1000 gap_ms] [100000..8000000 Hz]", shell_spi2swapdma),

        /* 一个 512 字节物理块容纳两个独立的 V3 帧。 */
        SHELL_CMD(spi2swapblock2, NULL, "V10 512B/2 frames [1..10000 blocks] [0..1000 gap_ms] [100000..8000000 Hz]", shell_spi2swapblock2),

        /* 环形槽的应答比当前请求落后两个块。 */
        SHELL_CMD(spi2circ, NULL, "V11 hardware RX ring/2-block ACK [1..10000 blocks] [0..1000 gap_ms] [100000..8000000 Hz]", shell_spi2circ),
#if IS_ENABLED(CONFIG_FILE_SYSTEM)

        /* app 子表的文件命令。z_shell_find_cmd 按 syntax 匹配，exec_cmd 把源路径和目标文件名传给 shell_spi2file。 */
        SHELL_CMD(spi2file, NULL, "Send a local file at 4 MHz <source path> <destination basename>", shell_spi2file),

        /* 生成可复算的文件，支持指定首发坏块。 */
        SHELL_CMD(spi2filetest, NULL, "Send generated data <1..10000 blocks> <destination basename> [bad block index]", shell_spi2filetest),

        /* 在 app 子命令表中将 spi2ram 绑定到 shell_spi2ram；当前构建需同时启用 Shell、板级 SPI2 和文件系统。 */
        SHELL_CMD(spi2ram, NULL, "Benchmark SPI to UMA503 RAM at 4 MHz <1..10000 blocks> [bad block index]", shell_spi2ram),
#ifdef P4_EMBEDDED_VALIDATION

        /* 仅验证资源固件注册板端 P4 入口，重试相同 ID 可对账。 */
        SHELL_CMD(p4upload, NULL, "Upload embedded M4A [14-digit test localFileId]; reuse ID on retry", shell_p4upload),
#endif
#ifdef P4_LOCAL_UPLOAD
#if P4_SHA_OFFLINE && !P4_READER
        SHELL_CMD(p4sha, NULL, "Offline NOR/SHA <file> <manifest> <sw|hw|no-channel|timeout|contend|kat>", shell_p4sha),
#endif
        /* 从 NOR 读取录音和清单后走正式 P4 上传。不同构建可另注册短样本和离线校验。 */
#if P4_R14_DIAG
        SHELL_CMD(p4gapdump, NULL, "Print 503 PUT evidence after P4 FILE result", shell_p4gapdump),
        SHELL_CMD(p4uploadfile, NULL, "P4 HTTPS upload <m4a path> <manifest path> [--packed4|--packed8|--packed8-first-ready|--packed8-first-ready-burst]", shell_p4uploadfile),
#if P4_FILE10_PACKED_SHORT
        SHELL_CMD(p4clock, NULL, "R14 cumulative clock counters", shell_p4clock),
        SHELL_CMD(p4packed, NULL, "R14 default OFF, ready=ready-off (R13 ready was 1s), only ready-1s enables 1s: 8 <full|ready|ready-off|ready-1s|burst> or <4|8> <first|tail|groups> [crc]", shell_p4packed),
#endif
#elif P4_READER
#ifdef CONFIG_P4_W52_TRIM
        SHELL_CMD_ARG(p4local, NULL, "Offline START_SHORT /NOR:/p4large35.m4a", shell_p4local, 1, 0),
#if P4_V218_MEASURE
        SHELL_CMD_ARG(p4218cal, NULL, "Offline UART timing calibration", shell_p4218cal, 1, 0),
#endif
#if P4_V217_QUIET_TRACE
        SHELL_CMD_ARG(p4quiet, NULL, "Synthetic PAIR: short|long|bad|show|clear", shell_p4quiet, 2, 0),
#endif
#if P4_V217_LIVE
        SHELL_CMD_ARG(p4reconcile, NULL, "Signed INIT/COMPLETE only <m4a path> <manifest path>", shell_p4reconcile, 3, 0),
#endif
#endif
        SHELL_CMD(p4uploadfile, NULL, "P4 HTTPS upload <m4a path> <manifest path>", shell_p4uploadfile),
#else
        SHELL_CMD(p4uploadfile, NULL, "P4 HTTPS upload <m4a path> <manifest path> [--group200]", shell_p4uploadfile),
#if P4_FILE10_PACKED_SHORT
        SHELL_CMD(p4packed, NULL, "P4 FILE10 offline: <4|12.8> <first|tail|groups> [crc]", shell_p4packed),
#endif
#endif
#endif

        /* 以规格文件指定 HTTP 方法和头，将响应写入新文件。 */
        SHELL_CMD(spi2http, NULL, "503 HTTPS <spec> <body> <offset> <bytes> <new-result>", shell_spi2http),

        /* 读取指定文件的字节区间作为 PUT 正文。 */
        SHELL_CMD(spi2putfile, NULL, "503 HTTPS PUT <file> <offset> <bytes> <url>", shell_spi2putfile),

        /* 生成正文并通过直接提供的 URL 做 HTTPS PUT。 */
        SHELL_CMD(spi2put, NULL, "503 HTTPS PUT of generated data <bytes> <url>", shell_spi2put),

        /* 将请求规格分段暂存于 RAM，指定总长及整体 CRC32。 */
        SHELL_CMD(spi2putcfg, NULL, "RAM PUT spec: begin <bytes> <crc32hex> | data <offset> <hex> | clear", shell_spi2putcfg),

        /* 验证已暂存的规格后仅发起一次生成正文的 PUT。 */
        SHELL_CMD(spi2putgen, NULL, "503 HTTPS PUT generated <bytes> using staged RAM spec (single-use)", shell_spi2putgen),

        /* 离线模拟流式消费，在指定字节位置注入失败。 */
        SHELL_CMD(spi2stream, NULL, "8 MHz offline PUT <bytes> <pause_ms> [fail_at_byte]", shell_spi2stream),

        /* 按交付组验证背压和可选坏块补发。 */
        SHELL_CMD(spi2deliver, NULL, "8 MHz RAM delivery <bytes> <hold_ms> [bad block index]", shell_spi2deliver),
#ifdef P4_SPI_SOAK

        /* 离线执行设备查询、RAM 和 QUIET，首错现场可查看和清除。 */
        SHELL_CMD(spi2soak, NULL, "<rounds 1..10> <idle_ms 0..60000> <quiet_ms 0..15000> | show | clear", shell_spi2soak),
#endif

        /* 配对模式每次 READY 连续送两个块，可请求指定时钟。 */
#ifdef SPI_LINK_BATCH_PROBE
        SHELL_CMD(spi2batch, NULL, "[rounds=1..1000 [trigger]] UMA503 batch10 RAM throughput at 12.8 MHz", shell_spi2batch),
#endif
#ifdef SPI_LINK_FILE_BATCH
        SHELL_CMD(spi2ram10, NULL, "FILE10 <1..10000 blocks> [bad block] [--ack-crc|--ack-drop] [--crc-flash] at 12.8 MHz", shell_spi2ram10),
        SHELL_CMD(spi2file10, NULL, "FILE10 <local path> <remote name> at 12.8 MHz", shell_spi2file10),
#endif
        SHELL_CMD(spi2rampair, NULL, "UMA503 RAM <1..10000 blocks> [bad block index] [--hz 100000..12800000] (default 4000000; >8MHz experimental)", shell_spi2rampair),
#endif

        /* GPIO61 双边沿只唤醒等待者，发送之前还会核对实际电平。 */
        SHELL_CMD(spi2swapready, NULL, "V7 READY GPIO61 [1..10000 count] [0..1000 gap_ms] [100000..8000000 Hz]", shell_spi2swapready),

        /* 以低速 GPIO 时钟执行有界的双向 V3 帧诊断。 */
        SHELL_CMD(spi2swapgpio, NULL, "GPIO Mode 3 [count] [gap_ms] [100000..400000 Hz]", shell_spi2swapgpio),

        /* 不发数据的主机入口检查。 */
        SHELL_CMD(spi2entry, NULL, "master idle check; UMA must be slave first", shell_spi2entry),
#endif

/* 只为启用 SPI2 从机的固件编译测试命令。 */
#if defined(CONFIG_SPI_SLAVE) && IS_ENABLED(CONFIG_SPI_2)

        /* 保留旧命令别名，配合固定图案主机使用。 */
        SHELL_CMD(spi2test, NULL, "send 16 zero bytes (alias of spi2test0)", shell_spi2test0),

        /* 注册旧版单帧全零图案命令。 */
        SHELL_CMD(spi2test0, NULL, "send 16 zero bytes over SPI2", shell_spi2test0),

        /* 注册旧版单帧 B0～BF 图案命令。 */
        SHELL_CMD(spi2test1, NULL, "send B0 through BF over SPI2", shell_spi2test1),

        /* 注册当前连续 CRC/序号测试命令。 */
        SHELL_CMD(spi2stress, NULL, "CRC16 continuous test [1..1000], default 100", shell_spi2stress),
#endif    /* 结束当前条件编译分支。 */

        /* 将此子命令绑定到右侧处理函数；仅在所在CONFIG分支启用时注册。 */
        SHELL_CMD(set_config, NULL, "set system config", shell_set_config),
        SHELL_CMD(input, NULL, "input key event", shell_input_key_event),
#ifdef CONFIG_MONKEY_TEST

        /* 将此子命令绑定到右侧处理函数；仅在所在CONFIG分支启用时注册。 */
        SHELL_CMD(monkey, NULL, "monkey test ", shell_monkey_event),
#endif

        /* 将此子命令绑定到右侧处理函数；仅在所在CONFIG分支启用时注册。 */
        SHELL_CMD(btinfo, NULL, "dump bt info", shell_dump_bt_info),
#ifdef CONFIG_UART_2

        /* 将此子命令绑定到右侧处理函数；仅在所在CONFIG分支启用时注册。 */
        SHELL_CMD(at2tx, NULL, "send any AT command to the module over UART2", shell_at2tx),
        SHELL_CMD(at2http, NULL, "run a full HTTP GET over UART2 and show the response head", shell_at2http),
        SHELL_CMD(at2gex, NULL, "range GET over UART2, judge if server supports HTTP Range", shell_at2gex),
        SHELL_CMD(at2get, NULL, "loop-generic range GET, dump hex to console", shell_at2get),
#endif

#ifdef CONFIG_UI_MANAGER

        /* 将此子命令绑定到右侧处理函数；仅在所在CONFIG分支启用时注册。 */
        SHELL_CMD(uistack, NULL, "dump ui stack", shell_dump_uistack),
#endif

        SHELL_SUBCMD_SET_END
    );

/**
 * @brief         处理app根命令的帮助或未识别子命令。
 * @param  shell  [输入] 有效Shell实例，用于帮助和错误输出。
 * @param  argc   [输入] 参数数量，至少1；只有根命令时为1。
 * @param  argv   [输入] 至少argc个有效字符串指针，框架持有；未知参数时读取argv[1]。
 * @retval        SHELL_CMD_HELP_PRINTED：已打印帮助；-EINVAL：未知子命令。
 */
static int cmd_acts_app(const struct shell *shell, size_t argc, char **argv)
{
#ifdef P4_V222_RESTRICT_SHELL
    /* 共用头文件中的诊断回调仍做编译期类型检查。未注册的表由链接器回收。 */
    ARG_UNUSED(acts_app_cmds);
#endif
    /* 已登记的子命令由 Shell 表分派，此函数处理根入口和未知子命令。 */
    if(argc == 1)                         /* 只有app根命令时进入帮助路径。 */
    {
        shell_help(shell);                /* 显示根命令帮助及可用子命令。 */
        return SHELL_CMD_HELP_PRINTED;    /* 通知Shell框架帮助已经输出。 */
    }

    /* 报告未匹配的子命令。 */
    shell_error(shell, "%s unknown parameter: %s", argv[0], argv[1]);

    return -EINVAL;                       /* 根命令收到未知参数。 */
}

#ifdef P4_V222_RESTRICT_SHELL
    /* 只保留受上传状态机保护的业务入口，不公开原始 SPI/AT 或注错命令。 */
    SHELL_STATIC_SUBCMD_SET_CREATE(p4_business_cmds,
        SHELL_CMD(p4uploadfile, NULL, "P4 HTTPS upload <m4a path> <manifest path>", shell_p4uploadfile),
#if P4_V217_LIVE
        SHELL_CMD_ARG(p4reconcile, NULL, "Signed INIT/COMPLETE only <m4a path> <manifest path>", shell_p4reconcile, 3, 0),
#endif
        SHELL_SUBCMD_SET_END
    );
    SHELL_CMD_REGISTER(app, &p4_business_cmds, "Application shell commands", cmd_acts_app);
#else
    /* 登记根命令 app 及其子命令表 acts_app_cmds；匹配 spi2ram 时，Shell 执行该子项保存的处理函数。 */
    SHELL_CMD_REGISTER(app, &acts_app_cmds, "Application shell commands", cmd_acts_app);
#endif
#endif
