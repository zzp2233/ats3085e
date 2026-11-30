/*
 * Copyright (c) 2017 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/* 炬芯 UART 驱动。每个端口把寄存器、时钟和 IRQ 绑定到 Zephyr 设备。UART_0 中断先进入 uart_acts_isr，再由已注册的 Shell 回调读取接收 FIFO。 */
#include <kernel.h>              /* 提供内核和中断注册所用接口。 */
#include <device.h>              /* 提供设备实例注册及驱动表访问接口。 */
#include <string.h>              /* 提供配置复制与结构体清零函数。 */
#include <drivers/uart.h>        /* 提供 uart_driver_api、线路配置和回调类型。 */
#include <soc.h>                 /* 提供 SoC 时钟、复位和中断号。 */
#include <drivers/uart_dma.h>    /* 引入厂商 UART DMA 扩展接口。 */
#include <board_cfg.h>           /* 给出各端口的板级设备名和配置。 */
#ifdef CONFIG_CFG_DRV
#include <config.h>
#include <drivers/cfg_drv/driver_config.h>
#endif

#define UART_DMA_INVALID_CHAN       	(0xff)    /* 设备状态中尚未申请 DMA 通道的哨兵值。 */

/* 每个端口的只读板级配置，保存硬件资源和启动速率。 */
struct acts_uart_config {
    uint32_t base;                              /* 本端口寄存器组的基地址。 */
    const char *dma_dev_name;                   /* 从设备模型中查找 DMA 控制器时使用的名称。 */
    uint8_t txdma_id;                           /* 该端口 TX 的 DMA 外设请求编号。 */
    uint8_t txdma_chan;                         /* 板级指定的 TX DMA 通道申请参数。 */
    uint8_t rxdma_id;                           /* 该端口 RX 的 DMA 外设请求编号。 */
    uint8_t rxdma_chan;                         /* 板级指定的 RX DMA 通道申请参数。 */
    uint8_t clock_id;                           /* 初始化时打开的 UART 时钟门控编号。 */
    uint8_t reset_id;                           /* 初始化时解除的外设复位编号。 */
    uint8_t flag_use_txdma:1;                   /* 此实例是否允许使用发送 DMA。 */
    uint8_t flag_use_rxdma:1;                   /* 此实例是否允许使用接收 DMA。 */
    uint32_t baud_rate;                         /* 板级初始波特率，单位 bit/s。 */
    uart_irq_config_func_t	irq_config_func;    /* 本实例的 IRQ 连接函数。 */

};

/* 每个端口独享的运行状态，保存回调、DMA 和电源管理快照。 */
struct acts_uart_data {
    /* 设备保存的线路配置副本。 */
    struct uart_config cfg;    /* 保存当前配置以供 config_get 读回。 */

    uint32_t baud_rate;    /* 设备私有状态预留的波特率字段；本实现使用 cfg.baudrate 编程分频。 */

#ifdef CONFIG_UART_INTERRUPT_DRIVEN
        /* 由 IRQ 回调注册槽设置，ISR 使用回调和上下文分派事件。 */
        uart_irq_callback_user_data_t cb;    /* 当前登记的 IRQ 回调。 */
        void *user_data;                     /* 注册时保存的上下文，由 ISR 原样传回。 */
#endif

#ifdef CONFIG_UART_DMA_DRIVEN
        struct device *dma_dev;    /* 绑定后的 DMA 设备，收发公用。 */
        uint8_t txdma_chan;        /* 已申请的 TX 通道号。 */
        uint8_t rxdma_chan;        /* 已申请的 RX 通道号。 */
#endif

    uint32_t reg_br_bak;     /* 进入挂起前保存的波特率分频寄存器。 */
    uint32_t reg_ctl_bak;    /* 进入挂起前保存的控制寄存器。 */
};

/* 分别取本设备的只读配置、私有状态和寄存器块。 */
#define DEV_CFG(dev) \
    ((const struct acts_uart_config * const)(dev)->config)
#define DEV_DATA(dev) \
    ((struct acts_uart_data * const)(dev)->data)
#define UART_STRUCT(dev) \
    ((struct acts_uart_controller *)(DEV_CFG(dev))->base)

/* 按寄存器顺序映射端口，volatile 保留对硬件的真实读写。 */
typedef struct acts_uart_controller {
    volatile uint32_t ctrl;    /* 偏移 0x00，线路格式、FIFO、IRQ 及 DMA 请求使能。 */

    volatile uint32_t rxdat;    /* 偏移 0x04，读取接收 FIFO 中的下一个字节。 */

    volatile uint32_t txdat;    /* 偏移 0x08，写入发送 FIFO 以便硬件移出。 */

    volatile uint32_t stat;    /* 偏移 0x0C，读取实时状态，按定义写位确认挂起或错误。 */

    volatile uint32_t br;    /* 偏移 0x10，用相同分频值设置高、低两个半字。 */
} uart_register_t;

/* CTRL、STAT 及波特率字段，寄存器位按功能分组。 */
#define UART_CTL_RX_EN              BIT(31)    /* 开启接收器。 */
#define UART_CTL_TX_EN              BIT(30)    /* 开启发送器。 */

#define UART_CTL_TX_FIFO_EN         BIT(29)    /* 开启硬件发送 FIFO。 */
#define UART_CTL_RX_FIFO_EN         BIT(28)    /* 开启硬件接收 FIFO。 */

#define UART_CTL_TX_DST_SHIFT       26    /* 发送 FIFO 路由字段的起始位。 */
#define UART_FIFO_CPU         0           /* 将 FIFO 交由 CPU 读写。 */
#define UART_FIFO_DMA         1           /* 将 FIFO 交由 DMA 搬运。 */
#define UART_FIFO_DSP         2           /* DSP 路由编号，当前 FIFO 切换入口仅接受 CPU 或 DMA。 */

/* 将原始编码移入发送 FIFO 路由所在位段。 */
#define UART_CTL_TX_DST(x)          ((x) << UART_CTL_TX_DST_SHIFT)

/* 用于屏蔽或提取发送 FIFO 路由字段。 */
#define UART_CTL_TX_DST_MASK        UART_CTL_TX_DST(0x3)

#define UART_CTL_RX_SRC_SHIFT       24    /* 接收 FIFO 路由字段的起始位。 */

/* 将原始编码移入接收 FIFO 路由所在位段。 */
#define UART_CTL_RX_SRC(x)          ((x) << UART_CTL_RX_SRC_SHIFT)
#define UART_CTL_RX_SRC_MASK        UART_CTL_RX_SRC(0x3)    /* 用于屏蔽或提取接收 FIFO 路由字段。 */

//#define UART_CTL_TX_DMA             BIT(21)
#define UART_CTL_LB_EN              BIT(20)    /* 串口内部环回使能位。 */
#define UART_CTL_TX_IE              BIT(19)    /* 发送中断使能位。 */
#define UART_CTL_RX_IE              BIT(18)    /* 接收中断使能位。 */
#define UART_CTL_TX_DE              BIT(17)    /* 发送 DMA 请求使能位。 */
#define UART_CTL_RX_DE              BIT(16)    /* 接收 DMA 请求使能位。 */
#define UART_CTL_EN             BIT(15)        /* 控制串口整体使能。 */
//#define UART_CTL_RX_DMA             BIT(14)
#define UART_CTL_RTS_EN             BIT(13)       /* RTS 使能位。 */
#define UART_CTL_AF_EN              BIT(12)       /* 自动流控使能位。 */
#define UART_CTL_RX_FIFO_THREHOLD_SHIFT     10    /* 接收 FIFO 门限字段的起始位。 */

/* 将原始编码移入接收 FIFO 门限所在位段。 */
#define UART_CTL_RX_FIFO_THREHOLD(x)        ((x) << UART_CTL_RX_FIFO_THREHOLD_SHIFT)

/* 用于屏蔽或提取接收 FIFO 门限字段。 */
#define UART_CTL_RX_FIFO_THREHOLD_MASK      UART_CTL_RX_FIFO_THREHOLD(0x3)

/* 选择1 字节的接收 FIFO 门限设置。 */
#define     UART_CTL_RX_FIFO_THREHOLD_1BYTE     UART_CTL_RX_FIFO_THREHOLD(0x0)

/* 选择4 字节的接收 FIFO 门限设置。 */
#define     UART_CTL_RX_FIFO_THREHOLD_4BYTES    UART_CTL_RX_FIFO_THREHOLD(0x1)

/* 选择8 字节的接收 FIFO 门限设置。 */
#define     UART_CTL_RX_FIFO_THREHOLD_8BYTES    UART_CTL_RX_FIFO_THREHOLD(0x2)

/* 选择12 字节的接收 FIFO 门限设置。 */
#define     UART_CTL_RX_FIFO_THREHOLD_12BYTES   UART_CTL_RX_FIFO_THREHOLD(0x3)
#define UART_CTL_TX_FIFO_THREHOLD_SHIFT     8    /* 发送 FIFO 门限字段的起始位。 */

/* 将原始编码移入发送 FIFO 门限所在位段。 */
#define UART_CTL_TX_FIFO_THREHOLD(x)        ((x) << UART_CTL_TX_FIFO_THREHOLD_SHIFT)

/* 用于屏蔽或提取发送 FIFO 门限字段。 */
#define UART_CTL_TX_FIFO_THREHOLD_MASK      UART_CTL_TX_FIFO_THREHOLD(0x3)

/* 选择1 字节的发送 FIFO 门限设置。 */
#define     UART_CTL_TX_FIFO_THREHOLD_1BYTE     UART_CTL_TX_FIFO_THREHOLD(0x0)

/* 选择4 字节的发送 FIFO 门限设置。 */
#define     UART_CTL_TX_FIFO_THREHOLD_4BYTES    UART_CTL_TX_FIFO_THREHOLD(0x1)

/* 选择8 字节的发送 FIFO 门限设置。 */
#define     UART_CTL_TX_FIFO_THREHOLD_8BYTES    UART_CTL_TX_FIFO_THREHOLD(0x2)

/* 选择12 字节的发送 FIFO 门限设置。 */
#define     UART_CTL_TX_FIFO_THREHOLD_12BYTES   UART_CTL_TX_FIFO_THREHOLD(0x3)
//#define UART_CTL_CTS_EN             BIT(7)
#define UART_CTL_PARITY_SHIFT           4    /* 校验方式字段的起始位。 */

/* 将原始编码移入校验方式所在位段。 */
#define UART_CTL_PARITY(x)          ((x) << UART_CTL_PARITY_SHIFT)

/* 用于屏蔽或提取校验方式字段。 */
#define UART_CTL_PARITY_MASK            UART_CTL_PARITY(0x7)

/* 关闭校验位。 */
#define     UART_CTL_PARITY_NONE            UART_CTL_PARITY(0x0)

/* 使用奇校验。 */
#define     UART_CTL_PARITY_ODD         UART_CTL_PARITY(0x4)

/* 校验位固定高。 */
#define     UART_CTL_PARITY_LOGIC_1         UART_CTL_PARITY(0x5)

/* 使用偶校验。 */
#define     UART_CTL_PARITY_EVEN            UART_CTL_PARITY(0x6)

/* 校验位固定低。 */
#define     UART_CTL_PARITY_LOGIC_0         UART_CTL_PARITY(0x7)
#define UART_CTL_STOP_SHIFT         2    /* 停止位字段的起始位。 */

/* 将原始编码移入停止位所在位段。 */
#define UART_CTL_STOP(x)            ((x) << UART_CTL_STOP_SHIFT)
#define UART_CTL_STOP_MASK          UART_CTL_STOP(0x1)    /* 用于屏蔽或提取停止位字段。 */

/* 选择1 位的停止位设置。 */
#define     UART_CTL_STOP_1BIT          UART_CTL_STOP(0x0)

/* 选择2 位的停止位设置。 */
#define     UART_CTL_STOP_2BIT          UART_CTL_STOP(0x1)
#define UART_CTL_DATA_WIDTH_SHIFT       0    /* 有效数据位宽字段的起始位。 */

/* 将原始编码移入有效数据位宽所在位段。 */
#define UART_CTL_DATA_WIDTH(x)          ((x) << UART_CTL_DATA_WIDTH_SHIFT)

/* 用于屏蔽或提取有效数据位宽字段。 */
#define UART_CTL_DATA_WIDTH_MASK        UART_CTL_DATA_WIDTH(0x3)

/* 选择5 位的有效数据位宽设置。 */
#define     UART_CTL_DATA_WIDTH_5BIT        UART_CTL_DATA_WIDTH(0x0)

/* 选择6 位的有效数据位宽设置。 */
#define     UART_CTL_DATA_WIDTH_6BIT        UART_CTL_DATA_WIDTH(0x1)

/* 选择7 位的有效数据位宽设置。 */
#define     UART_CTL_DATA_WIDTH_7BIT        UART_CTL_DATA_WIDTH(0x2)

/* 选择8 位的有效数据位宽设置。 */
#define     UART_CTL_DATA_WIDTH_8BIT        UART_CTL_DATA_WIDTH(0x3)

#define UART_STA_PAER               BIT(23)        /* 奇偶校验错误状态位。 */
#define UART_STA_STER               BIT(22)        /* 映射到 UART_ERROR_FRAMING 的停止位错误。 */
#define UART_STA_UTBB                   BIT(21)    /* 初始化时据此等待发送硬件不再忙。 */
#define UART_STA_TXFL_SHIFT         16             /* 发送 FIFO 占用量字段的起始位。 */

/* 用于屏蔽或提取发送 FIFO 占用量字段。 */
#define UART_STA_TXFL_MASK          (0x1f << UART_STA_TXFL_SHIFT)
#define UART_STA_RXFL_SHIFT         11    /* 接收 FIFO 占用量字段的起始位。 */

/* 用于屏蔽或提取接收 FIFO 占用量字段。 */
#define UART_STA_RXFL_MASK          (0x1f << UART_STA_RXFL_SHIFT)
#define UART_STA_TFES                   BIT(10)    /* TX FIFO 为空。 */
#define UART_STA_RFFS               BIT(9)         /* 接收 FIFO 满标志。 */
#define UART_STA_RTSS               BIT(8)         /* RTS 线路状态。 */
#define UART_STA_CTSS               BIT(7)         /* CTS 线路状态。 */
#define UART_STA_TFFU               BIT(6)         /* TX FIFO 已满，不能继续填字节。 */
#define UART_STA_RFEM               BIT(5)         /* RX FIFO 为空，不能继续取字节。 */

/* 接收状态标志，本驱动将其纳入批量清除的掩码。 */
#define UART_STA_RXST               BIT(4)
#define UART_STA_TFER               BIT(3)    /* 本驱动映射为溢出错误的状态位。 */
#define UART_STA_RXER               BIT(2)    /* 归入接收帧错误的状态位。 */
#define UART_STA_TIP                BIT(1)    /* 发送中断挂起，向该位写一确认。 */
#define UART_STA_RIP                BIT(0)    /* 接收中断挂起，向该位写一确认。 */

#define UART_STA_ERRS               (UART_STA_RXER | UART_STA_TFER | \
                         UART_STA_RXST | UART_STA_PAER | \
                         UART_STA_STER)

/* 按四舍五入求 UART 分频，保持接收和发送两个半字使用同一速率。
 * 用输入时钟频率和目标波特率求整数分频，余数达到半个分母时向上取整。 */
#define UART_BAUD_DIV(freq, baud_rate)  (((freq) / (baud_rate))) + ((((freq) % (baud_rate)) + ((baud_rate) >> 1)) / baud_rate)

/**
 * @brief       将缓存的线路配置写入控制器，并清除旧的错误及接收数据。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      无。
 * @note        波特率必须非零；本实现只把数据位编码低两位写入相应字段，停止位只区分两位与一位。
 * @note        阶段 1 组合线路格式 → 2 更新波特率 → 3 清理旧接收状态。
 */
static void uart_acts_init_bycfg(const struct device *dev)
{
    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cfg。 */
    struct acts_uart_data *dev_data   = DEV_DATA(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl、br、stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* cfg：定位设备缓存的线路参数。 */
    struct uart_config *cfg           = &dev_data->cfg;

    /* div 是波特率分频值，ctl 保存线路格式，ctl_mask 选出要更新的控制位。 */
    unsigned int div, ctl, ctl_mask;

    /* rx_data 接收旧字节的丢弃槽，读取 rxdat 本身会取走数据。 */
    unsigned int rx_data;
    int try_cnt = 0;                           /* try_cnt：限制清空 RX FIFO 时读取寄存器的次数。 */

    /* 阶段 1｜组合线路格式。从 cfg 取数据位、停止位及校验方式，保留 CTRL 中与格式无关的位。
     * 将数据位枚举的低两位移入 CTRL 格式字段。 */
    ctl = UART_CTL_DATA_WIDTH((cfg->data_bits & 0x3));

    /* 该驱动只把值为“两位”的配置映射为双停止位，其余使用一位。 */
    if(cfg->stop_bits == UART_CFG_STOP_BITS_2)
    {
        ctl |= UART_CTL_STOP_2BIT;             /* 选中该分支对应的帧格式硬件编码。 */
    }
    else
    {
        ctl |= UART_CTL_STOP_1BIT;             /* 选中该分支对应的帧格式硬件编码。 */
    }

    /* 将 SDK 的校验枚举逐项映射为硬件 CTRL 编码。 */
    switch(cfg->parity)
    {
        case UART_CFG_PARITY_NONE:
            ctl |= UART_CTL_PARITY_NONE;       /* 选中该分支对应的帧格式硬件编码。 */
            break;
        case UART_CFG_PARITY_ODD:
            ctl |= UART_CTL_PARITY_ODD;        /* 选中该分支对应的帧格式硬件编码。 */
            break;
        case UART_CFG_PARITY_EVEN:
            ctl |= UART_CTL_PARITY_EVEN;       /* 选中该分支对应的帧格式硬件编码。 */
            break;
        case UART_CFG_PARITY_MARK:
            ctl |= UART_CTL_PARITY_LOGIC_1;    /* 选中该分支对应的帧格式硬件编码。 */
            break;
        case UART_CFG_PARITY_SPACE:
            ctl |= UART_CTL_PARITY_LOGIC_0;    /* 选中该分支对应的帧格式硬件编码。 */
            break;
    }

    /* 合并本次允许改动的线路格式位。 */
    ctl_mask = UART_CTL_PARITY_MASK | UART_CTL_STOP_MASK | UART_CTL_DATA_WIDTH_MASK;

    /* 只替换格式字段，保留原有 FIFO 及中断开关。 */
    uart->ctrl = (uart->ctrl & (~ctl_mask)) | ctl;

    /* 阶段 2｜更新波特率。依据 A：CTRL 的 UART_CTL_EN（bit15）清零时关闭串口。先关闭，再把
     * UART_BAUD_DIV 算出的分频分别写入 BR 的两个半字，最后将 UART_CTL_EN 置 1，以新速率收发。 */
    uart->ctrl &= ~UART_CTL_EN;

    /* 将高速晶振 MHz 换成 Hz 后计算最接近的分频。 */
    div      = UART_BAUD_DIV(CONFIG_HOSC_CLK_MHZ * 1000000, cfg->baudrate);
    uart->br = (div | (div << 16));            /* 把同一分频装入 BR 的两个半字。 */
    uart->ctrl |= UART_CTL_EN;                 /* 新分频写入后重新启用 UART。 */

    /* 阶段 3｜清理旧接收状态。写 UART_STA_ERRS 确认锁存错误，再从 RXDAT 丢弃至多 16 个旧字节。
     * 依据 A：UART_STA_RFEM 是 STAT 的 bit5，置 1 即接收 FIFO 为空；即使仍有字节也在上限处退出。 */
    uart->stat = UART_STA_ERRS;                /* 按错误组掩码写一确认已有错误记录。 */

    /* FIFO 为空或已达到 16 次读取上限时退出。 */
    while(!(uart->stat & UART_STA_RFEM) && (try_cnt++ < 16))
    {
        rx_data = uart->rxdat;                 /* 读取即消耗旧数据，随后不再使用该值。 */
    }
}

/**
 * @brief       复制新的线路配置并立即重新编程 UART。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  cfg  [输入] 非空的波特率及帧格式配置。
 * @retval      固定返回 0。
 * @note        重写分频时会短暂关闭端口并排空旧 RX 数据，运行中修改前应协调并发使用者。
 */
static int uart_acts_set_config(const struct device *dev, const struct uart_config *cfg)
{
    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cfg。 */
    struct acts_uart_data *dev_data = DEV_DATA(dev);
    struct uart_config *dcfg        = &dev_data->cfg;    /* dcfg：定位设备缓存的线路参数。 */

    /* 先把调用者的参数复制到 dev_data->cfg，再由 uart_acts_init_bycfg 重设 CTRL 和 BR；随后查询得到这一份副本。 */
    memcpy(dcfg, cfg, sizeof(struct uart_config));
    uart_acts_init_bycfg(dev);
    return 0;
}

/**
 * @brief       读回设备保存的软件线路配置。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  cfg  [输出] 可写的 uart_config，接收设备保存的线路配置。
 * @retval      固定返回 0。
 * @note        返回最近一次保存的配置，未逐项回读寄存器。
 */
static int uart_acts_get_config(const struct device *dev, struct uart_config *cfg)
{
    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cfg。 */
    struct acts_uart_data *dev_data = DEV_DATA(dev);
    struct uart_config *dcfg        = &dev_data->cfg;    /* dcfg：定位设备缓存的线路参数。 */

    /* 将 dev_data->cfg 的完整副本交回调用方。此查询不读取 CTRL 或 BR，外部直接改寄存器不会反映到输出。 */
    memcpy(cfg, dcfg, sizeof(struct uart_config));
    return 0;
}

/**
 * @brief       忙等接收 FIFO 有数据后取走一个字节。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  c    [输出] 非空、可写的单字节接收位置。
 * @retval      读到后返回 0。
 * @note        本实现没有超时。Shell 的中断接收路径使用 fifo_read。
 */
static int uart_acts_poll_in(const struct device *dev, unsigned char *c)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat、rxdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 等待接收 FIFO 出现字符。
     * RX FIFO 尚空时持续等待，本实现没有空队列立即返回的路径。 */
    while(uart->stat & UART_STA_RFEM)
    {
        ;
    }

    /* RX FIFO 已有字节，从数据端口读取后交给调用者。 */
    *c = (unsigned char)uart->rxdat;    /* 取走一个 FIFO 元素，只交付低八位。 */

    return 0;
}

/**
 * @brief       等待发送 FIFO 出现空间后写入一个字节。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  c    [输入] 要写入发送 FIFO 的字节。
 * @retval      无。
 * @note        无超时；写入后即可返回，最后一位仍可在发送线上移出。
 */
static void uart_acts_poll_out(const struct device *dev, unsigned char c)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat、txdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 等待发送 FIFO 出现可写空间。 */
    while(uart->stat & UART_STA_TFFU)
    {
        ;    /* TX FIFO 满时忙等，此路径未设置超时。 */
    }

    /* 将字符写入发送数据端口，后续由硬件移出。
     * 送入一个字节后返回，上层不在这里等待线路发送结束。 */
    uart->txdat = (uint32_t)c;
}

/* 启用中断驱动接口时，以下函数通过 FIFO 出入字节，并由上层 IRQ 回调分派。 */
#ifdef CONFIG_UART_INTERRUPT_DRIVEN

/**
 * @brief       将状态寄存器中检测到的线路错误合成为公共错误位图。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      0 表示没有映射到错误位；正值为 UART_ERROR_* 的组合。
 * @note        读取后写错误位组清除锁存；溢出分支原表达式的两个操作数均为 TFER。
 */
static int uart_acts_err_check(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);
    uint32_t error                    = 0;    /* error 从全零位图开始汇总本次发现的错误。 */

    /* 先用 UART_STA_ERRS 检查状态寄存器是否有错误；命中才逐位转换为通用错误码。 */
    if(uart->stat & UART_STA_ERRS)
    {
        /* 两个掩码操作数都是 TFER，本表达式实际只测试这一位。 */
        if(uart->stat &
           (UART_STA_TFER | UART_STA_TFER))
        {
            error |= UART_ERROR_OVERRUN;      /* 把相应错误加入返回给调用者的状态位图。 */
        }

        /* 停止位错误 STER 或接收错误 RXER 命中任一位，就向上层报告帧错误。 */
        if(uart->stat & (UART_STA_STER | UART_STA_RXER))
        {
            error |= UART_ERROR_FRAMING;      /* 把相应错误加入返回给调用者的状态位图。 */
        }

        /* PAER 置位表示奇偶校验出错，将该原因加入本次错误位图。 */
        if(uart->stat & UART_STA_PAER)
        {
            error |= UART_ERROR_PARITY;       /* 把相应错误加入返回给调用者的状态位图。 */
        }

        /* 向状态寄存器写错误位组，清除已锁存的错误。 */
        uart->stat = UART_STA_ERRS;           /* 按错误组掩码写一确认已有错误记录。 */
    }

    return error;                             /* 返回公共 UART 错误位的组合。 */
}

/**
 * @brief           把调用者的发送区尽可能多地装入硬件 TX FIFO。
 * @param  dev      [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  tx_data  [输入] 至少 len 字节的可读发送区。
 * @param  len      [输入] 要搬运的字节数。
 * @retval          实际写入的字节数，FIFO 已满时可为 0。
 * @note            IRQ 路径在 FIFO 已满或数据全部写入时停止，随后确认 TX 挂起位。
 */
static int uart_acts_fifo_fill(const struct device *dev, const uint8_t *tx_data, int len)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat、txdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);
    uint8_t num_tx                    = 0;    /* num_tx：本次成功装入 FIFO 的字节数。 */

    /* 遇到请求长度已满足或 FIFO 满即停止。 */
    while((len - num_tx > 0) && !(uart->stat & UART_STA_TFFU))
    {
        /* 取下一个待发字节写入硬件 TX FIFO。 */
        uart->txdat = (uint8_t)tx_data[num_tx++];
    }

    /* 确认本方向已处理的中断挂起位。 */
    uart->stat = UART_STA_TIP;                /* 向状态位写 TIP 确认发送中断。 */

    return (int)num_tx;                       /* 向上层返回实际消耗的发送字节数。 */
}

/**
 * @brief           将 RX FIFO 中已有的数据搬到调用者缓冲，随后确认 RX 中断。
 * @param  dev      [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  rx_data  [输出] 至少 size 字节的可写接收区。
 * @param  size     [输入] 此次接收缓冲的字节容量。
 * @retval          实际读取的字节数，FIFO 已空时可为 0。
 * @note            UART_0 的 Shell 中断先预留 RX 软件环的一段空间，把地址通过 uart_fifo_read 传到这里，再按返回数量发布给线程。
 */
static int uart_acts_fifo_read(const struct device *dev, uint8_t *rx_data, const int size)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat、rxdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);
    uint8_t num_rx                    = 0;    /* num_rx：本次实际从硬件取出的字节数。 */

    /* 按实际 FIFO 状态读到空或达到目的缓冲的容量为止。 */
    while((size - num_rx > 0) && !(uart->stat & UART_STA_RFEM))
    {
        /* 从接收寄存器取走一个字节并推进目标区下标。
         * 从 RXDAT 取走低八位，写到软件队列已预留的位置。 */
        rx_data[num_rx++] = (uint8_t)uart->rxdat;
    }

    /* 确认本方向已处理的中断挂起位。 */
    uart->stat = UART_STA_RIP;                /* 本轮搬运后向 RIP 写一确认接收中断。 */

    return num_rx;                            /* 让上层按实际长度发布软件队列中的新字节。 */
}

/**
 * @brief       使能 TX FIFO 中断源。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      无。
 */
static void uart_acts_irq_tx_enable(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：将 CTRL 的 UART_CTL_TX_IE（bit19）置 1，允许该端口的发送中断；保留其他方向的中断设置。 */
    uart->ctrl |= UART_CTL_TX_IE;
}

/**
 * @brief       关闭 TX FIFO 中断源。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      无。
 */
static void uart_acts_irq_tx_disable(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：清除 CTRL 的 UART_CTL_TX_IE（bit19）后屏蔽发送中断；此操作不清空 FIFO 中已经写入的数据。 */
    uart->ctrl &= ~UART_CTL_TX_IE;
}

/**
 * @brief       判断 TX FIFO 是否还有空间接受字节。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      1 表示可写，0 表示 FIFO 已满。
 */
static int uart_acts_irq_tx_ready(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：STAT 的 UART_STA_TFFU（bit6）置 1 表示 TX FIFO 已满，此时返回 0，上层须等可写后再填字节。 */
    return !(uart->stat & UART_STA_TFFU);
}

/**
 * @brief       清除旧 RX 挂起状态，再允许接收中断。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      无。
 */
static void uart_acts_irq_rx_enable(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat、ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 确认本方向已处理的中断挂起位。 */
    uart->stat = UART_STA_RIP;       /* 打开接收中断前先确认旧挂起位。 */
    uart->ctrl |= UART_CTL_RX_IE;    /* 允许下次接收事件触发 CPU 中断。 */
}

/**
 * @brief       屏蔽 UART 接收中断。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      无。
 */
static void uart_acts_irq_rx_disable(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：清零 CTRL 的 UART_CTL_RX_IE（bit18）后，接收事件不再通知 CPU；保留接收器和 FIFO 原配置。 */
    uart->ctrl &= ~UART_CTL_RX_IE;
}

/**
 * @brief       读取 TX FIFO 空状态供通用接口查询。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      置位的 TFES 掩码表示 TX FIFO 空，0 表示非空。
 * @note        本函数仅检查 TFES；初始化等待旧线路停稳时还会查看 UTBB。
 */
static int uart_acts_irq_tx_complete(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：STAT 的 UART_STA_TFES（bit10）置 1 表示 TX FIFO 已空，返回此位掩码；接口未检查发送移位器的忙位。 */
    return (uart->stat & UART_STA_TFES);
}

/**
 * @brief       判断硬件 RX FIFO 中有无字符可读。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      1 表示可读，0 表示为空。
 */
static int uart_acts_irq_rx_ready(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：STAT 的 UART_STA_RFEM（bit5）为 0 才有字节可读；空队列返回 0，上层无需再从 RXDAT 取数。 */
    return !(uart->stat & UART_STA_RFEM);
}

/**
 * @brief       结合收发中断使能和挂起标志判断本端口是否待处理。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      1 表示至少一路中断待处理，0 表示均无。
 */
static int uart_acts_irq_is_pending(const struct device *dev)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl、stat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* tx_pending 表示发送中断待处理，rx_pending 表示接收中断待处理。 */
    int tx_pending, rx_pending;

    /* 发送中断已使能且 TIP 挂起才算 TX 待处理。 */
    tx_pending = (uart->ctrl & UART_CTL_TX_IE) && (uart->stat & UART_STA_TIP);

    /* 接收中断已使能且 RIP 挂起才算 RX 待处理。 */
    rx_pending = (uart->ctrl & UART_CTL_RX_IE) && (uart->stat & UART_STA_RIP);

    return (tx_pending || rx_pending);    /* 任一方向有待处理事件即提示上层继续检查。 */
}

/**
 * @brief       实现通用 IRQ 入口的状态更新钩子。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      固定返回 1。
 * @note        本设备从寄存器实时查询状态，无须在此缓存。
 */
static int uart_acts_irq_update(const struct device *dev)
{
    /* 本控制器的 IRQ 状态可直接读取，通用更新钩子报告就绪。 */
    return 1;
}

/**
 * @brief             在设备私有数据中保存或替换 IRQ 回调及上下文。
 * @param  dev        [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  cb         [输入] IRQ 要调用的处理函数，NULL 表示不再转调。
 * @param  user_data  [输入] 供 cb 使用的调用者上下文，可为空。
 * @retval            无。
 * @note              回调在硬件 ISR 中执行，已登记的上下文须一直有效到回调解除。
 */
static void uart_acts_irq_callback_set(const struct device *dev, uart_irq_callback_user_data_t cb,
                                       void *user_data)
{
    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cb、user_data。 */
    struct acts_uart_data *const dev_data = DEV_DATA(dev);

    /* 成对保存回调和上下文，uart_acts_isr 只在 cb 非空时分派。直到解除或替换回调，调用者都须保留该上下文。 */
    dev_data->cb        = cb;           /* 保存中断服务函数；UART 中断到来时通过它通知订阅者。 */
    dev_data->user_data = user_data;    /* 记录回调的上下文，中断分派时原样作为参数传回。 */
}

/**
 * @brief       响应指定端口的硬件中断，清错误锁存后分派到已登记的上层回调。
 * @param  arg  [输入] IRQ_CONNECT 登记的端口设备指针。
 * @retval      无。
 * @note        Shell 的 uart_callback 在此上下文内读取 FIFO；后续命令解析由 Shell 线程进行。
 */
void uart_acts_isr(void *arg)
{
    struct device *dev                    = arg;    /* dev：还原 IRQ_CONNECT 注册的具体设备。 */

    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cb、user_data。 */
    struct acts_uart_data *const dev_data = DEV_DATA(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 stat。 */
    struct acts_uart_controller *uart     = UART_STRUCT(dev);

    /* 向状态寄存器写错误位组，清除已锁存的错误。 */
    uart->stat = UART_STA_ERRS;                     /* 按错误组掩码写一确认已有错误记录。 */

    if(dev_data->cb)                                /* 尚未注册回调时只执行前面的错误确认。 */
    {
        /* 在中断上下文分派；UART_0 的串口后端从此进入 uart_callback。 */
        dev_data->cb(dev, dev_data->user_data);
    }
}
#endif    /* CONFIG_UART_INTERRUPT_DRIVEN */

/* 启用厂商 DMA 扩展时，下列函数提供 UART 的单独 DMA 通路。 */
#ifdef CONFIG_UART_DMA_DRIVEN

#include <drivers/dma.h>

/**
 * @brief             在 CPU 和 DMA 之间切换指定方向的 FIFO 访问方。
 * @param  dev        [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  is_tx      [输入] 非零选择发送，零选择接收。
 * @param  fifo_type  [输入] UART_FIFO_CPU 或 UART_FIFO_DMA。
 * @retval            0 为切换成功，-EINVAL 表示 fifo_type 超出支持的范围。
 * @note              切换 TX 前忙等发送完成；配置该方向阈值和 DMA 请求时先关闭原中断源。
 * @note              阶段 1 保存当前路由 → 2 选择搬运路径 → 3 提交路由控制字。
 */
int uart_acts_fifo_switch(struct device *dev, uint32_t is_tx, uint32_t fifo_type)
{
    /* tmp：先在临时控制字中构造完整设置，最后一次写回。 */
    int tmp;

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 阶段 1｜保存当前路由。先读取 CTRL，后续仅替换本次指定方向的 FIFO 路由及请求使能。 */
    tmp = uart->ctrl;                                  /* 保存其他控制位的现值。 */

    /* 阶段 2｜选择搬运路径。TX 等待先前发送完成，RX 按目标选择 DMA 或 CPU 的阈值与请求位。
     * 选择 TX 和 RX 各自的 FIFO 路由字段。 */
    if(is_tx)
    {
        /* fifo_type 超过支持的 DMA 枚举值时拒绝切换，返回 -EINVAL。 */
        if(fifo_type > UART_FIFO_DMA)
        {
            return -EINVAL;                            /* 指定的路由超过该入口支持的范围。 */
        }

        while(!uart_irq_tx_complete(dev))
        {
        }                                              /* 切换发送路由前等待 TX FIFO 空。 */

        /* 切换所有者前先清除旧的发送使能和阈值。
         * 移除旧的 TX 路由、阈值、DMA 请求和 TX 中断使能。 */
        tmp &= (~(UART_CTL_TX_DST_MASK | UART_CTL_TX_FIFO_THREHOLD_MASK | UART_CTL_TX_DE | UART_CTL_TX_IE));

        /* 选择由 CPU 或 DMA 给发送 FIFO 填数。 */
        tmp |= UART_CTL_TX_DST(fifo_type);

        /* 发送端选择 DMA 时设置八字节门限并放行 TX DMA 请求，其他模式不启用此请求。 */
        if(fifo_type == UART_FIFO_DMA)
        {
            /* DMA 写 TX 时选择八字节门限并开放外设请求。 */
            tmp |= UART_CTL_TX_FIFO_THREHOLD_8BYTES | UART_CTL_TX_DE;
        }
        else
        {
            tmp |= UART_CTL_TX_FIFO_THREHOLD_1BYTE;    /* CPU 写 TX 时使用一字节门限。 */
        }
    }
    else
    {
        /* fifo_type 超过支持的 DMA 枚举值时拒绝切换，返回 -EINVAL。 */
        if(fifo_type > UART_FIFO_DMA)
        {
            return -EINVAL;                            /* 指定的路由超过该入口支持的范围。 */
        }

        /* 先解除旧的接收请求。
         * 移除旧的 RX 路由、门限及 DMA 和中断使能。 */
        tmp &= (~(UART_CTL_RX_SRC_MASK | UART_CTL_RX_FIFO_THREHOLD_MASK | UART_CTL_RX_DE | UART_CTL_RX_IE));

        tmp |= UART_CTL_RX_SRC(fifo_type);             /* 将 RX FIFO 连接到所选读取端。 */

        /* 接收端选择 DMA 时设置一字节门限并放行 RX DMA 请求。 */
        if(fifo_type == UART_FIFO_DMA)
        {
            /* DMA 模式要同时允许外设发出请求。
             * RX DMA 使用一字节阈值并开放接收请求。 */
            tmp |= UART_CTL_RX_FIFO_THREHOLD_1BYTE | UART_CTL_RX_DE;
        }
        else
        {
            tmp |= UART_CTL_RX_FIFO_THREHOLD_1BYTE;    /* CPU 收数时保留一字节门限。 */
        }
    }

    /* 阶段 3｜提交路由控制字。一次写回 uart->ctrl，保留另一方向已有配置。 */
    uart->ctrl = tmp;                                  /* 将已经组合好的路由设置一次写入 CTRL。 */

    return 0;
}

/**
 * @brief            查找 DMA 设备，申请发送通道并提交内存到 UART 的初始配置。
 * @param  dev       [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  callback  [输入] DMA 完成回调，可为空。
 * @param  arg       [输入] 随 DMA 完成回调传回的调用者上下文，可为空。
 * @retval           未启用板级 TX DMA 或绑定 DMA 设备失败返回 -1，走到配置结束返回 0。
 * @note             实际发送地址及长度在 send 时通过 dma_reload 设置，本层未传回 dma_config 结果。
 * @note             阶段 1 检查发送资源 → 2 取得发送通道 → 3 构建发送描述符。
 */
int uart_acts_dma_send_init(struct device *dev, dma_callback_t callback, void *arg)
{
    struct dma_config dma_cfg;                      /* dma_cfg 暂存外设请求号、方向和回调参数。 */
    struct dma_block_config head_block;             /* head_block：准备通道的首个块配置。 */

    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、txdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);

    /* uart_config：定位端口的板级资源配置。 */
    struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* 阶段 1｜检查发送资源。板级 TX DMA 开关和控制器绑定决定是否允许继续，引用缺失先返回。 */
    if(!uart_config->flag_use_txdma)                /* 先确认本端口配置允许使用所选方向的 DMA。 */
    {
        printk("err:dma not config by dts\n");
        return -1;                                  /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    if(!uart_data->dma_dev)                         /* 检查 DMA 控制器是否已绑定。 */
    {
        /* 按板级配置的设备名查找 DMA 控制器。 */
        uart_data->dma_dev = (struct device *)device_get_binding( uart_config->dma_dev_name);
        if(!uart_data->dma_dev)                     /* 检查 DMA 控制器是否已绑定。 */
        {
            printk("err:get dma(%s) dev fail\n", uart_config->dma_dev_name);
            return -1;                              /* 缺少本方向需要的 DMA 配置、设备或通道。 */
        }
    }

    /* 阶段 2｜取得发送通道。UART_DMA_INVALID_CHAN 表示尚未分配；dma_request 的返回值被直接保存，
     * 此处未检查通道申请失败，后续仍会调用 dma_config。
     * 检查此方向是否已保存合法通道号。 */
    if(uart_data->txdma_chan == UART_DMA_INVALID_CHAN)
    {
        /* 按板级指定参数申请并保存此方向的通道。 */
        uart_data->txdma_chan = dma_request( uart_data->dma_dev, uart_config->txdma_chan);
        printk("uart use txdma chan=%d\n", uart_data->txdma_chan);
    }

    /* 阶段 3｜构建发送描述符。设置传输方向 MEMORY_TO_PERIPHERAL 和外设请求号，实际缓冲地址随后装入；本入口未向上层传回 dma_config 的返回值。 */
    memset(&dma_cfg, 0, sizeof(dma_cfg));           /* 清零此描述，以确定未显式设置的字段。 */
    memset(&head_block, 0, sizeof(head_block));

    if(callback)                                    /* 只在调用者需要完成通知时配置回调。 */
    {
        dma_cfg.dma_callback         = callback;    /* 保存 DMA 完成后要调用的处理函数。 */
        dma_cfg.user_data            = arg;         /* 将调用者上下文和回调成对传递。 */
        dma_cfg.complete_callback_en = 1;           /* 允许完成事件通知调用者。 */
    }

    /* 发送源地址先留空，实际发送时 dma_reload 填入调用方缓冲地址。 */
    head_block.source_address   = (unsigned int)NULL;

    /* TX 目的地址暂未装载，提交发送时才指向 UART 的 TXDAT。 */
    head_block.dest_address     = (unsigned int)NULL;

    /* 这次配置没有载荷；发送入口用本次的字节数重装长度。 */
    head_block.block_size       = 0;
    head_block.source_reload_en = 0;                /* 禁止块结束后重新装入源地址。 */

    dma_cfg.block_count   = 1;                      /* 发送以一个块建立初始 DMA 配置。 */
    dma_cfg.head_block    = &head_block;            /* 把首块描述交给通道配置入口。 */

    /* 初始化时置零，实际缓冲和字节数在提交传输时装入。 */
    head_block.block_size = 0;

    /* 选择本 UART 对应方向的 DMA 外设请求。 */
    dma_cfg.dma_slot          = uart_config->txdma_id;

    /* 明确由内存向 UART 搬运。 */
    dma_cfg.channel_direction = MEMORY_TO_PERIPHERAL;
    dma_cfg.dest_data_size    = 1;                  /* 目标 UART 数据端口按字节单位配置。 */

    /* 提交通道初始配置，此处没有检查底层返回状态。 */
    dma_config(uart_data->dma_dev, uart_data->txdma_chan, &dma_cfg);

    return 0;
}
/**
 * @brief       释放已申请的发送 DMA 通道并恢复无效标志。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      未初始化或通道无效时返回 -1，执行释放后返回 0。
 */
int uart_acts_dma_send_exit(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、txdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);

    /* 先检查设备和已保存的 TX 通道。缺失时返回 -1；否则调用 dma_free，并将缓存通道号复位为 UART_DMA_INVALID_CHAN。 */
    if(!uart_data->dma_dev)
    {
        printk("err:no uart dma inited\n");
        return -1;    /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    /* 检查此方向是否已保存合法通道号。 */
    if(uart_data->txdma_chan == UART_DMA_INVALID_CHAN)
    {
        printk("err:tx no uart dma channel\n");
        return -1;    /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    /* 把不再使用的通道归还给 DMA 驱动。 */
    dma_free(uart_data->dma_dev, uart_data->txdma_chan);
    printk("free uart txdma chan=%d\n", uart_data->txdma_chan);

    /* 保存尚未持有通道的哨兵，供下次初始化检查。 */
    uart_data->txdma_chan = UART_DMA_INVALID_CHAN;
    return 0;
}

/**
 * @brief       把内存数据区和 UART 发送端口交给 DMA，并启动传输。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  s    [输入] 至少 len 字节且搬运期间可读的发送区。
 * @param  len  [输入] 要搬运的字节数。
 * @retval      固定返回 0，未转交 dma_reload、dma_start 的返回码。
 * @note        要求已初始化发送通道，DMA 使用源缓冲期间调用者须保持数据有效。
 */
int uart_acts_dma_send(struct device *dev, char *s, int len)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、txdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    // struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 txdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 断言 DMA 设备已经绑定。 */
    __ASSERT(uart_data->dma_dev, "uart dma dev not config\n");

    /* 把 s 作为源、TXDAT 作为目的端口，同时装入本次字节数。 */
    dma_reload(uart_data->dma_dev, uart_data->txdma_chan, (unsigned int)s, (unsigned int)(&uart->txdat), len);

    /* 启动 DMA，从缓冲向 TX FIFO 搬运。 */
    dma_start(uart_data->dma_dev, uart_data->txdma_chan);

    return 0;
}

/**
 * @brief       从发送 DMA 通道状态查询剩余长度。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      剩余长度为 0 返回 1，否则返回 0。
 * @note        读取的是 DMA 进度；线路发完还取决于 UART 自身。
 */
int uart_acts_dma_send_complete(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、txdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    //struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);
    struct dma_status stat;         /* stat 接收通道的运行状态与剩余长度快照。 */

    /* 断言 DMA 设备已经绑定。 */
    __ASSERT(uart_data->dma_dev, "uart dma dev not config\n");

    /* 采样此方向的 DMA 状态，后续使用其中的剩余字节数。 */
    dma_get_status(uart_data->dma_dev, uart_data->txdma_chan, &stat);
    if(stat.pending_length == 0)    /* 剩余量为零表示该通道报告已搬完。 */
    {
        return 1;
    }

    return 0;
}

/**
 * @brief       向 DMA 驱动发出停止发送请求。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      固定返回 0，未转交停止结果。
 */
int uart_acts_dma_send_stop(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、txdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    // struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* 请求 DMA 控制器停止当前 TX 通道。本层忽略 dma_stop 的状态并返回 0，通道仍留待独立的退出接口释放。 */
    dma_stop(uart_data->dma_dev, uart_data->txdma_chan);
    return 0;
}

/**
 * @brief            查找 DMA 设备并准备从 UART 向内存搬运的接收通道。
 * @param  dev       [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  callback  [输入] DMA 完成回调，可为空。
 * @param  arg       [输入] 随 DMA 完成回调传回的调用者上下文，可为空。
 * @retval           板级未启用 RX DMA 或 DMA 设备绑定失败返回 -1，执行配置后返回 0。
 * @note             这里传递的原始 block_count 和 dest_data_size 都为 200，具体由 DMA 后端解释。
 * @note             阶段 1 检查接收资源 → 2 取得接收通道 → 3 构建接收描述符。
 */
int uart_acts_dma_receive_init(struct device *dev, dma_callback_t callback, void *arg)
{
    struct dma_config dma_cfg;               /* dma_cfg 暂存外设请求号、方向和回调参数。 */
    struct dma_block_config head_block;      /* head_block：准备通道的首个块配置。 */

    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);

    /* uart_config：定位端口的板级资源配置。 */
    struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* 阶段 1｜检查接收资源。仅对启用 RX DMA 的实例取得 DMA 控制器，绑定失败时结束配置。 */
    if(!uart_config->flag_use_rxdma)         /* 先确认本端口配置允许使用所选方向的 DMA。 */
    {
        printk("err:dma rx not config by dts\n");
        return -1;                           /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    if(!uart_data->dma_dev)                  /* 检查 DMA 控制器是否已绑定。 */
    {
        /* 按板级配置的设备名查找 DMA 控制器。 */
        uart_data->dma_dev = (struct device *)device_get_binding( uart_config->dma_dev_name);
        if(!uart_data->dma_dev)              /* 检查 DMA 控制器是否已绑定。 */
        {
            printk("err:get dma(%s) dev fail\n", uart_config->dma_dev_name);
            return -1;                       /* 缺少本方向需要的 DMA 配置、设备或通道。 */
        }
    }

    /* 阶段 2｜取得接收通道。UART_DMA_INVALID_CHAN 表示尚未分配；dma_request 的返回值被直接保存，
     * 此处未检查通道申请失败，后续仍会调用 dma_config。
     * 检查此方向是否已保存合法通道号。 */
    if(uart_data->rxdma_chan == UART_DMA_INVALID_CHAN)
    {
        /* 保存 RX 通道申请返回值，后续启动和释放用此编号。 */
        uart_data->rxdma_chan = dma_request(uart_data->dma_dev, uart_config->rxdma_chan);
    }

    printk("uart use rxdma chan=%d\n", uart_data->rxdma_chan);

    /* 阶段 3｜构建接收描述符。将回调、外设请求及 PERIPHERAL_TO_MEMORY 方向交给 dma_config，本层未检查其返回状态。 */
    memset(&dma_cfg, 0, sizeof(dma_cfg));    /* 清零此描述，以确定未显式设置的字段。 */
    memset(&head_block, 0, sizeof(head_block));

    if(callback)                             /* 只在调用者需要完成通知时配置回调。 */
    {
        /* 保存 DMA 完成后要调用的处理函数。 */
        dma_cfg.dma_callback         = callback;

        /* 将调用者上下文和回调成对传递。 */
        dma_cfg.user_data            = arg;
        dma_cfg.complete_callback_en = 1;    /* 允许完成事件通知调用者。 */
    }

    /* RX 源地址先留空，提交接收时由 dma_reload 指向 UART 的 RXDAT。 */
    head_block.source_address   = (unsigned int)NULL;

    /* RX 目的地址暂未装载，提交接收时才指向调用方缓冲。 */
    head_block.dest_address     = (unsigned int)NULL;
    head_block.block_size       = 0;         /* 尚未指定要接收多少字节，实际长度随接收请求装入。 */
    head_block.source_reload_en = 0;         /* 禁止块结束后重新装入源地址。 */

    dma_cfg.block_count   = 200;             /* 接收配置此处写入的块数为 200。 */
    dma_cfg.head_block    = &head_block;     /* 把首块描述交给通道配置入口。 */
    head_block.block_size = 0;               /* 初始化时置零，实际缓冲和字节数在提交传输时装入。 */

    /* 选择本 UART 对应方向的 DMA 外设请求。 */
    dma_cfg.dma_slot            = uart_config->rxdma_id;

    /* 明确由 UART 向内存搬运。 */
    dma_cfg.channel_direction   = PERIPHERAL_TO_MEMORY;

    /* 接收配置将目的数据大小字段设为 200，后端按自身实现解释。 */
    dma_cfg.dest_data_size      = 200;
    dma_cfg.source_burst_length = 1;         /* 接收源突发长度写为一个单位。 */

    /* 提交通道初始配置，此处没有检查底层返回状态。 */
    dma_config(uart_data->dma_dev, uart_data->rxdma_chan, &dma_cfg);

    return 0;
}

/**
 * @brief       释放接收 DMA 通道并清除设备保存的通道号。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      未初始化或通道无效返回 -1，执行释放后返回 0。
 */
int uart_acts_dma_receive_exit(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);

    /* 按 RX 通道的所有权归还资源。设备或通道无效时返回 -1；已持有的通道交给 dma_free，再清除本实例的通道号。 */
    if(!uart_data->dma_dev)
    {
        printk("err:no uart dma inited\n");
        return -1;    /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    /* 检查此方向是否已保存合法通道号。 */
    if(uart_data->rxdma_chan == UART_DMA_INVALID_CHAN)
    {
        printk("err:no uart dma channel\n");
        return -1;    /* 缺少本方向需要的 DMA 配置、设备或通道。 */
    }

    /* 把不再使用的通道归还给 DMA 驱动。 */
    dma_free(uart_data->dma_dev, uart_data->rxdma_chan);
    printk("free uart rxdma chan=%d\n", uart_data->rxdma_chan);

    /* 保存尚未持有通道的哨兵，供下次初始化检查。 */
    uart_data->rxdma_chan = UART_DMA_INVALID_CHAN;
    return 0;
}

/**
 * @brief       设置接收寄存器到目标内存的 DMA 并提交启动。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  d    [输出] 至少 len 字节且搬运期间保持有效的接收区。
 * @param  len  [输入] 要搬运的字节数。
 * @retval      固定返回 0，未转交 DMA 装载和启动结果。
 * @note        调用者在传输结束或停止前保持缓冲有效。
 */
int uart_acts_dma_receive(struct device *dev, char *d, int len)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    // struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 rxdat。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 断言 DMA 设备已经绑定。 */
    __ASSERT(uart_data->dma_dev, "uart dma dev not config\n");

    /* 把 RXDAT 作为源、调用者缓冲 d 作为目的地址。 */
    dma_reload(uart_data->dma_dev, uart_data->rxdma_chan, (unsigned int)(&uart->rxdat), (unsigned int)d, len);

    /* 启动 RX DMA，后续由 UART 的接收请求推动搬运。 */
    dma_start(uart_data->dma_dev, uart_data->rxdma_chan);

    return 0;
}

/**
 * @brief       从 RX DMA 状态判断预定长度是否已经搬完。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      剩余长度为零返回 1，否则返回 0。
 */
int uart_acts_dma_receive_complete(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    //struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);
    struct dma_status stat;         /* stat 接收通道的运行状态与剩余长度快照。 */

    /* 断言 DMA 设备已经绑定。 */
    __ASSERT(uart_data->dma_dev, "uart dma dev not config\n");

    /* 采样此方向的 DMA 状态，后续使用其中的剩余字节数。 */
    dma_get_status(uart_data->dma_dev, uart_data->rxdma_chan, &stat);
    if(stat.pending_length == 0)    /* 剩余量为零表示该通道报告已搬完。 */
    {
        return 1;
    }

    return 0;
}

/**
 * @brief       读取接收 DMA 通道尚待搬运的字节数。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      返回状态快照中的 pending_length。
 */
int uart_acts_dma_receive_remain(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    //struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);
    struct dma_status stat;        /* stat 接收通道的运行状态与剩余长度快照。 */

    /* 断言 DMA 设备已经绑定。 */
    __ASSERT(uart_data->dma_dev, "uart dma dev not config\n");

    /* 采样此方向的 DMA 状态，后续使用其中的剩余字节数。 */
    dma_get_status(uart_data->dma_dev, uart_data->rxdma_chan, &stat);
    return stat.pending_length;    /* 向调用者返回这个时刻采样的剩余长度。 */
}

/**
 * @brief       先读取 RX DMA 进度，再请求停止该通道。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      返回请求停止之前的剩余字节数。
 * @note        统计快照和真正停止时刻可以不同。
 */
int uart_acts_dma_receive_stop(struct device *dev)
{
    /* uart_data 借用 dev 的驱动运行区，本次操作使用其中的 dma_dev、rxdma_chan。 */
    struct acts_uart_data *uart_data = DEV_DATA(dev);
    struct dma_status stat;        /* stat 接收通道的运行状态与剩余长度快照。 */

    // struct acts_uart_config *uart_config = (struct acts_uart_config *)DEV_CFG(dev);

    /* 采样此方向的 DMA 状态，后续使用其中的剩余字节数。 */
    dma_get_status(uart_data->dma_dev, uart_data->rxdma_chan, &stat);

    /* 取过剩余量以后再请求停止通道。 */
    dma_stop(uart_data->dma_dev, uart_data->rxdma_chan);

    return stat.pending_length;    /* 交付停通道之前的进度快照。 */
}

/**
 * @brief              控制 UART 的 RX DMA 请求输出。
 * @param  dev         [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  drq_enable  [输入] true 打开外设请求，false 关闭。
 * @retval             固定返回 0。
 * @note               只改变外设请求使能位，不重新装载 DMA 地址和计数。
 */
int uart_acts_dma_receive_drq_switch(struct device *dev, bool drq_enable)
{
    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl。 */
    struct acts_uart_controller *uart = UART_STRUCT(dev);

    /* 依据 A：CTRL 的 UART_CTL_RX_DE（bit16）置 1 放行接收 DMA 请求，清零则阻断后续请求；此位不改变 DMA 通道的地址或剩余计数。 */
    if(drq_enable)
    {
        uart->ctrl |= UART_CTL_RX_DE;     /* 打开 UART 到 DMA 的接收请求。 */
    }
    else
    {
        uart->ctrl &= ~UART_CTL_RX_DE;    /* 关闭 UART 到 DMA 的接收请求。 */
    }

    return 0;
}
#endif

/* 设备注册时将这张操作表交给 dev->api；通用 UART 接口通过这里绑定到炬芯驱动。 */
__unused static const struct uart_driver_api uart_acts_driver_api = {
    .poll_in    = uart_acts_poll_in,       /* 将 poll_in 接口绑定到本端口的对应实现。 */
    .poll_out   = uart_acts_poll_out,      /* 将 poll_out 接口绑定到本端口的对应实现。 */
    .configure  = uart_acts_set_config,    /* 将 configure 接口绑定到本端口的对应实现。 */
    .config_get = uart_acts_get_config,    /* 将 config_get 接口绑定到本端口的对应实现。 */
#ifdef CONFIG_UART_INTERRUPT_DRIVEN
        .err_check        = uart_acts_err_check,    /* 将 err_check 接口绑定到本端口的对应实现。 */
        .fifo_fill        = uart_acts_fifo_fill,    /* 将 fifo_fill 接口绑定到本端口的对应实现。 */

        /* 将公开的 uart_fifo_read 分派到本设备从 RXDAT 读数的函数。 */
        .fifo_read        = uart_acts_fifo_read,

        /* 将 irq_tx_enable 接口绑定到本端口的对应实现。 */
        .irq_tx_enable    = uart_acts_irq_tx_enable,

        /* 将 irq_tx_disable 接口绑定到本端口的对应实现。 */
        .irq_tx_disable   = uart_acts_irq_tx_disable,

        /* 将 irq_tx_ready 接口绑定到本端口的对应实现。 */
        .irq_tx_ready     = uart_acts_irq_tx_ready,

        /* 将 irq_rx_enable 接口绑定到本端口的对应实现。 */
        .irq_rx_enable    = uart_acts_irq_rx_enable,

        /* 将 irq_rx_disable 接口绑定到本端口的对应实现。 */
        .irq_rx_disable   = uart_acts_irq_rx_disable,

        /* 将 irq_tx_complete 接口绑定到本端口的对应实现。 */
        .irq_tx_complete  = uart_acts_irq_tx_complete,

        /* 将 irq_rx_ready 接口绑定到本端口的对应实现。 */
        .irq_rx_ready     = uart_acts_irq_rx_ready,

        /* 将 irq_is_pending 接口绑定到本端口的对应实现。 */
        .irq_is_pending   = uart_acts_irq_is_pending,

        /* 将 irq_update 接口绑定到本端口的对应实现。 */
        .irq_update       = uart_acts_irq_update,

        /* 将 irq_callback_set 接口绑定到本端口的对应实现。 */
        .irq_callback_set = uart_acts_irq_callback_set,
#endif

};

/* 动态引脚配置只在 CONFIG_CFG_DRV 下编译。 */
#ifdef CONFIG_CFG_DRV
/**
 * @brief    取动态配置给控制台 TX 和 RX 设置引脚号及复用功能。
 * @param    无。
 * @retval   无。
 * @note     在 CONFIG_CFG_DRV 下定义；本文件初始化中的调用位于停用的条件分支。
 * @note     阶段 1 装入控制台默认引脚 → 2 读取收发引脚覆盖值。
 */
static void acts_pinmux_setup_pins_dynamic_uart(void)
{
    /* pinconf 的两项分别保存 TX 和 RX 的板级引脚配置。 */
    struct acts_pin_config pinconf[2];

    /* pin_val 接收配置项的引脚和复用编码，GPIO_NONE 表示无覆盖值。 */
    unsigned short pin_val;

    /* 阶段 1｜装入控制台默认引脚。依据控制台设备名选择 UART0 或 UART1 的板级配置。 */
#if (CONFIG_UART_CONSOLE_ON_DEV_NAME == CONFIG_UART_0_NAME)
    pinconf[0] = UART0_MFP_CFG;
    pinconf[1] = UART0_MFP_CFG;
#endif

#if (CONFIG_UART_CONSOLE_ON_DEV_NAME == CONFIG_UART_1_NAME)
    pinconf[0] = UART1_MFP_CFG;
    pinconf[1] = UART1_MFP_CFG;
#endif

    /* 阶段 2｜读取收发引脚覆盖值。先查 TX，再查 RX，最后一次提交两个引脚。 */
    pin_val = GPIO_NONE;                        /* 用无引脚值开始，允许缺省 TX 配置保留原引脚。 */

    /* TX 配置项读取成功且值不是 GPIO_NONE，才覆盖默认发送脚与复用号。 */
    if(cfg_get_by_key(ITEM_UART_TX_PIN, &pin_val, 2) && (pin_val != GPIO_NONE))
    {
        pinconf[0].pin_num = pin_val & 0xff;    /* 配置字低八位保存 GPIO 编号。 */

        /* 只替换功能复用选择字段。
         * 保留 TX 引脚原有的电气配置，仅替换外设复用选择。 */
        pinconf[0].mode = (pinconf[0].mode & (~GPIO_CTL_MFP_MASK)) | ((pin_val >> 8) & GPIO_CTL_MFP_MASK);
    }

    pin_val = GPIO_NONE;                        /* 重新置空，再单独读取 RX 的动态配置。 */

    /* RX 配置项读取成功且值不是 GPIO_NONE，才覆盖默认接收脚与复用号。 */
    if(cfg_get_by_key(ITEM_UART_RX_PIN, &pin_val, 2) && (pin_val != GPIO_NONE))
    {
        pinconf[1].pin_num = pin_val & 0xff;    /* 取 RX 的 GPIO 编号。 */

        /* 此表达式参考 TX 条目的非复用位，再组合 RX 的复用值。
         * RX 复用号来自 RX 配置字，其余位实际取自 TX 的 pinconf[0]。 */
        pinconf[1].mode = (pinconf[0].mode & (~GPIO_CTL_MFP_MASK)) | ((pin_val >> 8) & GPIO_CTL_MFP_MASK);
    }

    acts_pinmux_setup_pins(pinconf, 2);         /* 一次将发送和接收两个引脚的配置写入板级硬件。 */
}

#endif

/**
 * @brief       使 UART 设备按板级波特率进入收发状态，并按构建配置连接中断。
 * @param  dev  [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @retval      完成本函数固定返回 0。
 * @note        UART_ACTS_DEVICE_INIT 通过 DEVICE_DEFINE 注册此入口，Zephyr 在 PRE_KERNEL_1 调用。
 * @note        阶段 1 取得端口资源 → 2 开启外设资源 → 3 应用默认线路配置 → 4 接入异步收发。
 */
__unused static int uart_acts_init(const struct device *dev)
{
    /* 阶段 1｜取得端口资源。DEV_CFG 给出时钟、复位和板级速率；DEV_DATA 持有本端口的线路参数。
     * UART_STRUCT 由设备配置定位寄存器，后续对 CTRL 和 BR 的写入均落在该端口。
     * dev_cfg：定位端口的板级资源配置。 */
    const struct acts_uart_config *dev_cfg = DEV_CFG(dev);

    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 cfg、rxdma_chan、txdma_chan。 */
    struct acts_uart_data *dev_data        = DEV_DATA(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 ctrl、stat。 */
    struct acts_uart_controller *uart      = UART_STRUCT(dev);

    /* cfg：定位设备缓存的线路参数。 */
    struct uart_config *cfg                = &dev_data->cfg;

#ifdef CONFIG_CFG_DRV
    /* pinconf 的两项分别保存 TX 和 RX 的板级引脚配置。 */
    struct acts_pin_config pinconf[2];

    /* pin_val 接收配置项的引脚和复用编码，GPIO_NONE 表示无覆盖值。 */
    unsigned short pin_val;
#endif

    /* 阶段 2｜开启外设资源。打开时钟并解除复位，已使能的端口须先等 STAT 的 UART_STA_UTBB（bit21）清零。
     * 依据 A：UART_CTL_EN 与 UART_STA_UTBB 定义在本文件；忙位持续为 1 时，此等待不会超时。 */
    acts_clock_peripheral_enable(dev_cfg->clock_id);      /* 打开此 UART 对应的时钟门控。 */
    acts_reset_peripheral_deassert(dev_cfg->reset_id);    /* 撤销外设复位，寄存器进入可访问状态。 */

    /* 若端口先前已使能，重新配置前等待发送忙标志解除。 */
    if(uart->ctrl & UART_CTL_EN)
    {
        while(uart->stat & UART_STA_UTBB)
        {
            ;                                             /* 旧线路仍在发送时等待 UTBB 解除。 */
        }
    }

    /* 同时启用收发器与两侧 FIFO，初值为 8 数据位、1 停止位、无奇偶校验。 */
    uart->ctrl = UART_CTL_EN | UART_CTL_RX_EN | UART_CTL_RX_FIFO_EN | UART_CTL_RX_FIFO_THREHOLD_1BYTE |
                 UART_CTL_TX_EN | UART_CTL_TX_FIFO_EN | UART_CTL_TX_FIFO_THREHOLD_1BYTE |
                 UART_CTL_DATA_WIDTH_8BIT | UART_CTL_STOP_1BIT | UART_CTL_PARITY_NONE;

    /* 阶段 3｜应用默认线路配置。当前路径取板级波特率并设置 8 位、1 停止位、无校验及无流控；
     * uart_acts_init_bycfg 据此写入寄存器并排空旧接收数据；下方 #if 0 保存了已停用的动态引脚和速率读取示例。 */
#if 0
    //#ifdef CONFIG_CFG_DRV
    acts_pinmux_setup_pins_dynamic_uart();

    /* 读不到动态波特率时退回此 UART 的板级默认值。 */
    if(!cfg_get_by_key(ITEM_UART_BAUDRATE, &cfg->baudrate, 4))
    {
        /* 取板级初始波特率，让线路配置与此设备的启动参数一致。 */
        cfg->baudrate = dev_cfg->baud_rate;
    }

    printk("drv cfg: console,baud=%d\n", dev_cfg->baud_rate);
    //#else
#endif

    cfg->baudrate = dev_cfg->baud_rate;                   /* 从所选 UART 的板级配置取初始速率。 */
    //#endif
    cfg->parity    = UART_CFG_PARITY_NONE;                /* 默认使用无奇偶校验。 */
    cfg->stop_bits = UART_CFG_STOP_BITS_1;                /* 默认使用一个停止位。 */
    cfg->data_bits = UART_CFG_DATA_BITS_8;                /* 每个字符包含八个有效数据位。 */
    cfg->flow_ctrl = UART_CFG_FLOW_CTRL_NONE;             /* 默认关闭硬件流控。 */

    /* 把默认线路参数应用到寄存器并清理接收状态。 */
    uart_acts_init_bycfg(dev);

    /* 此处保留停用示例；uart_acts_init_bycfg 已向 STAT 写入 UART_STA_ERRS，确认旧错误。 */
    //uart->stat = UART_STA_ERRS;

    /* 阶段 4｜接入异步收发。可选中断分支连接实例 ISR，DMA 私有通道初始化为尚未申请。 */
#ifdef CONFIG_UART_INTERRUPT_DRIVEN

    /* 按设备实例连接 uart_acts_isr 并开放对应中断。 */
    DEV_CFG(dev)->irq_config_func(dev);
#endif

#ifdef CONFIG_UART_DMA_DRIVEN

    /* 保存尚未持有通道的哨兵，供下次初始化检查。 */
    dev_data->rxdma_chan = UART_DMA_INVALID_CHAN;

    /* 初始没有已申请的 TX 通道，发送初始化成功后才记下通道号。 */
    dev_data->txdma_chan = UART_DMA_INVALID_CHAN;
#endif

    return 0;
}

/* 设备电源管理打开时注册挂起与恢复回调。 */
#ifdef CONFIG_PM_DEVICE
/**
 * @brief          在挂起与恢复时保存或还原非 UART0 实例的控制和分频寄存器。
 * @param  dev     [输入] 当前 UART 设备对象，非空，从中取得板级配置及私有运行状态。
 * @param  action  [输入] 电源管理动作，处理 SUSPEND 和 RESUME。
 * @retval         固定返回 0。
 * @note           UART0 不进入这个寄存器备份分支。
 */
int uart_acts_pm_control(const struct device *dev, enum pm_device_action action)
{
    /* dev_data 借用 dev 的驱动运行区，本次操作使用其中的 reg_br_bak、reg_ctl_bak。 */
    struct acts_uart_data *dev_data        = DEV_DATA(dev);

    /* uart 指向该 UART 实例的寄存器块，代码经它访问 br、ctrl。 */
    struct acts_uart_controller *uart      = UART_STRUCT(dev);

    /* dev_cfg：定位端口的板级资源配置。 */
    const struct acts_uart_config *dev_cfg = DEV_CFG(dev);
    //printk("uart-clkid=%d \n",dev_cfg->clock_id);

    /* 本电源管理分支只备份和恢复非 UART0 的端口。 */
    if(dev_cfg->clock_id != CLOCK_ID_UART0)
    {
        /* 挂起通知到达时保存波特率和控制寄存器，供原端口恢复使用。 */
        if(action == PM_DEVICE_ACTION_SUSPEND)
        {
            dev_data->reg_br_bak  = uart->br;      /* 先保存分频值。 */

            /* 再保存串口使能、线路、FIFO 和 IRQ 等控制位。 */
            dev_data->reg_ctl_bak = uart->ctrl;
        }

        /* 恢复通知到达时写回先前保存的 BR 和 CTRL；其他电源动作不走此分支。 */
        if(action == PM_DEVICE_ACTION_RESUME)
        {
            uart->br   = dev_data->reg_br_bak;     /* 恢复分频设置。 */
            uart->ctrl = dev_data->reg_ctl_bak;    /* 恢复此前的控制配置。 */
        }
    }

    return 0;
}
#else
#define uart_acts_pm_control 	NULL    /* 未启用设备电源管理时注册空的管理回调。 */
#endif

/*
.rxdma_id =DT_INST_DMAS_CELL_BY_NAME(n, rx, devid),\
.rxdma_chan = DT_INST_DMAS_CELL_BY_NAME(n, rx, channel),\

*/

/* 若板级允许 TX DMA，以下宏同步填入两个方向的请求号及通道配置。 */
#define  dma_use(n)  	(\
        /* 按此名称绑定 DMA 控制器，后续请求和释放均发给该设备。 */ \
        .dma_dev_name   = CONFIG_DMA_0_NAME, \
        /* 选择本串口的 TX 请求源，决定哪一条外设请求触发搬运。 */ \
        .txdma_id       = CONFIG_UART_##n##_TX_DMA_ID, \
        /* 板级配置的发送通道参数，分配时使用；它与 TX 请求号含义不同。 */ \
        .txdma_chan     = CONFIG_UART_##n##_TX_DMA_CHAN, \
        /* 选择本串口的 RX 请求源，用于把收到的字节搬入内存。 */ \
        .rxdma_id       = CONFIG_UART_##n##_RX_DMA_ID, \
        /* 板级接收通道参数，供接收初始化申请通道。 */ \
        .rxdma_chan     = CONFIG_UART_##n##_RX_DMA_CHAN, \
        .flag_use_txdma = 1,    /* 允许此实例走 DMA 发送路径。 */ \
        .flag_use_rxdma = 1,    /* 允许此实例走 DMA 接收路径。 */ \
        )

/* 关闭板级 DMA 选择时，把两个方向的使用标志清零。 */
#define dma_not(n)	(\
        .flag_use_txdma = 0,    /* 本实例不配置 TX DMA，发送不依赖 DMA 通道。 */ \
        .flag_use_rxdma = 0,    /* 本实例不配置 RX DMA，接收不依赖 DMA 通道。 */ \
         )

/* 按端口号生成只读配置和专属 IRQ 连接函数。IRQ_CONNECT 将该设备对象传给统一的 uart_acts_isr。 */
#define UART_ACTS_DEFINE_CONFIG(n)					\
    static const struct device DEVICE_NAME_GET(uart_acts_##n);		\
                                    \
    static void uart##n##_acts_irq_config(const struct device *port)			\
    {								\
        IRQ_CONNECT(IRQ_ID_UART##n, CONFIG_UART_##n##_IRQ_PRI,	\
                uart_acts_isr,				\
                DEVICE_GET(uart_acts_##n), 0);		\
        irq_enable(IRQ_ID_UART##n);				\
    }												\
    static const struct acts_uart_config uart_acts_config_##n = {    \
           .base      = UART##n##_REG_BASE,    /* 硬件实例号决定本 UART 的寄存器起始地址。 */ \
           .clock_id  = CLOCK_ID_UART##n,      /* 使能外设时由时钟控制器用此 ID 打开对应门控。 */ \
           .reset_id  = RESET_ID_UART##n,      /* 初始化时由复位控制器用此 ID 复位对应串口。 */ \
           /* 取本板为该 UART 配置的波特率，作为启动时的线路速率。 */ \
           .baud_rate = CONFIG_UART_##n##_SPEED, \
            COND_CODE_1(CONFIG_UART_##n##_USE_TX_DMA,dma_use(n), dma_not(n))\
           /* 绑定本实例的中断配置入口，用于连接对应的 UART 中断线。 */ \
           .irq_config_func = uart##n##_acts_irq_config, \
    }

/* 为每个端口分配独立运行数据，以 PRE_KERNEL_1 初始化并绑定 uart_acts_driver_api。 */
#define UART_ACTS_DEVICE_INIT(n)						\
    UART_ACTS_DEFINE_CONFIG(n);					\
    static struct acts_uart_data uart_acts_dev_data_##n ;\
    DEVICE_DEFINE(uart_acts_##n,				\
                CONFIG_UART_##n##_NAME,				\
                &uart_acts_init, uart_acts_pm_control, &uart_acts_dev_data_##n,	\
                &uart_acts_config_##n, PRE_KERNEL_1,		\
                0, &uart_acts_driver_api);

/* 只有已启用的实例才注册到设备模型，Shell 根据配置名查找 UART_0。 */
#if IS_ENABLED(CONFIG_UART_0)
        UART_ACTS_DEVICE_INIT(0)
#endif

#if IS_ENABLED(CONFIG_UART_1)
        UART_ACTS_DEVICE_INIT(1)
#endif

#if IS_ENABLED(CONFIG_UART_2)
        UART_ACTS_DEVICE_INIT(2)
#endif

#if IS_ENABLED(CONFIG_UART_3)
        UART_ACTS_DEVICE_INIT(3)
#endif

#if IS_ENABLED(CONFIG_UART_4)
        UART_ACTS_DEVICE_INIT(4)
#endif
