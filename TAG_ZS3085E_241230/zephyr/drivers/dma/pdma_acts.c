/*
 * Copyright (c) 2018 Google LLC.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
/* Actions 物理 DMA。request 按通道预留，config 立即将一个块写入寄存器，start 开放搬运，stop 与 free 分别负责停机和归还所有权。 */
#include <device.h>
#include <soc.h>
#include <drivers/dma.h>

#include <board_cfg.h>
#include <logging/log.h>
LOG_MODULE_REGISTER(dma_acts, CONFIG_DMA_LOG_LEVEL);

#define DMA_INVALID_CHAN        (0xff)    /* 动态申请通道的哨兵。 */

#define DMA_ID_MEM              0                         /* 控制字中的内存请求源编码。 */
#define MAX_DMA_CH              CONFIG_DMA_0_PCHAN_NUM    /* 实例的物理通道数来自板级配置。 */

/* 将编号映射为基地址后第 ch+1 个通道窗口。 */
#define DMA_CHAN(base, ch)      ((struct acts_dma_chan_reg*)((base) +  (ch+1) * 0x100))
/* 单次允许写入块长度的上限，单位为字节。 */
#define DMA_ACTS_MAX_DATA_ITEMS     0x7ffff    /* 单块字节数的驱动限制。 */

/* 通道控制字包含请求槽、地址模式、数据宽度、突发模式与硬件重载。 */
#define DMA_CTL_SRC_TYPE_SHIFT          0    /* 源请求槽在控制字中的最低位。 */

/* 源请求槽的硬件编码。 */
#define DMA_CTL_SRC_TYPE(x)         ((x) << DMA_CTL_SRC_TYPE_SHIFT)

/* 源请求槽的字段掩码。 */
#define DMA_CTL_SRC_TYPE_MASK           DMA_CTL_SRC_TYPE(0x1f)
#define DMA_CTL_SAM_CONSTANT            (0x1 << 7)    /* 源地址固定，对应启用。 */
#define DMA_CTL_DST_TYPE_SHIFT          8             /* 目的请求槽在控制字中的最低位。 */

/* 目的请求槽的硬件编码。 */
#define DMA_CTL_DST_TYPE(x)         ((x) << DMA_CTL_DST_TYPE_SHIFT)

/* 目的请求槽的字段掩码。 */
#define DMA_CTL_DST_TYPE_MASK           DMA_CTL_DST_TYPE(0x1f)
#define DMA_CTL_DAM_CONSTANT            (0x1 << 15)    /* 目的地址固定，对应启用。 */

#define DMA_CTL_ADUDIO_TYPE_SHIFT           16    /* 音频地址模式在控制字中的最低位。 */

/* 音频地址模式的硬件编码。 */
#define DMA_CTL_ADUDIO_TYPE(x)      ((x) << DMA_CTL_ADUDIO_TYPE_SHIFT)

/* 音频地址模式的字段掩码。 */
#define DMA_CTL_ADUDIO_TYPE_MASK    DMA_CTL_ADUDIO_TYPE(0x1)

/* 音频地址模式，对应交错。 */
#define DMA_CTL_ADUDIO_TYPE_INTER   DMA_CTL_ADUDIO_TYPE(0)

/* 音频地址模式，对应分离。 */
#define DMA_CTL_ADUDIO_TYPE_SEP     DMA_CTL_ADUDIO_TYPE(1)

#define DMA_CTL_TRM_SHIFT           17    /* 突发方式在控制字中的最低位。 */

/* 突发方式的硬件编码。 */
#define DMA_CTL_TRM(x)              ((x) << DMA_CTL_TRM_SHIFT)
#define DMA_CTL_TRM_MASK            DMA_CTL_TRM(0x1)    /* 突发方式的字段掩码。 */
#define DMA_CTL_TRM_BURST8          DMA_CTL_TRM(0)      /* 突发方式，对应八拍突发。 */
#define DMA_CTL_TRM_SINGLE          DMA_CTL_TRM(1)      /* 突发方式，对应单次。 */

#define DMA_CTL_RELOAD              (0x1 << 18)    /* 硬件循环通道使能位。 */

#define DMA_CTL_TWS_SHIFT           20    /* 搬运元素位宽在控制字中的最低位。 */

/* 搬运元素位宽的硬件编码。 */
#define DMA_CTL_TWS(x)              ((x) << DMA_CTL_TWS_SHIFT)
#define DMA_CTL_TWS_MASK            DMA_CTL_TWS(0x3)    /* 搬运元素位宽的字段掩码。 */
#define DMA_CTL_TWS_8BIT            DMA_CTL_TWS(2)      /* 搬运元素位宽，对应八位。 */
#define DMA_CTL_TWS_16BIT           DMA_CTL_TWS(1)      /* 搬运元素位宽，对应十六位。 */
#define DMA_CTL_TWS_32BIT           DMA_CTL_TWS(0)      /* 搬运元素位宽，对应三十二位。 */

/* 全局待决寄存器分别锁存整块与半块事件，对相应位写一清除。 */
#define DMA_PD_TCIP(ch)             (1 << ch)         /* 整块传输完成待决位。 */
#define DMA_PD_HFIP(ch)             (1 << (ch+16))    /* 传输达到半程的待决位。 */

/* 中断使能位决定是否通知 CPU，轮询 DMAIP 可独立观察已锁存事件。 */
#define DMA_IE_TCIP(ch)             (1 << ch)         /* 整块完成中断使能。 */
#define DMA_IE_HFIP(ch)             (1 << (ch+16))    /* 半程中断使能。 */

#define DMA_START_START             (0x1 << 0)    /* 硬件通道运行控制位。 */

/* 单个通道窗口的寄存器顺序，volatile 保证发出访问；计数与运行标志需分别采样。 */
struct acts_dma_chan_reg {
    volatile uint32_t ctl;       /* 控制字，包括请求源、地址递增、位宽与重载。 */
    volatile uint32_t start;     /* 启动寄存器，写入控制运行、读回用于确认。 */
    volatile uint32_t saddr0;    /* 主源地址。 */
    volatile uint32_t saddr1;    /* 分离模式的附加源地址。 */
    volatile uint32_t daddr0;    /* 主目的地址。 */
    volatile uint32_t daddr1;    /* 分离模式的附加目的地址。 */

    /* 本通道编程的块字节数，对应转储中的 DMA_LEN。SPI2 循环接收一次为整环配置 1024。 */
    volatile uint32_t bc;

    /* 本通道实时剩余字节数，对应 DMA_RMAIN_LEN，通道内偏移 0x1c。RX 重载可回到整环长度，TX 的独立计数则应归零。 */
    volatile uint32_t rc;
};
struct acts_dma_reg {
    volatile uint32_t dma_ip;    /* 全局半传输与完成待决位。 */
    volatile uint32_t dma_ie;    /* 对应的全局中断使能位。 */
};

struct dma_acts_channel {
    dma_callback_t cb;                       /* 上层注册的通知函数。 */
    void   *cb_arg;                          /* 提交配置时保存并在回调时还给调用者的上下文。 */
    uint16_t reload_count;                   /* 中断服务中观察到重载模式的次数。 */
    uint16_t  complete_callback_en  : 1;     /* 是否允许调用完成回调。 */
    uint16_t  hcom_callback_en      : 1;     /* 重载模式是否可开启半程中断。 */
    uint16_t  channel_direction     : 3;     /* 已配置的传输方向，供状态查询。 */
    uint16_t  busy                  : 1;     /* 驱动的分配占用位，独立于通道 START。 */
    uint16_t  reserved              : 10;    /* 软件状态预留位。 */

};

struct dma_acts_data {
    uint32_t base;                                   /* 控制器寄存器基地址。 */
    int chan_num;                                    /* 当前设备支持的物理通道总数。 */
    struct dma_acts_channel channels[MAX_DMA_CH];    /* 按通道号索引所有权与回调状态。 */
};

/* 由已注册的设备对象取得控制器状态，通道数组为静态存储。 */
#define DEV_DATA(dev) \
    ((struct dma_acts_data *const)(dev)->data)

static struct dma_acts_data dmac_data;    /* 供唯一物理控制器实例使用的静态状态。 */

DEVICE_DECLARE(dma_acts_0);    /* 允许 ISR 取得在文件末尾定义的设备对象。 */

#if defined(CONFIG_DMA_DBG_DUMP)

/**
 * @brief        打印一个物理通道的配置与当前计数。
 * @param  ddev  [输入]非空控制器状态。
 * @param  id    [输入]合法的物理通道编号。
 * @retval       无。
 * @note         仅调试构建读取活动寄存器。
 */
static void dma_acts_dump_reg(struct dma_acts_data *ddev, uint32_t id)
{
    /* cregs 从 ddev 基址和 id 算出单个物理通道的寄存器地址，供诊断逐项回读。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, id);

    /* 读取通道快照。DMA_CHAN 按物理编号确定窗口；记录 CTL、首尾地址、BC、RC 与 START 可区分未启动和中途停止，不会确认 DMAIP。 */
    LOG_INF("Using channel: %d", id);
    LOG_INF("  DMA_CTL:      0x%x", cregs->ctl);
    LOG_INF("  DMA_SADDR0:    0x%x", cregs->saddr0);
    LOG_INF("  DMA_SADDR1:    0x%x", cregs->saddr1);
    LOG_INF("  DMA_DADDR0:    0x%x", cregs->daddr0);
    LOG_INF("  DMA_DADDR1:    0x%x", cregs->daddr1);
    LOG_INF("  DMA_LEN:       0x%x", cregs->bc);
    LOG_INF("  DMA_RMAIN_LEN: 0x%x", cregs->rc);
}
/**
 * @brief  遍历所有物理通道并打印预留及硬件状态。
 * @param  无。
 * @retval 无。
 * @note   仅调试构建可用，多次寄存器读取并非同一时刻的快照。
 */
void dma_dump_info(void)
{
    int i;    /* i 遍历所有物理通道索引，检查哪些槽已被申请。 */

    /* pchan 指向当前索引的软件通道状态，用 busy 筛选须打印的通道。 */
    struct dma_acts_channel *pchan;

    /* ddev 指向静态控制器 dmac_data，提供通道数、状态表和寄存器基址。 */
    struct dma_acts_data *ddev = &dmac_data;

    /* 读取通道池。逐个打印所有通道的 busy 软件标志及硬件寄存器；这是顺序采样的调试视图，不能作为分配或停机证据。 */
    LOG_INF("----pchan= %d stauts:--------\n", ddev->chan_num);
    for(i = 0; i < ddev->chan_num; i++)
    {
        pchan = &ddev->channels[i];
        printk("chan%d: isbusy=%d\n", i, pchan->busy);
        dma_acts_dump_reg(ddev, i);
    }
}
#endif

/**
 * @brief       分发一个物理通道的半传输和整块完成事件。
 * @param  arg  [输入]注册 IRQ 时编码为指针值的通道编号，不解引用。
 * @retval      无。
 * @note        阶段 1 过滤本通道事件 → 2 分发完成通知。
 * @note        中断上下文调用已注册回调，先清待决再通知；关闭 IRQ 的 SPI2 循环入口自行确认事件。
 * @note        DMA_ACTS_IRQ_CONNECT(n) 将通道号 n 绑定为中断参数；ISR 读取 DMAIP、DMAIE 并分派向 dma_config 注册的回调。
 * @note        各物理通道中断携带自身通道号，共用一个服务例程。
 */
static void dma_acts_isr(void *arg)
{
    /* id 来自 IRQ_CONNECT 的入口参数，指明本次中断对应哪一个物理通道。 */
    uint32_t id                     = (uint32_t)arg;

    /* dev 是绑定的 PDMA 设备对象，回调收到它来识别事件来自哪台控制器。 */
    const struct device *dev        = DEVICE_GET(dma_acts_0);

    /* ddev 指向静态控制器的运行数据，提供有效通道数和软件通道表。 */
    struct dma_acts_data *ddev      = &dmac_data;

    /* cregs 指向 id 对应通道的寄存器组，读取 CTL 判断是否使能重载。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, id);

    /* gregs 指向所有通道共享的寄存器区，在此读取 DMAIE、确认 DMAIP。 */
    struct acts_dma_reg *gregs      = (struct acts_dma_reg *)ddev->base;

    /* chan 指向 id 的软件状态，保存调用者的回调及本通道重载计数。 */
    struct dma_acts_channel *chan   = &ddev->channels[id];

    /* hf_pending、tc_pending 分别保存已放行的半程与整块事件，同时发生时依次通知。 */
    uint32_t hf_pending, tc_pending;

    /* 阶段 1｜过滤本通道事件。IRQ_CONNECT 的 arg 是通道号。只取 DMAIP 与 DMAIE 交集中的 HF 和 TC，对两位写一清除；
     * 没有有效事件直接退出，不通知客户端。
     */
    if(id >= ddev->chan_num)
    {
        return;
    }

    hf_pending = DMA_PD_HFIP(id) & gregs->dma_ip & gregs->dma_ie;

    tc_pending = DMA_PD_TCIP(id) & gregs->dma_ip & gregs->dma_ie;

    /* 对刚读出的终点与半程挂起位写一确认，避免同一批事件再次触发中断。 */
    gregs->dma_ip = tc_pending | hf_pending;

    /* 两种已使能事件均未挂起时退出，避免向回调上报虚假完成。 */
    if((tc_pending | hf_pending) == 0)
    {
        return;
    }

    /* 阶段 2｜分发完成通知。先回调半程（状态 1），再回调整块（状态 0）。仅当完成回调已打开且 cb 非空才通知；重载模式还累计已服务的中断次数。 */
    if(chan->complete_callback_en && chan->cb)
    {
        //chan->cb(dev, chan->cb_arg, id, !!hf_pending);
        if(hf_pending)    /* HF 有效就先通知半程，回调状态为 1；仅 TC 时跳过半程。 */
        {
            chan->cb(dev, chan->cb_arg, id, 1);
        }

        if(tc_pending)    /* TC 有效就通知整块结束，回调状态为 0，可与同次半程事件并存。 */
        {
            chan->cb(dev, chan->cb_arg, id, 0);
        }
    }

    /* 本通道 CTL 启用重载时才累计本次已处理的中断。 */
    if(cregs->ctl & DMA_CTL_RELOAD)
    {
        chan->reload_count++;
    }
}

/**
 * @brief           根据方向、地址和块属性生成 PDMA 控制字。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @param  config   [输入]非空描述，head_block 须非空。硬件配置在返回前完成，回调及 user_data 在使用期间须持续有效。
 * @retval          0 为配置完成，-EINVAL 为通道越界或块超过 0x7ffff 字节。
 * @note            阶段 1 核对通道和长度 → 2 保存通知策略 → 3 登记地址与方向 → 4 选择搬运参数 → 5 提交控制字。
 * @note            只消费首块。两端位宽都非零时目的端设置优先，源或目的任一 reload 标志均打开同一硬件重载位。
 * @note            来自公共 DMA 配置接口的单块参数同步写入硬件。
 */
static int dma_acts_config(const struct device *dev, uint32_t channel, struct dma_config *config)
{
    /* ddev 指向 dev 的运行数据，其中保存各物理通道的寄存器基址及占用状态。 */
    struct dma_acts_data *ddev          = DEV_DATA(dev);

    /* chan 指向 channel 对应的软件状态，记录该通道的回调、方向及重载信息。 */
    struct dma_acts_channel *chan       = &ddev->channels[channel];

    /* cregs 由 ddev->base 和 channel 定位，本次 CTL、源地址、目的地址及块长写入这里。 */
    struct acts_dma_chan_reg *cregs     = DMA_CHAN(ddev->base, channel);

    /* head_block 是调用者提供的首块描述，读取传输端点、长度和重载标记。 */
    struct dma_block_config *head_block = config->head_block;
    uint32_t ctl;                   /* ctl 暂存由方向、寻址方式、重载和数据宽度拼出的通道控制字。 */

    /* data_width 汇集源和目的访问宽度，供 CTL 字段编码；两者都给值时目的设置在后。 */
    int data_width = 0;

    /* 阶段 1｜核对通道和长度。提交通道号必须小于 chan_num，BC 上限由 DMA_ACTS_MAX_DATA_ITEMS 给出。
     * 超限返回 -EINVAL，以下地址和控制字段不会写入。
     */
    if(channel >= ddev->chan_num)
    {
        LOG_ERR("DMA error:ch=%d > dma max chan=%d\n", channel, ddev->chan_num);

        return -EINVAL;
    }

    /* 首块长度超出 DMA_ACTS_MAX_DATA_ITEMS 时寄存器无法容纳，直接拒绝配置。 */
    if(head_block->block_size > DMA_ACTS_MAX_DATA_ITEMS)
    {
        LOG_ERR("DMA error: Data size too big: %d", head_block->block_size);
        return -EINVAL;
    }

    /* 阶段 2｜保存通知策略。
     * 从 dma_config 保留回调和 user_data 供 dma_acts_isr 异步使用，未请求回调时清除旧入口，避免新传输通知旧客户。
     */
    if(config->complete_callback_en || config->error_callback_en)
    {
        /* 保存完成通知函数，ISR 发生相应事件时通过它通知调用者。 */
        chan->cb                   = config->dma_callback;

        /* 保存 ISR 回调的私有参数，回调取得的仍是提交配置时传入的对象。 */
        chan->cb_arg               = config->user_data;

        /* 记录是否要求整块完成通知，start 据此设置本通道的中断使能。 */
        chan->complete_callback_en = config->complete_callback_en;
    }
    else
    {
        /* 本次无人接收 DMA 通知，清除上一次登记的回调。 */
        chan->cb                   = NULL;

        /* 禁止本次整块完成通知，防止旧配置在重用通道时生效。 */
        chan->complete_callback_en = 0;
    }

    chan->hcom_callback_en = 0;     /* 默认关闭半程通知，后面只有重载配置才允许开启。 */

    /* 阶段 3｜登记地址与方向。head_block 仅描述首块，源、目的和字节数写入 SADDR0、DADDR0、BC。方
     * 向决定固定端与请求源，PERIPHERAL_TO_MEMORY 用 DMA_CTL_SAM_CONSTANT 保持 RXDAT 不变。
     * SADDR0 记录首块的源地址，传输开始后从这里取数据。
     */
    cregs->saddr0 = (uint32_t)head_block->source_address;

    /* DADDR0 记录首块的目的地址，传输开始后向这里写数据。 */
    cregs->daddr0 = (uint32_t)head_block->dest_address;

    /* BC 写本块字节数，硬件据此开始倒计数。 */
    cregs->bc     = (uint32_t)head_block->block_size;

    /* 保留本次传输方向，get_status 用它填充查询结果。 */
    chan->channel_direction = config->channel_direction;
    chan->reload_count      = 0;    /* 重新配置后从零统计重载次数，之前的完成记录不属于新任务。 */

    /* 内存到外设时以 dma_slot 作目的请求号，外设地址固定。 */
    if(config->channel_direction == MEMORY_TO_PERIPHERAL)
    {
        ctl = DMA_CTL_SRC_TYPE(DMA_ID_MEM) | DMA_CTL_DST_TYPE(config->dma_slot) | DMA_CTL_DAM_CONSTANT;
    }
    else if(config->channel_direction == PERIPHERAL_TO_MEMORY)
    {
        /* 外设到内存时源端取固定外设地址；其余方向进入下面的内存到内存配置。 */
        ctl = DMA_CTL_SRC_TYPE(config->dma_slot) | DMA_CTL_SAM_CONSTANT | DMA_CTL_DST_TYPE(DMA_ID_MEM);
    }
    else
    {
        ctl = DMA_CTL_SRC_TYPE(DMA_ID_MEM) | DMA_CTL_DST_TYPE(DMA_ID_MEM);
    }

    /* 阶段 4｜选择搬运参数。音频分离模式另设地址类型，单元素请求置 DMA_CTL_TRM_SINGLE。
     * 目的位宽非零时覆盖源位宽，任一 reload 请求置 DMA_CTL_RELOAD 并允许半程通知。
     */
    if(config->reserved == 1 && config->channel_direction == MEMORY_TO_PERIPHERAL)
    {
        ctl |= DMA_CTL_ADUDIO_TYPE_SEP;
    }
    else if(config->reserved == 1 && config->channel_direction == PERIPHERAL_TO_MEMORY)
    {
        /* reserved 为 1 且方向为外设到内存时启用音频分离模式，普通 SPI 搬运跳过。 */
        ctl |= DMA_CTL_ADUDIO_TYPE_SEP;
    }

    /* 任一端突发长度为 1 就选择单元素传输，其他长度保留通常的突发模式。 */
    if(config->source_burst_length == 1 || config->dest_burst_length == 1)
    {
        ctl |= DMA_CTL_TRM_SINGLE;
    }

    if(config->source_data_size)    /* 源宽度非零时先用于编码，未提供时保留当前默认值。 */
    {
        data_width = config->source_data_size;
    }

    if(config->dest_data_size)      /* 目的宽度非零时取其值，覆盖前面选定的源宽度。 */
    {
        data_width = config->dest_data_size;
    }

    /* 源或目的请求重载时置 DMA_CTL_RELOAD 并允许半程通知，否则使用单块结束路径。 */
    if(head_block->source_reload_en || head_block->dest_reload_en)
    {
        /* 在 CTL 中置 DMA_CTL_RELOAD，硬件在块传完后才能再次装入起始配置。 */
        ctl |= DMA_CTL_RELOAD;

        /* 选择重载时允许 start 同时打开半程通知，使回调能区分半块与整块。 */
        chan->hcom_callback_en = 1;
    }

    /* 阶段 5｜提交控制字。按 DMA_CTL_TWS_* 编码 8、16 或 32 位后写 CTL；
     * 此处不会置 START，调用者还须 dma_start 才会执行。
     */
    switch(data_width)
    {
        case 2:
            ctl |= DMA_CTL_TWS_16BIT;
            break;
        case 4:
            ctl |= DMA_CTL_TWS_32BIT;
            break;
        case 1:
        default:
            ctl |= DMA_CTL_TWS_8BIT;
            break;
    }

    /* 把选定的触发源、方向、位宽和重载模式写入通道 CTL，START 留待单独启动。 */
    cregs->ctl = ctl;
    return 0;
}

/**
 * @brief           清旧事件、选择通知方式并启动通道。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @retval          0 为已置启动位，-EINVAL 为通道越界。
 * @note            阶段 1 校验通道 → 2 准备待决和中断使能 → 3 写启动位。
 * @note            处理中断使能和启动寄存器期间关闭本地中断。
 */
static int dma_acts_start(const struct device *dev, uint32_t channel)
{
    /* ddev 从 dev 取得物理 DMA 控制器的基址和通道状态表。 */
    struct dma_acts_data *ddev      = DEV_DATA(dev);

    /* chan 指向已配置的通道，启动时读取先前保存的回调使能项。 */
    struct dma_acts_channel *chan   = &ddev->channels[channel];

    /* cregs 指向该通道的 CTL、地址和 START 寄存器。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, channel);

    /* gregs 指向共用的挂起与中断使能寄存器，按 channel 仅改变本通道的位。 */
    struct acts_dma_reg *gregs      = (struct acts_dma_reg *)ddev->base;

    uint32_t key;    /* key 保存 irq_lock 的原中断状态，在设置 START 后原样恢复。 */

    /* 阶段 1｜校验通道。无效通道返回 -EINVAL，避免用无效的位掩码操作其他通道。 */
    if(channel >= ddev->chan_num)
    {
        return -EINVAL;
    }

    /* 阶段 2｜准备待决和中断使能。在 irq_lock 保护下向 DMAIP 写一清除旧 TC/HF。
     * 仅当注册了完成通知才开放 TC，半程还要求 hcom_callback_en；无回调时保留新待决供轮询调用者观察。
     */
    key = irq_lock();

    /* 对终点和半程的旧挂起位写一清除，避免旧事件被算作本轮完成。 */
    gregs->dma_ip = DMA_PD_TCIP(channel) | DMA_PD_HFIP(channel);

    /* 先屏蔽该通道两类中断，再按通道保存的回调设置逐项开启。 */
    gregs->dma_ie &= ~(DMA_IE_TCIP(channel) | DMA_IE_HFIP(channel));

    /* 完成通知已启用才开启 TC 中断；未启用时半程与整块位均保持屏蔽。 */
    if(chan->complete_callback_en)
    {
        /* 打开该通道的整块完成通知，数据搬到终点才产生该类中断。 */
        gregs->dma_ie |= DMA_IE_TCIP(channel);

        /* 在已开启完成通知的前提下，hcom_callback_en 为真才额外放行 HF 半程中断。 */
        if(chan->hcom_callback_en)
        {
            /* 允许报告本通道半程，供使用重载与回调的配置消费。 */
            gregs->dma_ie |= DMA_IE_HFIP(channel);
        }
    }

    /* 阶段 3｜写启动位。音频分离模式先根据固定端补上另一地址。再置 START bit0（DMA_START_START），恢复本地中断；
     * 返回 0 仅表示已下发启动。
     */
    if(cregs->ctl & DMA_CTL_ADUDIO_TYPE_SEP)
    {
        /* 分离模式下根据目的类型选择补写哪个地址寄存器，类型零表示内存目的端。 */
        if((cregs->ctl & DMA_CTL_DST_TYPE_MASK) == 0)
        {
            /* 目的类型为内存时，以主源地址填入 DADDR1，完成分离模式的附加地址配置。 */
            cregs->daddr1 = cregs->saddr0;
        }
        else
        {
            /* 另一方向以主目的地址填入 SADDR1，补齐分离模式使用的第二地址。 */
            cregs->saddr1 = cregs->daddr0;
        }
    }

    /* 置 START 后硬件可响应 DMA 请求，随后才退出临界区。 */
    cregs->start |= DMA_START_START;
    irq_unlock(key);

    return 0;
}

/**
 * @brief           屏蔽通道中断，关重载并请求停机。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @retval          0 为已发出停止写入，-EINVAL 为通道越界。
 * @note            本实现不等待 START 回读和 RC 清零，也不归还通道。SPI2 负责独立回读。
 */
static int dma_acts_stop(const struct device *dev, uint32_t channel)
{
    /* ddev 指向当前控制器的寄存器基址，停用的是该控制器上给定的 channel。 */
    struct dma_acts_data *ddev      = DEV_DATA(dev);

    /* cregs 用于清本通道 START，终止后续搬运。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, channel);

    /* gregs 用于屏蔽该通道中断并清除其挂起位。 */
    struct acts_dma_reg *gregs      = (struct acts_dma_reg *)ddev->base;
    uint32_t key;                     /* key 保存关中断前的状态，停机寄存器更新完毕后恢复。 */

    /* 下发停机命令。检查编号后屏蔽本通道中断，清待决；清 CTL bit18（DMA_CTL_RELOAD）阻止重装，清 START bit0 请求停机。
     * 调用者需用 spi2_dma_stop_channel 回读后才复用缓冲。
     */
    if(channel >= ddev->chan_num)
    {
        return -EINVAL;
    }

    key = irq_lock();

    /* 先屏蔽该通道的半程与终点中断，停机过程中不再派发新通知。 */
    gregs->dma_ie &= ~(DMA_IE_TCIP(channel) | DMA_IE_HFIP(channel));

    /* 以写一方式清除旧挂起位，下一次启动不会捡到上轮中断。 */
    gregs->dma_ip = DMA_PD_TCIP(channel) | DMA_PD_HFIP(channel);

    cregs->ctl &= ~DMA_CTL_RELOAD;    /* 清 CTL 的重载位，使到达块尾时不会自动开始下一轮。 */

    /* 清 START 请求停止通道；需要确认实际停机的调用者仍需回读。 */
    cregs->start &= ~DMA_START_START;
    irq_unlock(key);

    return 0;
}

/**
 * @brief           在临界区更新传输地址和字节计数。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @param  src      [输入]源总线地址。
 * @param  dst      [输入]目的总线地址。
 * @param  size     [输入]新块长度，单位字节。
 * @retval          0 为寄存器已写入，-EINVAL 为通道越界。
 * @note            此入口不会置 START，调用者须保证重配时机。
 */
static int dma_acts_reload(const struct device *dev, uint32_t channel, uint32_t src, uint32_t dst, size_t size)
{
    /* ddev 从 dev 取该控制器的硬件基址，供计算通道地址。 */
    struct dma_acts_data *ddev      = DEV_DATA(dev);

    /* cregs 指向待重装通道，源地址、目标地址和新块长写入该寄存器组。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, channel);
    uint32_t key;            /* key 保存 irq_lock 前的状态，使地址与计数能在同一个临界区更新。 */

    /* 同步更新地址与计数。编号有效时在临界区改写 SADDR0、DADDR0、BC。此操作不置 START；等待旧搬运停止以及重新启动由上层负责。 */
    if(channel >= ddev->chan_num)
    {
        return -EINVAL;
    }

    key           = irq_lock();
    cregs->saddr0 = src;     /* 新一轮从 src 指定的地址读，替换原先的源起点。 */
    cregs->daddr0 = dst;     /* 将 dst 设为下一块的数据落点，替换原先的目的地址。 */
    cregs->bc     = size;    /* BC 设为新块的字节数，描述此次重装的有效范围。 */
    irq_unlock(key);
    return 0;
}

/**
 * @brief           查询通道运行标志、方向和可见的剩余计数。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @param  stat     [输出]非空、可写的状态对象。
 * @retval          0 为状态已写入，-EINVAL 为通道越界或输出为空。
 * @note            已停止时 pending_length 被写为 0，此结果不足以判断是正常完成还是提前停止。
 */
static int dma_acts_get_status(const struct device *dev, uint32_t channel, struct dma_status *stat)
{
    /* ddev 提供当前控制器的基址与通道表，供状态查询定位。 */
    struct dma_acts_data *ddev      = DEV_DATA(dev);

    /* cregs 指向该通道的 START 和 RC，读取是否运行及剩余量。 */
    struct acts_dma_chan_reg *cregs = DMA_CHAN(ddev->base, channel);

    /* chan 指向软件通道记录，查询时由它取得方向等已配状态。 */
    struct dma_acts_channel *chan   = &ddev->channels[channel];

    /* 区分进行中与已停止。通道运行时透传 RC，已停止时 pending_length 由软件赋零。需要证明整帧完成的调用者还须读原始 RC；
     * 非法通道或空输出返回 -EINVAL。
     */
    if(channel >= ddev->chan_num || stat == NULL)
    {
        return -EINVAL;
    }

    if(cregs->start)                 /* START 非零时返回硬件 RC，停止状态则报告空闲和零余量。 */
    {
        /* START 仍置位，状态查询向调用者报告通道运行中。 */
        stat->busy           = true;

        /* 从通道 RC 取硬件剩余字节数，供调用者判断搬运进度。 */
        stat->pending_length = cregs->rc;
    }
    else
    {
        /* START 为零表示通道已停止，不能由此区分正常完成和提前停机。 */
        stat->busy           = false;
        stat->pending_length = 0;    /* 停止路径固定报告剩余零；需要辨别提前停机须直接读取 RC。 */
    }

    /* 随状态返回配置时保存的方向，便于区分收通道和发通道。 */
    stat->dir = chan->channel_direction;
    return 0;
}

/**
 * @brief           在临界区预留指定物理通道或从高编号开始寻找空闲通道。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]所需通道号，0xff 代表动态分配。
 * @retval          返回非负通道号；编号无效、已占用或池耗尽时返回 -EINVAL。
 * @note            阶段 1 申请指定编号 → 2 从公共池分配。
 * @note            预留位仅记录所有权，硬件运行状态须另查 START。
 */
static int dma_acts_request(const struct device *dev, uint32_t channel)
{
    /* ddev 指向控制器的通道表，按 chan_num 限定指定或自动分配的范围。 */
    struct dma_acts_data *ddev = DEV_DATA(dev);
    int i;                /* i 从最大索引向下寻找未占用通道；遍历结束仍为负表示已耗尽。 */

    /* key 保存 irq_lock 的返回值，使检查 busy 与标记占用不能被中断分开。 */
    uint32_t key;
    int ret = -EINVAL;    /* ret 初值 -EINVAL 保留失败结果，分配成功后换成实际通道编号。 */
    //printk("-------requset:dma chan%d \n", channel);

    /* 阶段 1｜申请指定编号。请求值不等于 DMA_INVALID_CHAN 时，仅可占用给定编号。
     * 越界或 busy 时返回 -EINVAL，busy 更新在 irq_lock 内完成。
     */
    if(channel != DMA_INVALID_CHAN)
    {
        /* 指定编号超过该控制器的通道数时返回 -EINVAL，不访问索引对应的状态。 */
        if(channel >= ddev->chan_num)
        {
            printk("request chan=%d max err\n", channel);
            return -EINVAL;
        }

        key = irq_lock();

        /* 指定槽已经 busy 就拒绝重领；保持原所有者的占用标记。 */
        if(ddev->channels[channel].busy)
        {
            printk("request chan id%d already used\n", channel);
            ret = -EINVAL;
        }
        else
        {
            ret                          = channel;

            /* 指定通道申请成功后标记占用，防止另一调用者重复取得它。 */
            ddev->channels[channel].busy = 1;
        }

        irq_unlock(key);
    }
    else
    {
        /* 阶段 2｜从公共池分配。DMA_INVALID_CHAN（0xff）触发逆序扫描；先把选中项置 busy 再恢复中断。池中无空闲通道时保留初始 -EINVAL。 */
        key = irq_lock();

        for(i = ddev->chan_num - 1; i >= 0; i--)
        {
            /* 从高编号向低编号找，碰到第一个空槽就退出搜索。 */
            if(!ddev->channels[i].busy)
            {
                break;
            }
        }

        if(i >= 0)        /* 找到非负索引才标记 busy 并返回编号，否则保留分配失败结果。 */
        {
            ret                    = i;

            /* 自动选择的槽也要登记占用，使下一次分配能跳过它。 */
            ddev->channels[i].busy = 1;
        }

        irq_unlock(key);
    }
    //printk("--- alloc dma chan%d \n", ret);

    return ret;
}
/**
 * @brief           归还此前预留的物理通道号。
 * @param  dev      [输入]设备模型持有的非空物理 DMA 控制器。
 * @param  channel  [输入]已申请的物理通道编号，应小于实际通道数。
 * @retval          无。
 * @note            本入口不检查通道范围或停止硬件，调用者须先确认停机。
 */
static void dma_acts_free(const struct device *dev, uint32_t channel)
{
    /* ddev 取 dev 所属控制器的运行数据，通过通道表撤销软件占用。 */
    struct dma_acts_data *ddev = DEV_DATA(dev);
    uint32_t key;                        /* key 保存临界区前的中断状态，在释放通道标记后还原。 */

    /* 清除软件所有权。irq_lock 保护 busy。重复归还仅记录诊断；本入口不发停机命令，调用者须先确认 START 已清再交回编号。 */
    key = irq_lock();

    if(!ddev->channels[channel].busy)    /* 槽已空表明重复释放，打印诊断；否则撤销其 busy 标记。 */
    {
        printk("err:dma chan%d is free\n", channel);
    }
    else
    {
        /* 通道归还后清除软件占用标记，允许后续分配者重用。 */
        ddev->channels[channel].busy = 0;
    }

    irq_unlock(key);
}

/* 每个通道连接独立 IRQ，回调参数携带物理编号。 */
#define DMA_ACTS_IRQ_CONNECT(n)                      \
    do {                                 \
        IRQ_CONNECT((IRQ_ID_DMA0+n),         \
                CONFIG_DMA_IRQ_PRI,      \
                dma_acts_isr, n, 0);     \
        irq_enable((IRQ_ID_DMA0+n));         \
    } while (0)

/* 编译时排除 LCD 和两种 SPI 闪存专用通道的 IRQ 注册。 */
#define DMA_NOT_RESERVE(chan) ((CONFIG_DMA_LCD_RESEVER_CHAN!=chan) \
                                && (CONFIG_DMA_SPINAND_RESEVER_CHAN!=chan) \
                                && (CONFIG_DMA_SPINOR_RESEVER_CHAN!=chan))

/**
 * @brief       上电并复位 PDMA，注册各通道 IRQ，标记板级专用通道。
 * @param  dev  [输入]设备模型持有的非空物理 DMA 控制器。
 * @retval      成功完成初始化返回 0。
 * @note        阶段 1 启用物理控制器 → 2 连接通道中断 → 3 预留专用通道。
 * @note        设备在 POST_KERNEL 阶段注册，LCD、SPI NAND 和 SPI NOR 的保留编号不能被动态申请。
 * @note        DEVICE_DEFINE(dma_acts_0, ...) 在 POST_KERNEL 阶段由设备初始化表分派，向 dma_acts_api 提供物理通道池。
 */
static int dma_acts_init(const struct device *dev)
{
    /* data 指向设备注册的控制器上下文，初始化基址、通道数与占用状态。 */
    struct dma_acts_data *data = DEV_DATA(dev);

    /* 阶段 1｜启用物理控制器。DEVICE_DEFINE(dma_acts_0, ...) 在 POST_KERNEL 注册此入口。
     * 启钟、复位并设置 MAX_DMA_CH，之后按实际通道数安装 IRQ。
     */
    data->base = DMA_REG_BASE;      /* 保存 PDMA 寄存器基址，之后由通道编号定位各组寄存器。 */
    acts_clock_peripheral_enable(CLOCK_ID_DMA);
    acts_reset_peripheral(RESET_ID_DMA);
    data->chan_num = MAX_DMA_CH;    /* 保存物理通道总数，申请、配置和状态查询以此作边界检查。 */

    /* 阶段 2｜连接通道中断。DMA_ACTS_IRQ_CONNECT(n) 将通道号作为 dma_acts_isr 的参数；
     * DMA_NOT_RESERVE 在编译期跳过板级专用通道，避免重设它们的 IRQ。
     */
#if MAX_DMA_CH > 0
#if DMA_NOT_RESERVE(0)
    DMA_ACTS_IRQ_CONNECT(0);
#endif
#endif

#if MAX_DMA_CH > 1
#if DMA_NOT_RESERVE(1)
    DMA_ACTS_IRQ_CONNECT(1);
#endif
#endif

#if MAX_DMA_CH > 2
#if DMA_NOT_RESERVE(2)
    DMA_ACTS_IRQ_CONNECT(2);
#endif
#endif

#if MAX_DMA_CH > 3
#if DMA_NOT_RESERVE(3)
    DMA_ACTS_IRQ_CONNECT(3);
#endif
#endif

#if MAX_DMA_CH > 4
#if DMA_NOT_RESERVE(4)
    DMA_ACTS_IRQ_CONNECT(4);
#endif
#endif

#if MAX_DMA_CH > 5
#if DMA_NOT_RESERVE(5)
    DMA_ACTS_IRQ_CONNECT(5);
#endif
#endif

#if MAX_DMA_CH > 6
#if DMA_NOT_RESERVE(6)
    DMA_ACTS_IRQ_CONNECT(6);
#endif
#endif

#if MAX_DMA_CH > 7
#if DMA_NOT_RESERVE(7)
    DMA_ACTS_IRQ_CONNECT(7);
#endif
#endif

#if MAX_DMA_CH > 8
#if DMA_NOT_RESERVE(8)
    DMA_ACTS_IRQ_CONNECT(8);
#endif
#endif

#if MAX_DMA_CH > 9
#if DMA_NOT_RESERVE(9)
    DMA_ACTS_IRQ_CONNECT(9);
#endif
#endif

    printk("dma-num=%d\n", data->chan_num);

    /* 阶段 3｜预留专用通道。
     * LCD、SPI NAND、SPI NOR 的配置编号在池范围内才置 busy，避免后续 dma_request(0xff) 抢走专用硬件。
     */
#if CONFIG_DMA_LCD_RESEVER_CHAN < MAX_DMA_CH
    data->channels[CONFIG_DMA_LCD_RESEVER_CHAN].busy = 1;
#endif

#if CONFIG_DMA_SPINAND_RESEVER_CHAN < MAX_DMA_CH
    data->channels[CONFIG_DMA_SPINAND_RESEVER_CHAN].busy = 1;
#endif

#if CONFIG_DMA_SPINOR_RESEVER_CHAN < MAX_DMA_CH
    data->channels[CONFIG_DMA_SPINOR_RESEVER_CHAN].busy = 1;
#endif

    return 0;
}

/* 公共 DMA API 从这张函数表进入实际的物理控制器。 */
static const struct dma_driver_api dma_acts_api = {
    .config     = dma_acts_config,        /* 将 dma_config 绑定到本控制器的通道描述写入函数。 */
    .start      = dma_acts_start,         /* dma_start 经此项使通道响应请求。 */
    .stop       = dma_acts_stop,          /* dma_stop 经此项撤销通道运行与重载。 */
    .reload     = dma_acts_reload,        /* dma_reload 经此项替换源、目的地址与下一块长度。 */
    .get_status = dma_acts_get_status,    /* dma_get_status 经此项读取运行状态和剩余量。 */
    .request    = dma_acts_request,       /* dma_request 经此项预留指定或自动挑选的物理通道。 */
    .free       = dma_acts_free,          /* dma_free 经此项归还已申请的通道，供其他设备使用。 */

};

/* 按板级设备名注册实例，优先级 1 的内核初始化完成后可绑定。 */
DEVICE_DEFINE(dma_acts_0, CONFIG_DMA_0_NAME, &dma_acts_init, NULL,
            &dmac_data, NULL, POST_KERNEL,
            1, &dma_acts_api);
