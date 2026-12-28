/* SPI2 硬件循环接收。RX 跨帧重载，TX 每块只发送 512 字节，约束全双工产生的时钟数。会话从打开到关闭一直占有设备锁。 */
#ifndef SPI_ACTS_SPI2_CIRCULAR_H_    /* 保证静态会话和外部入口只定义一次。 */
#define SPI_ACTS_SPI2_CIRCULAR_H_

/* 当前实现直接使用 LEOPARD 的 PDMA 通道寄存器。 */
#if defined(CONFIG_SOC_SERIES_LEOPARD) && defined(CONFIG_PDMA_ACTS)

/* 一次硬件片选下交换 512 个字节，MOSI 和 MISO 共用时钟。文件 DATA 的有效正文最多为其中的 480 字节。 */
#define SPI2_CIRC_BYTES 512u
#if P4_V217_QUIET_TRACE
struct spi2_quiet_sample *spi2_quiet_sample;
#endif
#include "r11_frame.h"
#if P4_R14_DIAG
struct r11_frame *r11_active;
#else
#define r11_active NULL
#endif

/* 接收区含两个等长槽，第二个槽末尾触发硬件重载。 */
#define SPI2_CIRC_RING_BYTES (2u * SPI2_CIRC_BYTES)
#define SPI2_CIRC_TIMEOUT_US 100000u     /* 单块完成轮询的时间预算为 100 ms。 */
#define SPI2_CIRC_RELOAD_GRACE_US 20u    /* 仅允许环尾重载过程中短暂采到 20 µs 以内的停机状态。 */
#define SPI2_CIRC_RELOAD (1u << 18)      /* 通道控制字第 18 位表示重载使能。 */
    static struct {
        const struct device *dev, *dma;    /* 分别保存总线所有者的 SPI 设备和实际 PDMA 设备。 */
        int rxch, txch;                    /* 会话期间独占的接收和发送物理通道号。 */

        /* blocks 每成功交付一帧才加一，奇偶决定 A/B；rx_starts 记录本会话接收通道的启动次数。 */
        uint32_t blocks, rx_starts;
        bool active, failed;    /* active 表示持锁，failed 表示须关闭会话再继续。 */
    } spi2_circ;
#if P4_TCP_BENCH || P4_SPI_BENCH || P4_V217
int p209_spi_mask(void)
{
    return spi2_circ.active && spi2_circ.rxch>=0 && spi2_circ.txch>=0 ?
        BIT(spi2_circ.rxch)|BIT(spi2_circ.txch) : 0;
}

/* L25 serializes AES and finite SPI TX in the same worker. Keep RX alive
 * at the PAIR boundary. Never free a channel with an outstanding request. */
int p209_tx_park(bool park)
{
    if (!spi2_circ.active || spi2_circ.failed || spi2_dma_faulted) return -EIO;
    struct acts_spi_controller *spi = DEV_CFG(spi2_circ.dev)->spi;
    if (!(spi->ctrl & SPI_CTL_SS) || (spi->ctrl & (SPI_CTL_TX_DRQ_EN | SPI_CTL_WR_MODE_MASK)) ||
        (spi->status & (SPI_STATUS_BUSY | SPI_STATUS_ERR_MASK)) ||
        !(spi->status & SPI_STATUS_TX_EMPTY)) return -EBUSY;
    if (park) {
        int tx = spi2_circ.txch;
        if (tx < 0) return -EINVAL;
        if (spi2_dma_stop_channel(spi2_circ.dma, tx)) {
            spi2_dma_faulted = true;
            return -EIO;
        }
        dma_free(spi2_circ.dma, tx);
        spi2_circ.txch = -1;
    } else {
        if (spi2_circ.txch >= 0) return -EINVAL;
        spi2_circ.txch = dma_request(spi2_circ.dma, 0xffu);
        if (spi2_circ.txch < 0) return -ENOSPC;
    }
    return BIT(spi2_circ.rxch);
}
#endif

/**
 * @brief      读取物理 PDMA 通道的剩余字节计数。
 * @param  ch  [输入]已经申请的物理通道号。
 * @retval     RC 寄存器低 20 位的当前计数，单位字节。
 * @note       停止标记与剩余计数独立采样，不能用 SDK 停止状态替代此回读。
 */
static uint32_t spi2_circ_rc(int ch)
{
    /* 读取原始余量。SPI2_DMA_REG 偏移 0x1c 对应 acts_dma_chan_reg.rc，取低 20 位。
     * dma_acts_get_status 在 START 为零时会把软件余量写成零，无法据此区分跑完或提前停机。
     */
    return sys_read32(SPI2_DMA_REG(ch, 0x1cu)) & 0xfffffu;
}

/**
 * @brief       关断 SPI 请求并检查两路 PDMA 是否已停止，然后释放会话锁。
 * @param  dev  [输入]已绑定的 SPI2 设备对象，非空，由设备模型持有。
 * @retval      0 表示通道均已停止，-EINVAL 为会话或设备不匹配，-ENOTSUP 为平台不支持；停止失败优先返回 RX 错误，否则返回 TX 错误。
 * @note        阶段 1 核对会话所有者 → 2 切断请求并确认停机 → 3 归还总线。
 * @note        释放前先拉高片选。任一停止失败会保留两个通道及静态缓冲区供隔离，后续 DMA 使用须待重启。
 * @note        sfile_run_context、shell_spi2circ 在收尾调用；open 在部分建立会话后遇错也使用同一入口。
 */
int spi_acts_spi2_circular_close(const struct device *dev)
{
    /* data 指向 DEV_DATA(dev) 的驱动运行数据，关闭时从它清缓存并归还 ctx.lock。 */
    struct acts_spi_data *data;

    /* spi 来自 DEV_CFG(dev)->spi，指向控制寄存器，用于禁止 DMA 请求、停用 FIFO 和释放片选。 */
    struct acts_spi_controller *spi;
    int r, t;                    /* r 记 RX、t 记 TX 的停机结果，RX 错误优先。 */

    /* 阶段 1｜核对会话所有者。没有活动会话，或 dev 与 open 登记的设备不同，均返回 -EINVAL，此时未触碰片选、通道或总线锁。 */
    if(!spi2_circ.active || dev != spi2_circ.dev)
    {
        return -EINVAL;
    }

    data = DEV_DATA(dev);
    spi  = DEV_CFG(dev)->spi;

    /* 阶段 2｜切断请求并确认停机。清 CTL 的 RX_DRQ_EN、TX_DRQ_EN、WR_MODE 并置 SS，结束帧、释放片选。
     * spi2_dma_stop_channel 把负通道号视为未申请。已分配且 dma_stop 成功才回读 START，停止请求报错直接返回。
     * RX 失败仍尝试停 TX；任一方向无法确认停稳，便隔离已分配通道，避免重新分配后覆盖共享缓冲。
     */
    spi->ctrl &= ~(SPI_CTL_TX_DRQ_EN | SPI_CTL_RX_DRQ_EN | SPI_CTL_WR_MODE_MASK);
    spi->ctrl |= SPI_CTL_SS;

    r = spi2_dma_stop_channel(spi2_circ.dma, spi2_circ.rxch);
    t = spi2_dma_stop_channel(spi2_circ.dma, spi2_circ.txch);
    if(r || t)                   /* 任一路停机失败都隔离两路通道，保留 DMA 对静态缓冲的独占权。 */
    {
        spi2_dma_faulted = true;
    }
    else
    {
        /* 两路均已停稳，只归还实际申请过的 RX 通道；负值表示 open 尚未取得它。 */
        if(spi2_circ.rxch >= 0)
        {
            dma_free(spi2_circ.dma, spi2_circ.rxch);
        }

        /* TX 通道号非负才归还。若 open 在申请 TX 前就失败，此处直接跳过。 */
        if(spi2_circ.txch >= 0)
        {
            dma_free(spi2_circ.dma, spi2_circ.txch);
        }
    }

    /* 阶段 3｜归还总线。关闭两个 FIFO 并撤销 DMA 时钟选择，使设备下次重新配置，再放开 ctx.lock。
     * 即使总线已解锁，停机失败锁存的 spi2_dma_faulted 仍会阻止下一会话复用通道。
     */
    spi->ctrl &= ~(SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN | SPI_CTL_CLK_SEL_MASK);
    printk("SPI11 DMA close blocks=%u stop=%d/%d rx_starts=%u\n", spi2_circ.blocks, r, t, spi2_circ.rx_starts);
    data->ctx.config = NULL;     /* 清除已应用的配置指针，下次占用设备必须重新配置硬件。 */
    spi2_circ.active = false;    /* 撤销会话有效标志，此后 transfer 不得再使用旧通道。 */
    k_sem_give(&data->ctx.lock);
    return r ? r : t;
}

/**
 * @brief          取得 SPI2 总线并启动跨帧持续工作的接收环。
 * @param  dev     [输入]已绑定的 SPI2 设备对象，非空，由设备模型持有。
 * @param  config  [输入]非空，主机、Mode 3、8 位、硬件片选 0，请求 100 kHz～12.8 MHz；超过 8 MHz 为实验档，实际频率还受 HOSC 分频档限制。
 * @retval         0 表示可收发。-EINVAL 为配置无效，-EBUSY 为会话已开启，-ENOTSUP 为平台、实例或存储区不符，-ENODEV 为 DMA 设备不可用，-EIO 为隔离或重载位异常。申请、时钟、配置与启动错误原样返回。
 * @note           阶段 1 校验主机配置 → 2 排除活动会话 → 3 核对实例和内存 → 4 绑定物理 DMA →
 *                 5 锁定总线并查隔离 → 6 登记会话所有权 → 7 禁止收发并释放片选 → 8 申请收发通道 →
 *                 9 设置传输时钟与格式 → 10 选择 DMA 访问路径 → 11 描述双槽接收环 →
 *                 12 下发接收通道描述 → 13 回读硬件重载位 → 14 启动跨帧接收 → 15 回收部分会话。
 * @note           持唤醒锁的同一线程配对调用 open、transfer 和 close。成功后跨帧持有设备锁；申请过程失败时自行回收已取得的资源。
 * @note           sfile_run_context 和 shell_spi2circ 调用此入口。
 */
int spi_acts_spi2_circular_open(const struct device *dev, const struct spi_config *config)
{
    /* cfg 指向设备注册的板级参数，用于核对 SPI2 实例、线制和驱动的 DMA 配置。 */
    const struct acts_spi_config *cfg;

    /* data 指向 SPI2 运行上下文，open 通过 ctx 独占总线并清除旧配置缓存。 */
    struct acts_spi_data *data;

    /* spi 指向 cfg 中的寄存器组；请求使能、片选、状态及 RXDAT 地址均由它取得。 */
    struct acts_spi_controller *spi;

    /* dc 描述接收通道的请求源、传输方向和访问宽度，dma_config 同步读取。 */
    struct dma_config dc          = {0};

    /* block 描述从 RXDAT 搬入双槽的地址、字节数和环尾重载；dc.head_block 引用它。 */
    struct dma_block_config block = {0};

    /* ret 接收申请、配置和启动的结果；失败时 close 回收部分会话，再返回原故障。 */
    int ret;

    /* 阶段 1｜校验主机配置。operation 必须恰好是主机、Mode 3 与 8 位；使用硬件片选 0。
     * 与 spi2rampair 升频测试一致，允许请求至 12.8 MHz；这不是从机稳定性保证。
     * 任一参数不合法返回 -EINVAL，不访问寄存器。
     */
    if(!dev || !config || config->operation != (SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8)) ||
       config->cs || config->slave || config->frequency < 100000u || config->frequency > 12800000u)
    {
        return -EINVAL;
    }

    /* 阶段 2｜排除活动会话。spi2_circ.active 表示上一会话仍占用环；已有会话直接返回 -EBUSY，不能重置其槽序号。 */
    if(spi2_circ.active)
    {
        return -EBUSY;
    }

    /* 阶段 3｜核对实例和内存。
     * 用 CLOCK_ID_SPI2、spi_3wire、flag_use_dma 与 spi2_dma_internal_ram 检查本专用途径；
     * 缓冲须完整落入本实现允许的片内 SRAM 范围，不符返回 -ENOTSUP。
     */
    cfg  = DEV_CFG(dev);         /* 取出静态板级配置，后面用它核对 SPI2 实例和四线条件。 */
    data = DEV_DATA(dev);        /* 取出本实例的运行数据，下面通过其中的 ctx 获取独占锁。 */
    spi  = cfg->spi;             /* 定位 CTRL 和 FIFO 所在的寄存器组，后面的设置作用于这一实例。 */

    /* 只允许四线 SPI2 且常规驱动未占 DMA；
     * TX 单帧或 RX 整环越出片内 SRAM 同样在拿锁前返回 -ENOTSUP。
     */
    if(cfg->clock_id != CLOCK_ID_SPI2 || cfg->spi_3wire || cfg->flag_use_dma ||
       !spi2_dma_internal_ram(spi2_dma_tx, SPI2_CIRC_BYTES) ||
       !spi2_dma_internal_ram(spi2_dma_rx, SPI2_CIRC_RING_BYTES))
    {
        return -ENOTSUP;
    }

    /* 阶段 4｜绑定物理 DMA。CONFIG_DMA_0_NAME 由设备模型提供；找不到返回 -ENODEV，此时未获取总线或通道。 */
    spi2_circ.dma = device_get_binding(CONFIG_DMA_0_NAME);
    if(!spi2_circ.dma)           /* 按设备名找不到 PDMA 时返回 -ENODEV，此时无锁和通道需要归还。 */
    {
        return -ENODEV;
    }

    /* 阶段 5｜锁定总线并查隔离。spi_context_lock 跨帧独占同一设备。上次未能确认停机时，只归还刚取得的锁并报 -EIO，保留可疑通道及其缓冲。 */
    spi_context_lock(&data->ctx, false, NULL);

    /* 上次停机未获确认就放弃此次打开，归还刚取得的总线锁，保留通道隔离。 */
    if(spi2_dma_faulted)
    {
        k_sem_give(&data->ctx.lock);
        return -EIO;
    }

    /* 阶段 6｜登记会话所有权。先登记设备并置 active，再申请通道；后续任一步失败，
     * close 都能按已取得的资源收尾。
     * 保存占用 SPI2 的设备；transfer 和 close 据此核对调用者。 */
    spi2_circ.dev       = dev;

    /* 标记会话已建立；后续申请失败时，close 可接手清理。 */
    spi2_circ.active    = true;

    /* 本轮尚无传输故障；一旦置位，后续传输须先关闭会话。 */
    spi2_circ.failed    = false;
    spi2_circ.blocks    = 0;     /* 已交付块数从零开始；偶数读 A 槽，奇数读 B 槽。 */
    spi2_circ.rx_starts = 0;     /* RX 启动次数从零开始；启动成功加一，close 打印此计数。 */

    /* 两个方向均未分到通道；close 遇到 -1 会跳过对应方向。 */
    spi2_circ.rxch      = spi2_circ.txch = -1;

    /* 阶段 7｜禁止收发并释放片选。
     * 依据 A：spi_acts.c 的 SPI_CTL_RX_DRQ_EN（bit6）、SPI_CTL_TX_DRQ_EN（bit7）置位允许相应 DMA 请求，清零屏蔽。
     * 清 WR_MODE，置 SS（bit3，1 释放、0 选中），配置期间保持无有效传输。
     */
    spi->ctrl &= ~(SPI_CTL_RX_DRQ_EN | SPI_CTL_TX_DRQ_EN | SPI_CTL_WR_MODE_MASK);
    spi->ctrl |= SPI_CTL_SS;     /* 置 SS 令片选无效，避免从机把配置过程当成帧开始。 */

    /* 阶段 8｜申请收发通道。dma_acts_request 将 0xff 解释为从池中选空闲物理通道。任一申请返回负
     * 值即转失败阶段，只回收已申请的通道。 为跨帧接收预留一个物理通道，返回的通道号供 RX 配置和
     * 回收使用。
     */
    spi2_circ.rxch = dma_request(spi2_circ.dma, 0xffu);

    /* RX 申请返回负值时尚无接收通道；fail 调 close 归还锁并保留申请错误。 */
    if(spi2_circ.rxch < 0)
    {
        ret = spi2_circ.rxch;
        goto fail;
    }

    /* 独立预留 TX 通道，每帧用它发送有限字节并产生时钟。 */
    spi2_circ.txch = dma_request(spi2_circ.dma, 0xffu);
    if(spi2_circ.txch < 0)       /* TX 申请返回负值时 RX 已取得；fail 调 close 处理半建会话。 */
    {
        ret = spi2_circ.txch;
        goto fail;
    }

#ifdef CONFIG_EPD_SPI3
    printk("EPD11 SPI2 RX channel=%d TX channel=%d\n", spi2_circ.rxch, spi2_circ.txch);
#endif
    /* 阶段 9｜设置传输时钟与格式。先清 ctx.config，避免同一配置指针命中缓存。
     * spi_acts_configure 为 SPI2 核对时钟回读，失败转统一回收。
     */
    data->ctx.config = NULL;

    ret = spi_acts_configure(cfg, data, config);
    if(ret)                      /* SPI 时钟或总线格式配置失败时，由 fail 调 close 停掉已领通道。 */
    {
        goto fail;
    }

    /* 阶段 10｜选择 DMA 访问路径。以 0xa5 填充整环作为诊断哨兵；清 FIFO、请求和读写模式，置 SPI_CTL_CLK_SEL_DMA。
     * 依据 A：SPI_STATUS_ERR_MASK 对应的错误状态写一清除；哨兵本身不能证明收到完整一帧。
     */
    memset(spi2_dma_rx, 0xa5, SPI2_CIRC_RING_BYTES);

    spi->ctrl = (spi->ctrl & ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_DMS_MASK | SPI_CTL_TX_DRQ_EN | SPI_CTL_RX_DRQ_EN |
                               SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN)) |
                SPI_CTL_SS | SPI_CTL_CLK_SEL_DMA;

    spi->status = SPI_STATUS_ERR_MASK;

    /* 阶段 11｜描述双槽接收环。SPI2_CIRC_RING_BYTES 是两个 SPI2_CIRC_BYTES 槽。PDMA 从固定 RXDAT
     * 按字节递增写 SRAM，B 尾重装回到 A；CONFIG_SPI_2_DMA_ID 是请求源，物理通道由阶段 8 取得。见
     * dma_acts_config 的 PERIPHERAL_TO_MEMORY 分支。 固定从 RXDAT 取数；每次 SPI 收到一字节都从
     * 同一个寄存器读出。
     */
    block.source_address = (uint32_t)&spi->rxdat;

    /* 从内部 SRAM 的接收区起点顺序写入，A、B 两槽共用此基址。 */
    block.dest_address   = (uint32_t)spi2_dma_rx;

    /* 整个环为两个 512 字节槽，写满 B 的末端才走完整环重载。 */
    block.block_size     = SPI2_CIRC_RING_BYTES;
    block.dest_reload_en = 1;    /* 请求块尾重载目的地址，使下一帧能从 A 槽重新开始写入。 */

    /* 使用 SPI2 的硬件请求号；控制器按这个号把 RX 请求送给已申请的通道。 */
    dc.dma_slot            = CONFIG_SPI_2_DMA_ID;

    /* 数据从外设流向内存，使控制器固定源地址并递增目的地址。 */
    dc.channel_direction   = PERIPHERAL_TO_MEMORY;

    /* 源和目的均按一字节访问，与 SPI 的 8 位数据字对应。 */
    dc.source_data_size    = dc.dest_data_size = 1;

    /* 两端突发长度均给 8，PDMA 据此使用突发路径，避开单元素请求模式。 */
    dc.source_burst_length = dc.dest_burst_length = 8;

    /* 只提交一个描述块，它覆盖整个双槽环，槽数与描述块数各自独立。 */
    dc.block_count         = 1;

    /* dma_config 从这个首描述块读取地址、长度及重载要求。 */
    dc.head_block          = &block;

    /* 阶段 12｜下发接收通道描述。dma_config 同步把首块的地址、BC 和 CTL 送入 dma_acts_config；
     * dest_reload_en 请求 DMA_CTL_RELOAD。没有设置 dma_callback，帧边界留给 transfer 轮询。配置失败走统一回收。
     */
    ret = dma_config(spi2_circ.dma, spi2_circ.rxch, &dc);

    /* PDMA 拒绝接收环描述时不能启动 RX；fail 调 close 归还已取得的资源。 */
    if(ret)
    {
        goto fail;
    }

    /* 阶段 13｜回读硬件重载位。依据 A：SPI2_CIRC_RELOAD 与 pdma_acts.c 的 DMA_CTL_RELOAD 都是 CTL bit18。
     * 1 允许块末重载，0 不能形成循环；发现为零报 -EIO，禁止以单次 DMA 冒充环。
     */
    if(!(sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 0)) & SPI2_CIRC_RELOAD))
    {
        ret = -EIO;
        goto fail;
    }

    /* 阶段 14｜启动跨帧接收。先允许两侧 FIFO，启动 RX 通道成功后才放行 RX 请求；失败先回收。
     * 此处 TX 请求仍关，产生一帧时钟要等 transfer 选中从机、启动有限 TX 并打开读写模式。
     */
    spi->ctrl |= SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN;

    ret = dma_start(spi2_circ.dma, spi2_circ.rxch);
    if(ret)                      /* RX 启动失败时不开放接收请求，交由 fail 调 close 回收。 */
    {
        goto fail;
    }

    ++spi2_circ.rx_starts;

    /* 放行接收 DMA 请求，让随后到达的字节进入当前环槽。 */
    spi->ctrl |= SPI_CTL_RX_DRQ_EN;

    printk("SPI11 DMA open rx_reload=1 ring=1024 tx_finite=512 rxch=%d txch=%d rev=11c-r5\n", spi2_circ.rxch,
           spi2_circ.txch);

    return 0;

fail:

    /* 阶段 15｜回收部分会话。阶段 6 后的失败统一调用 close；即使只领到 RX，也会检查它能否停机。原故障码返回调用者，停机不明时由 close 锁存隔离。 */
    (void)spi_acts_spi2_circular_close(dev);
    return ret;
}

/**
 * @brief       按当前环槽交换一个固定块并核对硬件完成边界。
 * @param  dev  [输入]已绑定的 SPI2 设备对象，非空，由设备模型持有。
 * @param  tx   [输入]非空且可读的 512 字节，函数先复制到内部 SRAM。
 * @param  rx   [输出]非空且可写的 512 字节，仅在整块校验通过后交付。
 * @retval      0 表示交付 512 字节，-EPERM 为会话无效，-EINVAL 为空缓冲，-EIO 为硬件状态、事件或计数不符，-ETIMEDOUT 为超过 100 ms，其他负值来自 DMA。无平台支持时返回 -ENOTSUP。
 * @note        阶段 1 核对帧和会话 → 2 检查上一帧边界 → 3 装载有限发送块 → 4 启动发送并选中从机 →
 *              5 轮询 DMA 和线路 → 6 确认当前槽完成 → 7 交付槽并推进序号 → 8 隔离失败会话。
 * @note        调用者按当前单块或配对规则取得 READY。函数同步等待有限 TX、持续重载的 RX 和 SPI 线路均达到本槽的结束条件，将 512 字节复制到 rx 后才返回成功。硬件故障后须 close。
 * @note        由 sfile_exchange 或 shell_spi2circ 调用；成功后上层解析当前帧，硬件错误时调用者转 close。
 */
#if P4_PIPE_BENCH
/* One worker, one finite TX. The split path shares every boundary check. */
static const uint8_t *pending211;
static uint32_t start211;
uint32_t p211_remaining(void)
{
    return pending211 ? spi2_circ_rc(spi2_circ.txch) : 0;
}
int p211_dma(const struct device *dev, const uint8_t *tx, uint8_t *rx, unsigned phase);
int spi_acts_spi2_circular_transfer(const struct device *dev, const uint8_t *tx, uint8_t *rx)
{
    return p211_dma(dev,tx,rx,0);
}
int p211_dma(const struct device *dev, const uint8_t *tx, uint8_t *rx, unsigned phase)
#else
int spi_acts_spi2_circular_transfer(const struct device *dev, const uint8_t *tx, uint8_t *rx)
#endif
{
    /* spi 指向当前 dev 的控制器寄存器，负责切换片选、请求线及读取 FIFO 状态。 */
    struct acts_spi_controller *spi;

    /* ts 接收 dma_get_status 的 TX 快照，其中 busy 与原始余量共同判定是否停稳。 */
    struct r11_frame *const trace = r11_active;
    if(trace)
        trace->t[0] = k_cycle_get_32();
    struct dma_status ts = {0};

    /* start 计整帧周期，status 为 SPI 状态；mask 筛选本 RX 通道，pending 为实读事件，
     * expected 为本槽应报事件。
     * remaining 和 txrem 分别是 RX 环和 TX 单块余量（字节），rxrun 取 RX START 位。
     */
    uint32_t start, status, pending, expected, mask, remaining, txrem, rxrun;

    /* reload_start 记首次观察到 B 槽可能重载的周期，后续轮询沿用这一起点。 */
    uint32_t reload_start = 0;
    uint32_t elapsed = 0, previous = 0, polls = 0;

    /* checking_reload 区分尚未计时与正在等待环尾恢复，避免反复重开 20 µs 宽限。 */
    bool checking_reload  = false;

    /* slot 取已交付块数的奇偶，0 对应 A 槽的半程事件，1 对应 B 槽的整环事件。 */
    unsigned int slot;

    /* stage 记录当前硬件检查点，失败时用它标记现场；首个检查是帧前置条件。 */
    const char *stage = "PRECHECK";

    /* ret 保存下层通道错误或本函数识别的状态错误，非零时跳过本槽交付。 */
    int ret           = 0;

    /* 阶段 1｜核对帧和会话。sfile_exchange 或 shell_spi2circ 交付一对 512 字节缓冲。
     * 会话无效报 -EPERM，缓冲为空报 -EINVAL；均不碰硬件，所有权仍在打开者。
     */
    /* 要求会话已打开、未锁存故障且设备匹配。否则无权碰该会话的控制器。 */
    if(!spi2_circ.active || spi2_circ.failed || dev != spi2_circ.dev)
    {
        return -EPERM;
    }

    /* 缺少可读 TX 或可写 RX 都无法交换完整一帧，返回 -EINVAL，现有会话由打开者持有。 */
    if(!tx || !rx || spi2_circ.txch < 0)
    {
        return -EINVAL;
    }

    spi = DEV_CFG(dev)->spi;

    /* 阶段 2｜检查上一帧边界。blocks 奇偶选择槽。依据 A：DMA_PD_HFIP(ch) 位于 ch+16，DMA_PD_TCIP
     * (ch) 位于 ch。开始时必须无旧事件、RX 仍启动且允许重载，片选高、两侧 FIFO 空且硬件不忙；任
     * 一不符转故障收尾。 已交付块数的最低位选择本帧目标：0 为 A 槽，1 为 B 槽。
     */
    slot      = spi2_circ.blocks & 1u;

    /* 把 RX 通道的半程和整块两位合成掩码，隔离其他通道的事件。 */
    mask      = (1u << spi2_circ.rxch) | (1u << (16u + spi2_circ.rxch));

    /* A 写满应看到通道的半程位，B 写满应看到整块位；本帧只认对应一位。 */
    expected  = 1u << (spi2_circ.rxch + (slot ? 0u : 16u));

    /* 读取本通道已有的挂起事件，开帧前非零表明上次边界尚未干净收尾。 */
    pending   = sys_read32(DMA_REG_BASE) & mask;

    /* 读取 RX 环通道 RC 的剩余字节数，保存为出现异常时的现场。 */
    remaining = spi2_circ_rc(spi2_circ.rxch);

    /* 独立读取有限 TX 块的 RC；两个方向的余量对应不同缓冲范围。 */
    txrem     = spi2_circ_rc(spi2_circ.txch);

    /* 读取 SPI 自身的忙、FIFO 与错误位，用它核对上一帧是否已退回空闲。 */
    status    = spi->status;

    /* 单独回读 RX 通道 START bit0，确认接收环仍在运行。 */
    rxrun     = sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 4)) & 1u;

    /* 遗留事件、片选仍有效、RX 未重载或已停、SPI 忙或报错、任一 FIFO 非空都表示帧边界未就绪；
     * fail 隔离会话。
     */
#if P4_PIPE_BENCH
    if(phase>2 || (phase==2 ? pending211!=tx : pending211!=NULL))return -EBUSY;
    if(phase==2){
        start=start211;
        pending211=NULL;
        stage="L27_JOIN";
        if(k_cyc_to_us_floor32(k_cycle_get_32()-start)>=SPI2_CIRC_TIMEOUT_US){
            ret=-ETIMEDOUT;
            goto fail;
        }
        goto join211;
    }
#endif
    if(pending || !(spi->ctrl & SPI_CTL_SS) || !(sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 0)) & SPI2_CIRC_RELOAD) ||
       !rxrun || (status & (SPI_STATUS_BUSY | SPI_STATUS_ERR_MASK)) || !(status & SPI_STATUS_RX_EMPTY) ||
       !(status & SPI_STATUS_TX_EMPTY))
    {
        ret = -EIO;
        goto fail;
    }

    /* 阶段 3｜装载有限发送块。先复制 TX 到内部 SRAM，再配置固定 SPI2_CIRC_BYTES 的单次通道。
     * 检查 TX 的 DMA_CTL_RELOAD 已清，防止重载带来额外时钟；配置或回读失败都在拉低片选前退出。
     */
    if(trace)
        trace->t[1] = k_cycle_get_32();
    memcpy(spi2_dma_tx, tx, SPI2_CIRC_BYTES);
#if P4_V217_QUIET_TRACE
    struct spi2_quiet_sample *sample = spi2_quiet_sample;
    if(sample) {
        memcpy(sample->tx, spi2_dma_tx, SPI2_CIRC_BYTES);
        sample->block = spi2_circ.blocks;
        sample->ctrl = spi->ctrl;
        sample->status = status;
        sample->tx_valid = true;
    }
#endif
    if(trace)
        trace->t[2] = k_cycle_get_32();
    stage = "TX_CONFIG";
    ret   = spi2_dma_config_channel(spi2_circ.dma, spi, spi2_circ.txch, true, SPI2_CIRC_BYTES);
    if(ret)                      /* 有限 TX 描述下发失败时保留原错误并进 fail，本帧尚未拉低片选。 */
    {
        goto fail;
    }

    if(trace)
        trace->t[3] = k_cycle_get_32();
    stage = "TX_MODE";

    /* TX 的 CTL 若也置位 RELOAD，会在 512 字节后继续请求发送；报 -EIO，停止本次会话。 */
    if(sys_read32(SPI2_DMA_REG(spi2_circ.txch, 0)) & SPI2_CIRC_RELOAD)
    {
        ret = -EIO;
        goto fail;
    }

    /* 阶段 4｜启动发送并选中从机。DMB 排序之前的缓冲写入与设备访问；启动 TX 后清 SPI_CTL_SS 拉低片选，开放 TX_DRQ 和双向读写模式。
     * 启动失败保留原错误，禁止交付。
     */
    __asm__ volatile("dmb" ::: "memory");
    stage = "TX_START";
    ret   = dma_start(spi2_circ.dma, spi2_circ.txch);
    if(ret)                      /* TX 启动失败就进入 fail，不选中从机；调用者随后关闭会话。 */
    {
        goto fail;
    }

    spi->ctrl &= ~SPI_CTL_SS;    /* 拉低片选，告诉从机本帧开始；RX 环已经运行。 */
    start = k_cycle_get_32();    /* 片选有效后以本机周期数开始计时，限制这一帧的轮询总时间。 */

    /* 打开 TX DMA 请求并选全双工模式，由有限发送触发这一帧时钟。 */
    spi->ctrl |= SPI_CTL_TX_DRQ_EN | SPI_CTL_WR_MODE_READ_WRITE;
    if(trace) {
        trace->t[4] = trace->last_poll = start;
        trace->longest_poll = 0;
    }

#if P4_PIPE_BENCH
    if(phase==1){
        start211=start;
        pending211=tx;
        return 0;
    }
join211:
#endif
    /* 阶段 5｜轮询 DMA 和线路。同一次循环采 TX busy、两路原始 RC、RX START、HF/TC 与 SPI_STATUS。
     * 错槽事件、FIFO 错误、TX 提前停止都会结束本帧。环尾仅按 SPI2_CIRC_RELOAD_GRACE_US 给重载瞬态 20 µs；
     * 整帧上限 SPI2_CIRC_TIMEOUT_US 为 100 ms。
     */
    for(;;)
    {
        ret = dma_get_status(spi2_circ.dma, spi2_circ.txch, &ts);

        /* 读取 TX 状态失败，当前 busy 不可用于判定完成；退出轮询并交给 fail。 */
        if(ret)
        {
            stage = "TX_STATUS";
            break;
        }

        /* 更新半程、整块事件快照；出现预期以外的一位即转入故障处理。 */
        pending   = sys_read32(DMA_REG_BASE) & mask;

        /* 更新 RX 环剩余字节数，和目标槽的事件一起判定位置。 */
        remaining = spi2_circ_rc(spi2_circ.rxch);

        /* 更新 TX 块剩余字节数，有限发送必须将该值消耗到零。 */
        txrem     = spi2_circ_rc(spi2_circ.txch);

        /* 采样 SPI 的忙、错误及 FIFO 位，DMA 到边界后还要确认 SPI 也已收尾。 */
        status = spi->status;

        /* 检查 RX START，帮助区分环尾短暂重载与真正停机。 */
        rxrun  = sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 4)) & 1u;

        /* SPI 错误状态置位，或 RX 收到本槽预期之外的 HF/TC，都按错帧处理。 */
        if((status & SPI_STATUS_ERR_MASK) || (pending & ~expected))
        {
            stage = (status & SPI_STATUS_ERR_MASK) ? "RX_HW" : "RX_EVENT";
            if(checking_reload)
                elapsed = k_cycle_get_32() - reload_start;
            ret   = -EIO;
            break;
        }

        /* 两路余量与事件均在 RX START 之前读取，可能横跨 B 槽环尾。
         * RX 仍配置重载时，首次观察到 START=0 就开启固定宽限，
         * 丢弃这组混合采样。下一轮重新读取 TX、RX 及 SPI 状态。 */
        if(!rxrun && !checking_reload)
        {
            if(!slot || !(sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 0)) & SPI2_CIRC_RELOAD))
            {
                stage = "RX_STOP";
                ret   = -EIO;
                break;
            }
            checking_reload = true;
            reload_start = k_cycle_get_32();
            continue;
        }

        /* START 恢复后仍须在同一宽限内取得 TC、整环余量及空闲 FIFO；
         * 运行位抖动、缺事件或错误余量都不能重开计时或拖到整帧超时。 */
        if(checking_reload)
        {
            /* Use the same time read for the cutoff and the snapshot.
             * Late even if this poll already looks like a complete B slot. */
            elapsed = k_cycle_get_32() - reload_start;
            ++polls;
            if(k_cyc_to_us_floor32(elapsed) >= SPI2_CIRC_RELOAD_GRACE_US)
            {
                stage = "RX_RELOAD_TIMEOUT";
                ret   = -EIO;
                break;
            }
            previous = elapsed;
        }

        /* TX 已停止却仍有字节未搬完，按短传输出错，不向调用者交付该槽。 */
        if(!ts.busy && txrem)
        {
            stage = "TX_COUNT";
            ret   = -EIO;
            break;
        }

        /* 阶段 6｜确认当前槽完成。A 必须见 HF 且余 512；B 必须见 TC 且重装到 1024。
         * 两者均须 RX 在运行、TX 停止且余零、SPI 空闲，收发 FIFO 为空。单看 RC=1024 也可能是刚打开的初态，不能作为 B 完成依据。
         */
        if(rxrun && !ts.busy && pending == expected && remaining == (slot ? SPI2_CIRC_RING_BYTES : SPI2_CIRC_BYTES) &&
           !(status & SPI_STATUS_BUSY) && (status & SPI_STATUS_TX_EMPTY))
        {
            /* 总线和 DMA 到达边界后 RX FIFO 仍有字节，按 RX_FIFO 出错并跳过交付。 */
            if(!(status & SPI_STATUS_RX_EMPTY))
            {
                stage = "RX_FIFO";
                ret   = -EIO;
            }
            break;
        }

        /* 从拉低片选起满 100 ms 仍未见完整边界，退出轮询，由 fail 释放片选并标记会话失败。 */
        uint32_t sampled = k_cycle_get_32();
        if(trace && !checking_reload) {
            uint32_t gap = sampled - trace->last_poll;
            if(gap > trace->longest_poll)
                trace->longest_poll = gap;
            trace->last_poll = sampled;
        }
        if(k_cyc_to_us_floor32(sampled - start) >= SPI2_CIRC_TIMEOUT_US)
        {
            stage = "TIMEOUT";
            ret   = -ETIMEDOUT;
            break;
        }
    }

    /* 阶段 7｜交付槽并推进序号。先关 TX 请求并释放片选，仅向 DMAIP 写本槽事件位清待决，DMB 后才复制给调用者。A 交付时 RX 已指向 B；
     * 有限 TX 在下一次调用前不再提供时钟，所以 CPU 在本次复制期间不会被下一帧绕回覆盖。成功后才递增 blocks。
     */
    if(ret)
    {
        goto fail;
    }

    /* 屏蔽发送请求并撤销读写模式，阻止边界外继续产生时钟。 */
    spi->ctrl &= ~(SPI_CTL_TX_DRQ_EN | SPI_CTL_WR_MODE_MASK);
    spi->ctrl |= SPI_CTL_SS;     /* 置 SS 拉高片选，标记本块结束；RX 通道保留给下一块。 */

    if(trace)
        trace->t[5] = k_cycle_get_32();
    sys_write32(expected, DMA_REG_BASE);
    __asm__ volatile("dmb" ::: "memory");
    if(trace)
        trace->t[6] = k_cycle_get_32();
    memcpy(rx, spi2_dma_rx + slot * SPI2_CIRC_BYTES, SPI2_CIRC_BYTES);
#if P4_V217_QUIET_TRACE
    if(sample) {
        sample->completed = k_cycle_get_32();
        sample->selected = start;
        sample->remaining = remaining;
        sample->tx_remaining = txrem;
        sample->pending = pending;
        memcpy(sample->rx, rx, SPI2_CIRC_BYTES);
        sample->rx_valid = true;
    }
#endif
    if(trace) {
        trace->t[7] = k_cycle_get_32();
        uint32_t gap = trace->t[5] - trace->last_poll;
        if(gap > trace->longest_poll)
            trace->longest_poll = gap;
    }
    ++spi2_circ.blocks;
    return 0;

fail:

    /* 阶段 8｜隔离失败会话。标记 failed、关两路请求并释放片选；保存判错时和关断后的寄存器快照。
     * 调用者的 rx 未收到新块，通道和总线仍由打开者通过 close 停止、回收。
     */
    spi2_circ.failed = true;     /* 锁存会话故障，后续 transfer 在关闭并重新打开前会被拒绝。 */

    /* 同时切断两侧 DMA 请求和读写模式，避免故障继续推进环游标。 */
    spi->ctrl &= ~(SPI_CTL_TX_DRQ_EN | SPI_CTL_RX_DRQ_EN | SPI_CTL_WR_MODE_MASK);
    spi->ctrl |= SPI_CTL_SS;     /* 拉高片选终止故障帧，调用者随后用 close 回收会话。 */

    printk("SPI11 DMA fail rev=11c-r5 stage=%s ret=%d block=%u slot=%u\n", stage, ret, spi2_circ.blocks, slot);
    printk("SPI11 DMA sample sta=%08x pending=%08x expect=%08x rxrem=%u txrem=%u rxrun=%u\n", status, pending, expected,
           remaining, txrem, rxrun);
    printk("SPI11 DMA reload=%u cycles=%u prev=%u polls=%u txbusy=%u\n",
           checking_reload, elapsed, previous, polls, (unsigned int)ts.busy);
    printk("SPI11 DMA halted ctrl=%08x sta=%08x rxrun=%u txrun=%u rxrc=%u txrc=%u\n", spi->ctrl, spi->status,
           sys_read32(SPI2_DMA_REG(spi2_circ.rxch, 4)) & 1u, sys_read32(SPI2_DMA_REG(spi2_circ.txch, 4)) & 1u,
           spi2_circ_rc(spi2_circ.rxch), spi2_circ_rc(spi2_circ.txch));
    return ret;
}
/* 只有前一帧释放 CS 且收发 FIFO 清空后，才允许改分频。 */
/**
 * @brief        在两帧之间切换 SPI2 的 SCK，保持 RX DMA 环运行。
 * @param   dev  [输入] 当前会话绑定的 SPI2 设备。
 * @param   hz   [输入] 目标 SCK 频率，单位 Hz。
 * @retval       0 表示读回目标 Hz。-EPERM 表示会话不可用，-EBUSY 表示控制器未空闲，-ERANGE 表示频率读回不符，-ENOTSUP 表示未构建硬件路径。
 * @note         由拥有会话的发送路径在片选已释放且 FIFO 为空时调用。
 */
int spi_acts_spi2_circular_set_rate(const struct device *dev, uint32_t hz)
{
    if(!spi2_circ.active || spi2_circ.failed || dev != spi2_circ.dev)
        return -EPERM;

    struct acts_spi_controller *spi = DEV_CFG(dev)->spi;
    const uint32_t ctrl = spi->ctrl;
    const uint32_t status = spi->status;
    const uint32_t fifo_empty = SPI_STATUS_RX_EMPTY | SPI_STATUS_TX_EMPTY;

    /* 用 SPI 控制与状态字段确认 CS 已释放、写模式及 TX 请求关闭、无忙或错误且两个 FIFO 都为空。任一条件不符即拒绝切频。 */
    if(!(ctrl & SPI_CTL_SS) || (ctrl & (SPI_CTL_WR_MODE_MASK | SPI_CTL_TX_DRQ_EN)) ||
       (status & (SPI_STATUS_BUSY | SPI_STATUS_ERR_MASK)) || (status & fifo_empty) != fifo_empty)
        return -EBUSY;

    /* 只改 HOSC 分频字段。再次读回实际 Hz，拒绝使用未达到目标的频率。 */
    int ret = clk_set_spi2_rate_quiet(hz);
    if(ret)
        return ret;
    return clk_get_rate(CLOCK_ID_SPI2) == hz ? 0 : -ERANGE;
}

/* 在会话所有者发起下一帧前，最近一次交付的 RX 槽保持可供取证。 */
int spi_acts_spi2_circular_snapshot(const struct device *dev, uint8_t *rx, uint32_t *completed)
{
    if(!rx || !completed)
    {
        return -EINVAL;
    }
    if(!spi2_circ.active || spi2_circ.failed || dev != spi2_circ.dev || !spi2_circ.blocks)
    {
        return -EPERM;
    }
    __asm__ volatile("dmb" ::: "memory");
    memcpy(rx, spi2_dma_rx + ((spi2_circ.blocks - 1u) & 1u) * SPI2_CIRC_BYTES, SPI2_CIRC_BYTES);
    *completed = spi2_circ.blocks;
    return 0;
}
#else    /* 未编译硬件路径时保留同名公共入口。 */
/**
 * @brief        在两帧之间切换 SPI2 的 SCK，保持 RX DMA 环运行。
 * @param   dev  [输入] 当前会话绑定的 SPI2 设备。
 * @param   hz   [输入] 目标 SCK 频率，单位 Hz。
 * @retval       0 表示读回目标 Hz。-EPERM 表示会话不可用，-EBUSY 表示控制器未空闲，-ERANGE 表示频率读回不符，-ENOTSUP 表示未构建硬件路径。
 * @note         由拥有会话的发送路径在片选已释放且 FIFO 为空时调用。
 */
int spi_acts_spi2_circular_set_rate(const struct device *dev, uint32_t hz)
{
    ARG_UNUSED(dev);
    ARG_UNUSED(hz);
    return -ENOTSUP;
}

int spi_acts_spi2_circular_snapshot(const struct device *d, uint8_t *r, uint32_t *completed)
{
    ARG_UNUSED(d);
    ARG_UNUSED(r);
    ARG_UNUSED(completed);
    return -ENOTSUP;
}
/**
 * @brief     提供未启用物理 DMA 的会话打开入口。
 * @param  d  [输入]保留的设备参数。
 * @param  c  [输入]保留的 SPI 配置参数。
 * @retval    固定返回 -ENOTSUP。
 * @note      仅在未配置 LEOPARD 或物理 PDMA 时编译，不访问外设或缓冲区。
 */
int spi_acts_spi2_circular_open(const struct device *d, const struct spi_config *c)
{
    /* 本构建没有 LEOPARD 物理 PDMA 实现。保留公共符号供链接，调用者取得 -ENOTSUP 后终止此路径。 */
    ARG_UNUSED(d);
    ARG_UNUSED(c);
    return -ENOTSUP;
}
/**
 * @brief     提供未启用物理 DMA 的会话收发入口。
 * @param  d  [输入]设备。
 * @param  t  [输入]发送缓冲。
 * @param  r  [输出]接收缓冲，此分支不写入。
 * @retval    固定返回 -ENOTSUP。
 * @note      仅在未配置 LEOPARD 或物理 PDMA 时编译，不访问外设或缓冲区。
 */
int spi_acts_spi2_circular_transfer(const struct device *d, const uint8_t *t, uint8_t *r)
{
    /* 本构建没有 LEOPARD 物理 PDMA 实现。保留公共符号供链接，调用者取得 -ENOTSUP 后终止此路径。 */
    ARG_UNUSED(d);
    ARG_UNUSED(t);
    ARG_UNUSED(r);
    return -ENOTSUP;
}
/**
 * @brief     提供未启用物理 DMA 的会话关闭入口。
 * @param  d  [输入]保留的设备参数。
 * @retval    固定返回 -ENOTSUP。
 * @note      仅在未配置 LEOPARD 或物理 PDMA 时编译，不访问外设或缓冲区。
 */
int spi_acts_spi2_circular_close(const struct device *d)
{
    /* 本构建没有 LEOPARD 物理 PDMA 实现。保留公共符号供链接，调用者取得 -ENOTSUP 后终止此路径。 */
    ARG_UNUSED(d);
    return -ENOTSUP;
}
#endif
#endif
