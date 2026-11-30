/* SPI2 有限帧收发实现，由 spi_acts.c 在配置函数之后引入。PDMA 搬运字节，调用线程轮询通道与 SPI 线端状态。 */
#ifndef SPI_ACTS_SPI2_DMA_H_    /* 防止同一编译单元重复定义静态缓冲和入口。 */
#define SPI_ACTS_SPI2_DMA_H_

/* 仅在 LEOPARD 使用物理 DMA 驱动时具备寄存器和通道实现。 */
#if defined(CONFIG_SOC_SERIES_LEOPARD) && defined(CONFIG_PDMA_ACTS)
#define SPI2_DMA_BYTES 512u           /* 最大帧 512 字节，同时接受旧诊断的 256 字节帧。 */
#define SPI2_DMA_TIMEOUT_US 40000u    /* 从发出 SPI 请求开始计时，收发轮询上限 40 ms。 */
/* 通道寄存器从 DMA 基址后第一个 0x100 字节窗口开始，各通道占一个窗口。
 * 用物理通道号及寄存器偏移计算 MMIO 地址。 */
#define SPI2_DMA_REG(ch, off) (DMA_REG_BASE + ((uint32_t)(ch) + 1u) * 0x100u + (off))

    /* 四字节对齐的 512 字节 PDMA 发送源。上层先装好 s_swap_tx，再由驱动复制到这里；总线锁覆盖硬件读取期间。 */
    static uint8_t spi2_dma_tx[SPI2_DMA_BYTES] __aligned(4);

    /* 连续 1024 字节的 PDMA 接收目的区。有限模式取首部，循环模式轮用偏移 0、512 的两个槽，完成后复制到调用者的 rx。 */
    static uint8_t spi2_dma_rx[2u * SPI2_DMA_BYTES] __aligned(4);

    /* 若无法确认 DMA 已停止，保留通道和缓冲区，避免仍在进行的写入破坏下一请求。 */
    static bool spi2_dma_faulted;     /* 停通道失败后锁存，后续请求拒绝复用缓冲。 */
    static bool spi2_dma_reported;    /* 仅第一次成功输出通道与剩余计数。 */

/**
 * @brief     判断整个地址区间能否由片内 SRAM 容纳。
 * @param  p  [输入]区间起始地址，仅比较数值。
 * @param  n  [输入]区间长度，单位字节。
 * @retval    true 表示区间位于 SRAM 内且末地址计算无溢出，否则为 false。
 * @note      供静态中转缓冲的 DMA 可达性检查。
 */
static bool spi2_dma_internal_ram(const void *p, size_t n)
{
    /* 核对暂存区边界。用 CONFIG_SRAM_BASE_ADDRESS 和以 KiB 表示的 CONFIG_SRAM_SIZE 核对整个区间；
     * 加法回绕或跨出范围都会拒绝 DMA，调用者可在取得总线前退出。
     */
    uintptr_t a = (uintptr_t)p;    /* a 保存 p 的整数地址，用片内 SRAM 上下界核对整个缓冲区。 */

    return a >= CONFIG_SRAM_BASE_ADDRESS && a + n >= a && a + n <= CONFIG_SRAM_BASE_ADDRESS + CONFIG_SRAM_SIZE * 1024u;
}

/**
 * @brief           配置一次性、单块、字节宽度的 SPI2 DMA 请求。
 * @param  dma      [输入]已绑定的非空 PDMA 设备。
 * @param  spi      [输入]SPI2 寄存器块，非空。
 * @param  channel  [输入]已申请的物理通道编号。
 * @param  tx       [输入]真为内存到 TXDAT，假为 RXDAT 到内存。
 * @param  len      [输入]搬运字节数，不能超过对应静态缓冲区。
 * @retval          返回 dma_config 的状态，0 表示描述符已提交。
 * @note            描述结构位于调用栈；当前 PDMA 驱动在配置调用中写入寄存器。
 */
static int spi2_dma_config_channel(const struct device *dma, struct acts_spi_controller *spi, int channel, bool tx,
                                   size_t len)
{
    /* block 记录一块的两个端点和字节数，由 config.head_block 引用。 */
    struct dma_block_config block = {0};

    /* config 描述物理通道的请求源、宽度和方向，dma_config 同步读取。 */
    struct dma_config config      = {0};

    /* 描述单次通道。RX 从固定 RXDAT 写入 spi2_dma_rx，TX 从 spi2_dma_tx 写固定 TXDAT；dma_slot
     * 由 CONFIG_SPI_2_DMA_ID 给出。两端按字节搬运，首块没有 reload，dma_config 的错误交给调用者。
     * 单通道此次处理 len 字节；收发两次配置使用同一总长度。
     */
    block.block_size           = len;

    /* TX 从内部发送缓冲取数，RX 从 SPI 接收寄存器 RXDAT 取数。 */
    block.source_address       = tx ? (uint32_t)spi2_dma_tx : (uint32_t)&spi->rxdat;

    /* TX 写入 TXDAT 启动串行发送，RX 写入内部接收缓冲等验证后交付。 */
    block.dest_address         = tx ? (uint32_t)&spi->txdat : (uint32_t)spi2_dma_rx;
    config.block_count         = 1;         /* 本次使用一个描述块，结束后不自动转入后继块。 */
    config.head_block          = &block;    /* 交给 dma_config 的首描述块持有本次地址和长度。 */

    /* 选择 SPI2 外设请求号，物理 DMA 通道已由调用者另行取得。 */
    config.dma_slot            = CONFIG_SPI_2_DMA_ID;

    /* TX 的源为内存、RX 的源为外设，由这个方向决定哪一端固定地址。 */
    config.channel_direction   = tx ? MEMORY_TO_PERIPHERAL : PERIPHERAL_TO_MEMORY;

    /* 两端均使用一字节访问宽度，对应线上每个 8 位数据字。 */
    config.source_data_size    = config.dest_data_size = 1;

    /* 两端采用突发长度 8，PDMA 驱动不会为本次置单元素传输位。 */
    config.source_burst_length = config.dest_burst_length = 8;

    return dma_config(dma, channel, &config);
}

/**
 * @brief           请求停止通道并回读 START 位。
 * @param  dma      [输入]非空的 PDMA 设备。
 * @param  channel  [输入]物理通道编号，负数代表尚未取得通道。
 * @retval          0 表示无需停止或已停止；返回 dma_stop 错误，或回读超时的 -ETIMEDOUT。
 * @note            2 ms 计时从 dma_stop 返回后开始，不约束该驱动调用自身的等待。
 */
static int spi2_dma_stop_channel(const struct device *dma, int channel)
{
    uint32_t start;    /* start 保存发出停机请求后的周期数，用于限制 START 位清零的等待时间。 */
    int ret;           /* ret 保存 dma_stop 的结果；请求失败时直接返回，成功才轮询硬件。 */

    /* 停止并回读通道。通道号为负表示从未申请。dma_stop 只发停止命令，还须轮询偏移 0x04 的 DMA_START_START（bit0）；
     * 2 ms 内未清零返回 -ETIMEDOUT，由调用者隔离缓冲。
     */
    if(channel < 0)
    {
        return 0;
    }

    ret = dma_stop(dma, channel);
    if(ret)            /* dma_stop 报错时无法证实已停，原错误交给调用者决定是否隔离通道。 */
    {
        return ret;
    }

    start = k_cycle_get_32();

    while(sys_read32(SPI2_DMA_REG(channel, 0x04u)) & 1u)
    {
        /* START 连续 2000 µs 仍未清零则报超时，上层保留通道以免重复分配。 */
        if(k_cyc_to_us_floor32(k_cycle_get_32() - start) >= 2000u)
        {
            return -ETIMEDOUT;
        }
    }
    return 0;
}
#endif

/**
 * @brief          用两个有限长度的 PDMA 通道完成一帧 SPI2 全双工交换。
 * @param  dev     [输入]已绑定的 SPI2 设备对象，非空，由设备模型持有。
 * @param  config  [输入]非空，主机、Mode 3、8 位、硬件片选 0，请求 100 kHz～8 MHz；实际频率还受 HOSC 分频档限制。
 * @param  tx      [输入]非空，可读至少 len 字节，同步调用期间有效。
 * @param  rx      [输出]非空，可写至少 len 字节，通过全部完成检查后才复制到此处。
 * @param  len     [输入]一帧的字节数，只接受 256 或 512。
 * @retval         0 表示已交付整帧。-EINVAL 为配置或长度无效，-ENOTSUP 为平台、实例或内部 SRAM 条件不符，-ENODEV 为 DMA 设备不可用，-EIO 为硬件状态异常，-ETIMEDOUT 为完成或停止回读超时。时钟和 DMA 驱动错误原样返回。
 * @note           阶段 1 检查交换条件 → 2 独占设备并申请通道 → 3 准备收发缓冲和时钟 → 4 配置有限双向传输 →
 *                 5 打开片选并启动读写 → 6 核对线上完成条件 → 7 停止请求并回收通道 → 8 提交接收结果。
 * @note           线程持唤醒锁调用。先取得总线锁，再布置 RX 和 TX，轮询期间允许中断；任一路无法确认停机时，两通道与静态缓冲区保留至重启。
 */
int spi_acts_spi2_transceive_dma(const struct device *dev, const struct spi_config *config, const uint8_t *tx,
                                 uint8_t *rx, size_t len)
{
#if defined(CONFIG_SOC_SERIES_LEOPARD) && defined(CONFIG_PDMA_ACTS)
    /* cfg 指向本实例的静态板级参数，从中取得控制器、时钟和复位编号。 */
    const struct acts_spi_config *cfg;

    /* data 指向本 SPI 实例的运行上下文，获取总线锁和清除配置缓存都经它。 */
    struct acts_spi_data *data;

    /* spi 指向 cfg->spi 的寄存器组，切换请求和片选并查询 FIFO 状态。 */
    struct acts_spi_controller *spi;

    /* dma 由 CONFIG_DMA_0_NAME 绑定；两路物理通道都在这台控制器上申请。 */
    const struct device *dma;

    /* rs 和 ts 分别接收 RX、TX 的 busy 快照，两端都停下后才核对各自的原始余量。 */
    struct dma_status rs = {0}, ts = {0};

    /* rxch、txch 是所持收发通道号，初值 -1 表示未取得。ret 保留首错；
     * rxstop、txstop 分别判定两路能否安全归还，任一路失败都保留两路。
     */
    int rxch             = -1, txch = -1, ret = 0, rxstop, txstop;

    /* start 记录片选有效的周期，status 保存 SPI 状态，
     * rxrem 与 txrem 是两个通道各自剩余的字节数，初值均为整帧。
     */
    uint32_t start, status = 0u, rxrem = (uint32_t)len, txrem = (uint32_t)len;

    /* selected 记录是否已拉低片选，configured 记录 SPI 是否已配好，分别决定清理时要恢复什么。 */
    bool selected            = false, configured = false;

    /* operation 是允许的完整操作字，限定四线主机时序为 Mode 3 且每字 8 位。 */
    const uint32_t operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8);

    /* 阶段 1｜检查交换条件。只支持指定主机格式及 256 或 SPI2_DMA_BYTES 字节；静态收发缓冲须通过 spi2_dma_internal_ram。
     * 输入、实例或绑定失败直接返回，尚未占用通道。
     */
    if(!dev || !config || !tx || !rx || (len != 256u && len != SPI2_DMA_BYTES) || config->operation != operation ||
       config->cs || config->slave || config->frequency < 100000u || config->frequency > 8000000u)
    {
        return -EINVAL;
    }

    cfg  = DEV_CFG(dev);     /* 读取 SPI 的静态板级配置，后面用其时钟号等字段核实设备。 */
    data = DEV_DATA(dev);    /* 取出设备运行数据，供总线锁和配置缓存共用。 */
    spi  = cfg->spi;         /* 用板级配置中的指针找到本实例的控制与 FIFO 寄存器。 */

    /* 仅支持四线 SPI2 专用路径；实例不符、三线或常规 DMA 已启用都在申请通道前拒绝。 */
    if(cfg->clock_id != CLOCK_ID_SPI2 || cfg->spi_3wire || cfg->flag_use_dma)
    {
        return -ENOTSUP;
    }

    /* 内部 TX 或 RX 缓冲的 len 字节超出允许的 SRAM 范围就退出，尚未拿锁。 */
    if(!spi2_dma_internal_ram(spi2_dma_tx, len) || !spi2_dma_internal_ram(spi2_dma_rx, len))
    {
        return -ENOTSUP;
    }

    dma = device_get_binding(CONFIG_DMA_0_NAME);
    if(!dma)                 /* 找不到物理 DMA 设备时返回 -ENODEV，尚未分配通道。 */
    {
        return -ENODEV;
    }

    /* 阶段 2｜独占设备并申请通道。总线锁保护共享缓冲。故障隔离时跳过通道申请；0xff 请求任一可用编号，两次申请部分成功时由 cleanup 停止已取得的通道。 */
    spi_context_lock(&data->ctx, false, NULL);

    if(spi2_dma_faulted)     /* 历次停机遗留隔离标志时不接触共享缓冲，release 只归还本轮总线锁。 */
    {
        ret = -EIO;
        goto release;
    }

    rxch = dma_request(dma, 0xffu);
    if(rxch < 0)             /* RX 申请返回负值时未持有任何通道，release 归还总线锁。 */
    {
        ret = rxch;
        goto release;
    }

    txch = dma_request(dma, 0xffu);
    if(txch < 0)             /* TX 申请返回负值时 RX 已分到手，由 cleanup 停止并回收 RX。 */
    {
        ret = txch;
        goto cleanup;
    }

    /* 阶段 3｜准备收发缓冲和时钟。复制 TX 并用 0xa5 填充 RX 供诊断；清配置缓存后重新核实时钟与位宽。配置失败保留原错误码转清理。 */
    memcpy(spi2_dma_tx, tx, len);
    memset(spi2_dma_rx, 0xa5, len);
    data->ctx.config = NULL;
    ret              = spi_acts_configure(cfg, data, config);
    if(ret)                  /* SPI 时钟或格式配置失败时不启动通道，转 cleanup 回收已有资源。 */
    {
        goto cleanup;
    }

    configured = true;

    /* 阶段 4｜配置有限双向传输。选中前保持 SS 高、屏蔽请求，用 spi2_dma_config_channel 配置相同长度的 RX/TX。
     * 先开 FIFO、DMB，再启动 RX、TX；任一命令失败都不会提交接收数据。
     */
    spi->ctrl = (spi->ctrl & ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_CLK_SEL_MASK | SPI_CTL_DMS_MASK | SPI_CTL_TX_DRQ_EN |
                               SPI_CTL_RX_DRQ_EN | SPI_CTL_TX_FIFO_EN | SPI_CTL_RX_FIFO_EN)) |
                SPI_CTL_SS;

    /* 对旧 SPI 异常标志写一清除，使后续轮询看到本笔传输的错误。 */
    spi->status = SPI_STATUS_ERR_MASK;
    ret         = spi2_dma_config_channel(dma, spi, rxch, false, len);
    if(ret)                  /* RX 描述下发失败时不配置 TX，转 cleanup。 */
    {
        goto cleanup;
    }

    ret = spi2_dma_config_channel(dma, spi, txch, true, len);
    if(ret)                  /* TX 描述下发失败时 RX 已配置但还未启动，由 cleanup 撤销准备。 */
    {
        goto cleanup;
    }

    spi->bc = len;           /* BC 记录本笔交换的字节数，有限长度约束主机发出的时钟。 */

    /* 接通 DMA 时钟路径并打开两路 FIFO，让通道可以承接收发请求。 */
    spi->ctrl |= SPI_CTL_CLK_SEL_DMA | SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN;
    __asm__ volatile("dmb" ::: "memory");
    ret = dma_start(dma, rxch);
    if(ret)                  /* RX 未启动便无法接住第一字节，转 cleanup，不启动 TX。 */
    {
        goto cleanup;
    }

    ret = dma_start(dma, txch);
    if(ret)                  /* TX 启动失败时 RX 已启动，须由 cleanup 停两路，不能直接放锁。 */
    {
        goto cleanup;
    }

    /* 阶段 5｜打开片选并启动读写。清 SPI_CTL_SS 拉低硬件片选，放开 RX/TX DMA 请求和双向模式。
     * 后续轮询按此时刻计时，SPI2_DMA_TIMEOUT_US 为 40 ms。

     * 拉低硬件片选，使从机从当前块的第一个字节开始采样。 */
    spi->ctrl &= ~SPI_CTL_SS;
    selected = true;         /* 标记片选已经有效，任何后续失败都必须经过释放片选的收尾。 */

    /* 用本机周期开始计算一次有限交换的超时预算。 */
    start    = k_cycle_get_32();

    /* 放行 RX、TX 请求并切换全双工，随后两路通道才随 SCK 推进。 */
    spi->ctrl |= SPI_CTL_RX_DRQ_EN | SPI_CTL_TX_DRQ_EN | SPI_CTL_WR_MODE_READ_WRITE;

    /* 阶段 6｜核对线上完成条件。先查两端运行状态；停止时直接读各通道 RC 低 20 位，避免 dma_acts_get_status 把提前停止误报为余零。
     * 还需 TX 空、BUSY 清且 RX 空；超时报 -ETIMEDOUT，残数或状态错报 -EIO。
     */
    for(;;)
    {
        ret = dma_get_status(dma, rxch, &rs);
        if(ret)              /* RX 状态读取失败时该快照无效，退出轮询并经 cleanup 停两路。 */
        {
            break;
        }

        ret = dma_get_status(dma, txch, &ts);
        if(ret)              /* TX 状态读取失败时无法证实有限发送已完成，退出轮询并调用 cleanup。 */
        {
            break;
        }

        status = spi->status;

        /* SPI_STATUS_ERR_MASK 任一位置位都按总线错误退出，本帧不交付。 */
        if(status & SPI_STATUS_ERR_MASK)
        {
            ret = -EIO;
            break;
        }

        /* RX 和 TX 都报告空闲后才核对原始 RC；任何一侧仍忙都须继续轮询。 */
        if(!rs.busy && !ts.busy)
        {
            /* 从 RX 通道 RC 的低 20 位取剩余字节数，校验收完这一块。 */
            rxrem = sys_read32(SPI2_DMA_REG(rxch, 0x1cu)) & 0xfffffu;

            /* 从 TX 通道独立取得剩余字节数，排除发送提前停止的情况。 */
            txrem = sys_read32(SPI2_DMA_REG(txch, 0x1cu)) & 0xfffffu;

            /* 任一通道已停却还剩字节说明提前结束，按 -EIO 回收并丢弃本帧。 */
            if(rxrem || txrem)
            {
                ret = -EIO;
                break;
            }

            /* TX FIFO 空且 SPI 已不忙才算时钟结束；否则还要继续等。 */
            if((status & SPI_STATUS_TX_EMPTY) && !(status & SPI_STATUS_BUSY))
            {
                /* 线上已经空闲但 RX FIFO 未空，数据未被完整搬走，按 -EIO 处理。 */
                if(!(status & SPI_STATUS_RX_EMPTY))
                {
                    ret = -EIO;
                }
                break;
            }
        }

        /* 从片选拉低起达到 SPI2_DMA_TIMEOUT_US 仍未完成，通知 cleanup 收尾并报超时。 */
        if(k_cyc_to_us_floor32(k_cycle_get_32() - start) >= SPI2_DMA_TIMEOUT_US)
        {
            ret = -ETIMEDOUT;
            break;
        }
    }
cleanup:

    /* 阶段 7｜停止请求并回收通道。关请求、释放已拉低的片选，再分别通过 spi2_dma_stop_channel 核实 START。
     * 停止失败锁存隔离，不归还任何通道；已配置且传输失败则复位外设。
     */
    if(configured)
    {
        /* 同时屏蔽收发 DMA 请求，使停机过程不会再接纳新字节。 */
        spi->ctrl &= ~(SPI_CTL_RX_DRQ_EN | SPI_CTL_TX_DRQ_EN);
    }
    if(selected)             /* 仅当本帧已经拉低片选才需拉高，未开始交换的失败路径跳过。 */
    {
        /* 恢复高电平片选，向从机标记本次交换结束。 */
        spi->ctrl |= SPI_CTL_SS;
    }

    /* 保存 RX 的实际停机结果，供清理路径决定能否释放通道和缓冲。 */
    rxstop = spi2_dma_stop_channel(dma, rxch);

    /* 独立检查 TX 的停机结果，任一通道不安全都需要隔离。 */
    txstop = spi2_dma_stop_channel(dma, txch);
    __asm__ volatile("dmb" ::: "memory");

    if(rxstop || txstop)     /* RX 或 TX 无法确认停机都隔离两路通道，防止硬件访问已归还的缓冲区。 */
    {
        spi2_dma_faulted = true;

        if(!ret)             /* 传输阶段已有首错就保留；此前成功才用停机错误，RX 优先于 TX。 */
        {
            ret = rxstop ? rxstop : txstop;
        }
    }
    else
    {
        if(rxch >= 0)        /* 两路已停稳时，RX 号非负表示曾取得该通道，可归还给 PDMA。 */
        {
            dma_free(dma, rxch);
        }

        if(txch >= 0)        /* 两路已停稳时，TX 号非负才归还；申请失败的路径跳过此步。 */
        {
            dma_free(dma, txch);
        }
    }

    if(configured)           /* 仅 SPI 成功配置过才撤销请求、FIFO 与 DMA 通路。 */
    {
        spi->ctrl &= ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_CLK_SEL_MASK | SPI_CTL_TX_FIFO_EN | SPI_CTL_RX_FIFO_EN);

        if(ret)              /* 已配置的 SPI 在错误后复位，恢复片选和 Mode 3 并使配置缓存失效。 */
        {
            acts_reset_peripheral(cfg->reset_id);

            /* 恢复片选无效与 Mode 3 的控制状态，保留故障隔离后的空闲配置。 */
            spi->ctrl = SPI_CTL_SS | SPI_CTL_MODE_CPOL | SPI_CTL_MODE_CPHA;
        }
    }

    /* 阶段 8｜提交接收结果。仅在原操作和两路停机都成功时复制内部 SRAM；错误保留调用者的 rx 并记录诊断。
     * release 统一清缓存、还锁，失败不会提前复用可疑缓冲。
     */
    if(!ret)
    {
        memcpy(rx, spi2_dma_rx, len);

        /* 首帧成功时打印收发余量和通道号；后续成功不重复输出。 */
        if(!spi2_dma_reported)
        {
            printk("SPI2 DMA FIRST_OK bytes=%u rx_ch=%d tx_ch=%d rx_rem=%u tx_rem=%u sta=%08x\n", (unsigned int)len,
                   rxch, txch, rxrem, txrem, status);
            spi2_dma_reported = true;
        }
    }

    if(ret)                  /* 收尾仍有错误时记录状态和两个停机结果，最终错误交给调用者。 */
    {
        printk("SPI2 DMA fail ret=%d rxch=%d txch=%d sta=%08x rx_rem=%u tx_rem=%u stop=%d/%d\n", ret, rxch, txch,
               status, rxrem, txrem, rxstop, txstop);
    }
release:
    /* 使 SPI 配置缓存失效，下次普通或专用入口必须重新配置。 */
    data->ctx.config = NULL;

    k_sem_give(&data->ctx.lock);
    return ret;
#else
    ARG_UNUSED(dev);
    ARG_UNUSED(config);
    ARG_UNUSED(tx);
    ARG_UNUSED(rx);
    ARG_UNUSED(len);
    return -ENOTSUP;
#endif
}
#endif
