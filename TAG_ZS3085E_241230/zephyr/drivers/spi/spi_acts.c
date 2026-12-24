/*
 * Copyright (c) 2018 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file
 * @brief Actions SPI 控制器驱动；公共 SPI API 通过设备函数表进入本实现。
 */

/* ATS3085E SPI2 是四线 Mode 3 主机。普通 API 走 FIFO；专用入口另行申请 PDMA，可选有限双向帧或持续接收环。GPIO 模拟入口供低速诊断。 */
#define LOG_LEVEL CONFIG_SPI_LOG_LEVEL
#include <logging/log.h>
LOG_MODULE_REGISTER(spi_acts);    /* 注册SPI驱动日志模块，级别由CONFIG_SPI_LOG_LEVEL决定。 */

#include "spi_context.h"
#include <errno.h>
#include <device.h>
#include <drivers/spi.h>
#include <drivers/spi_acts_entry.h>    /* 声明主机配置检查、GPIO 诊断、分段和 PDMA 专用入口。 */
#include <drivers/dma.h>
#include <soc.h>
#include <board_cfg.h>

/* 诊断打印预算：只输出前若干条，之后静默；
 * 打印带宽在 5 ms 级帧周期下会压过收发本身，导致从机来不及预装下一帧。
 * 驱动从机诊断最多使用这一预算，避免持续打印扰动时序。 */
static volatile uint32_t s_spi2_diag_budget = 40;

/* 控制/状态位编码；字段位置来自本驱动寄存器定义，不可套用 STM32 的 SPI_SR/SPI_CR1。
 * CPU/DMA 访问时钟选择：字段掩码，数值按原实现保留。 */
#define SPI_CTL_CLK_SEL_MASK        (0x1 << 31)
#define SPI_CTL_CLK_SEL_CPU         (0x0 << 31)    /* CPU/DMA 访问时钟选择：选择 CPU 路径。 */
#define SPI_CTL_CLK_SEL_DMA         (0x1 << 31)    /* CPU/DMA 访问时钟选择：选择 DMA 路径。 */

/* FIFO 数据访问宽度：字段掩码，数值按原实现保留。 */
#define SPI_CTL_FIFO_WIDTH_MASK     (0x1 << 30)
#define SPI_CTL_FIFO_WIDTH_8BIT     (0x0 << 30)    /* FIFO 数据访问宽度：选择 8 位访问。 */
#define SPI_CTL_FIFO_WIDTH_32BIT    (0x1 << 30)    /* FIFO 数据访问宽度：选择 32 位访问。 */

#define SPI_CTL_MODE_MASK       (3 << 28)    /* CPOL/CPHA 时钟模式：字段掩码，数值按原实现保留。 */

/* CPOL/CPHA 时钟模式：字段编码。 */
#define SPI_CTL_MODE(x)         ((x) << 28)
#define SPI_CTL_MODE_CPHA       (1 << 28)    /* CPOL/CPHA 时钟模式：CPHA。 */
#define SPI_CTL_MODE_CPOL       (1 << 29)    /* CPOL/CPHA 时钟模式：CPOL。 */

//#define SPI_CTL_DUAL_QUAD_SEL_MASK            (0x0 << 27)
//#define SPI_CTL_DUAL_QUAD_SEL_2x_4x           (0x0 << 27)
//#define SPI_CTL_DUAL_QUAD_SEL_DUAL_QUAL       (0x1 << 27)

/* 接收写入延时选择：字段掩码，数值按原实现保留。 */
#define SPI_CTL_RXW_DELAY_MASK      (0x1 << 26)
#define SPI_CTL_RXW_DELAY_2CYCLE    (0x0 << 26)    /* 接收写入延时选择：2周期编码。 */
#define SPI_CTL_RXW_DELAY_3CYCLE    (0x1 << 26)    /* 接收写入延时选择：3周期编码。 */

#define SPI_CTL_DMS_MASK        (0x1 << 25)    /* DMA 请求突发方式：字段掩码，数值按原实现保留。 */
#define SPI_CTL_DMS_BURST8      (0x0 << 25)    /* DMA 请求突发方式：8单位突发。 */
#define SPI_CTL_DMS_SINGLE      (0x1 << 25)    /* DMA 请求突发方式：单次请求。 */

/* 发送字节转换：字段掩码，数值按原实现保留。 */
#define SPI_CTL_TXCEB_MASK              (0x0 << 24)
#define SPI_CTL_TXCEB_NOT_CONVERT       (0x0 << 24)    /* 发送字节转换：不转换。 */
#define SPI_CTL_TXCEB_CONVERT           (0x1 << 24)    /* 发送字节转换：执行转换。 */

/* 接收字节转换：字段掩码，数值按原实现保留。 */
#define SPI_CTL_RXCEB_MASK              (0x0 << 23)
#define SPI_CTL_RXCEB_NOT_CONVERT       (0x0 << 23)    /* 接收字节转换：不转换。 */
#define SPI_CTL_RXCEB_CONVERT           (0x1 << 23)    /* 接收字节转换：执行转换。 */

#define SPI_CTL_MS_SEL_MASK         (0x1 << 22)    /* 主从角色：字段掩码，数值按原实现保留。 */
#define SPI_CTL_MS_SEL_MASTER       (0x0 << 22)    /* 主从角色：主机编码。 */
#define SPI_CTL_MS_SEL_SLAVE        (0x1 << 22)    /* 主从角色：从机编码。 */

#define SPI_CTL_SB_SEL_MASK     (0x1 << 21)    /* 串行位序：字段掩码，数值按原实现保留。 */
#define SPI_CTL_SB_SEL_MSB      (0x0 << 21)    /* 串行位序：最高位先传。 */
#define SPI_CTL_SB_SEL_LSB      (0x1 << 21)    /* 串行位序：最低位先传。 */

#if defined(CONFIG_SOC_SERIES_LEOPARD)

/* 接收采样延迟链：字段掩码，数值按原实现保留。 */
#define SPI_CTL_DELAYCHAIN_MASK     (0x1f << 15)
#define SPI_CTL_DELAYCHAIN_SHIFT    (15)           /* 接收采样延迟链：字段起始位号。 */
#define SPI_CTL_DELAYCHAIN(x)       ((x) << 15)    /* 接收采样延迟链：字段编码。 */

/* 接收 FIFO 半满状态，仅 LEOPARD 分支定义的状态位。 */
#define SPI_STATUS_RX_HALF_FULL     (1 << 13)

/* 发送 FIFO 半满状态，仅 LEOPARD 分支定义的状态位。 */
#define SPI_STATUS_TX_HALF_FULL     (1 << 12)
#else

/* 接收采样延迟链：字段掩码，数值按原实现保留。 */
#define SPI_CTL_DELAYCHAIN_MASK     (0xf << 16)
#define SPI_CTL_DELAYCHAIN_SHIFT    (16)           /* 接收采样延迟链：字段起始位号。 */
#define SPI_CTL_DELAYCHAIN(x)       ((x) << 16)    /* 接收采样延迟链：字段编码。 */
#endif

#define SPI_CTL_REQ_MASK        (0x0 << 15)    /* 请求控制：字段掩码，数值按原实现保留。 */
#define SPI_CTL_REQ_DISABLE     (0x0 << 15)    /* 请求控制：关闭编码。 */
#define SPI_CTL_REQ_ENABLE      (0x1 << 15)    /* 请求控制：开启编码。 */

#define SPI_CTL_QPIEN_MASK          (0x0 << 14)    /* QPI 使能：字段掩码，数值按原实现保留。 */
#define SPI_CTL_QPIEN_DISABLE       (0x0 << 14)    /* QPI 使能：关闭编码。 */
#define SPI_CTL_QPIEN_ENABLE        (0x1 << 14)    /* QPI 使能：开启编码。 */

/* 超时控制编码：字段掩码，数值按原实现保留。 */
#define SPI_CTL_TOUT_CTRL_MASK          (0x0 << 12)
#define SPI_CTL_TOUT_CTRL_(x)           ((x) << 12)    /* 超时控制编码：字段编码。 */

/* I/O 线模式：字段掩码，数值按原实现保留。 */
#define SPI_CTL_IO_MODE_MASK            (0x3 << 10)
#define SPI_CTL_IO_MODE_(x)             ((x) << 10)    /* I/O 线模式：字段编码。 */

#define SPI_CTL_TX_IRQ_EN       (1 << 9)          /* 发送FIFO中断使能位。 */
#define SPI_CTL_RX_IRQ_EN       (1 << 8)          /* 接收FIFO中断使能位。 */
#define SPI_CTL_TX_DRQ_EN       (1 << 7)          /* 发送DMA硬件请求使能位。 */
#define SPI_CTL_RX_DRQ_EN       (1 << 6)          /* 接收DMA硬件请求使能位。 */
#define SPI_CTL_TX_FIFO_EN      (1 << 5)          /* 发送FIFO使能位。 */
#define SPI_CTL_RX_FIFO_EN      (1 << 4)          /* 接收FIFO使能位。 */
#define SPI_CTL_SS              (1 << 3)          /* 主机硬件片选控制位，驱动清零选中、置位释放。 */
#define SPI_CTL_LOOP            (1 << 2)          /* 内部回环测试使能位。 */
#define SPI_CTL_WR_MODE_MASK        (0x3 << 0)    /* 读写工作模式：字段掩码，数值按原实现保留。 */
#define SPI_CTL_WR_MODE_DISABLE     (0x0 << 0)    /* 读写工作模式：关闭编码。 */
#define SPI_CTL_WR_MODE_READ        (0x1 << 0)    /* 读写工作模式：只读编码。 */
#define SPI_CTL_WR_MODE_WRITE       (0x2 << 0)    /* 读写工作模式：只写编码。 */
#define SPI_CTL_WR_MODE_READ_WRITE  (0x3 << 0)    /* 读写工作模式：全双工编码。 */

#define SPI_STATUS_TX_FIFO_WERR     (1 << 11)    /* 发送 FIFO 写错误的状态位。 */
#define SPI_STATUS_RX_FIFO_WERR     (1 << 9)     /* 接收 FIFO 写错误的状态位。 */
#define SPI_STATUS_RX_FIFO_RERR     (1 << 8)     /* 接收 FIFO 读错误的状态位。 */
#define SPI_STATUS_RX_FULL      (1 << 7)         /* 接收 FIFO 满的状态位。 */
#define SPI_STATUS_RX_EMPTY     (1 << 6)         /* 接收 FIFO 空的状态位。 */
#define SPI_STATUS_TX_FULL      (1 << 5)         /* 发送 FIFO 满的状态位。 */

/* 发送 FIFO 已空；确认最后一位离开移位器还要结合 BUSY 判断。 */
#define SPI_STATUS_TX_EMPTY     (1 << 4)
#define SPI_STATUS_TX_IRQ_PD        (1 << 3)    /* 发送中断挂起的状态位。 */
#define SPI_STATUS_RX_IRQ_PD        (1 << 2)    /* 接收中断挂起的状态位。 */
#define SPI_STATUS_BUSY         (1 << 0)        /* 硬件忙状态，完成判断需区分主从模式的状态位。 */
/* 汇总接收读错、接收写错和发送写错，用于清除及检测本轮硬件错误。 */
#define SPI_STATUS_ERR_MASK     (SPI_STATUS_RX_FIFO_RERR |  \
                     SPI_STATUS_RX_FIFO_WERR |  \
                     SPI_STATUS_TX_FIFO_WERR)

/* 保留的 DMA 最小传输长度常量，单位字节；本文件选择 DMA 仍按板级开关。 */
#define SPI_DMA_STRANFER_MIN_LEN 8

/* CPU 从机预装发送 FIFO 的软件上限为 64 字节；DMA 帧长由独立描述符决定。 */
#define SPI_FIFO_LEN                   64
//#define CONFIG_STANDARD_SPI

/* 寄存器映射按 32 位顺序排列；volatile 保留每次硬件访问，不提供互斥、缓存维护或处理器内存屏障。 */
struct acts_spi_controller
{
    volatile uint32_t ctrl;      /* 偏移 0x00，控制寄存器，配置角色、模式和 FIFO。 */
    volatile uint32_t status;    /* 偏移 0x04，状态寄存器，含 FIFO 空满及错误标志。 */

    /* 偏移 0x08，CPU 或 TX DMA 写此端口，把字节送进发送 FIFO；随后移位器才按 SCK 将它送到 MOSI。 */
    volatile uint32_t txdat;

    /* 偏移 0x0C，CPU 或 RX DMA 读此端口取走已收字节。主机循环接收时 PDMA 将它们写入 spi2_dma_rx。 */
    volatile uint32_t rxdat;
    volatile uint32_t bc;    /* 偏移 0x10，字节计数；完成判据需区分主从语义。 */
} ;

/* 每个实例的只读硬件资源配置，来自 SPI_ACTS_DEFINE_CONFIG；不是应用传入的 spi_config。 */
struct acts_spi_config {
    struct acts_spi_controller *spi;    /* 本实例的硬件寄存器基址。 */
    uint32_t spiclk_reg;                /* 设备配置保留的时钟诊断字段，当前宏填入 SPI 基址。 */
    const char *dma_dev_name;           /* DMA 控制器设备名，只有启用 DMA 才用于绑定。 */
    uint8_t txdma_id;                   /* 发送 DMA 外设请求源编号。 */
    uint8_t txdma_chan;                 /* 发送 DMA 期望通道或已申请的通道号，依所属结构而定。 */
    uint8_t rxdma_id;                   /* 接收 DMA 外设请求源编号。 */
    uint8_t rxdma_chan;                 /* 接收 DMA 期望通道或已申请的通道号，依所属结构而定。 */
    uint8_t clock_id;                   /* SoC 时钟门控和频率选择使用的 CLOCK_ID_*。 */
    uint8_t reset_id;                   /* SoC 复位控制使用的 RESET_ID_*。 */

    /* 选择普通 SPI API 的搬运方式；专用 SPI2 PDMA 入口要求该位为零，以自行管理通道。 */
    uint8_t flag_use_dma:1;
#if defined(CONFIG_SOC_SERIES_LEOPARD)
        uint8_t spi_3wire:1;      /* LEOPARD 的三线模式配置，当前实例初始化为 0。 */
        uint8_t delay_chain:6;    /* LEOPARD 配置保存的延迟链编码。 */
#else
        uint8_t delay_chain:7;    /* 其他 SoC 分支保存的延迟链编码。 */
#endif
};

/* 每个实例的可变运行状态，设备对象 data 指向这里；与只读 config 分离。 */
struct acts_spi_data {
    struct spi_context ctx;    /* 缓存配置、独占锁及双向缓冲游标。 */
#if defined(CONFIG_SOC_SERIES_LEOPARD)
        uint32_t spi2_hz;    /* SPI2 硬件分频回读值，供主机收发节拍和完成等待使用。 */
#endif

    const struct device *dma_dev;    /* 初始化时绑定的 DMA 设备。 */
    struct k_sem dma_sync;           /* DMA 回调给出、传输函数等待的二值完成信号。 */
    uint8_t rxdma_chan;              /* 接收 DMA 期望通道或已申请的通道号，依所属结构而定。 */
    uint8_t txdma_chan;              /* 发送 DMA 期望通道或已申请的通道号，依所属结构而定。 */
};

/* 从设备对象取得本驱动的静态资源配置；宏参数必须是本驱动设备。 */
#define DEV_CFG(dev) \
    ((const struct acts_spi_config *const)(dev)->config)

/* 从设备对象取得本驱动的可变上下文。 */
#define DEV_DATA(dev) \
    ((struct acts_spi_data *const)(dev)->data)

/**
 * @brief        检查当前上下文是否仍有发送或接收数据。
 * @param  data  [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @retval       true：任一当前块剩余非零；false：均无剩余。
 * @note         只读取游标，不读取硬件忙标志。
 */
bool spi_acts_transfer_ongoing(struct acts_spi_data *data)
{
    /* 检查剩余工作量。TX、RX 任一游标尚有数据字，transceive 就继续下一段；两者归零才转片选收尾。 */
    return spi_context_tx_on(&data->ctx) || spi_context_rx_on(&data->ctx);
}

/**
 * @brief       等待 TX FIFO 排空，并在主机模式下等待硬件不忙。
 * @param  spi  [输入/输出]已开时钟的控制器寄存器映射，不可为空。
 * @retval      无。
 * @note        轮询无超时；从机不使用主机 BUSY 完成判据。SPI2 CPU 从机专用路径另有 10 ms 等待。
 */
static void spi_acts_wait_tx_complete(struct acts_spi_controller *spi)
{
    /* 等待发送收尾。先看 SPI_STATUS_TX_EMPTY（bit4）确认 FIFO 已排空。
     * 主机还须等 SPI_STATUS_BUSY（bit0）清零，最后一位才已离开移位器；此入口没有超时。
     */
    while(!(spi->status & SPI_STATUS_TX_EMPTY))
    {
        ;
    }

    while(((spi->ctrl & SPI_CTL_MS_SEL_MASK) == SPI_CTL_MS_SEL_MASTER) && spi->status & SPI_STATUS_BUSY)
    {
        ;
    }
}

/* 缓存各实例上次成功配置的请求频率（Hz）；SPI2 的分频回读值另存于驱动上下文。
 * spi_context 只按配置指针比较，无法发现应用复用同一地址后改了 frequency。 */
#define SPI_CLOCK_REQ_SLOTS 9u    /* 时钟 ID 可作为缓存下标的数量，越界时直接重新配置。 */

/* 保存成功提交的请求 Hz，实际分频回读另存于实例。 */
static uint32_t s_spi_clock_req_hz[SPI_CLOCK_REQ_SLOTS];

/**
 * @brief           配置 SPI 控制器时钟并等待时钟稳定。
 * @param  cfg      [输入]本设备的有效只读静态配置，不可为空。
 * @param  freq_hz  [输入]目标控制器时钟频率，单位 Hz。
 * @retval          0：设置完成；负数：SoC 时钟配置失败。
 * @note            配置成功后等待 100 微秒；从机线上的 SCK 仍由外部主机提供。
 */
static int spi_acts_set_clk(const struct acts_spi_config *cfg, uint32_t freq_hz)
{

    /* ret 保存 clk_set_rate 的原始结果，成功才等时钟稳定，失败直接传回 configure。 */
    int ret = clk_set_rate(cfg->clock_id, freq_hz);

    /* clk_set_rate 成功才等待 100 µs 再继续，失败则直接带回时钟驱动错误。 */
    if(!ret)
    {
        k_busy_wait(100);
    }

    return ret;
}

/**
 * @brief                 在 DMA 回调中唤醒等待搬运完成的 SPI 调用。
 * @param  dev            [输入]DMA 控制器设备，当前未使用。
 * @param  callback_data  [输入/输出]提交时保存的 acts_spi_data 地址，不可为空。
 * @param  ch             [输入]DMA 通道号，当前未使用。
 * @param  type           [输入]DMA 回调类型，当前实现未筛选。
 * @retval                无。
 * @note                  原过滤判断已注释掉，因此本实现对收到的任何回调类型都给出完成许可，不能将其描述为只处理成功完成。
 * @note                  spi_acts_start_dma 把此函数放入 dma_config.dma_callback；PDMA 中断通过 cb 唤醒等待 dma_sync 的调用者。
 */
static void dma_done_callback(const struct device *dev, void *callback_data, uint32_t ch, int type)
{
    /* data 由 DMA 回调参数传入，找到本 SPI 实例等待完成的同步对象。 */
    struct acts_spi_data *data = (struct acts_spi_data *)callback_data;

    //if (type != DMA_IRQ_TC)
    //return;

    /* 唤醒同步传输。由 spi_acts_start_dma 注册为 DMA 回调，以 user_data 找到设备的 dma_sync。
     * 许可使等待线程继续检查 FIFO；本回调不代表最后一位已在线上发完。
     */
    LOG_DBG("spi dma transfer is done");

    k_sem_give(&data->dma_sync);
}

/**
 * @brief            构造单块 DMA 搬运描述并配置、启动指定方向通道。
 * @param  cfg       [输入]本设备的有效只读静态配置，不可为空。
 * @param  data      [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  dma_chan  [输入]已申请的 DMA 通道号。
 * @param  buf       [输入/输出]至少 len 字节区；发送可读、接收可写，不可为空。
 * @param  len       [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @param  is_tx     [输入]true 从内存搬到 TXDAT，false 从 RXDAT 搬到内存。
 * @param  callback  [输入]可选完成回调；非空时保存 data 并启用完成通知。
 * @retval           0：配置及启动请求均成功；-1：配置或启动失败。
 * @note             阶段 1 登记通知目标 → 2 描述固定外设端 → 3 配置并启动通道。
 * @note             常规 DMA 路径使用此函数。SPI2 专用 DMA 入口自行配置有限 TX 与独立 RX，局部描述符由物理 DMA 驱动在配置期间消费。
 */
static int spi_acts_start_dma(const struct acts_spi_config *cfg, struct acts_spi_data *data, uint32_t dma_chan,
                              uint8_t *buf, int32_t len, bool is_tx, dma_callback_t callback)
{
    /* spi 指向 cfg 提供的控制器寄存器，收发描述的外设地址取自 RXDAT 或 TXDAT。 */
    struct acts_spi_controller *spi       = cfg->spi;

    /* dma_cfg 描述请求号、方向和每次搬运宽度，供 dma_config 使用。 */
    struct dma_config dma_cfg             = {0};

    /* dma_block_cfg 是此次唯一的 DMA 块，填写 FIFO 与内存地址和实际字节数。 */
    struct dma_block_config dma_block_cfg = {0};

    /* 阶段 1｜登记通知目标。需要回调时把设备上下文交给 PDMA，运行期间由 dma_done_callback 给 dma_sync。
     * 无回调的另一方向不会重复唤醒等待者。
     */
    if(callback)
    {
        /* 绑定 DMA 通知入口；控制器发生完成事件时调用传入的 callback。 */
        dma_cfg.dma_callback         = callback;

        /* 把本 SPI 实例的运行数据交给回调，使它能够通知正确的 dma_sync。 */
        dma_cfg.user_data            = data;

        /* 要求整块完成中断，等待线程据此获知这一方向已经结束。 */
        dma_cfg.complete_callback_en = 1;
    }

    /* 阶段 2｜描述固定外设端。只提交一块，TX 从调用者缓冲写 TXDAT，RX 从 RXDAT 读到用户缓冲。请求号取自本实例 cfg；
     * 短于 8 字节设单元素突发。
     */
    dma_cfg.block_count      = 1;            /* 每个方向只提交一个 DMA 描述块。 */

    /* 指向本次配置时读取的首块，控制器从中取地址和字节数。 */
    dma_cfg.head_block       = &dma_block_cfg;
    dma_block_cfg.block_size = len;          /* 描述调用者此次要求搬运的字节数。 */

    /* is_tx 决定方向，发送从内存到 TXDAT，接收固定从 RXDAT 写入缓冲。 */
    if(is_tx)
    {
        /* 选择本 SPI 实例的发送请求号，让 TX FIFO 驱动相应 DMA 请求。 */
        dma_cfg.dma_slot             = cfg->txdma_id;

        /* 指定内存到外设方向，控制器使源地址前进并固定外设端。 */
        dma_cfg.channel_direction    = MEMORY_TO_PERIPHERAL;

        /* 从调用者的 buf 起点依次读取待发送字节。 */
        dma_block_cfg.source_address = (uint32_t)buf;

        /* 固定写 TXDAT，硬件从这里取走下一个线上字节。 */
        dma_block_cfg.dest_address   = (uint32_t)&spi->txdat;

        /* TXDAT 每次接收一字节，与本路径使用的 SPI 字宽对应。 */
        dma_cfg.dest_data_size       = 1;
    }
    else
    {
        /* 选择本实例的接收请求号，使 DMA 响应 RX FIFO 有数据的请求。 */
        dma_cfg.dma_slot             = cfg->rxdma_id;

        /* 指定外设到内存方向，由控制器固定外设源地址。 */
        dma_cfg.channel_direction    = PERIPHERAL_TO_MEMORY;

        /* 始终从 RXDAT 读取下一个已收字节。 */
        dma_block_cfg.source_address = (uint32_t)&spi->rxdat;

        /* 从调用者 buf 起点向后填充收到的数据。 */
        dma_block_cfg.dest_address   = (uint32_t)buf;
        dma_cfg.source_data_size     = 1;    /* 接收端每次从 RXDAT 搬运一个字节。 */
    }

    /* 长度小于八字节时让 DMA 按单元素请求取数，其他长度保留突发配置。 */
    if(len < 8)
    {
        /* 短于 8 字节时请求单元素搬运，PDMA 会选择 DMA_CTL_TRM_SINGLE。 */
        dma_cfg.source_burst_length = 1;
    }

    /* 阶段 3｜配置并启动通道。dma_config 或 dma_start 非零时记录通道并返回 -1，调用者走自己的停机路径。
     * log 中的通道号是物理 DMA 通道。
     */
    if(dma_config(data->dma_dev, dma_chan, &dma_cfg))
    {
        LOG_ERR("dma%d config error", dma_chan);
        return -1;
    }

    /* 通道无法启动就记录通道号并返回失败，由外层恢复 SPI 请求配置。 */
    if(dma_start(data->dma_dev, dma_chan))
    {
        LOG_ERR("dma%d start error", dma_chan);
        return -1;
    }

    return 0;
}

/**
 * @brief            请求 DMA 驱动停止指定搬运通道。
 * @param  cfg       [输入]本设备的有效只读静态配置，不可为空。
 * @param  data      [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  dma_chan  [输入]要停止的已申请通道号。
 * @retval           无；忽略 dma_stop 的返回状态。
 * @note             不释放通道所有权，也不自行复位 SPI。
 */
static void spi_acts_stop_dma(const struct acts_spi_config *cfg, struct acts_spi_data *data, uint32_t dma_chan)
{
    /* 请求停机。转交物理驱动 dma_stop。这个普通 SPI 助手忽略停机返回值；专用循环会话另用 spi2_dma_stop_channel 回读 START。 */
    dma_stop(data->dma_dev, dma_chan);
}

/**
 * @brief        启动 RX DMA 并等待完成，退出时关闭接收 DMA 请求。
 * @param  cfg   [输入]本设备的有效只读静态配置，不可为空。
 * @param  data  [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  buf   [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len   [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval       0：DMA 启动路径成功；-1：DMA 配置或启动失败。
 * @note         阶段 1 配置只读请求 → 2 等待接收写入 → 3 关断接收通道。
 * @note         K_FOREVER 无超时；停止通道后返回启动状态，未独立传播回调错误。
 */
#ifdef CONFIG_EPD_SPI3
BUILD_ASSERT(CONFIG_HOSC_CLK_MHZ == 32);
BUILD_ASSERT(CONFIG_EPD_SPI3_HZ == 4000000 || CONFIG_EPD_SPI3_HZ == 8000000);
static volatile uint32_t epd_tc_count;
static struct epd_tx_snapshot {
    uint32_t elapsed_us, queued, length, ctl, sta, bc, tc;
} epd_tx_error;

void spi_acts_epd_error(int err)
{
    printk("EPD11 SPI3 err=%d elapsed_us=%u queued=%u/%u ctl=%08x sta=%08x bc=%08x tc=%u\n",
           err, epd_tx_error.elapsed_us, epd_tx_error.queued, epd_tx_error.length,
           epd_tx_error.ctl, epd_tx_error.sta, epd_tx_error.bc, epd_tx_error.tc);
}
static uint8_t epd_dma_params[64] __aligned(4);

static void epd_tx_complete(const struct device *dev, void *arg, uint32_t ch, int event)
{
    struct acts_spi_data *data = arg;
    if (ch == data->txdma_chan && event == 0) {
        ++epd_tc_count;
        k_sem_give(&data->dma_sync);
    }
}

static uint32_t epd_wire_hz(void)
{
    uint32_t reg = sys_read32(CMU_SPI3CLK);
    if ((reg & 0x30f) != (32000000 / CONFIG_EPD_SPI3_HZ - 1))
        return 0;
    return 32000000 / ((reg & 0xf) + 1);
}

void spi_acts_epd_report(const struct device *dev)
{
    const struct acts_spi_config *cfg = DEV_CFG(dev);
    printk("EPD11 SPI3 request=%u CMU_SPI3CLK=%08x effective=%u ctl=%08x sta=%08x "
           "pin19=%x pin21=%x pin26=%x DMA_ID=%d channel=%d TC=%u\n",
           CONFIG_EPD_SPI3_HZ, sys_read32(CMU_SPI3CLK), epd_wire_hz(),
           cfg->spi->ctrl, cfg->spi->status, sys_read32(GPION_CTL(19)),
           sys_read32(GPION_CTL(21)), sys_read32(GPION_CTL(26)),
           cfg->flag_use_dma ? cfg->txdma_id : -1,
           cfg->flag_use_dma ? DEV_DATA(dev)->txdma_chan : -1, epd_tc_count);
}

int spi_acts_epd_prepare(const struct device *dev)
{
    const struct acts_spi_config *cfg = DEV_CFG(dev);
    if (cfg->clock_id != CLOCK_ID_SPI3 || (sys_read32(GPION_CTL(21)) & 31) != 4 ||
        (sys_read32(GPION_CTL(19)) & 31) != 4)
        return -ENODEV;
    int err = spi_acts_set_clk(cfg, CONFIG_EPD_SPI3_HZ);
    if (!err) cfg->spi->ctrl = SPI_CTL_SS; /* Mode 0, eight bits, MSB first. */
    spi_acts_epd_report(dev);
    return err ? err : (epd_wire_hz() ? 0 : -EIO);
}

/* The EPD worker owns this dedicated bus. The public transceive entry rejects SPI3. */
int spi_acts_epd_tx(const struct device *dev, const uint8_t *bytes, size_t length, bool inject_timeout)
{
    const struct acts_spi_config *cfg = DEV_CFG(dev);
    struct acts_spi_data *data = DEV_DATA(dev);
    struct acts_spi_controller *spi = cfg->spi;
    uint32_t hz = epd_wire_hz();
    if (!hz || cfg->clock_id != CLOCK_ID_SPI3) {
        epd_tx_error = (struct epd_tx_snapshot){ .length = length, .ctl = spi->ctrl,
            .sta = spi->status, .bc = spi->bc, .tc = epd_tc_count };
        acts_reset_peripheral(cfg->reset_id);
        spi->ctrl = SPI_CTL_SS;
        return -EIO;
    }
    if (!length || length > UINT16_MAX) return -EINVAL;

    uint32_t wire_us = (length * 8u * (32000000u / hz) + 31u) / 32u;
    uint32_t minimum = k_us_to_cyc_ceil32(wire_us);
    /* Allow FIFO service gaps and IRQ latency. Record actual margins on the board. */
    uint32_t budget_us = 3 * wire_us + 5000;
    uint32_t budget = k_us_to_cyc_ceil32(budget_us);
    size_t queued = 0;
    bool dma = cfg->flag_use_dma;
    int err = 0;
    spi->status = SPI_STATUS_ERR_MASK;
    spi->bc = length;
    if (dma) {
        /* Commands and LUT parameters may live in XIP. DMA reads them from SRAM. */
        if (length <= sizeof(epd_dma_params)) {
            memcpy(epd_dma_params, bytes, length);
            bytes = epd_dma_params;
        }
        k_sem_reset(&data->dma_sync);
    }
    uint32_t start = k_cycle_get_32();
    spi->ctrl = SPI_CTL_TX_FIFO_EN | SPI_CTL_WR_MODE_WRITE |
                (dma ? SPI_CTL_CLK_SEL_DMA | SPI_CTL_TX_DRQ_EN : 0) |
                (dma && length < 8 ? SPI_CTL_DMS_SINGLE : 0);
    if (dma && !inject_timeout) {
        err = spi_acts_start_dma(cfg, data, data->txdma_chan, (uint8_t *)bytes,
                                 length, true, epd_tx_complete);
        if (!err && k_sem_take(&data->dma_sync, K_USEC(budget_us))) err = -ETIMEDOUT;
        if (!err) queued = length;
    }
    while (!err) {
        uint32_t status = spi->status;
        uint32_t elapsed = k_cycle_get_32() - start;
        if (status & SPI_STATUS_ERR_MASK) {
            err = -EIO;
        } else if (elapsed >= budget) {
            err = -ETIMEDOUT;
        } else if (!dma && queued < length && !(status & SPI_STATUS_TX_FULL) &&
                   (!inject_timeout || queued < length / 2)) {
            spi->txdat = bytes[queued++];
        } else if (queued == length && elapsed >= minimum && (status & SPI_STATUS_TX_EMPTY) &&
                   !(status & SPI_STATUS_BUSY)) {
            break;
        }
    }
    if (err) {
        epd_tx_error = (struct epd_tx_snapshot){ .elapsed_us = k_cyc_to_us_floor32(k_cycle_get_32()-start),
            .queued = queued, .length = length, .ctl = spi->ctrl, .sta = spi->status,
            .bc = spi->bc, .tc = epd_tc_count };
    }
    if (dma) spi_acts_stop_dma(cfg, data, data->txdma_chan);
    spi->ctrl = SPI_CTL_SS;
    if (err) {
        acts_reset_peripheral(cfg->reset_id);
        spi->ctrl = SPI_CTL_SS;
    }
    return err;
}
#endif


static int spi_acts_read_data_by_dma(const struct acts_spi_config *cfg, struct acts_spi_data *data, uint8_t *buf,
                                     int32_t len)
{
    /* spi 指向本控制器寄存器，用来设置接收请求并在结束时恢复控制位。 */
    struct acts_spi_controller *spi = cfg->spi;
    int ret;          /* ret 保存 RX 描述启动结果，交给调用者判定本段是否成功。 */

    /* 阶段 1｜配置只读请求。BC 写接收字节数，设置 READ、CLK_SEL_DMA 与 RX_DRQ；
     * 不足 8 字节时选 SPI_CTL_DMS_SINGLE，避免短尾依赖突发。
     */
    spi->bc = len;    /* 用 BC 限定这次主机需要接收的字节数。 */

    spi->ctrl = (spi->ctrl & ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_DMS_MASK)) | SPI_CTL_WR_MODE_READ | SPI_CTL_CLK_SEL_DMA |
                SPI_CTL_RX_DRQ_EN;

    if(len < 8)       /* 段长不足八字节时启用 SPI 单元素请求，与接收 DMA 的短块配置匹配。 */
    {
        /* 短块切换 SPI 请求到单元素模式，与配置给 PDMA 的请求粒度配套。 */
        spi->ctrl |= SPI_CTL_DMS_SINGLE;
    }

    /* 阶段 2｜等待接收写入。启动外设到内存搬运后等 dma_sync。无超时，若回调一直未到，等待线程不能进入收尾；启动失败直接走 out。 */
    ret = spi_acts_start_dma(cfg, data, data->rxdma_chan, buf, len, false, dma_done_callback);
    if(ret)           /* RX 通道启动失败则进 out，撤销本次 SPI 接收设置。 */
    {
        LOG_ERR("faield to start dma chan 0x%x\n", data->rxdma_chan);
        goto out;
    }

    k_sem_take(&data->dma_sync, K_FOREVER);

out:

    /* 阶段 3｜关断接收通道。成功和错误同走 out，停 RX 并关闭 DMA 访问及 RX_DRQ，向选择此路径的读入口交还 ret。 */
    spi_acts_stop_dma(cfg, data, data->rxdma_chan);

    spi->ctrl = spi->ctrl & ~(SPI_CTL_CLK_SEL_DMA | SPI_CTL_RX_DRQ_EN);

    return ret;
}

/**
 * @brief        启动 TX DMA，等待搬运及 TX FIFO 排空后关闭发送 DMA 请求。
 * @param  cfg   [输入]本设备的有效只读静态配置，不可为空。
 * @param  data  [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  buf   [输入]至少 len 字节的可读发送区，不可为空。
 * @param  len   [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval       0：DMA 启动路径成功；-1：DMA 配置或启动失败。
 * @note         阶段 1 配置只写请求 → 2 等待发送队列排空 → 3 关断发送通道。
 * @note         信号量等待和 FIFO 排空均没有超时。
 */
static int spi_acts_write_data_by_dma(const struct acts_spi_config *cfg, struct acts_spi_data *data, const uint8_t *buf,
                                      int32_t len)
{
    /* spi 指向本控制器寄存器，用于设置只写模式、打开请求和结束发送。 */
    struct acts_spi_controller *spi = cfg->spi;
    int ret;          /* ret 保存 TX DMA 启动状态，最终返回给片段发送方。 */

    /* 阶段 1｜配置只写请求。按 BC 字节数选择 WRITE、CLK_SEL_DMA 和 TX_DRQ。短于 8 字节用单元素搬运，TXDAT 由 DMA 填充。 */
    spi->bc = len;    /* BC 给出这次写操作的字节数，避免产生超出正文的时钟。 */

    spi->ctrl = (spi->ctrl & ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_DMS_MASK)) | SPI_CTL_WR_MODE_WRITE | SPI_CTL_CLK_SEL_DMA |
                SPI_CTL_TX_DRQ_EN;

    if(len < 8)       /* 短于八字节时使用单元素发送请求，避免等待填满普通突发。 */
    {
        /* 不足 8 字节时改为单元素请求，使短发送不依赖一次完整突发。 */
        spi->ctrl |= SPI_CTL_DMS_SINGLE;
    }

    /* 阶段 2｜等待发送队列排空。TX 回调只表示搬运完成，还须轮询 SPI_STATUS_TX_EMPTY，防止队列尾部数据尚未发送就关闭请求。 */
    ret = spi_acts_start_dma(cfg, data, data->txdma_chan, (uint8_t *)buf, len, true, dma_done_callback);
    if(ret)           /* TX 启动失败时通过 out 完成清理，不继续发送。 */
    {
        LOG_ERR("faield to start tx dma chan 0x%x\n", data->txdma_chan);
        goto out;
    }

    k_sem_take(&data->dma_sync, K_FOREVER);

    while(!(spi->status & SPI_STATUS_TX_EMPTY))
    {
        ;
    }

out:

    /* 阶段 3｜关断发送通道。出错与成功都停 TX，再清时钟选择和 TX_DRQ。启动失败保留 ret，不会继续等待完成信号。 */
    spi_acts_stop_dma(cfg, data, data->txdma_chan);

    spi->ctrl = spi->ctrl & ~(SPI_CTL_CLK_SEL_DMA | SPI_CTL_TX_DRQ_EN);

    return ret;
}

/**
 * @brief          先提交 RX DMA，再提交 TX DMA，等待接收回调后停止双通道。
 * @param  cfg     [输入]本设备的有效只读静态配置，不可为空。
 * @param  data    [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  tx_buf  [输入]至少 len 字节的可读发送区，不可为空，保持到函数结束。
 * @param  rx_buf  [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len     [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval         当前实现固定返回 0，包括启动失败跳到 out 的路径。
 * @note           阶段 1 配置双向请求 → 2 先配置接收通道 → 3 启动发送并等待接收 → 4 停止双向请求。
 * @note           专用 SPI2 PDMA 入口另行检查并传递错误。
 */
int spi_acts_write_read_data_by_dma(const struct acts_spi_config *cfg, struct acts_spi_data *data,
                                    const uint8_t *tx_buf, uint8_t *rx_buf, int32_t len)
{
    /* spi 指向当前控制器，配置全双工和两路 DMA 请求。 */
    struct acts_spi_controller *spi = cfg->spi;
    int ret;          /* ret 保存先 RX 后 TX 的启动结果，失败时走同一收尾出口。 */

    /* 阶段 1｜配置双向请求。BC 与上下行共用一个字节数，READ_WRITE 同时开放 RX_DRQ 与 TX_DRQ。
     * 短尾按 SPI_CTL_DMS_SINGLE 单次搬运。
     */
    spi->bc = len;    /* 全双工两个方向使用同一字节数，每个 SCK 周期组同时收和发。 */

    spi->ctrl = (spi->ctrl & ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_DMS_MASK)) | SPI_CTL_WR_MODE_READ_WRITE |
                SPI_CTL_CLK_SEL_DMA | SPI_CTL_TX_DRQ_EN | SPI_CTL_RX_DRQ_EN;

    if(len < 8)       /* 双向段不足八字节时，收发均使用 SPI 单元素请求。 */
    {
        /* 短于一次普通突发时选择单元素 SPI 请求。 */
        spi->ctrl |= SPI_CTL_DMS_SINGLE;
    }

    /* 阶段 2｜先配置接收通道。先将 RXDAT 映射到接收缓冲并注册唯一完成回调；RX 启动失败直接进入 out，跳过发送与等待。 */
    ret = spi_acts_start_dma(cfg, data, data->rxdma_chan, rx_buf, len, false, dma_done_callback);
    if(ret)           /* RX 无法启动就进入 out，不允许 TX 单独产生时钟。 */
    {
        LOG_ERR("faield to start dma rx chan 0x%x\n", data->rxdma_chan);
        goto out;
    }

    /* 阶段 3｜启动发送并等待接收。TX 从调用者缓冲送 TXDAT，依靠 RX 的 dma_done_callback 通知最后一个接收字节；
     * TX 启动失败也走共同停机。
     */
    ret = spi_acts_start_dma(cfg, data, data->txdma_chan, (uint8_t *)tx_buf, len, true, NULL);
    if(ret)           /* TX 启动失败时 RX 已准备好，由 out 统一停止并恢复请求设置。 */
    {
        LOG_ERR("faield to start dma tx chan 0x%x\n", data->txdma_chan);
        goto out;
    }

    k_sem_take(&data->dma_sync, K_FOREVER);

out:

    /* 阶段 4｜停止双向请求。out 无条件停 RX/TX 并清 DMA 时钟选择与两路请求。这个旧函数即使启动出错也固定返回 0，诊断须看前面的错误日志。 */
    spi_acts_stop_dma(cfg, data, data->rxdma_chan);
    spi_acts_stop_dma(cfg, data, data->txdma_chan);

    spi->ctrl = spi->ctrl & ~(SPI_CTL_CLK_SEL_DMA | SPI_CTL_TX_DRQ_EN | SPI_CTL_RX_DRQ_EN);

    return 0;
}

/**
 * @brief        在只写模式下逐字节填充发送 FIFO。
 * @param  spi   [输入/输出]已开时钟的控制器寄存器映射，不可为空。
 * @param  wbuf  [输入]至少 len 字节的可读发送区，不可为空。
 * @param  len   [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval       固定返回 0；只表示本函数完成装载。
 * @note         内部等待 FIFO 空间没有超时；装载完不等价于线上发送完。
 */
static int spi_acts_write_data_by_cpu(struct acts_spi_controller *spi, const uint8_t *wbuf, int32_t len)
{
    int tx_len = 0;     /* tx_len 统计已写入 TX FIFO 的字节数，用于决定何时退出填充循环。 */

    /* 轮询可写空间。设置 BC 与只写模式，在 TX_FULL 为零时才递交一个字节。这里只确认数据进入 FIFO，线上完成由外层检查。 */
    spi->bc   = len;    /* BC 指定本次 CPU 路径发送的字节总数。 */

    /* 将 WR_MODE 设为只写，由软件继续向 TX FIFO 供数。 */
    spi->ctrl = (spi->ctrl & ~SPI_CTL_WR_MODE_MASK) | SPI_CTL_WR_MODE_WRITE;

    while(tx_len < len)
    {
        /* TX_FULL 清零表示 FIFO 仍有空位，此时才写下一字节并增加计数。 */
        if(!(spi->status & SPI_STATUS_TX_FULL))
        {
            spi->txdat = *wbuf++;
            tx_len++;
        }
    }
    return 0;
}

/**
 * @brief        在只读模式下轮询接收 FIFO 并写入缓冲。
 * @param  spi   [输入/输出]已开时钟的控制器寄存器映射，不可为空。
 * @param  rbuf  [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len   [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval       固定返回 0。
 * @note         内部轮询无超时；依赖硬件最终产生足够接收数据。
 */
static int spi_acts_read_data_by_cpu(struct acts_spi_controller *spi, uint8_t *rbuf, int32_t len)
{
    /* rx_len 是已从 RX FIFO 取出的字节数，达到 len 时读缓冲才完整。 */
    int rx_len = 0;

    /* 轮询已接收字节。设置 BC 与只读模式；仅当 SPI_STATUS_RX_EMPTY 为零才读取 RXDAT，缓冲填满才返回，无超时。 */
    spi->bc   = len;    /* 把待读取字节总量写入 BC，限定这次接收。 */

    /* 选择只读模式，随后软件轮询 RX FIFO 取回数据。 */
    spi->ctrl = (spi->ctrl & ~SPI_CTL_WR_MODE_MASK) | SPI_CTL_WR_MODE_READ;

    while(rx_len < len)
    {
        /* RX_EMPTY 为零才有可读数据，读取 RXDAT 后推进目的指针。 */
        if(!(spi->status & SPI_STATUS_RX_EMPTY))
        {
            *rbuf++ = spi->rxdat;
            rx_len++;
        }
    }

    return 0;
}

/**
 * @brief        交替装载 TX 和取走 RX，从机先预装发送 FIFO 再开放收发。
 * @param  spi   [输入/输出]已开时钟的控制器寄存器映射，不可为空。
 * @param  wbuf  [输入]至少 len 字节的可读发送区，不可为空。
 * @param  rbuf  [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len   [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @param  hz    [输入]主机定时参考频率，单位 Hz；传 0 时按 FIFO 状态推进，不加周期闸门。
 * @retval       0：收发字节数均达到 len；-ETIMEDOUT：循环超过约 1000 ms。
 * @note         阶段 1 预装从机发送队列 → 2 限制轮询超前量 → 3 记录并搬运 FIFO → 4 检查传输超时 →
 *               5 报告采样结果。
 * @note         使用 k_cycle_get_32 差值及 k_cyc_to_ms_ceil32 换算；依赖硬件计数器；从机模式需要外部主机提供SCK。函数本身不完成 FIFO 关闭或失败复位。
 */
static int spi_acts_write_read_data_by_cpu(struct acts_spi_controller *spi, const uint8_t *wbuf, uint8_t *rbuf,
                                           int32_t len, uint32_t hz)
{
    /* rx_len、tx_len 分别跟踪已从 RX FIFO 取出和已送入 TX FIFO 的字节，两个方向可不同时推进。 */
    int rx_len = 0, tx_len = 0;

    /* s_dbg_sta 保存八个采样点的 SPI STATUS，供首次完整诊断输出。 */
    static uint32_t s_dbg_sta[8];

    /* s_dbg_bc 保存与 STATUS 同步采样的 SPI BC 值，辅助判断帧进度。 */
    static uint32_t s_dbg_bc[8];

    /* s_dbg_tx、s_dbg_rx 保存各采样点的软件发送与接收计数，可和硬件快照对照。 */
    static int32_t s_dbg_tx[8], s_dbg_rx[8];
    static int32_t s_dbg_n;            /* s_dbg_n 是已经填写的诊断槽数，满八个后停止追加。 */

    /* s_dbg_done 标记是否已打印完整快照，避免重复输出影响传输时序。 */
    static uint8_t s_dbg_done;
    int32_t s_dbg_next      = 0;       /* s_dbg_next 是下一次记录进度的采样门槛。 */

    /* preload_before、preload_after 分别保存从机预填 TX FIFO 前后的状态快照。 */
    uint32_t preload_before = 0, preload_after = 0;

    /* slave 从 CTRL 的 MS_SEL 取得角色，控制从机预装与诊断路径。 */
    bool slave              = (spi->ctrl & SPI_CTL_MS_SEL_SLAVE) != 0;

    /* cycle 保存双向读写启用后的周期起点，用来估计进度和限制轮询。 */
    uint32_t cycle;

    /* 阶段 1｜预装从机发送队列。BC 约束本轮字节数。
     * 外部时钟由主机决定，从机在打开双向模式前以 SPI_FIFO_LEN 为上限预装 TX，避免首字节迟于首个时钟。
     */
    spi->bc = len;                     /* 指定本次全双工字节数，接收与发送共用该计数。 */

    /* 从机须在外部 SCK 到来前预装首批 TX 数据，主机无需这段准备。 */
    if(spi->ctrl & SPI_CTL_MS_SEL_SLAVE)
    {
        /* 先清读写模式，以便在真正开启交换前预填发送 FIFO。 */
        spi->ctrl &= ~SPI_CTL_WR_MODE_MASK;

        /* 预填从机 TX FIFO 前先采一次 STATUS，供诊断对照填入后的变化。 */
        preload_before = spi->status;

        while(tx_len < len && tx_len < SPI_FIFO_LEN && !(spi->status & SPI_STATUS_TX_FULL))
        {
            spi->txdat = *wbuf++;
            tx_len++;
        }
        preload_after = spi->status;
    }

    /* 选择全双工，开始将已预填的字节移出并同步接收。 */
    spi->ctrl = (spi->ctrl & ~SPI_CTL_WR_MODE_MASK) | SPI_CTL_WR_MODE_READ_WRITE;
    cycle     = k_cycle_get_32();      /* 保存进入全双工模式的周期，用于进度估算与轮询超时。 */

    /* 阶段 2｜限制轮询超前量。有频率输入时按 8 位/字节换算周期，并允许比估计进度多处理 4 字节；未设置频率时按总块长推进。时钟估算仅限速。 */
    uint32_t cyc_pb = 0;

    if(hz)                             /* hz 非零才用八个 SCK 周期折算一字节的 CPU 周期数。 */
    {
        cyc_pb = (uint32_t)(((uint64_t)CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC * 8ull) / (uint64_t)hz);
    }

    if(cyc_pb == 0u)                   /* 换算结果因整数除法变为零时钳到一，避免后续估算除以零。 */
    {
        cyc_pb = 1u;
    }

    while(rx_len < len || tx_len < len)
    {
        int32_t due = len;

        /* 已知 hz 时按耗时估算可处理的字节上限，缺省时允许推进到整段。 */
        if(hz)
        {
            uint32_t el = (uint32_t)(k_cycle_get_32() - cycle);
            uint32_t d  = el / cyc_pb + 4u;

            due         = (d > (uint32_t)len) ? len : (int32_t)d;
        }

        /* 阶段 3｜记录并搬运 FIFO。最多保存八个诊断采样，随后在 TX 非满、RX 非空时分别搬运字节；两端计数独立，任何一端落后都须继续轮询。 */
        if(s_dbg_n < 8 && tx_len >= s_dbg_next)
        {
            /* 保存这一采样点的 STATUS，回看当时 FIFO 是空、满还是忙。 */
            s_dbg_sta[s_dbg_n] = spi->status;

            /* 保存软件已写入 TX FIFO 的字节数，写入 FIFO 与完成移出有时间差。 */
            s_dbg_tx[s_dbg_n]  = tx_len;

            /* 保存软件已经从 RX FIFO 取回的字节数，供诊断收发进度差。 */
            s_dbg_rx[s_dbg_n]  = rx_len;

            /* 记录同一时刻的硬件 BC，与软件收发计数并排核对。 */
            s_dbg_bc[s_dbg_n]  = spi->bc;
            s_dbg_n++;
            s_dbg_next += 8;
        }

        while((tx_len < due) && (tx_len < len) && !(spi->status & SPI_STATUS_TX_FULL))
        {
            spi->txdat = *wbuf++;
            tx_len++;
        }

        while((rx_len < due) && (rx_len < len) && !(spi->status & SPI_STATUS_RX_EMPTY))
        {
            *rbuf++ = spi->rxdat;
            rx_len++;
        }

        /* 阶段 4｜检查传输超时。超过 1000 ms 时记录已收发字数、BC、CTL 和 STATUS，返回 -ETIMEDOUT；外层负责释放片选、清理部分硬件状态。 */
        if(k_cyc_to_ms_ceil32(k_cycle_get_32() - cycle) > 1000)
        {
            LOG_ERR("spi err: txlen=%d, rxlen=%d, bc=0x%x, ctl=0x%x, status=0x%x\n", tx_len, rx_len, spi->bc, spi->ctrl,
                    spi->status);
            return -ETIMEDOUT;
        }
    }

    /* 阶段 5｜报告采样结果。采样集满后仅首次打印明细，从机摘要另受 s_spi2_diag_budget 限制。诊断不会把未满长度的交换提升为成功。 */
    if(s_dbg_n == 8 && !s_dbg_done)
    {
        s_dbg_done = 1;
        printk("SPI sta dbg A: %08x/%d/%d/%08x %08x/%d/%d/%08x %08x/%d/%d/%08x %08x/%d/%d/%08x\n", s_dbg_sta[0],
               s_dbg_tx[0], s_dbg_rx[0], s_dbg_bc[0], s_dbg_sta[1], s_dbg_tx[1], s_dbg_rx[1], s_dbg_bc[1], s_dbg_sta[2],
               s_dbg_tx[2], s_dbg_rx[2], s_dbg_bc[2], s_dbg_sta[3], s_dbg_tx[3], s_dbg_rx[3], s_dbg_bc[3]);
        printk("SPI sta dbg B: %08x/%d/%d/%08x %08x/%d/%d/%08x %08x/%d/%d/%08x %08x/%d/%d/%08x\n", s_dbg_sta[4],
               s_dbg_tx[4], s_dbg_rx[4], s_dbg_bc[4], s_dbg_sta[5], s_dbg_tx[5], s_dbg_rx[5], s_dbg_bc[5], s_dbg_sta[6],
               s_dbg_tx[6], s_dbg_rx[6], s_dbg_bc[6], s_dbg_sta[7], s_dbg_tx[7], s_dbg_rx[7], s_dbg_bc[7]);
        printk("SPI swap end: len=%d tx=%d rx=%d bc=%08x status=%08x\n", len, tx_len, rx_len, spi->bc, spi->status);
    }

    if(slave && s_spi2_diag_budget)    /* 只有从机且仍剩诊断额度才输出预填状态，避免持续刷屏。 */
    {
        LOG_INF("SPI slave diag-v2: pre_sta=0x%x loaded_sta=0x%x tx=%d rx=%d", preload_before, preload_after, tx_len,
                rx_len);
        s_spi2_diag_budget--;
    }

    return 0;
}

/**
 * @brief          按板级 DMA 开关选择只写搬运路径。
 * @param  cfg     [输入]本设备的有效只读静态配置，不可为空。
 * @param  data    [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  tx_buf  [输入]至少 len 字节的可读发送区，不可为空，保持到函数结束。
 * @param  len     [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval         原样返回 CPU 或 DMA 分支状态。
 * @note           CPU 分支等待无超时；最终发送完成由上层判断。
 */
int spi_acts_write_data(const struct acts_spi_config *cfg, struct acts_spi_data *data, const uint8_t *tx_buf, int len)
{
    int ret;    /* ret 接收 CPU 或 DMA 写段的结果，再交还本段传输调用者。 */

    /* 选择发送路径。
     * 按实例 flag_use_dma 在通道搬运与 CPU 填写 TXDAT 之间分派，保留底层状态，由 spi_acts_transfer_data 处理段尾。
     */
    if(cfg->flag_use_dma)
    {
        ret = spi_acts_write_data_by_dma(cfg, data, tx_buf, len);
    }
    else
    {
        ret = spi_acts_write_data_by_cpu(cfg->spi, tx_buf, len);
    }

    return ret;
}

/**
 * @brief          按板级 DMA 开关选择只读搬运路径。
 * @param  cfg     [输入]本设备的有效只读静态配置，不可为空。
 * @param  data    [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  rx_buf  [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len     [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval         原样返回 CPU 或 DMA 分支状态。
 * @note           当前 SPI2 CPU 主机使用等长双向专用路径。
 */
int spi_acts_read_data(const struct acts_spi_config *cfg, struct acts_spi_data *data, uint8_t *rx_buf, int len)
{
    int ret;    /* ret 接收 CPU 或 DMA 读段的结果，用于报告接收是否完成。 */

    /* 选择接收路径。DMA 实例将 RXDAT 搬到用户缓冲；CPU 路径直接轮询 FIFO。上层负责安排片选与游标更新。 */
    if(cfg->flag_use_dma)
    {
        ret = spi_acts_read_data_by_dma(cfg, data, rx_buf, len);
    }
    else
    {
        ret = spi_acts_read_data_by_cpu(cfg->spi, rx_buf, len);
    }

    return ret;
}

/**
 * @brief          按板级 DMA 开关选择全双工收发路径。
 * @param  cfg     [输入]本设备的有效只读静态配置，不可为空。
 * @param  data    [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  tx_buf  [输入]至少 len 字节的可读发送区，不可为空，保持到函数结束。
 * @param  rx_buf  [输出]至少 len 字节的可写接收区，不可为空。
 * @param  len     [输入]本轮传输字节数，应为非负且不超过缓冲容量。
 * @retval         原样返回所选分支状态；DMA 分支原实现固定返回 0。
 * @note           双向区域至少各有 len 字节，不能假定各分支错误传播完全相同。
 */
int spi_acts_write_read_data(const struct acts_spi_config *cfg, struct acts_spi_data *data, uint8_t *tx_buf,
                             uint8_t *rx_buf, int len)
{
    int ret;    /* ret 保存双向 CPU 或 DMA 交换结果，驱动上层据此处理本段。 */

    /* 选择双向路径。cfg->flag_use_dma 决定使用双通道还是 CPU 交替喂取 FIFO；这条公共 CPU 路径不传时钟估算值。 */
    if(cfg->flag_use_dma)
    {
        ret = spi_acts_write_read_data_by_dma(cfg, data, tx_buf, rx_buf, len);
    }
    else
    {
        ret = spi_acts_write_read_data_by_cpu(cfg->spi, tx_buf, rx_buf, len, 0);
    }

    return ret;
}

/**
 * @brief               执行当前数据块并处理完成判据、硬件错误与缓冲推进。
 * @param  cfg          [输入]本设备的有效只读静态配置，不可为空。
 * @param  data         [输入/输出]本设备运行数据及上下文，不可为空；调用方需串行化。
 * @param  burst_bytes  [输入]一段的最大字节数，0 表示直接处理当前共同缓冲长度。
 * @retval              0：完成；-EINVAL：SPI2 CPU 主从专用路径的双向缓冲无效或不等长；-ETIMEDOUT：CPU 收发或 TX 排空超时；-EIO：硬件错误；其他值来自底层路径。
 * @note                阶段 1 限制本段长度 → 2 执行 SPI2 从机交换 → 3 核对从机发送尾部 →
 *                      4 准备 SPI2 主机交换 → 5 清除旧接收并传输 → 6 核对主机线路结束 → 7 分派其他实例与模式 →
 *                      8 收尾常规传输。
 * @note                SPI2 CPU 从机成功才推进游标，失败关闭 FIFO、复位并清缓存；其他旧路径存在先推进后检查错误的不同顺序。
 */
static int spi_acts_transfer_data(const struct acts_spi_config *cfg, struct acts_spi_data *data,
                                  unsigned int burst_bytes)
{
    /* spi 指向 cfg 绑定的控制器，用于检查状态、设置 FIFO 与传输模式。 */
    struct acts_spi_controller *spi = cfg->spi;

    /* ctx 借用 data 内的 SPI 上下文，从这里读取当前收发缓冲并推进游标。 */
    struct spi_context *ctx         = &data->ctx;
    int chunk_size;                /* chunk_size 是本次能同时消费的帧数，本路径每帧一个字节。 */

    /* ret 初值成功，累积本段收发、超时或状态检查的错误以返回上层。 */
    int ret = 0;

    /* 阶段 1｜限制本段长度。spi_context_longest_current_buf 取双方共有的数据字数；
     * 有 burst_bytes 上限时再截短，片选控制仍属于 transceive。
     */
    chunk_size = spi_context_longest_current_buf(ctx);

    /* 配置了 burst_bytes 且当前段比它长时截短，避免跨过调用者要求的分段边界。 */
    if(burst_bytes && chunk_size > (int)burst_bytes)
    {
        chunk_size = (int)burst_bytes;
    }

    LOG_DBG("tx_len %d, rx_len %d, chunk_size %d", ctx->tx_len, ctx->rx_len, chunk_size);

    /* 阶段 2｜执行 SPI2 从机交换。从机由外部时钟驱动，要求两侧都有实际且等长的缓冲；
     * 清 SPI_STATUS_ERR_MASK 并开两侧 FIFO 后搬运，格式不符返回 -EINVAL。
     */
    if(cfg->clock_id == CLOCK_ID_SPI2 && !cfg->flag_use_dma &&
       SPI_OP_MODE_GET(ctx->config->operation) == SPI_OP_MODE_SLAVE)
    {
        /* CPU 从机全双工要求收发指针都有效且长度相等，任一不符返回 -EINVAL。 */
        if(!ctx->tx_buf || !ctx->rx_buf || ctx->tx_len != ctx->rx_len)
        {
            return -EINVAL;
        }

        /* 对旧异常写一清除，防止前一事务影响本轮错误判断。 */
        spi->status = SPI_STATUS_ERR_MASK;

        /* 打开收发两侧 FIFO，准备执行本轮全双工交换。 */
        spi->ctrl |= SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN;
        ret = spi_acts_write_read_data_by_cpu(spi, ctx->tx_buf, ctx->rx_buf, chunk_size, 0);

        /* 阶段 3｜核对从机发送尾部。收够字节后还要看 TX_EMPTY；给排空最多约 10 ms，并检查错误位。失败时停用 FIFO、复位并作废配置缓存；
         * 成功才推进游标。
         */
        if(!ret)
        {
            uint32_t start = k_cycle_get_32();

            while(!(spi->status & SPI_STATUS_TX_EMPTY))
            {
                /* TX FIFO 仍未空且等待超过 10 ms 时标记超时并结束等待。 */
                if(k_cyc_to_ms_ceil32(k_cycle_get_32() - start) > 10)
                {
                    ret = -ETIMEDOUT;
                    break;
                }
            }
        }

        if(s_spi2_diag_budget)     /* 从机诊断额度未耗尽才打印这一次控制器状态并消费额度。 */
        {
            LOG_INF("SPI2 slave diag-v2: ret=%d ctl=0x%x sta=0x%x bc=0x%x", ret, spi->ctrl, spi->status, spi->bc);
            s_spi2_diag_budget--;
        }

        /* 软件收发此前成功但 SPI 报错时，仍将本段记为 -EIO。 */
        if(!ret && (spi->status & SPI_STATUS_ERR_MASK))
        {
            ret = -EIO;
        }

#if defined(CONFIG_SOC_SERIES_LEOPARD)
        if(s_spi2_diag_budget)     /* 有剩余诊断额度才输出交换后的引脚复用值。 */
        {
            LOG_INF("SPI2 pins after: 57=%x 58=%x 59=%x 60=%x", sys_read32(GPION_CTL(57)), sys_read32(GPION_CTL(58)),
                    sys_read32(GPION_CTL(59)), sys_read32(GPION_CTL(60)));
            s_spi2_diag_budget--;
        }
#endif

        /* 结束这次读写模式并关闭两侧 FIFO，释放控制器工作状态。 */
        spi->ctrl &= ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN);

        if(ret)                    /* 从机本段失败时复位控制器并清配置缓存，由上层终止本次交换。 */
        {
            acts_reset_peripheral(cfg->reset_id);
            ctx->config = NULL;    /* 使已应用的配置缓存失效，后续调用才会按自己的参数重新配置。 */
            return ret;
        }

        spi_context_update_tx(ctx, 1, chunk_size);
        spi_context_update_rx(ctx, 1, chunk_size);
        return 0;
    }

    /* 阶段 4｜准备 SPI2 主机交换。CPU 主机仅接受等长双向缓冲。以实际 SPI2 时钟估算最少线时；无频率或格式错误不产生本段有效交付。 */
    if(cfg->clock_id == CLOCK_ID_SPI2 && !cfg->flag_use_dma &&
       SPI_OP_MODE_GET(ctx->config->operation) == SPI_OP_MODE_MASTER)
    {
        uint32_t frame_start;
        uint32_t start;
        uint32_t freq;
        uint64_t min_cycles;

        /* 主机特殊路径要求双向缓冲非空、长度相等且当前分段非空，否则拒绝启动。 */
        if(!ctx->tx_buf || !ctx->rx_buf || ctx->tx_len != ctx->rx_len || chunk_size <= 0)
        {
            return -EINVAL;
        }
#if defined(CONFIG_SOC_SERIES_LEOPARD)
        freq = data->spi2_hz;
#else
        freq = ctx->config->frequency;
#endif

        if(!freq)                  /* 无有效 SPI 时钟频率就不能估算最短线上时长，返回 -EIO。 */
        {
            return -EIO;
        }

        /* 写一确认原有 SPI 异常，接下来只判断本轮故障。 */
        spi->status = SPI_STATUS_ERR_MASK;

        /* 打开收发 FIFO，使主机可先排除 RX 残留，再在本段时钟下同步收发。 */
        spi->ctrl |= SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN;

        /* 阶段 5｜清除旧接收并传输。用 SPI_STATUS_RX_EMPTY 判断旧 RX 数据，限制读出次数后才开始本段，否则前一帧尾部可能混入新帧。 */
        {
            int flush = 0;

            while(!(spi->status & SPI_STATUS_RX_EMPTY) && flush < 64)
            {
                (void)spi->rxdat;
                flush++;
            }
        }

        /* 由本段字节数和 SCK 频率折算最短线上周期，防止过早宣布完成。 */
        min_cycles  = ((uint64_t)chunk_size * 8ull * CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC) / freq;

        /* 记录主机发起本帧的周期起点，供之后的最短线时检查。 */
        frame_start = k_cycle_get_32();
        ret         = spi_acts_write_read_data_by_cpu(spi, ctx->tx_buf, ctx->rx_buf, chunk_size, freq);

        /* 阶段 6｜核对主机线路结束。须同时等过最少帧时长、TX_EMPTY 置位且 BUSY 清零，另查错误位；失败由外层在片选释放后复位，游标保持原位。 */
        start = k_cycle_get_32();

        while(!ret && ((uint32_t)(k_cycle_get_32() - frame_start) < min_cycles ||
                       !(spi->status & SPI_STATUS_TX_EMPTY) || (spi->status & SPI_STATUS_BUSY)))
        {
            /* 已等超过 10 ms 仍未满足线上结束条件就报超时。 */
            if(k_cyc_to_ms_ceil32(k_cycle_get_32() - start) > 10)
            {
                ret = -ETIMEDOUT;
            }
        }

        /* 此前无错但硬件报告异常，同样拒绝提交这段收发结果。 */
        if(!ret && (spi->status & SPI_STATUS_ERR_MASK))
        {
            ret = -EIO;
        }

        /* 工作结束时撤销读写模式并关闭 FIFO，避免空闲时继续收发。 */
        spi->ctrl &= ~(SPI_CTL_WR_MODE_MASK | SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN);

        if(!ret)                   /* 只有本段无错才推进收发两个游标，失败时保留当前段位置。 */
        {
            spi_context_update_tx(ctx, 1, chunk_size);
            spi_context_update_rx(ctx, 1, chunk_size);
        }

        return ret;
    }

    /* 阶段 7｜分派其他实例与模式。以当前 TX/RX 长度及 CONFIG_STANDARD_SPI 选择读、写或同时交换。
     * 占位缓冲可引向单向路径，按该编译分支的实际规则推进游标。 打开普通收发路径的两个 FIFO，使缓
     * 冲描述可以交给控制器处理。
     */
    spi->ctrl |= SPI_CTL_RX_FIFO_EN | SPI_CTL_TX_FIFO_EN;

    /* 两个方向都有剩余帧时进入双向处理；单方向剩余走对应的只写或只读。 */
    if(ctx->tx_len && ctx->rx_len)
    {
#ifdef CONFIG_STANDARD_SPI
        /* 标准 SPI 分支中两端均有实际缓冲时并行收发，否则只处理有缓冲的一侧。 */
        if(ctx->tx_buf && ctx->rx_buf)
        {
            ret = spi_acts_write_read_data(cfg, data, (uint8_t *)ctx->tx_buf, ctx->rx_buf, chunk_size);
        }
        else if(ctx->tx_buf)       /* 仅 TX 有实际缓冲时发送本段，不向不存在的 RX 目的地址写入。 */
        {
            ret = spi_acts_write_data(cfg, data, (uint8_t *)ctx->tx_buf, chunk_size);
        }
        else
        {
            ret = spi_acts_read_data(cfg, data, ctx->rx_buf, chunk_size);
        }

        spi_context_update_tx(ctx, 1, chunk_size);
        spi_context_update_rx(ctx, 1, chunk_size);
#else
        /* 非标准 SPI 分支中有发送地址才执行发送，无缓冲时跳过实际搬运。 */
        if(ctx->tx_buf != NULL)
        {
            ret = spi_acts_write_data(cfg, data, ctx->tx_buf, ctx->tx_len);
        }

        if(ctx->rx_buf != NULL)    /* 非标准 SPI 分支中有接收地址才执行接收，无缓冲时跳过读取。 */
        {
            ret = spi_acts_read_data(cfg, data, ctx->rx_buf, ctx->rx_len);
        }

        spi_context_update_tx(ctx, 1, ctx->tx_len);
        spi_context_update_rx(ctx, 1, ctx->rx_len);
#endif
    }
    else if(ctx->tx_len)           /* 只有发送方向还有余量时走只写路径，另一种单向情形走只读。 */
    {
        ret = spi_acts_write_data(cfg, data, (uint8_t *)ctx->tx_buf, chunk_size);
        spi_context_update_tx(ctx, 1, chunk_size);
    }
    else
    {
        ret = spi_acts_read_data(cfg, data, ctx->rx_buf, chunk_size);
        spi_context_update_rx(ctx, 1, chunk_size);
    }

    /* 阶段 8｜收尾常规传输。成功时补等 TX 和移位器空闲，再检查错误；有错留存 CTL/STATUS 日志，关闭读写模式、清错并回传状态。 */
    if(!ret)
    {
        spi_acts_wait_tx_complete(spi);

        /* 异常位出现在 TX 收尾后时把段结果设成 -EIO。 */
        if(spi->status & SPI_STATUS_ERR_MASK)
        {
            ret = -EIO;
        }
    }

    if(ret)                        /* 非零结果才打印 CTRL 和 STATUS 现场，返回值继续传回上层。 */
    {
        LOG_ERR("spi(%p) transfer error: ctrl: 0x%x, status: 0x%x", spi, spi->ctrl, spi->status);
    }

    /* 撤销 WR_MODE，防止本次交换完成后继续读写。 */
    spi->ctrl = (spi->ctrl & ~SPI_CTL_WR_MODE_MASK) | SPI_CTL_WR_MODE_DISABLE;

    /* 以 SPI_STATUS_ERR_MASK 写回状态字，清除已锁存的异常位。 */
    spi->status |= SPI_STATUS_ERR_MASK;

    return ret;
}

/**
 * @brief          将公共 SPI 配置转换为控制器字段，并缓存配置地址。
 * @param  cfg     [输入]本设备的有效只读静态配置，不可为空。
 * @param  spi     [输入/输出]驱动运行数据，不是寄存器结构，不可为空。
 * @param  config  [输入]有效 SPI 配置，不可为空，传输期间保持地址和内容有效。
 * @retval         0：完成；-EINVAL：频率为零；-ERANGE：SPI2 频率不可达；-EIO：SPI2 时钟回读异常。
 * @note           阶段 1 核实时钟 → 2 检查格式缓存 → 3 生成控制字段 → 4 提交格式和片选。
 * @note           SPI2 保留 Hz 精度并核对分频回读；其他实例沿用原先的 kHz 粒度。
 */
int spi_acts_configure(const struct acts_spi_config *cfg, struct acts_spi_data *spi, const struct spi_config *config)
{
    /* ctrl 拼装待写的控制字，word_size 从 op 拆出字宽供 FIFO 模式选择。 */
    uint32_t ctrl, word_size;

    /* op 保存本次 operation，后续从中读取主从、相位、位序和字宽。 */
    uint32_t op = config->operation;

    LOG_DBG("%p (prev %p): op 0x%x", config, spi->ctx.config, op);

    /* 阶段 1｜核实时钟。SPI2 检查请求值和 clk_get_rate 回读；零请求或回读高于请求都拒绝。时钟错误传回调用者，避免按错误频率计算线时。 */
    ctrl = SPI_CTL_DELAYCHAIN(cfg->delay_chain);

    {
        unsigned int idx  = cfg->clock_id;
        uint32_t request  = config->frequency;
        uint32_t clock_hz = (request / 1000u) * 1000u;
        bool changed      = idx >= SPI_CLOCK_REQ_SLOTS || s_spi_clock_req_hz[idx] != request;
        int ret;

        if(!request)                /* 时钟请求为零不能建立位周期，直接返回参数错误。 */
        {
            return -EINVAL;
        }
#if defined(CONFIG_SOC_SERIES_LEOPARD)
        if(idx == CLOCK_ID_SPI2)    /* SPI2 还核对实测时钟与缓存，外部改钟时也要重配。 */
        {
            clock_hz = request;     /* 本轮使用调用者请求的频率，实际档位由平台时钟函数选取。 */

            /* 上次实测速率无效或寄存器读回已变时，即使配置地址相同也重新配时钟。 */
            changed  = changed || !spi->spi2_hz || clk_get_rate(idx) != spi->spi2_hz;
        }
#endif

        if(changed)                 /* 请求或读回状态改变才重新设置时钟，未变时沿用已缓存配置。 */
        {
            ret = spi_acts_set_clk(cfg, clock_hz);
            if(ret)                 /* 设置时钟返回错误时保留原码，不继续配置线制和字宽。 */
            {
                return ret;
            }

#if defined(CONFIG_SOC_SERIES_LEOPARD)
            /* 仅 SPI2 特殊路径缓存真实分频后的频率，供下次请求核对。 */
            if(idx == CLOCK_ID_SPI2)
            {
                /* 缓存时钟驱动返回的 SPI2 实际 Hz，供后续速率检查与打印。 */
                spi->spi2_hz = clk_get_rate(idx);

                /* 回读为零或实际频率超过请求上限均拒绝本次配置，报告 -EIO。 */
                if(!spi->spi2_hz || spi->spi2_hz > request)
                {
                    return -EIO;
                }
            }
#endif

            /* 只有时钟编号能索引请求缓存数组才保存，其他实例跳过缓存更新。 */
            if(idx < SPI_CLOCK_REQ_SLOTS)
            {
                s_spi_clock_req_hz[idx] = request;
            }
        }
    }

    /* 阶段 2｜检查格式缓存。时钟处理之后才按 config 指针判定是否可复用模式。对象原地改写时须由调用者先清 ctx.config，使下方写 CTL 生效。 */
    if(spi_context_configured(&spi->ctx, config))
    {
        return 0;
    }

    /* 阶段 3｜生成控制字段。按实例选线制，再组合角色、FIFO 位宽、CPOL、CPHA、位序和回环。
     * 依据 A：SPI_CTL_FIFO_WIDTH_32BIT 位于 bit30，置 1 为 32 位，清 0 为 8 位；未匹配位宽在本实现回退到 8 位。
     */
#if defined(CONFIG_SOC_SERIES_LEOPARD)
    /* SPI2 的三线或四线模式来自板级 spi_3wire，其他实例另按自身配置。 */
    if(cfg->clock_id == CLOCK_ID_SPI2)
    {
        ctrl |= SPI_CTL_IO_MODE_(cfg->spi_3wire);
    }
#endif

    /* 仅 SPI3 处理双线、四线请求，其余设备不在这里改 IO_MODE。 */
    if(cfg->clock_id == CLOCK_ID_SPI3)
    {
        if(op & SPI_LINES_DUAL)     /* 请求双线时把 IO_MODE 改为双线编码，独立的四线检查在后。 */
        {
            ctrl &= ~SPI_CTL_IO_MODE_MASK;
            ctrl |= SPI_CTL_IO_MODE_(2);
            LOG_INF("SPI_2X MODE==");
        }

        if(op & SPI_LINES_QUAD)     /* 请求四线时将 IO_MODE 改为四线编码，可覆盖前面的双线选择。 */
        {
            ctrl &= ~SPI_CTL_IO_MODE_MASK;
            ctrl |= SPI_CTL_IO_MODE_(3);
            LOG_INF("SPI_4X MODE==");
        }
    }

    /* 请求从机角色才置 MS_SEL_SLAVE，常规主机保持该位清零。 */
    if(SPI_OP_MODE_SLAVE == SPI_OP_MODE_GET(op))
    {
        ctrl |= SPI_CTL_MS_SEL_SLAVE;
    }

    word_size = SPI_WORD_SIZE_GET(op);
    if(word_size == 8)              /* 八位字选择八位 FIFO 宽度，接着再区分其他字宽。 */
    {
        ctrl |= SPI_CTL_FIFO_WIDTH_8BIT;
    }
    else if(word_size == 32)        /* 三十二位字选择宽 FIFO，未匹配的位宽由下一分支回退到八位。 */
    {
        ctrl |= SPI_CTL_FIFO_WIDTH_32BIT;
    }
    else
    {
        ctrl |= SPI_CTL_FIFO_WIDTH_8BIT;
    }

    if(op & SPI_MODE_CPOL)          /* CPOL 请求决定时钟空闲极性位，未设置沿用控制字的零值。 */
    {
        ctrl |= SPI_CTL_MODE_CPOL;
    }

    if(op & SPI_MODE_CPHA)          /* CPHA 请求决定时钟采样相位，未设置保持第一种相位配置。 */
    {
        ctrl |= SPI_CTL_MODE_CPHA;
    }

    if(op & SPI_MODE_LOOP)          /* 请求环回测试时才置 LOOP，普通通信跳过。 */
    {
        ctrl |= SPI_CTL_LOOP;
    }

    if(op & SPI_TRANSFER_LSB)       /* 请求低位先发时置 SB_SEL_LSB，否则保留高位先发。 */
    {
        ctrl |= SPI_CTL_SB_SEL_LSB;
    }

    /* 仅 SPI1 额外使能 SPI_CTL_REQ_ENABLE，SPI2 不经过此分支。 */
    if(cfg->clock_id == CLOCK_ID_SPI1)
    {
        ctrl |= SPI_CTL_REQ_ENABLE;
    }

    /* 阶段 4｜提交格式和片选。
     * 主机置 SPI_CTL_SS 使硬件片选空闲，写 CTL 并绑定 ctx.config 后才配置 GPIO 片选，避免从旧配置取极性和延时。
     */
    if(SPI_OP_MODE_GET(op) == SPI_OP_MODE_MASTER)
    {
        ctrl |= SPI_CTL_SS;
    }

    /* 将已组合的字宽、相位、极性、角色等选项提交到 SPI 控制寄存器。 */
    cfg->spi->ctrl = ctrl;

    spi->ctx.config = config;       /* 记住已成功应用的配置指针，公共路径可用它检查是否需要重配。 */

    spi_context_cs_configure(&spi->ctx);

    return 0;
}

/* 两种专用实现共享片内缓冲、通道配置和停机检查；循环实现须置于有限 DMA 实现之后。 */
#include "spi_acts_spi2_dma.h"
#include "spi_acts_spi2_circular.h"

/**
 * @brief       在总线互斥保护下检查 SPI2 主机入口，保持片选释放且不发数据。
 * @param  dev  [输入]本驱动注册的 SPI2 设备，不可为空。
 * @retval      0：角色及模式回读正确；-EINVAL：空指针；-ENOTSUP：非 LEOPARD SPI2 CPU 四线配置；-EIO：配置回读不符；时钟配置错误由下层传回。
 * @note        阶段 1 校验诊断实例 → 2 加锁并回读控制字 → 3 归还总线。
 * @note        调用者须持唤醒锁，且已确认对端不再运行主机固件。只验证配置，不验证线上时钟与数据。
 */
int spi_acts_spi2_entry_check(const struct device *dev)
{
#if defined(CONFIG_SOC_SERIES_LEOPARD)
    /* config 是自检使用的固定主机 Mode 3 配置，供配置后逐位核对 CTRL。 */
    static const struct spi_config config = {
        .frequency = 2300000,    /* 以 2.3 MHz 请求诊断时钟，后续按实际 SPI2 分频配置。 */

        /* 由 ATS 做主机，使用 Mode 3 的边沿和 8 位数据字读回配置。 */
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8),
    };

    /* cfg 指向目标的板级参数，确认实例、常规 DMA 与线制条件。 */
    const struct acts_spi_config *cfg;

    /* data 取 dev 的运行状态，操作总线锁及已配置参数缓存。 */
    struct acts_spi_data *data;
    uint32_t ctrl;               /* ctrl 是配置后读回的 SPI 控制寄存器，用于和自检掩码比较。 */
    int ret;                     /* ret 保存驱动配置或读回校验的结果，归还锁后返回。 */

    /* 阶段 1｜校验诊断实例。仅 LEOPARD 的四线、CPU SPI2 可用此检查。实例不符返回 -ENOTSUP，避免读写存储器等其他总线。 */
    if(!dev)
    {
        return -EINVAL;
    }

    cfg  = DEV_CFG(dev);         /* cfg 指向设备注册时的只读板级配置，包含寄存器地址和时钟号。 */
    data = DEV_DATA(dev);        /* data 指向该 SPI 实例的运行状态，锁和配置缓存保存在这里。 */

    /* 只有四线 SPI2 且常规 DMA 未占用才可执行入口自检，其余返回 -ENOTSUP。 */
    if(cfg->clock_id != CLOCK_ID_SPI2 || cfg->flag_use_dma || cfg->spi_3wire)
    {
        return -ENOTSUP;
    }

    /* 阶段 2｜加锁并回读控制字。清旧缓存并配置主机 Mode 3，回读 CTL 中格式、SS、FIFO 与读写模式。字段不符报 -EIO，整个检查不主动发送字节。 */
    spi_context_lock(&data->ctx, false, NULL);
    data->ctx.config = NULL;     /* 先清配置缓存，确保即便使用同一个 config 指针也重新写入硬件。 */

    /* 按本次入口自检参数配置 SPI，把配置错误保存在 ret。 */
    ret              = spi_acts_configure(cfg, data, &config);

    /* 取真实 CTRL 读回来核对模式和主从角色，不能只查看软件缓存。 */
    ctrl             = cfg->spi->ctrl;

    /* 仅在配置成功时检查主机、8 位、位序、Mode 3 和片选无效，还要求读写模式与两个 FIFO 均关闭；
     * 不匹配报 -EIO。
     */
    if(!ret && (ctrl & (SPI_CTL_MS_SEL_MASK | SPI_CTL_FIFO_WIDTH_MASK | SPI_CTL_SB_SEL_MASK | SPI_CTL_MODE_MASK |
                        SPI_CTL_SS | SPI_CTL_WR_MODE_MASK | SPI_CTL_TX_FIFO_EN | SPI_CTL_RX_FIFO_EN)) !=
                   (SPI_CTL_MODE_CPOL | SPI_CTL_MODE_CPHA | SPI_CTL_SS))
    {
        ret = -EIO;
    }

    printk("SPI2 ENTRY ret=%d ctl=%08x sta=%08x standard=%u DMA=%u\n", ret, ctrl, cfg->spi->status,
           IS_ENABLED(CONFIG_STANDARD_SPI), cfg->flag_use_dma);
    printk("SPI2 ENTRY pins CS57=%08x CLK58=%08x MISO59=%08x MOSI60=%08x\n", sys_read32(GPION_CTL(57)),
           sys_read32(GPION_CTL(58)), sys_read32(GPION_CTL(59)), sys_read32(GPION_CTL(60)));

    /* 阶段 3｜归还总线。打印控制器和引脚快照后由 spi_context_release 依据 ret 还锁。其他平台在编译分支直接返回 -ENOTSUP。 */
    spi_context_release(&data->ctx, ret);
    return ret;
#else
    ARG_UNUSED(dev);
    return -ENOTSUP;
#endif
}

#if defined(CONFIG_SOC_SERIES_LEOPARD)
/**
 * @brief         从上一条边沿开始等待最短半周期。
 * @param  start  [输入]上一条边沿后的硬件周期计数。
 * @param  ticks  [输入]等待的硬件周期数。
 * @retval        无。
 * @note          无符号差支持计数回绕。中断只会拉长当前半周期。
 */
static inline void spi2_gpio_wait(uint32_t start, uint32_t ticks)
{
    /* 等待时钟半周期。用 32 位周期差判断经过的 ticks，允许计数器回绕；任务若被抢占就延长这个半周期，不通过补发边沿追赶。 */
    while((uint32_t)(k_cycle_get_32() - start) < ticks)
    {
    }
}
#endif

/**
 * @brief       用 GPIO57～60 发出低速 Mode 3 时钟并交换一帧。
 * @param  dev  [输入]Actions SPI2 设备，不可为空。
 * @param  tx   [输入]至少 len 字节的可读缓冲区，不可为空。
 * @param  rx   [输出]至少 len 字节的可写缓冲区，不可为空。
 * @param  len  [输入]1～256 字节。
 * @param  hz   [输入]时钟上限 100000～400000 Hz。
 * @retval      0：完成；-EINVAL：参数无效；-ENOTSUP：实例不支持；-EBUSY：总线或引脚不可用；-ETIMEDOUT：帧超时。
 * @note        阶段 1 校验缓冲与速率 → 2 获取总线并检查引脚 → 3 切换 GPIO 所有权 → 4 建立半周期和片选 →
 *              5 按 Mode 3 交换字节 → 6 恢复复用并还锁。
 * @note        线程调用并持唤醒锁。与 SPI2 硬件共用互斥锁；传输期间允许中断。
 */
int spi_acts_spi2_gpio_transceive(const struct device *dev, const uint8_t *tx, uint8_t *rx, size_t len, uint32_t hz)
{
#if defined(CONFIG_SOC_SERIES_LEOPARD)
    /* select 是 GPIO57 的组内位掩码，用来模拟低有效片选。 */
    const uint32_t select   = GPIO_BIT(57);

    /* sclk 是 GPIO58 的位掩码，循环用它翻转串行时钟。 */
    const uint32_t sclk     = GPIO_BIT(58);

    /* miso 是 GPIO59 的位掩码，按位采样对端回传。 */
    const uint32_t miso     = GPIO_BIT(59);

    /* mosi 是 GPIO60 的位掩码，用于驱动当前发送位。 */
    const uint32_t mosi     = GPIO_BIT(60);

    /* outputs 合并片选、时钟和 MOSI；MISO 保持输入。 */
    const uint32_t outputs  = select | sclk | mosi;

    /* mux_mask 选择需临时修改的复用及 GPIO 方向位，其余控制位保留。 */
    const uint32_t mux_mask = GPIO_CTL_MFP_MASK | GPIO_CTL_GPIO_OUTEN | GPIO_CTL_GPIO_INEN;

    /* cfg 取自设备注册参数，验证 SPI2 及四线配置并取得寄存器地址。 */
    const struct acts_spi_config *cfg;

    /* data 取自设备运行对象，经它获取锁并阻止其他线程同时驱动 SPI2。 */
    struct acts_spi_data *data;
    uint32_t pin_ctl[4];        /* pin_ctl 保存四个引脚的原控制寄存器，退出时按原值逐个恢复。 */
    uint32_t latch;             /* latch 保存引脚输出锁存位，用于结束时还原原先的电平状态。 */
    uint32_t half_cycles;       /* half_cycles 是 GPIO 软件时钟半周期所需的 CPU 周期数。 */
    uint32_t frame_start;       /* frame_start 为本帧起始周期，用于限制整帧软件模拟时间。 */
    int ret = 0;                /* ret 初值成功，保存引脚占用或模拟超时状态，归还总线后返回。 */

    /* 阶段 1｜校验缓冲与速率。限制 1～256 字节、100～400 kHz 和 SPI2 四线配置，避免超出本 GPIO 诊断入口的时序与地址预算。 */
    if(!dev || !tx || !rx || !len || len > 256u || hz < 100000u || hz > 400000u)
    {
        return -EINVAL;
    }

    cfg  = DEV_CFG(dev);        /* 取得此实例的板级硬件描述，以它确定 SPI 控制器与管脚配置。 */
    data = DEV_DATA(dev);       /* 获取这一实例的运行数据，后面经其 ctx 锁住总线。 */

    /* 不是 SPI2 或启用了三线模式时没有此四引脚映射，直接返回不支持。 */
    if(cfg->clock_id != CLOCK_ID_SPI2 || cfg->spi_3wire)
    {
        return -ENOTSUP;
    }

    /* 阶段 2｜获取总线并检查引脚。最多等锁 100 ms。
     * 若硬件 BUSY 或 GPIO57～60 任一不属于 MFP_SPI2，走 unlock 还锁，不改引脚复用。
     */
    if(k_sem_take(&data->ctx.lock, K_MSEC(100)) != 0)
    {
        return -EBUSY;
    }

    /* SPI_BUSY 尚未清零时不可接管引脚，返回繁忙并归还已取得的锁。 */
    if(cfg->spi->status & SPI_STATUS_BUSY)
    {
        ret = -EBUSY;
        goto unlock;
    }

    /* pin 从 GPIO57 向上逐一检查四线 SPI2 的当前复用。 */
    for(unsigned int pin = 57u; pin <= 60u; ++pin)
    {
        pin_ctl[pin - 57u] = sys_read32(GPION_CTL(pin));

        /* 任一引脚的 MFP 不是 SPI2 就保留原复用，归还锁并报告 -EBUSY。 */
        if((pin_ctl[pin - 57u] & GPIO_CTL_MFP_MASK) != MFP_SPI2)
        {
            ret = -EBUSY;
            goto unlock;
        }
    }

    /* 阶段 3｜切换 GPIO 所有权。保存原始输出锁存和四个引脚配置；
     * 先设置片选与时钟空闲值，再将 CS/SCLK/MOSI 切输出、MISO 切输入，防止切换时误选从机。
     */
    if(!(cfg->spi->ctrl & SPI_CTL_MS_SEL_SLAVE))
    {
        /* 将 SS 置位使硬件片选保持高电平，总线空闲时不选中从机。 */
        cfg->spi->ctrl |= SPI_CTL_SS;
    }

    latch = sys_read32(GPION_ODAT(57)) & outputs;
    sys_write32(select | sclk, GPION_BSR(57));
    sys_write32(mosi, GPION_BRR(57));

    /* pin 从 GPIO57 往上依次把四根线配置为模拟传输所需的 GPIO。 */
    for(unsigned int pin = 57u; pin <= 60u; ++pin)
    {
        /* direction 按引脚选择方向，59 是 MISO 输入，其他三根由主机输出。 */
        uint32_t direction = pin == 59u ? GPIO_CTL_GPIO_INEN : GPIO_CTL_GPIO_OUTEN;

        sys_write32((pin_ctl[pin - 57u] & ~mux_mask) | direction, GPION_CTL(pin));
    }

    /* 阶段 4｜建立半周期和片选。根据 CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC 向上取整算半周期；
     * 拉低片选后先满足建立时间，再生成第一条边沿。
     */
    half_cycles = (CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC + 2u * hz - 1u) / (2u * hz);
    sys_write32(select, GPION_BRR(57));
    frame_start = k_cycle_get_32();
    spi2_gpio_wait(frame_start, half_cycles);

    /* 阶段 5｜按 Mode 3 交换字节。降沿设置 MOSI，升沿后取 MISO，每字节 8 位。
     * 整帧超出 100 ms 停止循环并保留超时错误，已经收到的前缀仍在 rx 中。

     * i 是当前交换的字节偏移，同一索引分别访问 tx 和 rx。 */
    for(size_t i = 0u; i < len; ++i)
    {
        uint8_t out = tx[i];    /* out 取 tx[i] 暂存当前发送字节，按位驱动 MOSI。 */
        uint8_t in  = 0u;       /* in 从零开始汇集当前八个采样位，收齐后写回 rx[i]。 */

        /* 整帧耗时达到 100 ms 时停时钟并走引脚恢复，向调用者报告超时。 */
        if(k_cyc_to_ms_ceil32(k_cycle_get_32() - frame_start) >= 100u)
        {
            ret = -ETIMEDOUT;
            break;
        }

        /* bit 标记当前字节的位序，控制每一对 SCK 边沿及相应数据位。 */
        for(unsigned int bit = 0u; bit < 8u; ++bit)
        {
            uint32_t edge;      /* edge 保存等待半周期所用的周期起点，约束相邻时钟翻转的间距。 */

            sys_write32(sclk, GPION_BRR(58));
            edge = k_cycle_get_32();
            sys_write32(mosi, (out & 0x80u) ? GPION_BSR(60) : GPION_BRR(60));
            spi2_gpio_wait(edge, half_cycles);
            sys_write32(sclk, GPION_BSR(58));
            edge = k_cycle_get_32();
            spi2_gpio_wait(edge, half_cycles);
            in = (uint8_t)((in << 1) | !!(sys_read32(GPION_IDAT(59)) & miso));
            out <<= 1;
        }
        rx[i] = in;
    }

    /* 阶段 6｜恢复复用并还锁。正常及超时都先释放片选，再逆序还原引脚、恢复输出锁存。先前只完成检查的失败分支直接跳到 unlock。 */
    sys_write32(select, GPION_BSR(57));

    /* pin 从最后的 GPIO60 逆序恢复先前的四个复用设置。 */
    for(unsigned int pin = 60u; pin >= 57u; --pin)
    {
        sys_write32(pin_ctl[pin - 57u], GPION_CTL(pin));
    }
    sys_write32(latch, GPION_BSR(57));
    sys_write32(outputs & ~latch, GPION_BRR(57));
unlock:
    k_sem_give(&data->ctx.lock);
    return ret;
#else
    ARG_UNUSED(dev);
    ARG_UNUSED(tx);
    ARG_UNUSED(rx);
    ARG_UNUSED(len);
    ARG_UNUSED(hz);
    return -ENOTSUP;
#endif
}

/**
 * @brief                串行化一次请求，配置控制器并处理全部缓冲块及片选收尾。
 * @param  dev           [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @param  config        [输入]有效 SPI 配置，不可为空，传输期间保持地址和内容有效。
 * @param  tx_bufs       [输入]发送集合，可为空；非空时 count 和首项须有效。
 * @param  rx_bufs       [输入/输出]接收集合，可为空；非空时描述可读、数据区可写。
 * @param  asynchronous  [输入]是否保存异步通知方式。
 * @param  signal        [输入/输出]可选异步完成信号，生命周期覆盖请求。
 * @param  burst_gap_us  SPI2 主机硬件分段间停顿，0 表示连续传输。
 * @param  burst_bytes   每段字节数上限，连续模式传 0。
 * @retval               0：成功或双向空集合；-EINVAL、-ETIMEDOUT、-EIO 等来自配置和传输路径。
 * @note                 阶段 1 串行化设备请求 → 2 配置控制器及缓冲 → 3 逐段收发 → 4 释放片选和设备。
 * @note                 获取上下文锁可能永久等待；当前实现实际收发在本调用内轮询执行。SPI2 CPU 从机每次请求复位且清缓存；从机不主动驱动硬件 SS。
 */
static int transceive(const struct device *dev, const struct spi_config *config, const struct spi_buf_set *tx_bufs,
                      const struct spi_buf_set *rx_bufs, bool asynchronous, struct k_poll_signal *signal,
                      unsigned int burst_gap_us, unsigned int burst_bytes)
{
    /* cfg 是 dev 注册时的板级配置，决定控制器实例、复位线和数据路径。 */
    const struct acts_spi_config *cfg = DEV_CFG(dev);

    ;
    struct acts_spi_data *data = DEV_DATA(dev);

    ;
    struct acts_spi_controller *spi = cfg->spi;
    int ret;

    /* 阶段 1｜串行化设备请求。两个空集合直接完成；其余请求由 ctx.lock 串行。
     * SPI2 从机 CPU 分支每次先复位并使模式缓存失效，避免上一帧状态影响本次。
     */
    if((tx_bufs && !tx_bufs->count) && (rx_bufs && !rx_bufs->count))
    {
        return 0;
    }

#ifdef CONFIG_EPD_SPI3
    if (cfg->clock_id == CLOCK_ID_SPI3) return -ENOTSUP;
#endif
    spi_context_lock(&data->ctx, asynchronous, signal);

#if defined(CONFIG_SOC_SERIES_LEOPARD)
    /* 仅 SPI2、常规 DMA 未启用且本次为从机的 CPU 路径才走专用复位诊断。 */
    if(cfg->clock_id == CLOCK_ID_SPI2 && !cfg->flag_use_dma && SPI_OP_MODE_GET(config->operation) == SPI_OP_MODE_SLAVE)
    {
        if(s_spi2_diag_budget)           /* 尚有额度才打印传输前控制状态，随后扣减一次。 */
        {
            LOG_INF("SPI2 diag-v2 before: ctl=0x%x sta=0x%x", spi->ctrl, spi->status);
            s_spi2_diag_budget--;
        }

        if(s_spi2_diag_budget)           /* 打印完 CTRL 后仍剩额度才追加四引脚快照。 */
        {
            LOG_INF("SPI2 pins before: 57=%x 58=%x 59=%x 60=%x", sys_read32(GPION_CTL(57)), sys_read32(GPION_CTL(58)),
                    sys_read32(GPION_CTL(59)), sys_read32(GPION_CTL(60)));
            s_spi2_diag_budget--;
        }

        acts_reset_peripheral(cfg->reset_id);
        data->ctx.config = NULL;
    }
#endif

    /* 阶段 2｜配置控制器及缓冲。硬件配置失败直接由 out 释放上下文；成功后按每数据字 1 字节建立两个缓冲游标，主机选中硬件 SS 或软件 GPIO。 */
    ret = spi_acts_configure(cfg, data, config);

    /* 总线格式或时钟配置失败则从 out 回收总线，跳过片选和传输。 */
    if(ret)
    {
        goto out;
    }

    spi_context_buffers_setup(&data->ctx, tx_bufs, rx_bufs, 1);

    /* 主机负责让从机选中，从机模式本身不驱动片选。 */
    if(SPI_OP_MODE_MASTER == SPI_OP_MODE_GET(config->operation))
    {
        /* 配了 GPIO 片选就通过 spi_context 控制，否则直接清硬件 SS。 */
        if(data->ctx.config->cs)
        {
            spi_context_cs_control(&data->ctx, true);
        }
        else
        {
            spi->ctrl &= ~SPI_CTL_SS;    /* 清 SS 使硬件片选有效，让对端识别本次诊断交换。 */
        }
    }

    /* 阶段 3｜逐段收发。spi_acts_transfer_data 更新本段游标。启用段间暂停时在片选仍有效且还有数据时延时，段错误立即结束循环。 */
    do
    {
        ret = spi_acts_transfer_data(cfg, data, burst_bytes);

        /* 到此无错、要求段间等待且仍有未完成的段时才插入微秒延迟。 */
        if(!ret && burst_gap_us && spi_acts_transfer_ongoing(data))
        {
            k_busy_wait(burst_gap_us);
        }
    } while(!ret && spi_acts_transfer_ongoing(data));

    /* 阶段 4｜释放片选和设备。主机按配置归还软件或硬件片选；CPU SPI2 主机失败时再复位、恢复空闲 Mode 3 并清配置缓存。
     * 所有退出路径由 out 按上下文策略归还锁。
     */
    if(SPI_OP_MODE_MASTER == SPI_OP_MODE_GET(config->operation))
    {
        /* 撤销片选时沿用配置的 GPIO 路径，无外部 GPIO 时释放硬件 SS。 */
        if(data->ctx.config->cs)
        {
            spi_context_cs_control(&data->ctx, false);
        }
        else
        {
            spi->ctrl |= SPI_CTL_SS;     /* 恢复高电平片选，结束本笔事务。 */
        }
    }

    /* SPI2 的 CPU 主机传输出错时复位外设并清除缓存；其他模式不执行此专用恢复。 */
    if(ret && cfg->clock_id == CLOCK_ID_SPI2 && !cfg->flag_use_dma &&
       SPI_OP_MODE_GET(config->operation) == SPI_OP_MODE_MASTER)
    {
        acts_reset_peripheral(cfg->reset_id);

        /* 设置空闲片选和 Mode 3 的两条时序位，使控制器回到已知状态。 */
        spi->ctrl        = SPI_CTL_SS | SPI_CTL_MODE_CPOL | SPI_CTL_MODE_CPHA;
        data->ctx.config = NULL;         /* 清除软件配置缓存，防止下一次根据旧指针跳过硬件设置。 */
    }

out:
    spi_context_release(&data->ctx, ret);

    return ret;
}

/**
 * @brief           作为设备函数表的同步入口，转交通用请求处理。
 * @param  dev      [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @param  config   [输入]有效 SPI 配置，不可为空，传输期间保持地址和内容有效。
 * @param  tx_bufs  [输入]发送集合，可为空；非空时 count 和首项须有效。
 * @param  rx_bufs  [输入/输出]接收集合，可为空；非空时描述可读、数据区可写。
 * @retval          与 transceive 相同。
 * @note            明确选择同步上下文，完成前不得释放配置和缓冲。
 */
static int spi_acts_transceive(const struct device *dev, const struct spi_config *config,
                               const struct spi_buf_set *tx_bufs, const struct spi_buf_set *rx_bufs)
{
    /* 转交同步请求。spi_acts_driver_api.transceive 经此提交；不插入段间暂停，调用者从 transceive 取得最终状态。 */
    return transceive(dev, config, tx_bufs, rx_bufs, false, NULL, 0u, 0u);
}

/**
 * @brief                在同一次片选内按指定上限分段交换单个缓冲，段间由主机暂停时钟。
 * @param  dev           [输入]已绑定的 SPI2 设备，非空。
 * @param  config        [输入]非空的八位主机配置；不得要求保持片选。
 * @param  tx_bufs       [输入]非空集合，含一块 1～256 字节的可读发送区。
 * @param  rx_bufs       [输出]非空集合，含一块与发送区等长的可写接收区。
 * @param  burst_gap_us  [输入]相邻段之间的停顿，1～1000 µs。
 * @param  burst_bytes   [输入]每段最多 2～16 字节，须为偶数。
 * @retval               0 为完成，-EINVAL 为帧格式或参数无效，-ENOTSUP 为实例或常规 DMA 配置不符。时钟配置、超时及硬件错误沿同步路径返回。
 * @note                 阶段 1 检查节拍约束 → 2 进入分段主机路径。
 * @note                 同步持锁执行，两个缓冲需在函数返回前保持有效；末段可以比指定上限短。
 */
int spi_acts_spi2_transceive_paced(const struct device *dev, const struct spi_config *config,
                                   const struct spi_buf_set *tx_bufs, const struct spi_buf_set *rx_bufs,
                                   unsigned int burst_gap_us, unsigned int burst_bytes)
{
    /* 阶段 1｜检查节拍约束。要求实存且等长的单一收发缓冲，段长为允许范围内的偶数，空隙非零且不超过 1000 µs；参数错误返回 -EINVAL，未占用总线。 */
    if(!dev || !config || !tx_bufs || !rx_bufs || !burst_gap_us || burst_gap_us > 1000u || burst_bytes < 2u ||
       burst_bytes > SPI_ACTS_SPI2_BURST_MAX || (burst_bytes & 1u) || !tx_bufs->buffers || !rx_bufs->buffers ||
       tx_bufs->count != 1u || rx_bufs->count != 1u || !tx_bufs->buffers[0].buf || !rx_bufs->buffers[0].buf ||
       !tx_bufs->buffers[0].len || tx_bufs->buffers[0].len > 256u ||
       tx_bufs->buffers[0].len != rx_bufs->buffers[0].len || SPI_OP_MODE_GET(config->operation) != SPI_OP_MODE_MASTER ||
       SPI_WORD_SIZE_GET(config->operation) != 8u || (config->operation & SPI_HOLD_ON_CS))
    {
        return -EINVAL;
    }

    /* 阶段 2｜进入分段主机路径。仅允许 CPU 驱动的 SPI2，其他实例返回 -ENOTSUP。
     * 支持时用同一 transceive 管理片选，按 burst_bytes 拆段并保留段间空隙。
     */
    if(DEV_CFG(dev)->clock_id != CLOCK_ID_SPI2 || DEV_CFG(dev)->flag_use_dma)
    {
        return -ENOTSUP;
    }

    return transceive(dev, config, tx_bufs, rx_bufs, false, NULL, burst_gap_us, burst_bytes);
}

#ifdef CONFIG_SPI_ASYNC

/**
 * @brief           作为可选异步函数表入口，保存通知参数后转交通用处理。
 * @param  dev      [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @param  config   [输入]有效 SPI 配置，不可为空，传输期间保持地址和内容有效。
 * @param  tx_bufs  [输入]发送集合，可为空；非空时 count 和首项须有效。
 * @param  rx_bufs  [输入/输出]接收集合，可为空；非空时描述可读、数据区可写。
 * @param  async    [输入/输出]可选完成信号。
 * @retval          与 transceive 相同。
 * @note            仅 CONFIG_SPI_ASYNC 构建存在；当前实现内部仍轮询，且此路径未调用 spi_context_complete，不能保证标准异步完成通知。
 */
static int spi_acts_transceive_async(const struct device *dev, const struct spi_config *config,
                                     const struct spi_buf_set *tx_bufs, const struct spi_buf_set *rx_bufs,
                                     struct k_poll_signal *async)
{
    /* 登记异步通知。
     * spi_acts_driver_api.transceive_async 传入 signal，由 transceive 按上下文规则完成传输并返回状态。
     */
    return transceive(dev, config, tx_bufs, rx_bufs, true, async, 0u, 0u);
}
#endif    /* CONFIG_SPI_ASYNC */

/**
 * @brief          强制释放上下文锁和可选 GPIO 片选。
 * @param  dev     [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @param  config  [输入]有效 SPI 配置，不可为空，传输期间保持地址和内容有效。
 * @retval         固定返回 0。
 * @note           本实现不检查 config 是否匹配锁所有者，调用者需遵守独占约定。
 */
static int spi_acts_release(const struct device *dev, const struct spi_config *config)
{
    /* data 指向 dev 的运行上下文，经 ctx 释放当前 SPI 锁。 */
    struct acts_spi_data *data = dev->data;

    /* 强制释放总线。spi_acts_driver_api.release 进入此处，覆盖 GPIO 片选保持策略并将 ctx.lock 恢复为可获取。 */
    spi_context_unlock_unconditionally(&data->ctx);
    return 0;
}

#ifdef SPI_TEST

/**
 * @brief       执行保留的主机自测并打印接收结果。
 * @param  dev  [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @retval      固定返回 0；传输错误通过日志报告。
 * @note        阶段 1 准备自测缓冲 → 2 提交自测并记录结果。
 * @note        仅定义 SPI_TEST 时构建调用；当前默认未启用。缓冲虽较大，实际描述长度仅各 1 字节。
 */
static int spi_test(const struct device *dev)
{
    /* config 保存诊断用的 2.5 MHz、8 位主机和片选 0 参数。 */
    struct spi_config config = {
        .frequency = 2500000,      /* 测试设备请求 2.5 MHz 的 SCK。 */

        /* 设为 8 位主机模式；此测试没有设置 CPOL 或 CPHA。 */
        .operation = SPI_OP_MODE_MASTER | SPI_WORD_SET(8),
        .slave     = 0,            /* 选用编号为 0 的从设备。 */
        .cs        = NULL,         /* 未提供 GPIO 片选描述，片选使用驱动的硬件路径。 */

    };

    struct spi_buf_set tx_bufs;    /* tx_bufs 是提交给接口的发送集合，只包含一个描述项。 */
    struct spi_buf_set rx_bufs;    /* rx_bufs 是提交给接口的接收集合，只包含一个描述项。 */

    /* tx_buf 保存向发送接口传递的起始地址和长度，本测试仅用第一项。 */
    struct spi_buf tx_buf[1];
    struct spi_buf rx_buf[1];      /* rx_buf 保存可写目的地址和接收长度，第一项指向 buf_rx。 */
    u8_t buf_tx[16];               /* buf_tx 保存发送测试字节，实际提交长度由 tx_buf 决定。 */

    /* buf_rx 用零初始化以便观察回写位置，测试只接收描述中的一个字节。 */
    u8_t buf_rx[48] = {0};
    int ret;                       /* ret 只决定自测日志是否报错；本诊断函数最终固定返回零。 */

    /* 阶段 1｜准备自测缓冲。SPI_TEST 配置使用发送数组中的第一个字节和长度 1 的接收描述，其余数组内容仅用于诊断打印。 */
    memset(buf_tx, 0x86, 16);

    printk("spi test:%s\n", dev->name);

    tx_buf[0].buf   = buf_tx;      /* 第一段发送描述引用测试字节所在的 buf_tx。 */
    tx_buf[0].len   = 1;           /* 只从发送缓冲读取一个字节。 */
    rx_buf[0].buf   = buf_rx;      /* 首个接收描述引用 buf_rx，使交换结果能回读。 */
    rx_buf[0].len   = 1;           /* 只接收一个字节，与发送长度一致。 */
    rx_bufs.buffers = rx_buf;      /* 把接收描述数组的首地址交给 SPI 接口。 */
    rx_bufs.count   = 1;           /* 本次接收集合只有一个连续内存段。 */
    tx_bufs.buffers = tx_buf;      /* 发送集合从 tx_buf 的第一项取描述。 */
    tx_bufs.count   = 1;           /* 发送侧也只有一段，不需要中途换缓冲。 */

    /* 阶段 2｜提交自测并记录结果。调用公共 spi_transceive，以 ret 选择日志；此诊断函数最终固定返回 0，结果要从打印和缓冲检查。 */
    ret = spi_transceive(dev, &config, &tx_bufs, &rx_bufs);

    /* 事务返回非零时打印失败提示，此诊断入口自身不向上转交错误码。 */
    if(ret)
    {
        printk("spi test error\n");
    }
    else
    {
        printk("spi test pass\n");
    }

    printk("buf_rx : 0x%x 0x%x 0x%x 0x%x\n", buf_rx[0], buf_rx[1], buf_rx[14], buf_rx[15]);

    return 0;
}
#endif

/**
 * @brief       初始化完成信号量、可选 DMA 通道，并启用时钟、复位及首次解锁。
 * @param  dev  [输入]由设备注册宏创建的 SPI 设备，不可为空。
 * @retval      0：初始化结束；-ENODEV：DMA 设备绑定或通道申请失败。
 * @note        阶段 1 绑定 DMA 资源 → 2 启动并放行设备。
 * @note        SPI_ACTS_DEVICE_INIT 经 DEVICE_DEFINE 登记；POST_KERNEL 阶段由设备初始化表按 CONFIG_SPI_INIT_PRIORITY 调用。SPI2 普通 DMA 关闭时，此处不预领通道。
 */
int spi_acts_init(const struct device *dev)
{
    /* config 取自设备注册的静态配置，提供引脚、时钟以及 DMA 设备等参数。 */
    const struct acts_spi_config *config = DEV_CFG(dev);

    /* data 是本实例可写的运行状态，用于保存 DMA 通道和 SPI 同步对象。 */
    struct acts_spi_data *data           = DEV_DATA(dev);
    int chan;                       /* chan 暂存每次申请返回的物理通道号，非负时登记到 data。 */

    /* 阶段 1｜绑定 DMA 资源。SPI_ACTS_DEVICE_INIT 通过 DEVICE_DEFINE 在 POST_KERNEL 登记本函数。
     * 普通 DMA 模式须找到控制器并取得 TX/RX；RX 申请失败时此实现直接返回 -ENODEV，未在此归还已取得的 TX。
     */
    k_sem_init(&data->dma_sync, 0, 1);

    /* 板级配置要求常规 DMA 时才绑定设备和申请通道，否则保留 CPU 路径。 */
    if(config->flag_use_dma)
    {
        /* 按板级名称取得 DMA 控制器，后续收发通道都在该设备上申请。 */
        data->dma_dev = device_get_binding(config->dma_dev_name);
        if(!data->dma_dev)          /* DMA 设备名无法绑定时停止初始化，不再申请 TX/RX 通道。 */
        {
            LOG_ERR("dma-dev binding err:%s\n", config->dma_dev_name);
            return -ENODEV;
        }

        chan = dma_request(data->dma_dev, config->txdma_chan);
        if(chan < 0)                /* TX 物理通道申请失败就终止该实例的初始化。 */
        {
            LOG_ERR("dma-dev txchan config err chan=%d\n", config->txdma_chan);
            return -ENODEV;
        }

        data->txdma_chan = chan;    /* 记录已取得的 TX 物理通道号，发送配置要用这个号码。 */

#ifdef CONFIG_EPD_SPI3
        if (config->clock_id != CLOCK_ID_SPI3)
#endif
        {
            chan             = dma_request(data->dma_dev, config->rxdma_chan);
            if(chan < 0)                /* RX 物理通道申请失败同样终止初始化，此前已执行 TX 申请。 */
            {
                LOG_ERR("dma-dev rxchan config err chan=%d\n", config->txdma_chan);
                return -ENODEV;
            }

            data->rxdma_chan = chan;    /* 记录已取得的 RX 物理通道号，接收配置与发送通道分别寻址。 */
        }
    }

    printk("spi:clkreg=0x%x, dma=%d \n", config->spiclk_reg, config->flag_use_dma);

    /* 阶段 2｜启动并放行设备。先使能对应时钟、复位外设，再通过 spi_context_unlock_unconditionally 释放静态实例的锁。
     * 只有成功走到这里才可使用该实例。
     */
    acts_clock_peripheral_enable(config->clock_id);

    acts_reset_peripheral(config->reset_id);
    spi_context_unlock_unconditionally(&data->ctx);
#ifdef SPI_TEST
    spi_test(dev);
#endif

    return 0;
}

/* 公共 spi_transceive 通过 dev->api->transceive 落到同步包装；异步入口仅在相应构建启用。 */
const struct spi_driver_api spi_acts_driver_api = {
    .transceive = spi_acts_transceive,    /* 公共同步 SPI 接口经这个槽进入本驱动的收发函数。 */
#ifdef CONFIG_SPI_ASYNC

        /* 开启异步支持时把提交入口绑定到可用完成信号通知的实现。 */
        .transceive_async = spi_acts_transceive_async,
#endif

    .release = spi_acts_release,    /* spi_release 经此项解除匹配的配置和总线占用。 */
};

/* DMA 实例初始化片段：绑定 DMA 控制器、请求源和收发通道，并设置 DMA 标志；多行宏保持原续行语义。 */
#define  dma_use(n)     (\
        /* 初始化时用该设备名绑定实际 PDMA 控制器。 */ \
        .dma_dev_name = CONFIG_DMA_0_NAME, \
        /* SPI 实例 n 的发送请求号，标识请求来自哪个外设。 */ \
        .txdma_id     = CONFIG_SPI_##n##_DMA_ID, \
        /* 发送路径申请的通道编号来自该实例板级配置。 */ \
        .txdma_chan   = CONFIG_SPI_##n##_TXDMA_CHAN, \
        /* 接收请求号将 RX FIFO 连接到 PDMA 的外设触发源。 */ \
        .rxdma_id     = CONFIG_SPI_##n##_DMA_ID, \
        /* 指定接收方向要申请的 DMA 通道，与 RX 请求号含义不同。 */ \
        .rxdma_chan   = CONFIG_SPI_##n##_RXDMA_CHAN, \
        .flag_use_dma = 1,    /* 选择普通 SPI API 的 DMA 实现，初始化时需要绑定控制器。 */ \
        )

/* 选择普通 API 的 CPU 路径，初始化时无需常驻 DMA 通道；SPI2 专用入口在调用时动态申请。 */
#define dma_not(n)  (\
        .flag_use_dma = 0,    /* 普通 SPI 接口使用 CPU 路径，专用 SPI2 入口可独立申请 DMA。 */ \
         )

#if defined(CONFIG_SOC_SERIES_LEOPARD)
/* 为编号 n 构造寄存器基址、时钟及复位资源；LEOPARD 分支另含三线配置。 */
#define SPI_ACTS_DEFINE_CONFIG(n)                   \
        static const struct acts_spi_config spi_acts_config_##n = {    \
               /* 用实例 n 的寄存器基址访问 CTRL、STATUS、TXDAT、RXDAT。 */ \
               .spi        = (struct acts_spi_controller *)SPI##n##_REG_BASE, \
               /* 保存 SPI 实例基址供初始化日志打印；实际选频按 clock_id 进行。 */ \
               .spiclk_reg = SPI##n##_REG_BASE, \
               /* 时钟操作按该模块编号打开门控并选择 SPI 时钟。 */ \
               .clock_id   = CLOCK_ID_SPI##n, \
               .reset_id   = RESET_ID_SPI##n,    /* 复位控制器据此选择要复位的 SPI 外设。 */ \
               .spi_3wire  = 0,                  /* 默认四线模式，MOSI 和 MISO 各用一根线。 */ \
                COND_CODE_1(CONFIG_SPI_##n##_USE_DMA,dma_use(n), dma_not(n))\
        }
#else
/* 为编号 n 构造寄存器基址、时钟及复位资源；LEOPARD 分支另含三线配置。 */
#define SPI_ACTS_DEFINE_CONFIG(n)                   \
        static const struct acts_spi_config spi_acts_config_##n = {    \
               /* 为对应编号的设备实例保存控制寄存器起点。 */ \
               .spi        = (struct acts_spi_controller *)SPI##n##_REG_BASE, \
               /* 将实例基址交给启动日志标识控制器，选频时使用单独的 clock_id。 */ \
               .spiclk_reg = SPI##n##_REG_BASE, \
               .clock_id   = CLOCK_ID_SPI##n,    /* 门控及选频使用该 SPI 实例自己的时钟编号。 */ \
               .reset_id   = RESET_ID_SPI##n,    /* 复位操作以本字段定位对应的外设。 */ \
                COND_CODE_1(CONFIG_SPI_##n##_USE_DMA,dma_use(n), dma_not(n))\
        }
#endif

/* 生成设备静态配置、运行数据与上下文信号量，并以 POST_KERNEL 阶段注册设备及函数表；不是逐帧调用代码。 */
#define SPI_ACTS_DEVICE_INIT(n)                     \
    static const struct device DEVICE_NAME_GET(spi_acts_##n);   \
    SPI_ACTS_DEFINE_CONFIG(n);                  \
    static struct acts_spi_data spi_acts_dev_data_##n = {       \
        SPI_CONTEXT_INIT_LOCK(spi_acts_dev_data_##n, ctx),  \
        SPI_CONTEXT_INIT_SYNC(spi_acts_dev_data_##n, ctx),  \
    };                              \
    DEVICE_DEFINE(spi_acts_##n,             \
                CONFIG_SPI_##n##_NAME,              \
                &spi_acts_init, NULL, &spi_acts_dev_data_##n,   \
                &spi_acts_config_##n, POST_KERNEL,      \
                CONFIG_SPI_INIT_PRIORITY, &spi_acts_driver_api);

#if IS_ENABLED(CONFIG_SPI_1)
                    SPI_ACTS_DEVICE_INIT(1)
#endif

#if IS_ENABLED(CONFIG_SPI_2)
                    SPI_ACTS_DEVICE_INIT(2)
#endif

#if IS_ENABLED(CONFIG_SPI_3)
                    SPI_ACTS_DEVICE_INIT(3)
#endif
