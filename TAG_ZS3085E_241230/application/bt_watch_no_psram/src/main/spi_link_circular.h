/* V11 环形 DMA 主机压测，每次 READY 授权交换一个 512 字节块。从机双槽轮换使 ACK 延后两块，开头两次读出的是流水历史。
 * 由 app spi2circ 分派至 shell_spi2circ；它经 spi_acts_spi2_circular_transfer 交换块，并在返回 Shell 前关闭环。 */
#ifndef ATS_SPI_LINK_CIRCULAR_H_
#define ATS_SPI_LINK_CIRCULAR_H_
#define CIRC_MASTER 0xc3u    /* V11 主机测试块的方向标识，避免接收方误用文件协议。 */
#define CIRC_SLAVE 0x3cu     /* 期待从机在两个逻辑槽中返回此方向。 */
#define CIRC_ACK_DELAY 2u    /* 两个环形槽提前预装的回复形成两块流水延迟。 */
static bool s_swap_file_used;    /* 一旦使用文件会话便锁定模式，防止压测改变已同步的槽位。 */

/**
 * @brief        执行 V11 双槽环形 DMA 主机回环压测。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]可选目标块数 1～10000、间隔 0～1000 ms 和请求频率 100000～8000000 Hz。
 * @retval       0 为全部目标块通过，负值表示参数、模式、READY、驱动或确认失败。
 * @note         默认请求 4 MHz，一次 READY 授予一个 512 字节块；补发两块取回流水尾部确认。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2circ, ...) 分派。
 * @note         阶段 1 校验测试边界 → 2 取得 READY 和唤醒锁 → 3 填充并排空确认流水 → 4 结束授权并汇报。
 */
static int shell_spi2circ(const struct shell *sh, size_t argc, char *argv[])
{
    static uint16_t sid;          /* sid 是跨命令递增的会话号，用来识别旧应答。 */

    /* config 是本次验证用的 SPI 主机配置，解析后的 hz 在 open 前写入。 */
    struct spi_config config = {
        .frequency = 4000000u,    /* 以 4 MHz 请求 SCK，实际档位由 SPI2 时钟驱动选择。 */

        /* 主机产生时钟，CPOL 与 CPHA 同时置位对应模式 3，每字八位。 */
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA |
                     SPI_WORD_SET(8),
    };
    const struct device *dev;     /* dev 借用设备模型注册的 SPI2 实例，交给开环、交换和关闭接口。 */

    /* count 是数据块目标数，gap 是块间毫秒数，hz 是请求频率；默认一块、无等待、4 MHz。 */
    unsigned long count = 1, gap = 0, hz = 4000000u;

    /* i 是物理交换轮次，good 只计验证通过的数据块，attempts 包含流水线填充和排空。 */
    unsigned int i, good = 0, attempts = 0;

    /* start 在打印 START 后、开环前采样；elapsed 是到 READY 收尾的毫秒数。waited 是单次等 READY 的微秒数。 */
    uint32_t start, elapsed, waited;
    uint64_t wait_total = 0;      /* wait_total 累加每次等 READY 的微秒数，结尾打印总等待时间。 */
    char *end;                    /* end 指向 strtoul 停止处，*end 非零表示还有未解析的字符。 */

    /* ret 记录握手与传输结果，close_ret 独立保存驱动关闭结果以便保留首错。 */
    int ret, close_ret;

    /* 阶段 1｜校验测试边界。argc 包含命令名，超过 4 表示多于三个可选参数；返回 -EINVAL，此时尚未持锁或开启 SPI。 */
    if(argc > 4)
    {
        return -EINVAL;
    }

    if(argc > 1)                  /* 提供第一项可选参数才指定测试块数，省略时只验证一个块。 */
    {
        /* 空串、有残留字符或块数超出 1～10000 都直接退出，不启动设备。 */
        count = strtoul(argv[1], &end, 10);
        if(!argv[1][0] || *end || count < 1 || count > 10000)
        {
            return -EINVAL;
        }
    }

    if(argc > 2)                  /* 第二项可选参数给出块间等待毫秒数，省略时不插入等待。 */
    {
        /* 间隔须完整解析且不超过 1000 ms；空串、尾随内容或超限均退出。 */
        gap = strtoul(argv[2], &end, 10);
        if(!argv[2][0] || *end || gap > 1000)
        {
            return -EINVAL;
        }
    }

    if(argc > 3)                  /* 第三项可选参数覆盖 SCK 请求频率，省略时沿用 4 MHz。 */
    {
        /* 空串、尾随字符或请求频率不在 100 kHz～8 MHz 内都拒绝。 */
        hz = strtoul(argv[3], &end, 10);
        if(!argv[3][0] || *end || hz < 100000 || hz > 8000000)
        {
            return -EINVAL;
        }
    }

    /* 阶段 2｜取得 READY 和唤醒锁。文件模式或旧协议已用过，或 READY 已用过但从未进入环形模式，均返回 -EPERM。
     * 模式兼容才查找 SPI2、持唤醒锁并建立 READY；建立失败由本命令解锁。 */
    if(s_swap_file_used || s_ready_legacy_used || (s_ready_used && !s_swap_circular_used))
    {
        return -EPERM;
    }

    /* 按板级配置名查找 SPI2 驱动对象。 */
    dev = device_get_binding(CONFIG_SPI_2_NAME);
    if(!dev)                      /* 设备模型中找不到 SPI2 时退出命令，尚未持唤醒锁。 */
    {
        return -ENODEV;
    }

    config.frequency = hz;        /* 将已验证频率写入本次调用的配置。 */

    /* 引脚切换和 DMA 期间保持系统唤醒。 */
    sys_wake_lock(FULL_WAKE_LOCK);
    ret = swap_ready_begin();     /* 建立 GPIO 电平输入、双边沿回调和等待机制。 */
    if(ret)                       /* READY 建立失败时输出对应诊断并释放本命令的唤醒锁，跳过开环。 */
    {
        /* -EPERM 表示链路已经禁止普通传输，需与初始化硬件故障区分。 */
        if(ret == -EPERM)
        {
            shell_error(sh, "SPI11 BLOCKED ret=%d; reboot both peers after a link fault", ret);
        }
        else
        {
            shell_error(sh, "SPI11 READY begin failed ret=%d", ret);
        }

        /* READY 初始化未通过时尚未打开 SPI，直接释放唤醒锁。 */
        sys_wake_unlock(FULL_WAKE_LOCK);
        return ret;               /* 在未发时钟时将 READY 初始化故障返回。 */
    }

    /* 成功取得 READY 后记录环形模式的使用历史。 */
    s_swap_circular_used = true;

    if(++sid == 0)                /* 递增后的会话号若回绕为零就再加一，线上会话号始终非零。 */
    {
        ++sid;                    /* 跳过保留给空闲回复的零会话号。 */
    }

    shell_print(sh, "SPI11 START sid=%u target=%u bytes=512 payload=480 ack_delay=2 hz=%u gap_ms=%u", sid,
                (unsigned int)count, (unsigned int)hz, (unsigned int)gap);
    start = k_uptime_get_32();    /* 让驱动开关和末块处理也进入本次耗时统计。 */

    /* 阶段 3｜填充并排空确认流水。每块经 spi_acts_spi2_circular_transfer 完成全双工交换。CIRC_ACK_DELAY 表示应答落后两块；尾部再发两笔才能检查最后的 DATA。 */
    ret = spi_acts_spi2_circular_open(dev, &config);

    /* 环形会话建立失败，由 end 收尾 READY 和唤醒锁；open 处理自身资源。 */
    if(ret)
    {
        /* 驱动没有打开，无需调用 close，直接处理 READY 清理。 */
        goto end;
    }

    /* 额外发送两个块以读出最后两笔请求的延迟 ACK。 */
    for(i = 0; i < count + CIRC_ACK_DELAY; ++i)
    {
        /* 填充包含两个 V3 逻辑帧的本轮物理块。 */
        swap_block_frame(s_swap_tx, CIRC_MASTER, sid, (uint16_t)i);

        /* 检查保持电平，只有匹配才允许启动本块时钟。 */
        ret = swap_ready_wait(&waited);
        wait_total += waited;     /* 每笔等待都计入总量，单凭一笔成功不能推断整轮通过。 */

        if(ret)                   /* 等待本块 READY 失败就退出循环，转入环形通道关闭。 */
        {
            break;
        }

        swap_ready_consume();     /* 先标记当前授权已消费，下一块必须等相反电平。 */
        ++attempts;               /* 实际驱动调用计数包含随后失败的传输。 */

        /* 交换一个完整 512 字节物理块。 */
        ret = spi_acts_spi2_circular_transfer(dev, s_swap_tx, s_swap_rx);
        if(ret)                   /* 环形交换出错时不能验证本块应答，退出并关闭驱动。 */
        {
            break;
        }

        /* 开头两个历史块也须通过双槽 CRC、图案和配对检查。 */
        ret = swap_block_check(s_swap_rx, CIRC_SLAVE);

        /* 任一逻辑帧校验失败，或流水填满后应答会话号不符、序号不是 i - CIRC_ACK_DELAY，均打印两帧头并以 -EIO 收尾。 */
        if(ret || (i >= CIRC_ACK_DELAY &&
                   (swap_u16(s_swap_rx + 2) != sid || swap_block_sequence(s_swap_rx) != i - CIRC_ACK_DELAY)))
        {
            /* 输出本次接收的会话号和块号，定位是否读到陈旧 ACK。 */
            shell_error(
                sh, "SPI11 ACK fail at=%u chk=%d sid=%u seq=%u", i, ret, swap_u16(s_swap_rx + 2),
                swap_block_sequence(s_swap_rx));
            shell_print(sh, "SPI11 RX headers frame0/frame1 (16 bytes each):");

            /* 输出首槽头部，便于独立检查方向、会话、序号。 */
            shell_hexdump(sh, s_swap_rx, 16);

            /* 同时输出第二槽开头以核实两帧的边界。 */
            shell_hexdump(sh, s_swap_rx + SWAP_SIZE, 16);
            ret = -EIO;
            break;                /* 不能容忍半槽或历史错位，本次按链路错误退出。 */
        }

        /* 前 CIRC_ACK_DELAY 帧用于填满应答流水线，随后校验通过的帧才计入 good。 */
        if(i >= CIRC_ACK_DELAY)
        {
            ++good;               /* 历史块不计入有效吞吐量。 */
        }

        /* 指定了间隔且还有下一帧才休眠，末帧不额外延迟收尾。 */
        if(gap && i + 1u < count + CIRC_ACK_DELAY)
        {
            k_msleep(gap);        /* 留下用户要求的块间停顿，末块后不再额外睡眠。 */
        }
    }

    /* 阶段 4｜结束授权并汇报。传输和验帧都成功才再等一次 READY，确认对端完成末块重装；有错误则直接关闭驱动。
     * swap_ready_end 恢复 GPIO，结果只计已确认载荷，退出时归还唤醒锁。 */
    if(!ret)
    {
        /* 观察末次 READY，此处不调用 swap_ready_consume，因此不会消费下一次授权。 */
        ret = swap_ready_wait(&waited);
        wait_total += waited;     /* 将末次 READY 的等待微秒数计入总量。 */
    }

    /* 完成时按驱动约定关闭本次环形主机会话。 */
    close_ret = spi_acts_spi2_circular_close(dev);

    if(!ret)                      /* 传输已有错误时保留首错，否则将关闭通道的结果交给 Shell。 */
    {
        ret = close_ret;          /* 仅在没有更早的错误时使用驱动收尾错误。 */
    }
end:
    /* 注销 READY 中断并恢复引脚配置，必要时锁存故障。 */
    ret     = swap_ready_end(ret);

    /* 用同一时间基准求整个压测实际耗时。 */
    elapsed = k_uptime_get_32() - start;

    /* 有效吞吐量 = good × 每块有效字节数 × 1000 ÷ elapsed（毫秒）；耗时为零时报告 0。 */
    shell_print(
        sh, "SPI11 RESULT sid=%u good=%u target=%u tx_blocks=%u ms=%u payload_Bps=%u ready_us=%llu ret=%d %s",
        sid, good, (unsigned int)count, attempts, elapsed,
        elapsed ? (unsigned int)((uint64_t)good * SWAP_BLOCK_PAYLOAD * 1000u / elapsed)
                : 0u,
        (unsigned long long)wait_total, ret, ret ? "FAIL" : "PASS");

    /* 退出后允许系统恢复正常低功耗策略。 */
    sys_wake_unlock(FULL_WAKE_LOCK);
    return ret;                   /* 传回驱动、授权、校验或收尾的实际结果。 */
}
#endif
