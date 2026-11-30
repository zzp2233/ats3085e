/*
 * Copyright (c) 2017 Intel Corporation
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file
 * @brief SPI 驱动私有上下文：串行化调用、维护缓冲游标并管理可选完成通知。
 */

/* 包含保护；本文件供 SPI 驱动使用，应用通过公共 spi.h 调用设备 API。 */
#ifndef ZEPHYR_DRIVERS_SPI_SPI_CONTEXT_H_
#define ZEPHYR_DRIVERS_SPI_SPI_CONTEXT_H_

/* gpio.h 提供软件片选操作；spi.h 提供配置、缓冲类型，并通过设备/内核头引入信号量。 */
#include <drivers/gpio.h>
#include <drivers/spi.h>

#ifdef __cplusplus
    extern "C" {
#endif

/* 上下文内部运行角色位，与公共 operation 中主机编码为 0 的规则不同，不应直接混用。 */
enum spi_ctx_runtime_op_mode {
    SPI_CTX_RUNTIME_OP_MODE_MASTER = BIT(0),    /* 内部主机运行角色标志。 */
    SPI_CTX_RUNTIME_OP_MODE_SLAVE  = BIT(1),    /* 内部从机运行角色标志。 */
};

/* 每个驱动实例持有一份上下文；配置仅保存指针，缓冲也不复制，调用者负责其生命周期。tx_len/rx_len 是数据字数，指针推进需乘每字节数 dfs。 */
struct spi_context {
    const struct spi_config *config;    /* 最近绑定的配置地址；不是配置对象的副本。 */

    struct k_sem lock;    /* 串行化访问同一控制器的二值信号量。 */
    struct k_sem sync;    /* 同步请求的完成通知信号量。 */
    int sync_status;      /* 完成处理记录的成功或负错误状态。 */

#ifdef CONFIG_SPI_ASYNC
        struct k_poll_signal *signal;    /* 异步构建保存的可选完成信号。 */
        bool asynchronous;               /* 异步构建保存的本次请求通知方式。 */
#endif                                       /* CONFIG_SPI_ASYNC */

    const struct spi_buf *current_tx;    /* 当前发送块描述的地址。 */
    size_t tx_count;                     /* 包含当前块在内的剩余发送块数。 */
    const struct spi_buf *current_rx;    /* 当前接收块描述的地址。 */
    size_t rx_count;                     /* 包含当前块在内的剩余接收块数。 */

    const uint8_t *tx_buf;    /* 当前块中下一待发送字节的地址，可为空占位。 */
    size_t tx_len;            /* 当前发送块剩余数据字数。 */
    uint8_t *rx_buf;          /* 当前块中下一待写入接收字节的地址，可为空丢弃。 */
    size_t rx_len;            /* 当前接收块剩余数据字数。 */

#ifdef CONFIG_SPI_SLAVE
        int recv_frames;    /* 从机支持构建累计接收的数据字数。 */
#endif                      /* CONFIG_SPI_SLAVE */
};

/* 静态初始化容量为 1、初值为 0 的总线锁；设备初始化末尾通过无条件解锁首次释放。 */
#define SPI_CONTEXT_INIT_LOCK(_data, _ctx_name)             \
        ._ctx_name.lock = Z_SEM_INITIALIZER(_data._ctx_name.lock, 0, 1)

/* 静态初始化初值为 0 的完成信号量，避免首次等待误判为已完成。 */
#define SPI_CONTEXT_INIT_SYNC(_data, _ctx_name)             \
        ._ctx_name.sync = Z_SEM_INITIALIZER(_data._ctx_name.sync, 0, 1)

/**
 * @brief          用配置对象地址判断是否可复用上次硬件配置。
 * @param  ctx     [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  config  [输入]待比较的配置地址。
 * @retval         true：地址相同；false：地址不同。
 * @note           只比较指针，不比较字段；硬件复位后须清除 ctx->config。
 */
static inline bool spi_context_configured(struct spi_context *ctx, const struct spi_config *config)
{
    /* 验证配置缓存。只比较 ctx.config 与请求指针。调用者若复用原对象并更改字段，须自行使缓存失效才会触发重配。 */
    return !!(ctx->config == config);
}

/**
 * @brief       从已绑定的配置中读取从机角色标志。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      true：从机；false：主机。
 * @note        ctx->config 必须已经绑定，函数不检查空配置。
 */
static inline bool spi_context_is_slave(struct spi_context *ctx)
{
    /* 检查设备角色。从已绑定的 config->operation 取 SPI_OP_MODE_SLAVE；只有配置指针有效时才能读取这一位。 */
    return (ctx->config->operation & SPI_OP_MODE_SLAVE);
}

/**
 * @brief                等待独占总线，并保存本次请求的完成通知方式。
 * @param  ctx           [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  asynchronous  [输入]本次是否采用异步通知；仅异步构建保存。
 * @param  signal        [输入/输出]异步完成信号，可为空；使用期间必须保持有效。
 * @retval               无。
 * @note                 K_FOREVER 可能永久阻塞；不能在中断中执行阻塞等待。
 */
static inline void spi_context_lock(struct spi_context *ctx, bool asynchronous, struct k_poll_signal *signal)
{
    /* 取得总线。ctx.lock 串行化外设与共享缓冲。等待无期限，不能从需要立即返回的中断调用；异步构建在获锁后登记 signal。 */
    k_sem_take(&ctx->lock, K_FOREVER);

#ifdef CONFIG_SPI_ASYNC

    /* 记住本轮是否异步，让完成路径选择唤醒线程或发布信号。 */
    ctx->asynchronous = asynchronous;
    ctx->signal       = signal;    /* 借用调用者提供的完成信号，异步收尾时向同一对象报告结果。 */
#endif /* CONFIG_SPI_ASYNC */
}

/**
 * @brief          按持锁选项、同步方式和失败状态决定是否归还总线锁。
 * @param  ctx     [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  status  [输入]本次驱动状态，负数表示失败。
 * @retval         无。
 * @note           从机支持构建中，成功且设置 SPI_LOCK_ON 时保留锁；异步成功的解锁通常留给完成处理。
 */
static inline void spi_context_release(struct spi_context *ctx, int status)
{
    /* 确定交还时机。从机支持路径中，成功并要求 SPI_LOCK_ON 时保留锁。异步请求提交失败或同步完成时可在此放行；已提交的异步请求由 complete 处理。 */
#ifdef CONFIG_SPI_SLAVE
    /* 上次操作成功且调用者设置 SPI_LOCK_ON 时保留锁，否则继续释放流程。 */
    if(status >= 0 && (ctx->config->operation & SPI_LOCK_ON))
    {
        return;
    }
#endif /* CONFIG_SPI_SLAVE */

#ifdef CONFIG_SPI_ASYNC
    /* 同步提交者或立即失败的异步提交在此放锁；成功异步由完成回调处理。 */
    if(!ctx->asynchronous || (status < 0))
    {
        k_sem_give(&ctx->lock);
    }
#else
    k_sem_give(&ctx->lock);
#endif /* CONFIG_SPI_ASYNC */
}

/**
 * @brief       等待完成信号量，并将从机成功状态转换为接收数据字数。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      等待超时返回 -ETIMEDOUT；否则返回 sync_status；从机无错误时返回 recv_frames。
 * @note        阶段 1 计算等待预算 → 2 等待完成通知 → 3 折算从机结果。
 * @note        等待预算按较长方向字数乘 8 估算毫秒，再加容差；frequency 必须非零。异步请求不等待信号量；当前 Actions CPU 路径并不调用此函数。
 */
static inline int spi_context_wait_for_completion(struct spi_context *ctx)
{
    int status = 0;           /* status 初值表示提交成功，同步等待结束后替换为完成方发布的结果。 */

    /* timeout_ms 是本次可阻塞等待的毫秒数，供 k_sem_take 限制等待。 */
    uint32_t timeout_ms;

    /* 阶段 1｜计算等待预算。以较长一侧的剩余字数按每字 8 位和配置频率估算毫秒数，再加
     * CONFIG_SPI_COMPLETION_TIMEOUT_TOLERANCE；不含其他模块的重试时间。 用较长方向的数据长度和配
     * 置频率换算等待预算的毫秒部分。
     */
    timeout_ms = MAX(ctx->tx_len, ctx->rx_len) * 8 * 1000 / ctx->config->frequency;

    /* 在线时间预算外再加配置的容差，给完成通知和线程调度预留时间。 */
    timeout_ms += CONFIG_SPI_COMPLETION_TIMEOUT_TOLERANCE;

    /* 阶段 2｜等待完成通知。同步方式从 ctx.sync 取许可，超时返回 -ETIMEDOUT；异步提交不在此阻塞。 */
#ifdef CONFIG_SPI_ASYNC
    if(!ctx->asynchronous)    /* 只有同步提交才等待 sync 信号量，异步提交立即返回。 */
    {
        /* 等待时间耗尽仍未取得完成信号量时返回 -ETIMEDOUT。 */
        if(k_sem_take(&ctx->sync, K_MSEC(timeout_ms)))
        {
            LOG_ERR("Timeout waiting for transfer complete");
            return -ETIMEDOUT;
        }

        status = ctx->sync_status;
    }
#else
    /* 此构建仅同步执行，规定毫秒内未获完成通知就向调用者报告超时。 */
    if(k_sem_take(&ctx->sync, K_MSEC(timeout_ms)))
    {
        LOG_ERR("Timeout waiting for transfer complete");
        return -ETIMEDOUT;
    }

    status = ctx->sync_status;
#endif /* CONFIG_SPI_ASYNC */

    /* 阶段 3｜折算从机结果。从机成功时可返回 recv_frames；传输发生错误时保留 sync_status 供调用者判断。 */
#ifdef CONFIG_SPI_SLAVE
    /* 从机传输成功时返回实际收帧数，否则保留原状态结果。 */
    if(spi_context_is_slave(ctx) && !status)
    {
        return ctx->recv_frames;
    }
#endif /* CONFIG_SPI_SLAVE */

    return status;
}

/**
 * @brief          记录完成状态，唤醒同步调用者或通知异步信号接收方。
 * @param  ctx     [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  status  [输入]驱动完成状态，0 为成功、负数为错误。
 * @retval         无。
 * @note           异步分支按 SPI_LOCK_ON 决定是否释放总线；无信号对象时不发送完成信号。
 */
static inline void spi_context_complete(struct spi_context *ctx, int status)
{
    /* 发布同步或异步结果。同步方式先写 sync_status 再唤醒等待者；
     * 异步方式按信号配置发布状态，SPI_LOCK_ON 未置位才交还总线，避免复用进行中的上下文。
     */
#ifdef CONFIG_SPI_ASYNC
    if(!ctx->asynchronous)    /* 同步请求须写入 sync_status 并唤醒提交线程；异步改走信号路径。 */
    {
        /* 保存同步调用的返回状态，让已阻塞的提交者在唤醒后读取。 */
        ctx->sync_status = status;
        k_sem_give(&ctx->sync);
    }
    else
    {
        if(ctx->signal)       /* 异步调用者提供 signal 才发布结果，未提供也继续执行锁的收尾。 */
        {
#ifdef CONFIG_SPI_SLAVE
            /* 从机传输无错时把实收帧数作为异步通知结果，有错保留错误码。 */
            if(spi_context_is_slave(ctx) && !status)
            {
                status = ctx->recv_frames;
            }
#endif /* CONFIG_SPI_SLAVE */

            k_poll_signal_raise(ctx->signal, status);
        }

        /* 未要求 SPI_LOCK_ON 的异步操作在完成回调内归还总线锁。 */
        if(!(ctx->config->operation & SPI_LOCK_ON))
        {
            k_sem_give(&ctx->lock);
        }
    }
#else

    /* 保存此次传输的结果码，等待线程随后取回该值。 */
    ctx->sync_status = status;
    k_sem_give(&ctx->sync);
#endif /* CONFIG_SPI_ASYNC */
}

/**
 * @brief       把片选有效极性转换为 GPIO 逻辑电平。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      高有效配置返回 1；默认低有效返回 0。
 * @note        必须先绑定有效配置。
 */
static inline int spi_context_cs_active_value(struct spi_context *ctx)
{
    /* 确定选中电平。SPI_CS_ACTIVE_HIGH 决定请求有效时送给 gpio_pin_set 的逻辑值；未指定则用低有效片选。 */
    if(ctx->config->operation & SPI_CS_ACTIVE_HIGH)
    {
        return 1;
    }

    return 0;
}

/**
 * @brief       把片选无效状态转换为 GPIO 逻辑电平。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      高有效配置返回 0；默认低有效返回 1。
 * @note        必须先绑定有效配置。
 */
static inline int spi_context_cs_inactive_value(struct spi_context *ctx)
{
    /* 确定空闲电平。返回与选中相反的逻辑电平，供软件片选配置初态和传输结束时使用。 */
    if(ctx->config->operation & SPI_CS_ACTIVE_HIGH)
    {
        return 0;
    }

    return 1;
}

/**
 * @brief       初始化可选 GPIO 片选并将其置为无效电平。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      无。
 * @note        配置及 GPIO 设备存在时才操作；未传播 GPIO 配置和写入错误。硬件片选无需此 GPIO 路径。
 */
static inline void spi_context_cs_configure(struct spi_context *ctx)
{
    /* 设置片选初始状态。GPIO 片选配置有效时，将对应引脚设为非选中态。未提供 GPIO 时由具体驱动决定硬件 SS。 */
    if(ctx->config->cs && ctx->config->cs->gpio_dev)
    {
        gpio_pin_configure(ctx->config->cs->gpio_dev, ctx->config->cs->gpio_pin, GPIO_OUTPUT);
        gpio_pin_set(ctx->config->cs->gpio_dev, ctx->config->cs->gpio_pin, spi_context_cs_inactive_value(ctx));
    }
    else
    {
        LOG_DBG("CS control inhibited (no GPIO device)");
    }
}

/**
 * @brief             按片选策略拉有效或释放 GPIO 片选，并执行配置的微秒延时。
 * @param  ctx        [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  on         [输入]true 拉有效，false 请求释放。
 * @param  force_off  [输入]释放时是否忽略 SPI_HOLD_ON_CS。
 * @retval            无。
 * @note              没有配置、片选描述或 GPIO 设备时不操作。忙等延时不主动让出 CPU。
 */
static inline void _spi_context_cs_control(struct spi_context *ctx, bool on, bool force_off)
{
    /* 执行选中或释放时序。软片选在选中后、释放前按 cs->delay 忙等。SPI_HOLD_ON_CS 使普通收尾保留片选；
     * force_off 允许显式释放覆盖该约定。
     */
    if(ctx->config && ctx->config->cs && ctx->config->cs->gpio_dev)
    {
        if(on)    /* on 为真时按配置极性拉到有效电平再延时；撤销片选走下一分支。 */
        {
            gpio_pin_set(ctx->config->cs->gpio_dev, ctx->config->cs->gpio_pin, spi_context_cs_active_value(ctx));
            k_busy_wait(ctx->config->cs->delay);
        }
        else
        {
            /* 仅在允许正常保持且设置 HOLD_ON_CS 时保留片选，强制关闭可越过该保护。 */
            if(!force_off && ctx->config->operation & SPI_HOLD_ON_CS)
            {
                return;
            }

            k_busy_wait(ctx->config->cs->delay);
            gpio_pin_set(ctx->config->cs->gpio_dev, ctx->config->cs->gpio_pin, spi_context_cs_inactive_value(ctx));
        }
    }
}

/**
 * @brief       按配置的保持片选策略控制 GPIO 片选。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  on   [输入]true 拉有效，false 请求释放。
 * @retval      无。
 * @note        不会强制覆盖 SPI_HOLD_ON_CS。
 */
static inline void spi_context_cs_control(struct spi_context *ctx, bool on)
{
    /* 应用片选保持策略。普通控制委托 _spi_context_cs_control 且 force_off 为假，请求释放时仍尊重 SPI_HOLD_ON_CS。 */
    _spi_context_cs_control(ctx, on, false);
}

/**
 * @brief       强制释放 GPIO 片选，并把空的总线信号量恢复为可用。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      无。
 * @note        设备初始化和显式 release 使用；不是可递归锁，也不检查调用者身份。
 */
static inline void spi_context_unlock_unconditionally(struct spi_context *ctx)
{
    /* 强制归还总线。先强制释放软件片选，再检查锁计数；已处于可用状态时不重复增加许可。 */
    _spi_context_cs_control(ctx, false, true);

    if(!k_sem_count_get(&ctx->lock))    /* 信号量计数为零才归还锁，防止已空闲时重复释放。 */
    {
        k_sem_give(&ctx->lock);
    }
}

/**
 * @brief           将双向缓冲集合的首块映射到当前传输游标，并清零完成状态。
 * @param  ctx      [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  tx_bufs  [输入]发送集合，可为空；非空时必须至少有一项。
 * @param  rx_bufs  [输入]接收集合，可为空；非空时必须至少有一项。
 * @param  dfs      [输入]每个数据字占用的字节数，必须大于 0；当前链路为 1。
 * @retval          无。
 * @note            阶段 1 定位发送缓冲 → 2 定位接收缓冲 → 3 清除旧完成状态。
 * @note            长度以 len/dfs 转换，余数截断；本函数不验证 count 或缓冲长度对齐。
 */
static inline void spi_context_buffers_setup(struct spi_context *ctx, const struct spi_buf_set *tx_bufs,
                                             const struct spi_buf_set *rx_bufs, uint8_t dfs)
{
    LOG_DBG("tx_bufs %p - rx_bufs %p - %u", tx_bufs, rx_bufs, dfs);

    /* 阶段 1｜定位发送缓冲。将首个 spi_buf 的地址、描述数和按 dfs 折算的字数登记为当前 TX 游标。无集合时清空游标，避免继承上次请求。 */
    if(tx_bufs)
    {
        /* 记录首个发送描述符，当前段用完才移到下一描述符。 */
        ctx->current_tx = tx_bufs->buffers;

        /* 保存发送集合的段数，每消费一段减一。 */
        ctx->tx_count   = tx_bufs->count;

        /* 首段起点指向下一批待发送字节，驱动从此指针读取。 */
        ctx->tx_buf     = (const uint8_t *)ctx->current_tx->buf;

        /* 将首段字节数除以每字字节数 dfs，得到可发送的数据字数。 */
        ctx->tx_len     = ctx->current_tx->len / dfs;
    }
    else
    {
        ctx->current_tx = NULL;    /* 当前没有发送描述符，禁止从旧集合读取下一段。 */
        ctx->tx_count   = 0;       /* 发送段数置零，使更新游标时不会再切换描述符。 */
        ctx->tx_buf     = NULL;    /* 清除发送内存地址，防止读取上一事务的数据。 */
        ctx->tx_len     = 0;       /* 将本段剩余字数置零，让 tx_on 返回无待发数据。 */
    }

    /* 阶段 2｜定位接收缓冲。RX 独立处理，首项长度同样由字节换算成数据字。空数据指针可用于丢弃，不等于整个集合为空。 */
    if(rx_bufs)
    {
        /* 指向第一个接收描述符，后续按顺序填充各段。 */
        ctx->current_rx = rx_bufs->buffers;

        /* 保存接收描述符总数，当前段填满后据此决定能否换段。 */
        ctx->rx_count   = rx_bufs->count;

        /* 指向当前可写内存，接收数据由这里向后填入。 */
        ctx->rx_buf     = (uint8_t *)ctx->current_rx->buf;

        /* 本段字节容量除以 dfs，得到可接收的 SPI 数据字数。 */
        ctx->rx_len     = ctx->current_rx->len / dfs;
    }
    else
    {
        ctx->current_rx = NULL;    /* 没有接收集合时清除描述符游标，避免沿用旧任务。 */
        ctx->rx_count   = 0;       /* 接收段数归零，后续更新不再切换到下一段。 */
        ctx->rx_buf     = NULL;    /* 清掉旧的可写地址，驱动不能再向上一任务的缓冲写数据。 */
        ctx->rx_len     = 0;       /* 本段可接收字数归零，rx_on 以此判断是否仍有空间。 */
    }

    /* 阶段 3｜清除旧完成状态。sync_status 清零；从机构建另清 recv_frames，避免本请求的完成字数混入前一笔。 */
    ctx->sync_status = 0;          /* 新传输先清除同步结果，完成路径稍后才写入本轮状态。 */

#ifdef CONFIG_SPI_SLAVE
    ctx->recv_frames = 0;          /* 从机按实际交换的数据字累计，本轮由零开始计数。 */
#endif /* CONFIG_SPI_SLAVE */

    LOG_DBG("current_tx %p (%zu), current_rx %p (%zu),"
            " tx buf/len %p/%zu, rx buf/len %p/%zu",
            ctx->current_tx, ctx->tx_count, ctx->current_rx, ctx->rx_count, ctx->tx_buf, ctx->tx_len, ctx->rx_buf,
            ctx->rx_len);
}

/**
 * @brief       扣除已发送数据字并在当前块耗尽时切换下一块。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  dfs  [输入]每数据字字节数，必须与初始化时一致。
 * @param  len  [输入]本次已发送数据字数，不能超过当前 tx_len。
 * @retval      无；更新越界时记录错误并保留当前游标。
 * @note        阶段 1 检查推进范围 → 2 交接下一发送块。
 * @note        调用者负责在硬件传输成功后更新；空数据指针可表示占位发送。
 */
static ALWAYS_INLINE void spi_context_update_tx(struct spi_context *ctx, uint8_t dfs, uint32_t len)
{
    /* 阶段 1｜检查推进范围。发送块已空直接返回；len 超过剩余字数仅记错，保持原游标，避免跨块读取。 */
    if(!ctx->tx_len)
    {
        return;
    }

    if(len > ctx->tx_len)    /* 推进的帧数超过当前 TX 段余量就记录错误并保持游标。 */
    {
        LOG_ERR("Update exceeds current buffer");
        return;
    }

    /* 阶段 2｜交接下一发送块。扣除已发字数，块耗尽后读取下一个 spi_buf；本块尚余数据时只将有效地址前移 dfs×len，空地址占位不会被解引用。 */
    ctx->tx_len -= len;      /* 从当前发送段扣除已传数据字数，归零时才换段。 */
    if(!ctx->tx_len)         /* 当前 TX 段余量降为零才能结束该段，继续处理下一段或置空。 */
    {
        ctx->tx_count--;

        if(ctx->tx_count)    /* 还有后续 TX 段才前移描述指针并装入新缓冲，末段后将发送指针清空。 */
        {
            ctx->current_tx++;

            /* 换到下一发送段的起始地址，从那里继续取数据。 */
            ctx->tx_buf = (const uint8_t *)ctx->current_tx->buf;

            /* 将新发送段字节数换成数据字数，成为本段新的剩余量。 */
            ctx->tx_len = ctx->current_tx->len / dfs;
        }
        else
        {
            ctx->tx_buf = NULL;
        }
    }
    else if(ctx->tx_buf)     /* 当前 TX 段有真实缓冲才前移其指针，空缓冲只消耗帧数。 */
    {
        ctx->tx_buf += dfs * len;
    }

    LOG_DBG("tx buf/len %p/%zu", ctx->tx_buf, ctx->tx_len);
}

/**
 * @brief       检查当前发送块是否还剩数据字。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      true：tx_len 非零；false：当前块没有剩余字。
 * @note        不检查 tx_buf 是否为空。
 */
static ALWAYS_INLINE bool spi_context_tx_on(struct spi_context *ctx)
{
    /* 检查发送工作量。tx_len 以数据字为单位，即使缓冲指针为空仍可有待交换时钟，上层据此安排占位传输。 */
    return !!(ctx->tx_len);
}

/**
 * @brief       检查当前发送块是否既有有效数据地址又有剩余数据字。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      true：可从实际发送缓冲取数；false：无实际发送数据。
 * @note        空指针占位发送与有实际数据的发送由此区分。
 */
static ALWAYS_INLINE bool spi_context_tx_buf_on(struct spi_context *ctx)
{
    /* 区分发送占位。同时检查 tx_buf 和 tx_len；只有两者均有效才能从内存取用户数据。 */
    return !!(ctx->tx_buf && ctx->tx_len);
}

/**
 * @brief       累计从机接收字数并推进接收缓冲游标。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @param  dfs  [输入]每数据字字节数，必须与初始化时一致。
 * @param  len  [输入]本次接收数据字数，不能超过当前 rx_len。
 * @retval      无；更新越界时记录错误并停止缓冲推进。
 * @note        阶段 1 累计接收字数 → 2 核对接收空间 → 3 交接下一接收块。
 * @note        从机 recv_frames 在长度检查前累加；调用者必须保证传入计数正确。
 */
static ALWAYS_INLINE void spi_context_update_rx(struct spi_context *ctx, uint8_t dfs, uint32_t len)
{
    /* 阶段 1｜累计接收字数。从机分支先累计 recv_frames，即使本次没有实际 RX 缓冲也记录已交换的数据字。 */
#ifdef CONFIG_SPI_SLAVE
    /* 从机要统计总交换帧数，含未写入实际缓冲的帧；主机不用累加。 */
    if(spi_context_is_slave(ctx))
    {
        /* 从机统计本次已经交换的数据字，包括没有保存到接收缓冲的字。 */
        ctx->recv_frames += len;
    }

#endif /* CONFIG_SPI_SLAVE */

    /* 阶段 2｜核对接收空间。当前块为空或推进量超出剩余时停止更新指针；上层按块长交付以避免越界。 */
    if(!ctx->rx_len)
    {
        return;
    }

    if(len > ctx->rx_len)    /* 推进的帧数超过当前 RX 段余量时记录错误并保留段内位置。 */
    {
        LOG_ERR("Update exceeds current buffer");
        return;
    }

    /* 阶段 3｜交接下一接收块。扣除字数后在块尾换用下一个 spi_buf；未耗尽时有效缓冲按 dfs×len 推进，丢弃占位不写内存。 */
    ctx->rx_len -= len;      /* 从当前接收段的剩余容量扣除已接收的数据字数。 */
    if(!ctx->rx_len)         /* 当前 RX 段用尽才切到下一接收段或完成全部缓冲。 */
    {
        ctx->rx_count--;

        if(ctx->rx_count)    /* 仍有 RX 段才取其地址和容量，最后一段结束则清空接收指针。 */
        {
            ctx->current_rx++;

            /* 切换到下一接收段的起始地址，后续数据写入新缓冲。 */
            ctx->rx_buf = (uint8_t *)ctx->current_rx->buf;

            /* 以 dfs 换算新接收段能容纳的数据字数。 */
            ctx->rx_len = ctx->current_rx->len / dfs;
        }
        else
        {
            ctx->rx_buf = NULL;
        }
    }
    else if(ctx->rx_buf)     /* 实际 RX 指针非空才前移，丢弃式接收可只更新余量。 */
    {
        ctx->rx_buf += dfs * len;
    }

    LOG_DBG("rx buf/len %p/%zu", ctx->rx_buf, ctx->rx_len);
}

/**
 * @brief       检查当前接收块是否还剩待接收数据字。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      true：rx_len 非零；false：当前块没有剩余字。
 * @note        不检查 rx_buf 是否为空。
 */
static ALWAYS_INLINE bool spi_context_rx_on(struct spi_context *ctx)
{
    /* 检查接收工作量。rx_len 统计尚待交换的数据字；指针可以为空，调用者仍须消耗这些线上时钟。 */
    return !!(ctx->rx_len);
}

/**
 * @brief       检查当前接收块是否有可写数据地址和待接收数据字。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      true：接收数据可存入实际缓冲；false：无实际接收空间。
 * @note        空指针可表示丢弃接收数据。
 */
static ALWAYS_INLINE bool spi_context_rx_buf_on(struct spi_context *ctx)
{
    /* 确认接收目的地。rx_buf 与 rx_len 均有效时才可写接收内存，否则由驱动处理占位。 */
    return !!(ctx->rx_buf && ctx->rx_len);
}

/**
 * @brief       确定本轮可共同推进的数据字数。
 * @param  ctx  [输入/输出]驱动实例的有效上下文，不可为空。
 * @retval      仅单方向有数据时返回其长度；双向都有数据时返回两者较小长度。
 * @note        函数名含 longest，但实现取双向最小非零长度；这保证不越过任一当前块边界。
 */
static inline size_t spi_context_longest_current_buf(struct spi_context *ctx)
{
    /* 选择本轮共同长度。双向同时活动时取较短块，避免一方越界；任一方为空时沿另一方剩余长度推进。 */
    if(!ctx->tx_len)
    {
        return ctx->rx_len;
    }
    else if(!ctx->rx_len)    /* 本段没有 RX 数据时可处理整个 TX 段，无须取双向公共长度。 */
    {
        return ctx->tx_len;
    }
    else if(ctx->tx_len < ctx->rx_len)
    {
        /* 发送段短于接收段时以发送长度为本轮上限，否则使用接收长度。 */
        return ctx->tx_len;
    }

    return ctx->rx_len;
}

#ifdef __cplusplus
    }
#endif

#endif    /* ZEPHYR_DRIVERS_SPI_SPI_CONTEXT_H_ */
