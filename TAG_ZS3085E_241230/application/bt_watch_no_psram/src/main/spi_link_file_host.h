/* ATS 文件协议主机。Shell 线程驱动 SPI2 发时钟，根据 READY 授权推进事务；CRC、事务号和请求号用于把流水应答对应到本次操作。
 * Shell 文件命令及 P4 经 sfile_run_context 建立会话。sfile_exchange 把物理块交给 spi_acts_spi2_circular_transfer，控制应答由 sfile_control 识别。 */
#ifndef ATS_SPI_LINK_FILE_H
#define ATS_SPI_LINK_FILE_H

#include <fs/fs.h>                     /* Zephyr 文件句柄及定位、读写和关闭接口。 */
#include "spi_link_file_protocol.h"    /* 两端一致的文件帧布局、控制码与校验函数。 */
#include "spi_link_entropy.h"          /* 为 HTTPS 启动控制帧取得硬件随机种子。 */
#if P4_FILE10_PUT
#if P4_PINGPONG_REAL
#include "p4pp_wire.h"
#endif
#include "spi_link_p4_file10_wire.h"
#endif
#ifdef SPI_LINK_FILE_BATCH
#include "spi_link_file_batch_crc.h"
#endif

#define SFILE_READY_TIMEOUT_MS 2000u    /* 普通文件控制等待 READY 的缺省毫秒数，网络阶段可覆盖。 */
#define SFILE_DEFAULT_HZ 4000000u       /* 普通文件和 RAM 测试使用的 SPI2 请求频率，单位 Hz。 */
/* 蜂窝/TLS 交付命令使用 4 MHz，避免沿用发生过从机 RX FIFO 溢出的 8 MHz 设置。SPI2 的 32 MHz HOSC 使用 /8 得到 4 MHz，最大 /14 分频无法得到 1 MHz。 */
#define SFILE_HTTPS_HZ 4000000u

#ifndef P4_FILE10_DATA_HZ
#define P4_FILE10_DATA_HZ SFILE_HTTPS_HZ
#endif
#if P4_FILE10_DATA_HZ != SFILE_HTTPS_HZ && (!P4_FILE10_PUT || (P4_FILE10_DATA_HZ != 8000000u && P4_FILE10_DATA_HZ != 12800000u))
#error Unsupported P4 FILE10 DATA frequency
#endif

extern struct k_heap sys_mem_pool;    /* 应用共享堆的外部声明，控制参数和调试快照使用即时分配。 */

/* P4_SPI_DIAG 保存长静默后首对块的寄存器和帧头，采样后再由 Shell 输出。 */
#ifdef P4_SPI_DIAG
    struct sfile_diag_sample {
        /* 七个外设寄存器、收发帧头各四字、传输微秒数和命令。 */
        uint32_t regs[7], tx[4], rx[4], transfer_us, command;
    };
    struct sfile_diag {
        struct sfile_diag_sample samples[2];    /* 两个物理块对应的诊断样本，容量限于一对。 */
        uint32_t initial[7], waited_us;         /* 初始寄存器快照及首次超过诊断阈值的等待时长。 */
        unsigned int count;                     /* 已采集的样本数，受固定两个槽限制。 */
    };

/**
 * @brief        保存 SPI2 时钟、控制、状态和 GPIO57～60 的复用快照。
 * @param  regs  [输出]至少七个 32 位字的可写数组。
 * @retval       无。
 */
static void sfile_diag_regs(uint32_t regs[7])
{

    /* i：仅在诊断构建读取七个寄存器，用于还原慢等待附近的硬件状态。 */
    unsigned int i;

    regs[0] = sys_read32(CMU_SPI2CLK);          /* 时钟源与分频选择的现场值。 */
    regs[1] = sys_read32(SPI2_REG_BASE);        /* SPI2 控制寄存器。 */
    regs[2] = sys_read32(SPI2_REG_BASE + 4);    /* SPI2 状态寄存器。 */

    /* 保存 GPIO57、58、59、60 各自的复用寄存器。 */
    for(i = 0; i < 4; ++i)
    {
        regs[3 + i] = sys_read32(GPIO_REG_BASE + (57u + i) * 4u);
    }
}
#endif

struct sfile_http_files {
    uint8_t radio_test;               /* 专用射频诊断构建使用：1 表示 init 前，2 表示 PUT 期间。 */
    uint8_t group_blocks;              /* 请求的组大小，由 START ACK 更新为实得组大小。 */
    struct fs_file_t spec, result;    /* 文件型命令已打开的规格输入和响应输出句柄。 */
    const uint8_t *spec_data;         /* 指向内存中的请求规格；为空时从已打开的规格文件读取。 */

    /* 规格字节数、从机报告的 HTTP 状态码和完整响应长度。 */
    uint16_t spec_size, http_code, response_size;
    bool console_result;    /* 为 true 时将响应分页转为串口十六进制。 */

    /* 每收完整一页交给上层，offset 为响应偏移，len 为有效字节数；非零返回中止。 */
    int (*receive)(void *context, uint32_t offset, const uint8_t *data, unsigned int len);
    void *receive_context;    /* receive 的调用者私有上下文，回调期间持续有效。 */

    /* 分别表示全部响应页已收齐、SPI 或清理阶段失败。 */
    bool response_complete, link_failed;
    bool transport_fault;        /* 保留实际传输失败，包括后续 RESYNC 成功的 CRC 故障。 */
#if P4_V217
    bool release_after_read;
#endif
#if P4_V220_DONE_RESYNC
    bool resync_confirmed;
#endif
    unsigned int wire_status;    /* 保存从机文件协议状态，使上层区分 HTTP、交付与链路错误。 */

#ifdef P4_SPI_DIAG
        struct sfile_diag *diag;    /* 可选的长等待诊断快照，普通镜像不保留这部分状态。 */
#endif
};

#ifdef P4_SPI_SOAK
    /* spi2soak 从堆上持有首错现场，避开 2 KiB 串口 Shell 栈。 */
    struct sfile_probe {
        /* 打开前后和关闭前后的四组快照、首错快照及有效阶段位图。 */
        uint32_t regs[4][7], fault_regs[7], regs_mask;

        /* 保留首错现场的一整个发送块和接收块。 */
        uint8_t tx[SWAP_BLOCK_SIZE], rx[SWAP_BLOCK_SIZE];

        /* 首错帧号、无效应答数、重同步尝试数及验证成功数。 */
        uint32_t frame, invalid, recoveries, recovered;
        int error;    /* 首次失败的错误码。 */

        /* 是否已捕获、帧缓冲是否有现场以及是否在做 QUIET 验证。 */
        bool captured, frame_valid, quiet;
    };
#endif

/* Optional RAM diagnostic: heap-owned first fault, never on the shell stack.
 * Keep a lifetime count independent of invalid_replies (reset by RESYNC). */
struct sfile_rx_audit {
    uint32_t invalid, frame, tx_index, tid;
    uint16_t length, received_crc, calculated_crc;
    uint8_t tx_type, half;
    bool crc_available, captured;
    uint8_t rx[SWAP_BLOCK_SIZE];
};

/* 主机内部返回原因：新启动同步后，未发出的设备查询已完成本地回收。 */
#define SFILE_DEVICE_QUERY_RESTART (-1100)

#if P4_R14_DIAG
/* Owned by one local upload. Only the matching PUT can bind it. */
struct p4_wait_row {
    uint32_t sleep_us, ready_us, ack_us;
    uint16_t busy;
    uint8_t skipped, ok;
};
/* Only a local command holding p4_local_lock can attach a log.
 * Preserve full precision while keeping the smaller allocation under 420 B. */
#define P4_WAIT_GROUPS 71u
#define P4_WAIT_TRIAL_HZ 8000000u
static inline bool p4_wait_rate(uint32_t hz)
{
    return hz == P4_WAIT_TRIAL_HZ;
}
static struct p4_wait_row p4_wait_static[50] __noinit;
struct p4_wait_log {
    struct p4_wait_row tail[P4_WAIT_GROUPS - ARRAY_SIZE(p4_wait_static)], repair;
    struct p4_wait_row *active;
    uint32_t tid, start, count, missing, retries, repair_first, error_group;
    int control_error, put_error;
    bool candidate, eligible, query_pending, start_valid, overflow, burst;
};
BUILD_ASSERT(sizeof(struct p4_wait_log) <= 400u);
BUILD_ASSERT(sizeof(p4_wait_static) <= 800u);

static inline struct p4_wait_row *p4_wait_group(struct p4_wait_log *d, unsigned int g)
{
    return g < ARRAY_SIZE(p4_wait_static) ? &p4_wait_static[g] :
           &d->tail[g - ARRAY_SIZE(p4_wait_static)];
}

static void p4_wait_add(struct p4_wait_log *d, uint32_t *sum, uint32_t us)
{
    if(UINT32_MAX - *sum < us)
        d->overflow = true;
    else
        *sum += us;
}
#endif
#ifdef CONFIG_EPD_SPI3
struct epd_ready_samples {
    uint32_t us[128];
    unsigned count, dropped;
};
#endif

struct sfile_sender {
#ifdef CONFIG_EPD_SPI3
    struct epd_ready_samples *epd_waits;
#endif
#if P4_R14_DIAG
    struct p4_wait_log *wait_log;
#endif
#if P4_FILE10_PUT
    bool put_file10;
#if P4_PINGPONG_REAL
    uint16_t pp_flags;
#endif

    /* 仅诊断构建选择注入类型。fired 锁存本轮已经注入，避免 ACK 重查或补发重复破坏。 */
    enum p4_file10_test file10_test;
    bool file10_test_fired;
    uint8_t (*file10_frames)[SWAP_BLOCK_SIZE]; /* PUT 正文期间借用尚未写入的响应区。 */
    /* 累计按 READY 成功发出并经末槽确认的十帧批次数。 */
    unsigned int file10_credits;
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
    /* 本次 DATA 请求频率，单位 Hz，零时采用当前构建默认值。 */
    uint32_t file10_hz, file10_data_rate, file10_pair_rate, file10_data_reg, file10_pair_reg;
#if P4_READER && !P4_R14_DIAG
    bool first_ready;
#ifdef CONFIG_P4_W52_TRIM
    unsigned int first_ready_skips;
#endif
#endif
    uint32_t file10_read_us, file10_prep_us, file10_ready_us, file10_dma_us;
#endif
#endif
    struct sfile_rx_audit *rx_audit;
    uint8_t *pair_tx;                 /* RAM 压测的次帧暂存，随命令分配。 */
#ifdef SPI_LINK_FILE_BATCH
    struct sfile10_crc_cache *crc_cache;
#endif
#ifdef P4_SPI_SOAK
        struct sfile_probe *probe;    /* 可选的离线诊断探针，由 spi2soak 管理内存。 */
#endif

    struct sfile_http_files *http;    /* 通用 HTTP 请求规格和响应输出；其他模式可空。 */
    uint8_t *device_info;             /* 设备查询模式的定长输出区，为空时按文件正文传输。 */
    bool retry_unsent_device;         /* 首次 init 的设备查询允许返回一次启动恢复原因。 */
    const struct shell *shell;        /* 输出本次诊断信息所用的 Shell。 */
    const char *url;                  /* 旧 HTTPS 命令直接传给从机的目标 URL。 */
    const struct device *dev;         /* 当前绑定的 SPI2 主机设备实例。 */

    /* 按块号读 len 字节到 data，repair 表示补传，0 成功，非零中止。 */
    int (*read_block)(void *context, uint32_t index, uint8_t *data,
                      unsigned int len, bool repair);
    void *source;    /* read_block 的源上下文，生成数据的模式可为空。 */

    /* 业务事务号、正文长度、流式 CRC、交换数、补传数、组数及诊断坏块号。 */
    uint32_t tid, size, crc, transfers, resent, groups, bad_block;

    /* 最近块索引、最长等待对应的索引和该等待的微秒数。 */
    uint32_t last_index, peak_index, peak_ready_us;

    /* 本次控制操作指定的 READY 超时及最大等待那次使用的超时，单位毫秒。 */
    uint32_t ready_timeout_ms, peak_timeout_ms;
    uint64_t ready_us, data_ready_us;    /* 所有 READY 等待及归属数据块的等待累计，单位微秒。 */
    uint16_t request;                    /* 递增的控制请求号，用于把延迟 ACK 与当前命令配对。 */
    uint8_t last_type, peak_type;        /* 最后一个非 IDLE 命令及最长等待所跟随的命令。 */
    unsigned int pairs;                  /* 已经发完两个物理块的配对数。 */
    uint32_t hold_ms, fail_at;           /* 交付保持毫秒数，以及流式诊断失败的字节位置。 */

    /* 组结束收到 BUSY 的次数、组等待总毫秒和峰值毫秒。 */
    uint32_t group_busy, group_wait_ms, group_peak_ms;
    unsigned int invalid_replies;         /* 配对模式下既非有效文件块也非有效历史测试块的回复数。 */
    bool resync_needed, resync_active;    /* 等待重同步与正在执行重同步分别记录，避免递归触发。 */
    uint8_t delivery_command;             /* 决定设备查询、内存交付或 HTTP 等开始操作。 */

    /* 分别为链路故障、坏块已补、双块模式、当前只发了半对。 */
    bool link_failed, repaired_bad_block, paired, half_pair;

#ifdef P4_SPI_WITNESS_TEST

        /* 单次见证字注入使能及是否观察到符合约定的重建通知。 */
        bool witness_once, witness_notice;
        uint8_t witness_frames;    /* 记录实际完成的注入帧数，区分准备和线上发送。 */
#endif
};

#ifdef P4_SPI_SOAK

/**
 * @brief               首次故障时保留计数、寄存器和可用的双向帧。
 * @param  x            [输入输出]当前会话的发送器、计数及链路状态。
 * @param  error        [输入]本次失败的错误码。
 * @param  frame_valid  [输入]当前收发缓存是否应随快照一同保存。
 * @retval              无。
 */
static void sfile_probe_fault(struct sfile_sender *x, int error, bool frame_valid)
{
    /* 仅在离线诊断且探针已挂接时记录，后续错误不覆盖首错。从当前发送器取得由 SOAK 任务分配的现场
     * 对象。 p 指向 x 挂接的诊断探针；有探针时才保存首个错误的现场。
     */
    struct sfile_probe *p = x->probe;

    /* 没有挂探针或探针已捕获首错时退出，避免后续故障覆盖首次证据。 */
    if(!p || p->captured)
    {
        return;
    }

    p->captured    = true;             /* 锁住第一处故障的快照，后续故障不得覆盖它。 */
    p->error       = error;            /* 保存本次返回码，供结束后查看最先发生的错误。 */
    p->frame       = x->transfers;     /* 记下出错时的物理交换计数，方便对照同一笔 SPI 日志。 */
    p->frame_valid = frame_valid;      /* 告知显示端是否应解析本次保存的收发缓冲。 */
    sfile_diag_regs(p->fault_regs);    /* 当场读取当前硬件状态，避免随后关闭驱动改变寄存器。 */

    if(frame_valid)                    /* 仅有对应事务时才保存收发缓存作帧诊断。 */
    {
        /* 保存触发故障的主机发送块。 */
        memcpy(p->tx, s_swap_tx, SWAP_BLOCK_SIZE);

        /* 与同一物理事务的从机返回块成对保留。 */
        memcpy(p->rx, s_swap_rx, SWAP_BLOCK_SIZE);
    }
}

/**
 * @brief         记录指定开关驱动阶段的寄存器并标记有效。
 * @param  x      [输入输出]当前会话的发送器、计数及链路状态。
 * @param  phase  [输入]现场类别的数组下标，0～3。
 * @retval        无。
 */
static void sfile_probe_regs(struct sfile_sender *x, unsigned int phase)
{
    /* 调用现场的 phase 为 0～3，对应打开和关闭操作的前后。 */
    if(!x->probe)
    {
        /* 业务请求没有挂接 SOAK 探针时跳过寄存器采样。 */
        return;
    }

    sfile_diag_regs(x->probe->regs[phase]);    /* 将当前硬件值直接写进指定阶段的槽位。 */
    x->probe->regs_mask |= 1u << phase;        /* 有效阶段置位，show 时据此排除从未采集的阶段。 */
}
#else
#define sfile_probe_regs(x, phase) ((void)0)    /* 未开启离线诊断时，阶段采样展开为空操作。 */
#endif

static bool sfile_pair_mode;    /* 跨命令保存双方已完成的配对模式切换。 */

/**
 * @brief     按当前命令的剩余预算等待从机授权，并累计延迟。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 电平匹配，负值为 GPIO、状态或超时错误。
 * @note      阶段 1 等待本次 → 2 累计等待时间并记录峰值。
 */
#if P4_V217_QUIET_TRACE
struct quiet_trial {
    struct sfile_sender sender;
    struct spi2_quiet_sample pair[2];
    uint32_t wait_us;
    unsigned int samples, events;
    struct { uint32_t wait; uint8_t cmd, half; } event[64];
    bool corrupt;
};
static struct quiet_trial *quiet_trial;
#endif
static int sfile_wait_ready(struct sfile_sender *x)
{
    /* 文件模式默认 2000 ms；网络组确认等操作可通过发送上下文指定时限。 */
    uint32_t waited;                           /* waited：实际等待的微秒数由 READY 层回填。 */

    /* timeout：特定控制阶段可给更长等待，其他情况沿用 2000 ms。 */
    uint32_t timeout = x->ready_timeout_ms ? x->ready_timeout_ms : SFILE_READY_TIMEOUT_MS;
#if P4_V217_QUIET_TRACE
    if(quiet_trial && x == &quiet_trial->sender && x->hold_ms)
        timeout = MAX(timeout, x->hold_ms + 2000u);
#endif

    /* 阶段 1｜等待本次。READY 授权 -ret：同步等待持有的授权电平，失败锁存由 READY 层处理。 */
    int ret = swap_ready_wait_timeout(&waited, timeout);
#if P4_V217_QUIET_TRACE
    if(quiet_trial && x == &quiet_trial->sender)
        quiet_trial->wait_us = waited;
#endif
#if P4_R14_DIAG
    struct p4_wait_log *d = x->wait_log;
    if(d && d->query_pending)
    {
        d->query_pending = false;
        p4_wait_add(d, &d->active->ready_us, waited);
    }

#endif

#ifdef P4_SPI_DIAG

    /* 只保留首次超过 100 ms 的成功等待，供后续配对采样。 */
    if(!ret && x->http && x->http->diag && waited >= 100000u &&
       !x->http->diag->waited_us)
    {
        x->http->diag->waited_us = waited;     /* 将慢等待值留给后续两个槽的诊断采样。 */
    }
#endif

    /* 阶段 2｜累计等待时间并记录峰值。 */
#ifdef CONFIG_EPD_SPI3
    if (x->epd_waits) {
        struct epd_ready_samples *samples = x->epd_waits;
        if (samples->count < ARRAY_SIZE(samples->us))
            samples->us[samples->count++] = waited;
        else
            samples->dropped++;
    }
#endif
    x->ready_us += waited;                     /* 不论是否成功都计入整个会话的等待开销。 */

    /* 上一有效帧为 DATA 才单独累计正文等待时间；总等待已计入 ready_us。 */
    if(x->last_type == SFILE_DATA)
    {
        /* 将等待归到最后的非空闲命令，便于区分数据与控制背压。 */
        x->data_ready_us += waited;
    }

    /* 新等待时长超过历史峰值才保存耗时、上一帧类型和索引，供收尾定位。 */
    if(waited > x->peak_ready_us)
    {
        x->peak_ready_us   = waited;           /* 出现新的最大值时同步记下命令、索引和本次预算。 */
        x->peak_type       = x->last_type;     /* 记录峰值前完成的非空闲命令。 */
        x->peak_index      = x->last_index;    /* 记录该命令所处的数据块或控制索引。 */

        /* 保存峰值样本真正使用的时限，便于区分网络静默和硬故障。 */
        x->peak_timeout_ms = timeout;
    }

    return ret;                                /* 保留电平读取、超时或成功的实际状态。 */
}

/**
 * @brief     按当前单双块授权推进一次 512 字节全双工交换。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 交换完成，-EBADMSG 为需重同步的完整配对，其余为 READY 或驱动错误。
 * @note      配对的第二块复用首块授权；接到从机重建通知仍需填完第二槽，才退出当前业务。
 * @note      由 sfile_control、sfile_send_data 等在已打开的环形会话内调用。依据 A：SWAP_BLOCK_SIZE、SFILE_PAIR_WITNESS_OFFSET、spi_acts_spi2_circular_transfer。
 * @note      阶段 1 领取发送授权 → 2 写入配对见证字 → 3 交换一个物理块 → 4 识别对端重建通知
 *            → 5 清理种子并推进槽位。
 */
static int sfile_exchange(struct sfile_sender *x)
{
    /* 阶段 1｜领取发送授权。ret 保存首槽的 READY 等待结果；尾槽沿用同一授权，ret 从零开始。等待失败不启动 DMA。 */
    int ret = x->half_pair ? 0 : sfile_wait_ready(x);

    /* 第二槽沿用同一次配对授权；需要等待的槽须 READY 成功才开始交换。 */
    if(!ret)
    {
#ifdef P4_SPI_WITNESS_TEST
        bool inject = false;      /* 此物理块默认不破坏配对尾标。 */
#endif

        /* 配对第二槽使用第一槽已消耗的授权，只有非第二槽才消费新的 READY。 */
        if(!x->half_pair)
        {
            /* 只在每对起点消费一次令牌，第二槽不能再次翻转期望电平。 */
            swap_ready_consume();
        }

        /* IDLE 是流水填充帧；只从非 IDLE 帧记录上一项有效命令和索引。 */
        if(s_swap_tx[2] != SFILE_IDLE)
        {
            /* 记录正在发送的业务类型，以归属随后的 READY 等待。 保存最近业务帧的类型，让 READY
             * 耗时能区分控制帧与数据帧。
             */
            x->last_type  = s_swap_tx[2];

            /* 从帧头偏移 8 取出业务索引，与帧类型一起定位后续等待。 */
            x->last_index = sfile_u32(s_swap_tx + 8);
        }

        /* 阶段 2｜写入配对见证字。配对模式把 SFILE_PAIR_WITNESS 放在块尾保留区，从机据此检查槽边界；显式故障测试可以破坏指定的一对见证字。 */
        if(x->paired)
        {
            /* 正常配对块放置两端约定的四字节常量。 */
            uint32_t witness = SFILE_PAIR_WITNESS;

#ifdef P4_SPI_WITNESS_TEST
            /* 只破坏一对 DEVICE_INFO/QUERY 的见证字，实际成功发出的块数在驱动返回后累计。 按命令、
             * 半槽状态及已完成数精确选择本次设备查询的两个槽。
             */
            inject = x->witness_once &&
                     ((!x->half_pair && !x->witness_frames && s_swap_tx[2] == SFILE_DEVICE_INFO) ||
                      (x->half_pair && x->witness_frames == 1 && s_swap_tx[2] == SFILE_QUERY));
            if(inject)            /* 该槽命中见证字注入条件时翻转一位，供从机检查槽边界。 */
            {
                /* 只改独立见证常量的最低位，头及有效载荷的 CRC 保持原规则。 */
                witness ^= 1u;
            }
#endif

            /* 把见证字写到 CRC 保护范围之外的块末预留区。 */
            sfile_put32(s_swap_tx + SFILE_PAIR_WITNESS_OFFSET, witness);
        }

        ++x->transfers;           /* 此计数包括已经进入驱动的失败尝试。 */

#ifdef P4_SPI_DIAG
        /* 长静默后只取首个配对的两个样本，先保留寄存器和小段帧头，退出时统一打印。
         * 诊断入口才有采样记录，普通 HTTP 会话可以没有。 */
        struct sfile_diag *d = x->http ? x->http->diag : NULL;

        /* 只有先记录了慢等待、且两个样本槽尚未用尽才采集。 */
        struct sfile_diag_sample *sample = d && d->waited_us && d->count < 2 ? &d->samples[d->count] : NULL;

        /* 只有诊断采样选中这一槽时才读取额外的周期计数。 */
        uint32_t transfer_start          = 0;

        if(sample)                /* 有可用诊断样本位置时，保存传输前寄存器和发送帧并开始计时。 */
        {
            /* 在实际发时钟前读取主机寄存器现场。 */
            sfile_diag_regs(sample->regs);

            /* 保存传输前的 TX 帧头和命令，后续统一打印。 */
            memcpy(sample->tx, s_swap_tx, sizeof(sample->tx));

            /* 记录这份快照对应的线上命令。 */
            sample->command = s_swap_tx[2];

            /* 稍后用周期差计算传输微秒数。 */
            transfer_start  = k_cycle_get_32();
        }
#endif

        /* 阶段 3｜交换一个物理块。spi_acts_spi2_circular_transfer 用 s_swap_tx 发出本块，同时把 RX 环中刚完成的槽复制到 s_swap_rx。调用返回后才可读取应答或复用发送区；负值交给会话层关闭驱动。 */
#if P4_V217_QUIET_TRACE
        if(quiet_trial && x == &quiet_trial->sender) {
            unsigned int i = quiet_trial->events;
            if(i < ARRAY_SIZE(quiet_trial->event)) {
                quiet_trial->event[i].wait = x->half_pair ? 0 : quiet_trial->wait_us;
                quiet_trial->event[i].cmd = s_swap_tx[2];
                quiet_trial->event[i].half = x->half_pair;
                ++quiet_trial->events;
            }
            i = quiet_trial->samples;
            if((i == 0 && !x->half_pair && s_swap_tx[2] == SFILE_FINISH) || i == 1) {
                if(quiet_trial->corrupt && i == 0)
                    s_swap_tx[SFILE_PAIR_WITNESS_OFFSET] ^= 1u;
                spi2_quiet_sample = &quiet_trial->pair[i];
                ++quiet_trial->samples;
            }
        }
#endif
        ret = spi_acts_spi2_circular_transfer(x->dev, s_swap_tx, s_swap_rx);
#if P4_V217_QUIET_TRACE
        spi2_quiet_sample = NULL;
#endif

        /* 配对审计与恢复通知共用这一次应答 CRC 检查。 */
        bool check_reply = !ret && x->paired;
#ifdef P4_SPI_SOAK
        check_reply = check_reply || x->probe;
#endif
        bool reply_valid = check_reply && sfile_valid(s_swap_rx, SFILE_SLAVE);

#ifdef P4_SPI_WITNESS_TEST
        if(!ret && inject)        /* 只有注入帧确实传输成功才递增已注入帧数。 */
        {
            /* 只有驱动确实完成的注入传输才记入验证数量。 */
            ++x->witness_frames;
        }
#endif

#ifdef P4_SPI_SOAK

        /* 挂有压力测试探针时才检查并累计无效帧和恢复通知，普通交换跳过。 */
        if(x->probe)
        {
            /* 文件格式与上电历史图案块均失败才计作无效。 */
            bool invalid = !reply_valid && swap_block_check(s_swap_rx, 0x3cu);

            /* 诊断将格式有效且命令为恢复通知的回包另行标记。 */
            bool recovery = reply_valid && s_swap_rx[2] == SFILE_LINK_RECOVERY;

            if(invalid)           /* 应答同时不符合文件和交换块格式时计错；已配对还需重新对齐。 */
            {
                /* 独立累计既不是有效文件块也不是预装图案块的回复。 */
                ++x->probe->invalid;

                /* 离线诊断见到首个坏回复即记录。配对模式先发完另一槽，才进入有界恢复。 */
                if(x->paired)
                {
                    /* 等到信用对的完整边界再开始有界重同步。 */
                    x->resync_needed = true;
                }
            }

            /* 传输出错、应答无效或收到恢复通知，都让探针记录最早的异常现场。 */
            if(ret || invalid || recovery)
            {
                /* 先记录首错帧，后续控制交换不能覆盖这一现场。 */
                sfile_probe_fault(x, ret ? ret : -EBADMSG, true);
            }
        }
#endif

        /* 阶段 4｜识别对端重建通知。SFILE_LINK_RECOVERY 必须同时通过帧 CRC、零身份字段和
         * SFILE_RECOVERY_COOKIE 校验。命中时记下 resync_needed，让完整槽对发完后停止业务。 仅信
         * 任方向、CRC、命令、保留身份、长度和 cookie 全部匹配的恢复通知。
         */
        if(!ret && x->paired && reply_valid && s_swap_rx[2] == SFILE_LINK_RECOVERY &&
           !sfile_u32(s_swap_rx + 4) && !sfile_u32(s_swap_rx + 8) && !swap_u16(s_swap_rx + 12) &&
           swap_u16(s_swap_rx + 14) == 4 && sfile_u32(s_swap_rx + SFILE_HEADER) == SFILE_RECOVERY_COOKIE)
        {
#ifdef P4_SPI_WITNESS_TEST
            /* 两帧故障已注入、当前未注入且尚未执行 RESYNC 时收到通知，才算本次验证的见证。 */
            if(!inject && x->witness_frames == 2 && !x->resync_active)
            {
                /* 两个注入块已发送，且后续确实收到有效恢复通知。 */
                x->witness_notice = true;
            }
#endif

            /* 首次获知需要重同步才报告，后续相同通知沿用同一状态。 */
            if(!x->resync_needed)
            {
                shell_error(x->shell, "SPI RESYNC required tid=%u peer RX boundary reset", x->tid);
            }

            /* 重建通知没有原业务请求的可信确认，不能作为文件成功结果。 */
            x->resync_needed = true;
        }

        /* 成功完成配对物理交换却无法识别任一合法应答格式，计作协议无效应答。 */
        if(!ret && x->paired && !reply_valid && swap_block_check(s_swap_rx, 0x3cu))
        {
            /* 多次无效的配对应答累计到控制层的重同步阈值。 */
            ++x->invalid_replies;
            if(x->rx_audit)
            {
                struct sfile_rx_audit *a = x->rx_audit;
                ++a->invalid;
                if(!a->captured)
                {
                    a->captured = true;
                    a->frame = x->transfers; /* one-based physical exchange */
                    a->tid = x->tid;
                    a->tx_type = s_swap_tx[2];
                    a->tx_index = sfile_u32(s_swap_tx + 8);
                    a->half = x->half_pair; /* 0=first, 1=second in this pair */
                    a->length = swap_u16(s_swap_rx + 14);
                    a->received_crc = swap_u16(s_swap_rx + SFILE_CRC_OFFSET);
                    a->crc_available = a->length <= SFILE_DATA_BYTES;
                    if(a->crc_available)
                        a->calculated_crc = swap_crc(s_swap_rx, SFILE_HEADER + a->length);
                    memcpy(a->rx, s_swap_rx, sizeof(a->rx));
                }
                /* Finish the granted pair first. Recovery may restore the link,
                 * but must never turn this diagnostic request into PASS. */
                if(!x->resync_active) x->resync_needed = true;
            }
        }
#ifdef P4_SPI_DIAG
        if(sample)                /* 传输前已预留诊断样本时补写耗时及 RX 内容，样本数随之推进。 */
        {
            /* 结果回到任务时由周期差得到本块实际耗时。 */
            sample->transfer_us = k_cyc_to_us_floor32( k_cycle_get_32() - transfer_start);

            /* 保存实际收回的配对帧头，同之前的发送现场一起核对。 */
            memcpy(sample->rx, s_swap_rx, sizeof(sample->rx));
            ++d->count;           /* 完成收发快照才占用一个样本名额。 */
        }
#endif

        /* 阶段 5｜清理种子并推进槽位。传输完成后擦除请求中的种子副本。成功的物理块才能翻转 half_pair；底层错误锁存 link_failed，禁止继续使用失去同步的流水。 */
        if(s_swap_tx[2] == SFILE_START_HTTPS || s_swap_tx[2] == SFILE_START_HTTP)
        {
            /* TLS 种子在开始载荷中紧随四字节长度字段。 */
            volatile uint8_t *seed = s_swap_tx + SFILE_HEADER + 4;
            unsigned int i;

            /* 启动参数包含 TLS 种子，发送结束后逐字节擦除 TX 副本。 */
            for(i = 0; i < SFILE_HTTPS_SEED_BYTES; ++i)
            {
                seed[i] = 0;
            }
        }

        if(!ret && x->paired)     /* 配对交换成功才翻转单双槽；发生传输错误时保留出错位置。 */
        {
            /* 只有驱动成功返回才推进本地半槽状态。 */
            x->half_pair = !x->half_pair;
            if(!x->half_pair)     /* 翻转后回到第一槽位置代表第二槽已结束，此时才计作一整对。 */
            {
                ++x->pairs;       /* 第二槽结束后增加完整配对计数。 */
            }
        }
    }
#ifdef P4_SPI_SOAK
    if(ret)                       /* 交换返回错误时记录探针首错，供区别 READY 失败和帧内容异常。 */
    {
        /* 等待或驱动返回错误，没有已记录的当前有效帧时仅留寄存器。 */
        sfile_probe_fault(x, ret, false);
    }
#endif

    if(ret)                       /* READY 或硬件交换失败就锁存链路失效，调用者随后停止本轮事务。 */
    {
        x->link_failed = true;    /* 底层等待或驱动出错时锁住本次链路。 */
    }

    if(!ret && !x->half_pair && x->resync_needed &&
       !x->resync_active)         /* 只有完整配对且未在重同步中，才把本次业务转为坏帧错误。 */
    {
        return -EBADMSG;          /* 向控制层报告需重同步，业务请求不能被确认。 */
    }

    return ret;
}

/**
 * @brief           检查当前接收块是否完整回应指定的控制请求。
 * @param  x        [输入输出]当前会话的发送器、计数及链路状态。
 * @param  command  [输入]期待回显的命令。
 * @param  index    [输入]期待的块号或页偏移。
 * @param  request  [输入]等待确认的请求号。
 * @retval          true 全部匹配，false 表示无效、陈旧或与命令不符。
 * @note            QUERY 取回先前操作的回执。CRC16 正确的旧 ACK 仍须丢弃，只有 tid、index、request、回显命令和载荷格式均对应本次请求才接受。
 */
static bool sfile_ack_matches(const struct sfile_sender *x, uint8_t command, uint32_t index, uint16_t request)
{
    unsigned int len = swap_u16(s_swap_rx + 14);    /* len：解出本次回包宣告的实际载荷字节数。 */

    /* 普通 ACK 只有状态及位图；FINISH、分页和设备信息可按各自命令附加数据。 http_result：旧
     * FINISH 结果可附不超过 192 字节的响应内容。
     */
    bool http_result = (x->url || x->http) && command == SFILE_FINISH && len >= SFILE_HTTP_RESULT_HEAD &&
                       len <= SFILE_HTTP_RESULT_HEAD +
                                  SFILE_HTTP_RESPONSE_MAX;

    /* http_page：分页 ACK 必须含非空正文，且至多 400 字节。 */
    bool http_page =
        x->http && command == SFILE_HTTP_READ && len > SFILE_ACK_BYTES &&
        len <= SFILE_ACK_BYTES + SFILE_HTTP_PAGE_BYTES;

    /* info：设备信息命令的扩展必须恰为 20 字节。 */
    bool info = x->device_info && command == SFILE_DEVICE_INFO && len == SFILE_ACK_BYTES + SFILE_DEVICE_INFO_BYTES;

    /* 匹配业务身份并限制扩展载荷形状，最后检查回显命令与整帧校验。 最后验证 ACK 回显的命令及帧头、
     * 长度与 CRC。
     */
    /* 常规 ACK 沿用固定长度。仅 200 块组选用较长的缺块位图，且限于 GROUP_END 的 MISSING 回执。 */
    unsigned int base_len = SFILE_ACK_BYTES;
    if(x->http && x->http->group_blocks == SFILE_HTTP_GROUP_MAX &&
       command == SFILE_GROUP_END && s_swap_rx[SFILE_HEADER + 1] == SFILE_MISSING)
    {
        base_len = 2u + SFILE_HTTP_GROUP_BITMAP;
    }
    return s_swap_rx[2] == SFILE_ACK && sfile_u32(s_swap_rx + 4) == x->tid &&
           sfile_u32(s_swap_rx + 8) == index && swap_u16(s_swap_rx + 12) == request &&
           (len == base_len || http_result || http_page || info) && s_swap_rx[SFILE_HEADER] == command &&
           sfile_valid(s_swap_rx, SFILE_SLAVE);
}

/**
 * @brief           用三次单块事务把双方切入每次授权两块的模式。
 * @param  x        [输入输出]当前会话的发送器、计数及链路状态。
 * @param  command  [输入]触发切换的开始或设备信息命令。
 * @param  body     [输入]至少 len 字节的有效开始参数。
 * @param  len      [输入]参数字节数，不超过单块载荷上限。
 * @retval          0 切换成功，正数为从机状态，负数为传输或确认错误。
 * @note            首块是开始命令，后两块为 QUERY。第三次返回的 ACK 必须与本次请求一致。
 * @note            阶段 1 发送单块握手 → 2 核对模式应答 → 3 提交配对状态。
 * @note            从机须收到严格三次单块事务后才切换配对。最后的 ACK 身份不符即锁住链路。
 */
static int sfile_pair_begin(struct sfile_sender *x, uint8_t command, const uint8_t *body, unsigned int len)
{
    unsigned int i;               /* i 是握手帧序号，0 发送开始命令，1 和 2 用 QUERY 取延迟应答。 */

    /* request：三次单块共享同一控制请求号。 */
    uint16_t request = ++x->request;
    int ret;                      /* ret 保存逐帧交换或配对握手的结果，任一帧失败便停止切换模式。 */

    /* 阶段 1｜发送单块握手。开始命令后紧跟两次 QUERY，三笔均按单块授权等待对端就绪。 */
    memcpy(s_swap_tx + SFILE_HEADER, body, len);
    for(i = 0; i < 3; ++i)
    {
        /* 首次发开始命令，随后两次发空载荷 QUERY 取回延迟 ACK。 */
        sfile_frame(s_swap_tx, SFILE_MASTER, i ? SFILE_QUERY : command, x->tid, 0, request, i ? 0 : len);

        /* 每笔单块各自消耗一次 READY。 */
        ret = sfile_exchange(x);
        if(ret)                   /* 单块握手的任何一次交换失败都立即退出，不能进入配对传输。 */
        {
            return ret;
        }
    }

    /* 阶段 2｜核对模式应答。对端是否进入双块模式只以明确 ACK 为据，含糊结果不能继续。 */
    if(!sfile_ack_matches(x, command, 0, request))
    {
        x->link_failed = true;    /* 无法判定从机是否已切换，阻止当前链路继续。 */
        return -EBADMSG;
    }

    /* 取对端在 ACK 中给出的文件协议状态。 */
    ret = s_swap_rx[SFILE_HEADER + 1];

    /* 开始应答成功且调用者提供设备信息缓冲时才核对扩展长度并复制。 */
    if(!ret && x->device_info)
    {
        /* 设备信息成功时必须携带完整定长数据。 */
        if(swap_u16(s_swap_rx + 14) !=
           SFILE_ACK_BYTES + SFILE_DEVICE_INFO_BYTES)
        {
            return -EBADMSG;
        }

        /* 跳过回显命令、状态和位图，把设备信息复制出去。 */
        memcpy(x->device_info, s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES, SFILE_DEVICE_INFO_BYTES);
    }

    /* 阶段 3｜提交配对状态。仅在对端状态为零时标记本地会话已配对；其余状态按原值上交。 */
    if(!ret)
    {
        /* 对端确认后才同时提交跨命令模式和本次发送器状态。 */
        sfile_pair_mode = x->paired = true;
    }

    return ret;                   /* 成功为零，正值保留从机拒绝或错误的状态。 */
}

/**
 * @brief           发送一个控制命令，在同一操作期限内轮询匹配 ACK。
 * @param  x        [输入输出]当前会话的发送器、计数及链路状态。
 * @param  command  [输入]需要完成的控制命令。
 * @param  index    [输入]该命令的组首块号、页偏移或零。
 * @param  body     [输入]有效控制参数，len 为零时可为 NULL。
 * @param  len      [输入]参数字节数，不超过 480。
 * @retval          0 成功，正数为从机状态，负值为超时、帧错误或底层失败。
 * @note            进入验证后只发 QUERY，配对边界完整才接受 ACK；FINISH 最长 120 s，组交付采用相应时限。
 * @note            由开始握手、组尾确认、HTTP 元数据和结果查询等路径复用。依据 A：sfile_frame、sfile_ack_matches、SFILE_ACK_BYTES。
 * @note            阶段 1 分配请求标识 → 2 共享控制截止时间 → 3 核验槽对和回复 → 4 接收终态或继续查询
 *                  → 5 结束超时控制。
 */
static int sfile_control(struct sfile_sender *x, uint8_t command, uint32_t index, const uint8_t *body,
                         unsigned int len)
{
    uint32_t start = k_uptime_get_32();    /* start：后续所有 QUERY 共用此控制操作的毫秒起点。 */

    /* delivery_group：交付命令的 GROUP_END 可能等待网络或消费者处理。 */
    bool delivery_group = x->delivery_command && command == SFILE_GROUP_END;

    /* timeout：普通控制 2 s，普通交付组 20 s，网络组 35 s，结束 120 s。 */
    uint32_t timeout =
        command == SFILE_FINISH
            ? 120000u
            : (delivery_group ? ((x->url || x->http) ? 35000u : 20000u)
                              : 2000u);
    uint16_t request;                      /* request：保存本次请求号，轮询期间保持不变。 */
    unsigned int i = 0;                    /* i：自本次请求起累计尝试次数，用于安排命令与 QUERY。 */

    /* verifying：收到 BUSY 之前可有限重发命令，之后转为只读查询。 */
    bool verifying = false;
#if P4_R14_DIAG
    struct p4_wait_log *d = delivery_group && x->wait_log && x->wait_log->active ? x->wait_log : NULL;
#endif

    /* 阶段 1｜分配请求标识。跳过零请求号，在同一 tid、index 和 request 下发送命令及后续 QUERY，避免把先前请求的 ACK 当作当前结果。 */
    if(++x->request == 0)
    {
        ++x->request;
    }

    request = x->request;                  /* 针对同一轮控制保持同一请求号。 */
    do
    {
        /* 未确认时每四次尝试发送一次原命令，其余用 QUERY 推进流水。 */
        bool send_command = !verifying && (i++ % 4u == 0);
        int ret;

        /* 仅在本轮发送原命令且确有载荷时复制正文，QUERY 不携带前一个命令的数据。 */
        if(send_command && len)
        {
            /* 只有发原命令且存在参数时才拷入有效载荷。 */
            memcpy(s_swap_tx + SFILE_HEADER, body, len);
        }

        /* 控制数据只随原命令发送；QUERY 的有效载荷为零。 */
        sfile_frame(s_swap_tx, SFILE_MASTER,
                    send_command ? command : SFILE_QUERY,
                    x->tid, index, request, send_command ? len : 0);

        /* 阶段 2｜共享控制截止时间。交付组尾或 HTTP FINISH 可能仍在处理网络请求，后续 READY 等待只用本次操作的剩余时间；一个慢查询不能无限延长期限。 */
        if((x->url || x->http
#ifdef P4_SPI_SOAK
            || (x->probe && x->probe->quiet)
#endif
                ) &&
           (delivery_group || command == SFILE_FINISH) && i > 1u)
        {
            /* 计算从本次控制开始已经消耗的总毫秒。 */
            uint32_t elapsed = (uint32_t)(k_uptime_get_32() - start);

            /* 整个控制操作共用截止时间，本轮分配剩余 READY 毫秒数。 */
            x->ready_timeout_ms = elapsed < timeout ? timeout - elapsed : 1u;
        }

        ret = sfile_exchange(x);           /* 一次收发同时送出控制或查询、读取此前流水回复。 */

        /* 阶段 3｜核验槽对和回复。配对边界上连续积累四块无效回复会要求重同步。本次硬件错误直接传回会话层，已损坏的接收块不能再解释为线协议状态。
         * 在完整配对边界处理累计四个无效回包，避免仅发送半对就停止。 */
        if(!ret && x->paired && !x->half_pair && x->invalid_replies >= 4u)
        {
            x->resync_needed = true;       /* 四次无效应答触发有界恢复，当前操作先失败。 */
            shell_error(x->shell, "SPI RESYNC required tid=%u invalid=%u rx=%08x/%08x", x->tid,
                        x->invalid_replies, sfile_u32(s_swap_rx), sfile_u32(s_swap_rx + 4));
            return -EBADMSG;               /* 报告应答无法作为有效业务确认。 */
        }

        x->ready_timeout_ms = 0;           /* 清除临时预算，以免影响下一种控制操作。 */

        /* 交换本身失败就保留错误返回，不能将当前接收缓冲解释为有效应答。 */
        if(ret)
        {
            return ret;
        }

        /* 阶段 4｜接收终态或继续查询。sfile_ack_matches 校验方向、类型和请求身份。设备信息与 HTTP 结果还要核对附加长度；交付组尾或 FINISH 的 BUSY 继续查询，越界字段返回 -EBADMSG。 */
        if(!x->half_pair && sfile_ack_matches(x, command, index, request))
        {
            /* ACK 载荷前两个字节为回显命令和结果，从第二字节取状态。 */
            ret = s_swap_rx[SFILE_HEADER + 1];
#if P4_R14_DIAG
            if(ret == P4PP_RX_ACCEPTED)
            {
                const uint32_t blocks = (x->size + SFILE_DATA_BYTES - 1u) / SFILE_DATA_BYTES;
                if(!(x->pp_flags & P4PP_ON) || command != SFILE_GROUP_END || index + SFILE_GROUP >= blocks)
                    return -EBADMSG;
                ret = SFILE_OK;
            }
#endif
            
            #if P4_FILE10_PUT && !defined(CONFIG_P4_W52_TRIM)
            if(x->file10_test == P4_FILE10_DROP_ACK && !x->file10_test_fired &&
               command == SFILE_GROUP_END && ret == SFILE_OK)
            {
                /* 只丢弃一个已校验的成功 ACK。接下来向同一请求号发 QUERY。 */
                x->file10_test_fired = true;
                verifying = true;
                shell_print(x->shell, "P4B1 ACK_DROP tid=%u first=%u req=%u", x->tid, index, request);
                continue;
            }
            if(x->file10_test == P4_FILE10_DROP_ACK && x->file10_test_fired &&
               command == SFILE_GROUP_END && !index && ret == SFILE_OK)
                shell_print(x->shell, "P4B1 ACK_QUERY_OK tid=%u first=%u req=%u", x->tid, index, request);
            #endif

            /* 对 FINISH 或交付组的 BUSY 继续查询，其他状态直接处理。 */
            if(ret != SFILE_BUSY || (command != SFILE_FINISH && !delivery_group))
            {
                /* 再按具体控制请求检查精确长度。 */
                unsigned int len = swap_u16(s_swap_rx + 14);

                /* 成功的 DEVICE_INFO 应答且调用者提供目的缓冲时才复制标识字段。 */
                if(!ret && x->device_info && command == SFILE_DEVICE_INFO)
                {
                    /* 应答长度须恰为基础 ACK 加设备信息，否则报告坏消息并跳过复制。 */
                    if(len != SFILE_ACK_BYTES + SFILE_DEVICE_INFO_BYTES)
                    {
                        /* 成功的设备信息回包必须完整，普通 ACK 长度不够。 */
                        return -EBADMSG;
                    }

                    /* 把设备查询附加区复制到上层持有的输出区。 */
                    memcpy(x->device_info, s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES, SFILE_DEVICE_INFO_BYTES);
                }

                /* 通用 HTTP 的 FINISH 返回成功或 HTTP 失败时均含可读取结果，
                 * 其余状态按原错误处理。
                 */
                if(x->http && command == SFILE_FINISH && (ret == SFILE_OK || ret == SFILE_HTTP_FAILED))
                {
                    /* 通用 HTTP 的 FINISH 结果携带状态码和响应总字节数。 */
                    if(len != SFILE_HTTP_RESULT_HEAD + 2u)
                    {
                        return -EBADMSG;
                    }

                    /* 解析从机报告的 16 位 HTTP 返回码。 */
                    x->http->http_code = swap_u16(s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES);

                    /* 提取响应总长以安排后面的 HTTP_READ 分页。 */
                    x->http->response_size = swap_u16(s_swap_rx + SFILE_HEADER + SFILE_HTTP_RESULT_HEAD);

                    /* 响应越过本地最大容量，或协议报成功而 HTTP 状态并非 2xx，
                     * 都按无效应答退出。
                     * 同时限制可分页的总长度，并要求协议成功时 HTTP 也为 2xx。 */
                    if(x->http->response_size >
                           SFILE_HTTP_BODY_MAX ||
                       (ret == SFILE_OK && (x->http->http_code < 200 || x->http->http_code >= 300)))
                    {
                        /* 声称成功的 HTTP 状态或响应长度不可信，终止任务。 */
                        return -EBADMSG;
                    }
                }

                /* 直接 URL 上传在 FINISH 时解析服务端响应摘要，其他控制请求跳过。 */
                if(x->url && command == SFILE_FINISH)
                {
                    /* 在内联内容不足以提取 HTTP 状态时保留零。 */
                    unsigned int code = 0;

                    /* 长度足够容纳响应头才读取 HTTP 码及其后正文，防止越界。 */
                    if(len >= SFILE_HTTP_RESULT_HEAD)
                    {
                        /* 旧版内联响应紧跟 ACK 基本字段和 HTTP 状态。 */
                        uint8_t *body = s_swap_rx + SFILE_HEADER + SFILE_HTTP_RESULT_HEAD;

                        /* 有效显示字节数不含结果头，j 为清理显示字符的索引。 */
                        unsigned int n = len - SFILE_HTTP_RESULT_HEAD, j;

                        /* 从内联响应头读取 HTTP 状态。 */
                        code = swap_u16(s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES);

                        /* 旧 URL 入口只为串口展示作可打印转换，通用分页另走无损路径。 */
                        for(j = 0; j < n; ++j)
                        {
                            /* 诊断输出只保留可打印 ASCII，控制字符和扩展字节替换为空格。 */
                            if(body[j] < 32 || body[j] > 126)
                            {
                                body[j] = ' ';
                            }
                        }                  /* 将不可打印字节变成空格供这条旧日志显示。 */
                        body[n] = 0;       /* 在合法载荷边界内为 Shell 字符串补终止符。 */
                        shell_print(x->shell, "SPI HTTPS tid=%u http=%u response=%s", x->tid, code,
                                    (const char *)body);
                    }

                    /* 对端宣告 SFILE_OK 却未给出 2xx HTTP 状态时，两层结果相矛盾，报告坏消息。 */
                    if(ret == SFILE_OK && (code < 200 || code >= 300))
                    {
                        /* 协议报成功却没有 2xx 时，不接受它作为交付成功。 */
                        return -EBADMSG;
                    }
                }

                /* 除需要继续查询的 BUSY 外，将明确的从机结果交还上层。 */
                return ret;
            }

            /* 组交付的忙回应才计入 group_busy，用来量化消费者带来的背压。 */
            if(delivery_group)
            {
                ++x->group_busy;           /* 组消费者仍在处理，记一次忙响应。 */
            }

            /* 此后仅发 QUERY 读取进度，避免重复执行原命令。 */
#if P4_R14_DIAG
            /* Only a matched BUSY on the complete pair reaches here.
             * verifying is local to this request and stays set across stale replies. */
            bool first_busy = !verifying;
            verifying = true;
            if(d)
            {
                if(d->active->busy == UINT16_MAX)
                    d->overflow = true;
                else
                    ++d->active->busy;
                if(first_busy)
                {
                    d->start = k_cycle_get_32();
                    d->start_valid = d->query_pending = true;
                    if(d->active == &d->repair)
                        ++d->repair_first;
                    if(d->candidate && d->eligible)
                    {
                        ++d->active->skipped;
                        continue; /* still tests the original do/while deadline */
                    }
                }
            }
        }
#else
#if P4_READER
            /* Only the first matched BUSY may skip one backoff. */
            if(delivery_group && !verifying && x->first_ready && !x->half_pair)
            {
#ifdef CONFIG_P4_W52_TRIM
                ++x->first_ready_skips;
#endif
                verifying = true;
                continue;
            }
#endif
            verifying = true;
        }
#endif

        /* 组交付或网络 FINISH 在等待结果且位于完整配对边界时让出 20 ms，半对中途不休眠。 */
        if((delivery_group || ((x->url || x->http) && command == SFILE_FINISH)) && verifying && !x->half_pair)
        {
#if P4_R14_DIAG
            uint32_t before = d ? k_cycle_get_32() : 0u;
            k_msleep(20);
            if(d)
                p4_wait_add(d, &d->active->sleep_us, k_cyc_to_us_floor32(k_cycle_get_32() - before));
#else
            k_msleep(20);                  /* 在配对边界让线程短暂休眠，避免持续空轮询。 */
#endif
        }
    }
    while(x->half_pair ||

          /* 总时限到期时若仅发了一半，仍要按协议填完该对。 */
          (uint32_t)(k_uptime_get_32() - start) < timeout);

    /* 阶段 5｜结束超时控制。整对发完仍未得到终态时返回 -ETIMEDOUT。是否适合发送 ABORT、关闭驱动由 sfile_run_context 根据提交状态决定。 */
    return -ETIMEDOUT;                     /* 控制操作到期且配对已完整，报告等待超时。 */
}

/**
 * @brief     在已排空的配对边界执行一次协议级重同步。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 验证双槽成功，-EPERM 为状态不允许，-EBADMSG 为复查错，其余为底层错误。
 * @note      先发 RESYNC/QUERY，再发两次 QUERY 核对两个新鲜 ACK 和 cookie；当前业务仍按失败结算。
 * @note      由 sfile_run_context 在完整槽对边界调用。依据 A：SFILE_LINK_RESYNC、SFILE_RESYNC_COOKIE。
 * @note      阶段 1 校验可恢复边界 → 2 发送重置请求 → 3 核对两个新应答 → 4 恢复后续传输资格。
 * @note      仅在完整配对边界重建一次。发送重置对时可遇到旧应答；下一对两个槽都须返回本次匹配的 CRC 有效 ACK。恢复后当前操作仍失败。
 */
static int sfile_resync(struct sfile_sender *x)
{
    unsigned int i;                 /* i 标记当前同步槽，逐份检查 RESYNC 的两份回应。 */

    /* request 是本次 RESYNC 的请求号，两槽应答须与同一次请求对应。 */
    uint16_t request;

    /* ret 保存各次物理交换结果，invalid 独立锁存两槽任一确认错误，避免后一个覆盖前一个。 */
    int ret, invalid = 0;

    /* 阶段 1｜校验可恢复边界。已配对、槽对完整、无底层硬故障才可发 SFILE_LINK_RESYNC；否则返回 -EPERM，由会话层关停硬件。 */
    if(!x->paired || x->half_pair || x->link_failed)
    {
        return -EPERM;
    }
#ifdef P4_SPI_SOAK
    if(x->probe)                    /* 有压力测试探针才累计一次恢复尝试，无论最后是否确认成功。 */
    {
        ++x->probe->recoveries;     /* 仅有离线现场时累加实际进入恢复的次数。 */
    }
#endif

    /* 标记正在恢复，使内部交换不会再次进入普通失败流程。 */
    x->resync_active = true;

    if(++x->request == 0)           /* 递增请求号若回绕为零就再前进一次，避免用保留值确认重同步。 */
    {
        ++x->request;               /* 为新恢复握手选择非零请求号，排除之前的确认回复。 */
    }

    request = x->request;           /* 两次重置发送和两次复核使用同一请求。 */
    shell_print(x->shell, "SPI RESYNC begin tid=%u request=%u", x->tid, request);

    /* 为对端停机重装及重发授权预留有限时限。 */
    x->ready_timeout_ms = 35000u;

    /* 阶段 2｜发送重置请求。用新请求号和 SFILE_RESYNC_COOKIE 发一次重置及一次 QUERY，占满两个槽；交换失败立即退出，不能继续猜测槽序。
     * 按同一授权填满两个原槽，暂不以这两份迟到回复判定恢复。 */
    for(i = 0; i < 2; ++i)
    {
        /* 命令块的有效载荷携带明确重同步标记。 */
        sfile_put32(s_swap_tx + SFILE_HEADER, SFILE_RESYNC_COOKIE);

        /* 先 RESYNC 后 QUERY 填满原授权对，此对可能仍读到旧响应。 */
        sfile_frame(s_swap_tx, SFILE_MASTER,
                    i ? SFILE_QUERY
                      : SFILE_LINK_RESYNC,
                    x->tid, 0, request, i ? 0 : 4);
        ret = sfile_exchange(x);    /* 交换一块，保留本次物理等待和 DMA 的错误。 */

        /* 发送 RESYNC 或对应配对帧出错就通知调用者，不能继续收集两份确认。 */
        if(ret)
        {
            return ret;
        }
    }

    /* 阶段 3｜核对两个新应答。下一份 READY 授权的两槽都必须带本次 tid、请求号和 cookie。任一内容不符，即使另一槽正确也不能解除故障。 */
    for(i = 0; i < 2; ++i)          /* 接下来两个槽均应携带从机重建后的新确认。 */
    {
        /* 用同一请求号发空载荷查询，取回每个已预装 ACK。 */
        sfile_frame(s_swap_tx, SFILE_MASTER, SFILE_QUERY, x->tid, 0, request, 0);
        ret = sfile_exchange(x);    /* 读取本槽并推进配对边界。 */
        if(ret)                     /* 读取恢复确认时传输失败立即退出，此次 RESYNC 不作成功记录。 */
        {
            return ret;
        }

        /* 下一授权上的两个槽都必须是匹配重置请求的新 ACK，逐项核对身份及 cookie。 */
        if(!sfile_valid(s_swap_rx, SFILE_SLAVE) || s_swap_rx[2] != SFILE_ACK ||
           sfile_u32(s_swap_rx + 4) != x->tid || sfile_u32(s_swap_rx + 8) ||
           swap_u16(s_swap_rx + 12) != request || swap_u16(s_swap_rx + 14) != SFILE_ACK_BYTES + 4u ||
           s_swap_rx[SFILE_HEADER] != SFILE_LINK_RESYNC || s_swap_rx[SFILE_HEADER + 1] ||
           sfile_u32(s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES) != SFILE_RESYNC_COOKIE)
        {
            invalid = 1;            /* 记下本槽不合格，但把当前授权对的另一槽也完成。 */
        }
    }

    /* 阶段 4｜恢复后续传输资格。清除本次延长的等待预算；坏应答返回 -EBADMSG。两槽均有效时清除恢复标志，当前业务仍由上层决定重试。 */
    x->ready_timeout_ms = 0;        /* 恢复结束后恢复普通文件 READY 缺省时限。 */

    /* 两份确认中任意一份校验失败都报告 -EBADMSG，由上层决定隔离会话。 */
    if(invalid)
    {
        return -EBADMSG;
    }
#ifdef P4_SPI_SOAK
    if(x->probe)                    /* 有探针且两槽确认均已通过才登记一次成功恢复。 */
    {
        ++x->probe->recovered;      /* 两个新确认都通过才增加成功恢复数。 */
    }
#endif

    /* 两个槽都确认后清空无效回包累计数，避免旧故障立即触发下一轮恢复。 */
    x->invalid_replies = 0;

    /* 两槽均确认后才撤销重同步标记，原业务结果由外层保留。 */
    x->resync_needed = x->resync_active = false;
    shell_print(x->shell, "SPI RESYNC PASS tid=%u; retry same file ID", x->tid);
    return 0;                       /* 这表示链路可供下个任务使用。 */
}

#ifdef SPI_LINK_BOOT_SYNC
    static bool sfile_boot_hard_fault;    /* 驱动关闭失败锁存为硬故障，之后启动探测也不再发时钟。 */

/**
 * @brief                用三次单块传输验证从机的启动通知和本次挑战应答。
 * @param  x             [输入输出]当前会话的发送器、计数及链路状态。
 * @param  failed_frame  [输出]当前正在尝试的帧号，1～3，供失败分类。
 * @retval               0 握手及最终 READY 成功，-EBADMSG 为通知或应答错误，其余为底层错误。
 * @note                 前两次返回须为有效启动通知，第三次须回显本次事务、请求、挑战及 cookie。
 * @note                 由 sfile_boot_sync 调用。依据 A：SFILE_BOOT_COOKIE、SFILE_LINK_BOOT、s_ready_expected。
 * @note                 阶段 1 建立启动挑战 → 2 核验启动流水 → 3 启用配对模式。
 * @note                 启动阶段先用三个单块：前两次读出启动通知，第三次读出携带此次挑战的 ACK。全部验证再进入配对，期间不触发业务。
 */
static int sfile_boot_attempt(struct sfile_sender *x, unsigned int *failed_frame)
{
    /* 阶段 1｜建立启动挑战。强制用未配对状态从高电平起步，取非零挑战值和新请求号。启动 ACK 必须
     * 原样返回它们，旧回复不能授权新会话。每次握手生成与当下周期相关的非零挑战，区分陈旧 ACK。
     * challenge 把启动时周期值的最低位置一以保证非零，回包必须回显才能排除旧应答。
     */
    uint32_t challenge = k_cycle_get_32() | 1u;
    unsigned int i;               /* i 为三帧启动握手序号，用于报出失败发生在哪一帧。 */

    /* request：三笔启动操作共享一次请求号，防止应答串到上次尝试。 */
    uint16_t request = ++x->request;
    int ret;                      /* ret 保存单块交换或应答校验产生的故障，交给启动重试逻辑。 */

    /* 启动阶段先回到单块授权，暂不宣布双方配对。 */
    x->paired        = x->half_pair = false;
    s_ready_expected = 1u;        /* 按启动信标的高电平开始观察 READY。 */
    s_ready_faulted  = false;     /* 暂时允许本次探测，后续失败由收尾重新锁定。 */
    shell_print(x->shell, "SPI BOOT SYNC begin tid=%u", x->tid);

    /* 阶段 2｜核验启动流水。先发 SFILE_LINK_BOOT 再发两次 QUERY。前两块必须是预装的启动通知，第三块才携带本次 ACK；各块先验 CRC，失败帧次留给 sfile_boot_sync 判别。 */
    for(i = 0; i < 3u; ++i)
    {
        /* 向上报告当前帧号，只有前两帧有特定恢复机会。 */
        *failed_frame = i + 1u;
        /* 启动标记位于第一个命令块的有效负载。 */
        sfile_put32(s_swap_tx + SFILE_HEADER, SFILE_BOOT_COOKIE);

        /* 第一块带启动 cookie，后两块以同一身份轮询。 */
        sfile_frame(s_swap_tx, SFILE_MASTER,
                    i ? SFILE_QUERY : SFILE_LINK_BOOT,
                    x->tid, challenge, request, i ? 0 : 4);

        /* 单块模式下每次交换都需要一份独立 READY 许可。 */
        ret = sfile_exchange(x);
        if(ret)                   /* 启动握手帧交换失败时保留底层错误，交给同步入口判断是否重试。 */
        {
            /* 未能可靠完成实际收发时，调用方按硬件状态决定停机。 */
            return ret;
        }

        /* 回复未通过从机帧格式校验就拒绝该握手，不继续解码字段。 */
        if(!sfile_valid(s_swap_rx, SFILE_SLAVE))
        {
            return -EBADMSG;
        }

        if(i < 2u)                /* 前两帧只接受启动信标；第三帧才有机会收到本次挑战的应答。 */
        {
            /* 前两块是从机预装的启动通知，身份字段应为零，且带约定的版本标记。 */
            if(s_swap_rx[2] != SFILE_LINK_BOOT || sfile_u32(s_swap_rx + 4) || sfile_u32(s_swap_rx + 8) ||
               swap_u16(s_swap_rx + 12) || swap_u16(s_swap_rx + 14) != 4u ||
               sfile_u32(s_swap_rx + SFILE_HEADER) != SFILE_BOOT_COOKIE)
            {
                /* 旧数据或错误 cookie 都不能当作上电预填通知。 */
                return -EBADMSG;
            }

            /* 第三块必须是针对当前传输号、挑战及请求号的 ACK。 */
        }
        else if(s_swap_rx[2] != SFILE_ACK || sfile_u32(s_swap_rx + 4) != x->tid ||
                sfile_u32(s_swap_rx + 8) != challenge || swap_u16(s_swap_rx + 12) != request ||
                swap_u16(s_swap_rx + 14) != SFILE_ACK_BYTES + 4u ||
                s_swap_rx[SFILE_HEADER] != SFILE_LINK_BOOT || s_swap_rx[SFILE_HEADER + 1] ||
                sfile_u32(s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES) != SFILE_BOOT_COOKIE)
        {
            /* 末帧必须是 ACK，匹配本次事务号、挑战值和请求号，长度与命令回显符合启动约定， 状态
             * 为成功且 cookie 正确；否则拒绝配对。 第三块不匹配时从机可能已经配对，外层不会盲目
             * 再试。
             */
            return -EBADMSG;
        }
    }

    /* 阶段 3｜启用配对模式。最后一次 READY 证明从机已经重新装载，才置位 sfile_pair_mode。超时原样传回，不能提前以双块节拍发送。 */
    ret = sfile_wait_ready(x);    /* 等待从机完成第三块并重新准备接收。 */
    if(ret)                       /* 末帧后的 READY 未到就返回错误，不宣布启动同步完成。 */
    {
        return ret;
    }

    /* 最终重新就绪也得到确认后，提交双方配对模式。 */
    sfile_pair_mode = x->paired = true;
    shell_print(x->shell, "SPI BOOT SYNC PASS tid=%u", x->tid);
    return 0;                     /* 首次或再次完整握手的结果由调用者判别。 */
}

/**
 * @brief     执行启动握手，在可判定的早期帧错误后有限恢复。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 首次成功，1 重握手成功但当前业务仍失败，负数为不可恢复错误。
 * @note      只接受前两帧的校验错误进入重试；静默 2200 ms 并重新观察启动信标后才允许再次发时钟。
 * @note      阶段 1 筛选可重试故障 → 2 等待启动信标 → 3 更换挑战重试 → 4 终止旧业务。
 * @note      对端可在启动前两阶段超时后于稳定空闲且 DMA 已停止时重新装载。等待新的启动信标后才允许再试；第三块出错时双方可能已经切换配对，不做猜测性重试。
 */
static int sfile_boot_sync(struct sfile_sender *x)
{
    unsigned int failed_frame = 0;    /* failed_frame：记录出错的是三个启动阶段中的哪一帧。 */

    /* ret：首先取得一次完整尝试的实际返回和帧号。 */
    int ret                   = sfile_boot_attempt(x, &failed_frame);

    /* 阶段 1｜筛选可重试故障。硬件错误或第三块失败时不重试，排除对端已切换模式的歧义。 */
    if(ret != -EBADMSG || x->link_failed || failed_frame > 2u)
    {
        return ret;
    }

    shell_error(x->shell, "SPI BOOT RECOVER wait frame=%u ret=%d; no clocks for 2200 ms", failed_frame, ret);

#ifdef P4_SPI_SOAK
    if(x->probe)                      /* 若挂接了探针，在等待重新发出的启动信标之前登记恢复尝试。 */
    {
        ++x->probe->recoveries;       /* 仅在允许重握手时累计恢复尝试。 */
    }
#endif

    /* 阶段 2｜等待启动信标。中止早期握手后先等待对端回到启动状态；观察到新的信标才从第一个槽重新验证。 */
    k_msleep(2200);
    ret = swap_ready_boot_probe();    /* 重新看到完整启动信标才有下一次发时钟的依据。 */

    /* 只有返回 1 才表示探测到新信标；底层负错原样返回，其他结果按坏消息处理。 */
    if(ret != 1)
    {
        shell_error(x->shell, "SPI BOOT RECOVER FAIL no fresh beacon ret=%d", ret);

        /* 未看到新信标时保留 GPIO 错误或返回坏帧。 */
        return ret < 0 ? ret : -EBADMSG;
    }

    /* 阶段 3｜更换挑战重试。第二次尝试更换挑战及请求号，仍逐帧核对两个通知和最终 ACK。 再次完整
     * 执行三块握手，而非移位或就地修正坏帧。
     */
    ret = sfile_boot_attempt(x, &failed_frame);
    if(ret)                           /* 重新握手也失败时报告失败帧，不再循环重试。 */
    {
        shell_error(x->shell, "SPI BOOT RECOVER FAIL retry frame=%u ret=%d", failed_frame, ret);
        return ret;                   /* 第二次失败直接结束，禁止无界反复试时钟。 */
    }
#ifdef P4_SPI_SOAK
    if(x->probe)                      /* 挂有探针且重试握手已通过才累计成功恢复次数。 */
    {
        ++x->probe->recovered;        /* 已看到新信标且严格握手成功才记录恢复成功。 */
    }
#endif

    shell_print(x->shell, "SPI BOOT RECOVER PASS; current task FAIL, retry same file ID");

    /* 阶段 4｜终止旧业务。用特殊成功值告知上层链路已恢复，但原任务必须结束。 */
    return 1;
}
#endif

/**
 * @brief     若只发了一半配对，则补一块 IDLE 结束这一对。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 已处于完整边界或补齐成功，负值表示交换失败。
 */
static int sfile_end_pair(struct sfile_sender *x)
{
    /* 在组确认或补传后保持两端 DMA 槽位一致。 */
    if(!x->half_pair)
    {
        return 0;    /* 当前恰好在配对边界时无需补块。 */
    }

    /* 用 IDLE 占用第二槽，保持双方对下一授权的认识相同。 */
    sfile_frame(s_swap_tx, SFILE_MASTER, SFILE_IDLE, x->tid, 0, 0, 0);

    /* 使用正常交换路径补第二槽，包括见证字、CRC 和故障检查。 */
    return sfile_exchange(x);
}

/**
 * @brief           按块号和块内偏移生成可重现的测试正文。
 * @param  context  [输入]此生成器不使用数据源，可为 NULL。
 * @param  index    [输入]零基数据块号。
 * @param  data     [输出]至少 len 字节的缓存。
 * @param  len      [输入]该块的实际字节数。
 * @param  repair   [输入]补发标志，此生成器忽略。
 * @retval          0 生成完毕。
 */
static int sfile_read_generated(void *context, uint32_t index, uint8_t *data, unsigned int len, bool repair)
{

    unsigned int i;    /* i：同一块首发和补发生成相同字节，无需保存完整文件。 */

    (void)context;     /* 生成数据完全由索引决定，不需要源句柄。 */
    (void)repair;      /* 补传时按相同规则重建图案。 */
    for(i = 0; i < len; ++i)
    {
        /* 图案仅依赖块号与块内偏移，重发可精确重建。 */
        data[i] = (uint8_t)(index ^ (index >> 8) ^ (i * 29u));
    }
    return 0;          /* 已按请求填满本块。 */
}

#ifdef SPI_LINK_FILE_BATCH
/* The low byte of i * 29 repeats every 256 bytes. Each word contains
 * four consecutive bytes in wire order on the little-endian ATS3085E. */
#define SFILE10_PATTERN_WORDS 64u

static void sfile10_init_pattern(uint32_t pattern[SFILE10_PATTERN_WORDS])
{
    for(unsigned int i = 0; i < SFILE10_PATTERN_WORDS; ++i)
    {
        unsigned int first = i * 4u;
        pattern[i] = (uint32_t)(uint8_t)(first * 29u) |
                     ((uint32_t)(uint8_t)((first + 1u) * 29u) << 8) |
                     ((uint32_t)(uint8_t)((first + 2u) * 29u) << 16) |
                     ((uint32_t)(uint8_t)((first + 3u) * 29u) << 24);
    }
}

static int sfile10_read_generated(void *context, uint32_t index, uint8_t *data,
                                  unsigned int len, bool repair)
{
    if(((uintptr_t)data & 3u) != 0u)
    {
        return sfile_read_generated(NULL, index, data, len, repair);
    }

    typedef uint32_t sfile10_word __attribute__((__may_alias__));
    const uint32_t *pattern = context;
    sfile10_word *out = (sfile10_word *)data;
    uint32_t seed = (uint8_t)(index ^ (index >> 8));
    uint32_t mask = seed * 0x01010101u;
    unsigned int words = len / 4u;
    unsigned int i = 0;

    for(; i + 4u <= words; i += 4u)
    {
        const uint32_t *p = pattern + (i % SFILE10_PATTERN_WORDS);
        out[i] = p[0] ^ mask;
        out[i + 1u] = p[1] ^ mask;
        out[i + 2u] = p[2] ^ mask;
        out[i + 3u] = p[3] ^ mask;
    }
    for(; i < words; ++i) out[i] = pattern[i % SFILE10_PATTERN_WORDS] ^ mask;
    for(i = words * 4u; i < len; ++i) data[i] = (uint8_t)(seed ^ (i * 29u));
    return 0;
}
#endif

struct sfile_file_source {
    struct fs_file_t file;        /* 只读文件系统句柄。 */
    uint32_t offset, position;    /* 源窗口基址与当前文件游标的绝对字节位置。 */
};

/**
 * @brief           按相对块号读出源文件范围的一块数据。
 * @param  context  [输入输出]含已打开文件、起始偏移和游标的 sfile_file_source。
 * @param  index    [输入]范围内的零基块号。
 * @param  data     [输出]至少 len 个字节。
 * @param  len      [输入]请求字节数。
 * @param  repair   [输入]补发标志，定位由实际偏移决定。
 * @retval          0 足量读出，-EIO 为定位失败或短读。
 */
static int sfile_read_file(void *context, uint32_t index, uint8_t *data, unsigned int len, bool repair)
{
    /* 顺序发送沿用文件位置，补发或跳块时按源起点重新定位。 */
    struct sfile_file_source *source = context;    /* source：取得源文件句柄以及迄今记录的游标。 */

    /* start：将协议块索引映射为本地文件绝对位置。 */
    uint32_t start                   = source->offset + index * SFILE_DATA_BYTES;

    /* 是否需要重定位取决于当前位置，不依赖 repair 布尔值。 */
    (void)repair;

    /* 顺序读取无需反复定位，回补早先的块才需要回退。 */
    if(source->position != start &&
       fs_seek(&source->file, start, FS_SEEK_SET))
    {
        return -EIO;                               /* 文件系统无法定位到块的绝对偏移。 */
    }

    /* 实际读取量不等于请求长度，含文件错误和短读，均拒绝发送不完整的块。 */
    if(fs_read(&source->file, data, len) != (ssize_t)len)
    {
        return -EIO;
    }

    source->position = start + len;                /* 用实际完整读出的字节数推进游标。 */
    return 0;                                      /* 缓冲中的字节可交给组帧逻辑。 */
}

struct sfile_data_timing {
    uint64_t source_us, checksum_us;
};

/**
 * @brief          从数据源读取载荷并封装一个 DATA，可注入首次 CRC 错误。
 * @param  x       [输入输出]当前发送状态及校验计数。
 * @param  frame   [输出]512 字节发送帧。
 * @param  index   [输入]当前正文内的零基块号。
 * @param  repair  [输入]true 表示位图要求重发。
 * @param  timing  [输入输出]可选的取数、封帧和校验耗时累加器。
 * @retval         0 完成，其他值为取数错误。
 */
#if P4_R14_DIAG
static int sfile_prepare_slot(struct sfile_sender *x, uint8_t *frame, uint32_t index, bool repair,
                              struct sfile_data_timing *timing, bool loaded)
#else
static int sfile_prepare_data_measured(struct sfile_sender *x, uint8_t *frame, uint32_t index, bool repair,
                                      struct sfile_data_timing *timing)
#endif
{
    /* 阶段 1｜确定数据块范围。x->read_block 在 P4 请求中绑定 p4_spi_read，len 是本块有效字节数。
     * 首发计入 CRC32，位图要求补发时重读同一块并单独计数。 offset：数据块序号转换成相对于本次正
     * 文起点的偏移。
     */
    uint32_t offset  = index * SFILE_DATA_BYTES;

    /* len：先取剩余文件长度，再限到单块载荷上限。 */
    unsigned int len = x->size - offset;

    /* data：直接把文件读入发送块的载荷区，减少一次复制。 */
    uint8_t *data    = frame + SFILE_HEADER;
    int ret;                       /* ret 接收数据源回读和 SPI 发送结果，读失败时不会发送该块。 */

    if(len > SFILE_DATA_BYTES)     /* 剩余正文超过单块容量就截成一块，末块保留实际余数。 */
    {
        len = SFILE_DATA_BYTES;    /* 末块只发送剩余有效字节。 */
    }

    /* 阶段 2｜取得载荷并累计校验。按全局块号从源文件回读或现场生成，首次与补发共用这一帧空间；主机无需缓存整组 48,000 字节。 */
    uint32_t start = timing ? k_cycle_get_32() : 0u;
#if P4_R14_DIAG
    ret = loaded ? 0 : x->read_block(x->source, index, data, len, repair);
#else
    ret = x->read_block(x->source, index, data, len, repair);
#endif
    uint32_t after_read = 0;
    if(timing)
    {
        after_read = k_cycle_get_32();
        timing->source_us += k_cyc_to_us_floor32(after_read - start);
    }
    if(ret)                        /* 源回调读失败时不能组出完整 DATA，立即把错误交回发送循环。 */
    {
        return ret;
    }

    /* 生成器补发的恰是注入坏块时登记已修复，实际文件传输跳过此测试标记。 */
    bool test_bad_block = index == x->bad_block && (!x->source
#ifdef SPI_LINK_FILE_BATCH
                         || x->read_block == sfile10_read_generated
#endif
                         );
    if(repair && test_bad_block)
    {
        /* 命中指定的生成数据坏块时记下已执行补发。 */
        x->repaired_bad_block = true;
    }

    if(!repair)                    /* 首发才把本块计入整文件 CRC，重发同一块不能重复累计。 */
    {
        sfile_frame_header(frame, SFILE_MASTER, SFILE_DATA, x->tid, index, 0, len);
        uint16_t frame_crc = swap_crc(frame, SFILE_HEADER);
        uint32_t file_crc = x->crc;
#ifdef SPI_LINK_FILE_BATCH
        sfile10_data_checksums(data, len, &frame_crc, &file_crc, x->crc_cache);
#else
        /* One read of arbitrary file data feeds both checksum accumulators. */
        for(unsigned int i = 0; i < len; ++i)
        {
            uint8_t byte = data[i];
            frame_crc = swap_crc_step(frame_crc, byte);
            file_crc = sfile_crc32_step(file_crc, byte);
        }
#endif
        x->crc = file_crc;
        sfile_put16(frame + SFILE_CRC_OFFSET, frame_crc);
    }
    else
    {
        ++x->resent;               /* 重发次数单列，避免重复把同一数据计入校验。 */
        sfile_frame(frame, SFILE_MASTER, SFILE_DATA, x->tid, index, 0, len);
    }

    if(!repair && test_bad_block)  /* 仅为生成数据的指定首发块破坏帧尾 CRC，测试缺块修复。 */
    {
        /* 翻转块尾 CRC 的一位，使接收端按缺块处理。 */
        frame[SFILE_CRC_OFFSET] ^= 1u;
    }

    if(timing) timing->checksum_us += k_cyc_to_us_floor32(k_cycle_get_32() - after_read);
    return 0;
}

#if P4_R14_DIAG
static int sfile_prepare_data_measured(struct sfile_sender *x, uint8_t *frame, uint32_t index, bool repair,
                                      struct sfile_data_timing *timing)
{
    return sfile_prepare_slot(x, frame, index, repair, timing, false);
}

#endif
static int sfile_prepare_data(struct sfile_sender *x, uint8_t *frame, uint32_t index, bool repair)
{
    return sfile_prepare_data_measured(x, frame, index, repair, NULL);
}

#if P4_PINGPONG_REAL
#include "p4pp_host.h"
#endif
static int sfile_send_data(struct sfile_sender *x, uint32_t index, bool repair)
{
    int ret = sfile_prepare_data(x, s_swap_tx, index, repair);

    return ret ? ret : sfile_exchange(x);
}

/* 在等待本对 READY 前备齐两个 DATA。次帧仍用同一授权和独立片选。 */
static int sfile_send_staged_pair(struct sfile_sender *x, uint32_t index)
{
    int ret = sfile_prepare_data(x, s_swap_tx, index, false);

    if(!ret)
    {
        ret = sfile_prepare_data(x, x->pair_tx, index + 1u, false);
    }
    if(!ret)
    {
        ret = sfile_exchange(x);
    }
    if(ret)
    {
        return ret;
    }

    memcpy(s_swap_tx, x->pair_tx, SWAP_BLOCK_SIZE);
    return sfile_exchange(x);
}

#if P4_FILE10_PUT
/* ARM 和 COMMIT 各走一对。只有 COMMIT 对内收到匹配 ARM 应答，
 * 且随后的 READY 电平到了，才使用十块授权。切换歧义按链路错误处理。 */
#if P4_R14_DIAG
#include "p4_gap_host.h"
#include "r11_stats.h"
#endif
/**
 * @brief                 以双帧 ARM 和 COMMIT 切换一组 DATA 的接收节拍。
 * @param   x             [输入输出] 持有当前会话、请求号和收发缓冲。
 * @param   first         [输入] 组首 DATA 块编号。
 * @param   armed_cookie  [输出] 从机已确认的切换标记。
 * @retval                0 表示 ARM 确认匹配。-EINVAL 表示请求编号或配对状态无效，-EBADMSG 表示应答或同步异常，其他传输错误直接返回。
 */
static int sfile10_put_arm(struct sfile_sender *x, uint32_t first, uint32_t *armed_cookie)
{
    const uint16_t request = ++x->request;
    if(!request || !x->paired || x->half_pair)
        return -EINVAL;
#ifdef CONFIG_P4_W52_TRIM
    const uint32_t cookie = SFILE10_COOKIE;
#else
    const uint32_t cookie = x->file10_test == P4_FILE10_STALL && !x->file10_test_fired && !first ?
                            P4_FILE10_STALL_COOKIE : SFILE10_COOKIE;
#endif
#if P4_R14_DIAG
    if(gap_host_matches(x->tid))
        gap_host.current.arm_start = k_cycle_get_32();
#endif
    for(unsigned int phase = P4_FILE10_ARM; phase <= P4_FILE10_COMMIT; ++phase)
    {
        for(unsigned int slot = 0; slot < 2; ++slot)
        {
            sfile_put32(s_swap_tx + SFILE_HEADER, cookie);
            sfile_frame(s_swap_tx, SFILE_MASTER, phase, x->tid, first, request, 4u);
            int ret = sfile_exchange(x);
            if(ret)
                return ret;
        }
        if(x->resync_needed)
            return -EBADMSG;
#if P4_R14_DIAG
        if(gap_host_matches(x->tid) && phase == P4_FILE10_ARM)
            gap_host.current.arm_end = k_cycle_get_32();
#endif
    }
    if(!p4_file10_control_valid(s_swap_rx, SFILE_SLAVE, P4_FILE10_ARM,
                                x->tid, first, request, cookie))
        return -EBADMSG;
    if(cookie == P4_FILE10_STALL_COOKIE)
        x->file10_test_fired = true;
#if P4_R14_DIAG
    if(gap_host_matches(x->tid))
    {
        struct gap_host_sample *p = &gap_host.current;
        p->armed = k_cycle_get_32();
        gap_host_add(GAP_ARM, first, p->arm_end - p->arm_start);
        gap_host_add(GAP_COMMIT, first, p->armed - p->arm_end);
    }
#endif
    *armed_cookie = cookie;
    return 0;
}
#if P4_R14_DIAG
/* The response workspace already owns ten consecutive slots. Read into the
 * bottom, then expand backwards: dst[i] >= src[i], so no earlier payload is
 * overwritten. Header, envelope and both CRCs are generated in forward order.
 * No READY consumed and no DMA started until every slot is complete. */
static int sfile10_load_batch(struct sfile_sender *x, uint32_t index, struct sfile_data_timing *tm)
{
    const unsigned int bytes = SFILE10_SLOTS * SFILE_DATA_BYTES;
    if(x->file10_hz != P4_WAIT_TRIAL_HZ || x->size != P4_GAP_FILE_BYTES ||
       index > (x->size - bytes) / SFILE_DATA_BYTES || x->pp_flags ||
       x->file10_test != P4_FILE10_NORMAL || !x->source || !x->file10_frames)
        return -EINVAL;
    uint8_t *raw = (uint8_t *)x->file10_frames;
    uint32_t start = k_cycle_get_32();
    int ret = x->read_block(x->source, index, raw, bytes, false);
    tm->source_us = k_cyc_to_us_floor32(k_cycle_get_32() - start);
    if(ret)
        return ret;
    BUILD_ASSERT(SFILE_HEADER + SFILE_DATA_BYTES == SFILE10_ENVELOPE);
    for(unsigned int i = SFILE10_SLOTS; i-- > 0u;)
        memmove(x->file10_frames[i] + SFILE_HEADER, raw + i * SFILE_DATA_BYTES, SFILE_DATA_BYTES);
    return 0;
}
#endif
/**
 * @brief           按每个 READY 授权连续发出十个 DATA 帧。
 * @param   x       [输入输出] 会话、预备帧缓冲和统计。
 * @param   first   [输入] 本组第一个 DATA 块号。
 * @param   count   [输入] 送入本函数的满批块数。
 * @param   cookie  [输入] ARM 阶段确认的切换标记。
 * @retval          0 表示完整批次均发出且末槽对端标记有效。其他值由取源、授权、SPI 或 ACK 校验返回。
 * @note            阶段 1 准备每帧与信封 → 2 等 READY 并连续收发 → 3 验证对端仍在本次批量模式。仅处理整十块。
 */
static int sfile10_put_credits(struct sfile_sender *x, uint32_t first, unsigned int count, uint32_t cookie)
{
    /* 只切换完整十块。短尾、补传和 GROUP_END 都用原 PAIR。 */
    for(unsigned int i = 0; i < count; i += SFILE10_SLOTS)
    {
        const uint32_t sequence = first + i + 1u;
#if P4_R14_DIAG
        struct p4pp_host *pp = p4pp_host(x);
        struct sfile_data_timing tm = {0};
        const bool gap_sample = !i && gap_host_matches(x->tid);
        uint32_t begin = (pp || gap_sample) ? k_cycle_get_32() : 0u;
        if(gap_sample)
            gap_host.current.prep_start = begin;
        uint32_t started = k_cycle_get_32();
        const bool later = i && gap_host_matches(x->tid);
        const bool burst = x->wait_log && x->wait_log->burst;
        if(burst)
        {
            int load = sfile10_load_batch(x, first + i, &tm);
            if(load)
                return load;
        }
#else
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        struct sfile_data_timing tm = {0};
        uint32_t started = k_cycle_get_32();
#endif
#endif
        for(unsigned int slot = 0; slot < SFILE10_SLOTS; ++slot)
        {
            uint8_t *frame = x->file10_frames[slot];
            const uint32_t index = first + i + slot;
#if P4_R14_DIAG
            int ret = sfile_prepare_slot(x, frame, index, false, burst ? NULL : &tm, burst);
#elif P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
            int ret = sfile_prepare_data_measured(x, frame, index, false, &tm);
#else
            int ret = sfile_prepare_data(x, frame, index, false);
#endif
            if(ret)
                return ret;
            sfile10_stamp(frame, sequence, SFILE10_SLOTS, slot);
#ifndef CONFIG_P4_W52_TRIM
            if(x->file10_test == P4_FILE10_BAD_DATA && !x->file10_test_fired && index == 17u)
            {
                frame[SFILE_CRC_OFFSET] ^= 1u;
                x->file10_test_fired = true;
                shell_print(x->shell, "P4B1 DATA_CRC tid=%u block=%u", x->tid, index);
            }
#endif
        }
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        uint32_t now = k_cycle_get_32();
        x->file10_read_us += (uint32_t)tm.source_us;
        uint32_t prep = k_cyc_to_us_floor32(now - started) - (uint32_t)tm.source_us;
        x->file10_prep_us += prep;
#if P4_R14_DIAG
        if(later)
        {
            gap_host.later_nor += (uint32_t)tm.source_us;
            gap_host.later_prep += prep;
        }
#endif
        started = now;
#endif
#if P4_PINGPONG_REAL
        if(pp)
        {
            pp->current.nor += (uint32_t)tm.source_us;
            pp->current.prep += k_cyc_to_us_floor32(k_cycle_get_32() - begin) - (uint32_t)tm.source_us;
        }
        if(gap_sample)
        {
            gap_host.current.nor_us = (uint32_t)tm.source_us;
            gap_host.current.wait_start = k_cycle_get_32();
        }
        const uint64_t ready_before = x->ready_us;
#endif
        int ret = sfile_wait_ready(x);
#if P4_PINGPONG_REAL
        if(gap_sample)
            gap_host.current.ready = k_cycle_get_32();
        if(pp)
            pp->current.ready += (uint32_t)(x->ready_us - ready_before);
#endif
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        now = k_cycle_get_32();
        uint32_t ready = k_cyc_to_us_floor32(now - started);
        x->file10_ready_us += ready;
#if P4_R14_DIAG
        if(later)
        {
            gap_host.later_ready += ready;
            if(ready > gap_host.later_max)
                gap_host.later_max = ready;
        }
#endif
#endif
        if(ret)
            return ret;
        swap_ready_consume();
#if P4_PINGPONG_REAL
        if(pp || gap_sample)
            begin = k_cycle_get_32();
        if(gap_sample)
            gap_host.current.dma_start = begin;
#endif
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        started = k_cycle_get_32();
#endif
#if P4_R14_DIAG
        const bool trace = later && x->delivery_command == P4_FILE10_START_SHORT &&
                           !x->http && x->wait_log && x->wait_log->candidate && !burst &&
                           x->file10_hz == P4_WAIT_TRIAL_HZ;
#endif
        for(unsigned int slot = 0; slot < SFILE10_SLOTS; ++slot)
        {
#if P4_R14_DIAG
            if(trace) {
                r11_active = &r11_storage.trace.frames[slot];
                r12_arm(first + i + slot, slot);
            }
#endif
            ret = spi_acts_spi2_circular_transfer(x->dev, x->file10_frames[slot], s_swap_rx);
#if P4_R14_DIAG
            if(trace) {
                r12_disarm();
                r11_active = NULL;
            }
#endif
            if(ret)
                return ret;
            ++x->transfers;
        }
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        uint32_t ended = k_cycle_get_32();
        uint32_t dma = k_cyc_to_us_floor32(ended - started);
#if P4_R14_DIAG
        if(trace)
            r11_batch(first + i, started, ended);
#endif
        x->file10_dma_us += dma;
#endif
#if P4_PINGPONG_REAL
        if(pp)
        {
            pp->current.dma += k_cyc_to_us_floor32(k_cycle_get_32() - begin);
            ++pp->current.batches;
        }
#endif
#if P4_R14_DIAG
        if(gap_sample)
            gap_host.current.dma_end = k_cycle_get_32();
#endif
        /* 每批最后一个 TX 槽仍是本组 ARM 应答。遇到重启或错位便停止，
         * 后续 READY 即使有边沿也不能当作此组的授权。 */
        if(!p4_file10_control_valid(s_swap_rx, SFILE_SLAVE, P4_FILE10_ARM,
                                    x->tid, first, x->request, cookie))
            return -EBADMSG;
#if P4_R14_DIAG
        if(gap_sample)
        {
            gap_host.current.valid |= 2u;
            gap_host_batch_done();
        }
        if(later)
        {
            ++gap_host.later_n;
            gap_host.later_dma += dma;
        }
#endif
        ++x->file10_credits;
    }
    return 0;
}

#if P4_READER
/* Clock source must read as HOSC. Report the register independently of the requested rate. */
static int sfile10_read_clock(uint32_t expected, uint32_t *rate, uint32_t *reg)
{
    *reg = sys_read32(CMU_SPI2CLK);
    *rate = clk_get_rate(CLOCK_ID_SPI2);
    return ((*reg & (3u << 8)) == 0u && *rate == expected) ? 0 : -ERANGE;
}

static int sfile10_put_groups_data(struct sfile_sender *x, uint32_t first, unsigned int count)
{
    uint32_t cookie;
    int ret = sfile10_read_clock(SFILE_HTTPS_HZ, &x->file10_pair_rate, &x->file10_pair_reg);
    if(!ret)
        ret = sfile10_put_arm(x, first, &cookie);
    if(ret)
        return ret;

    const uint32_t data_hz = x->file10_hz ? x->file10_hz : SFILE_HTTPS_HZ;
    const bool switch_clock = data_hz != SFILE_HTTPS_HZ;
    if(switch_clock)
        ret = spi_acts_spi2_circular_set_rate(x->dev, data_hz);
    if(!ret)
        ret = sfile10_read_clock(data_hz, &x->file10_data_rate, &x->file10_data_reg);
    if(!ret)
        ret = sfile10_put_credits(x, first, count, cookie);

    /* Also attempt to restore after a failed DATA switch or transmission. */
    int restore = switch_clock ? spi_acts_spi2_circular_set_rate(x->dev, SFILE_HTTPS_HZ) : 0;
    if(!restore)
        restore = sfile10_read_clock(SFILE_HTTPS_HZ, &x->file10_pair_rate, &x->file10_pair_reg);
    return ret ? ret : restore;
}
#else
/**
 * @brief          完成组内 FILE10 DATA 传输，必要时仅在 DATA 段升频。
 * @param   x      [输入输出] 当前已打开的 SPI2 会话。
 * @param   first  [输入] 本组起始块号。
 * @param   count  [输入] 可按十帧分批发送的块数。
 * @retval         0 表示 ARM、DATA 及必要的控制频率恢复全部成功，优先返回该组的首个错误。
 */
static int sfile10_put_groups_data(struct sfile_sender *x, uint32_t first, unsigned int count)
{
    uint32_t cookie;
    int ret = sfile10_put_arm(x, first, &cookie);
    if(ret)
        return ret;

#if P4_FILE10_DATA_HZ != SFILE_HTTPS_HZ
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
    const uint32_t data_hz = x->file10_hz ? x->file10_hz : P4_FILE10_DATA_HZ;
    if(data_hz == SFILE_HTTPS_HZ)
        return sfile10_put_credits(x, first, count, cookie);
#else
    const uint32_t data_hz = P4_FILE10_DATA_HZ;
#endif
    /* ARM 和 COMMIT 已成对完成。只在完整十帧 DATA 期间切换时钟。 */
    ret = spi_acts_spi2_circular_set_rate(x->dev, data_hz);
    if(ret)
    {
        shell_error(x->shell, "P4 FILE10 clock data=%u ret=%d", data_hz, ret);
        return ret;
    }
    ret = sfile10_put_credits(x, first, count, cookie);
    const int restore = spi_acts_spi2_circular_set_rate(x->dev, SFILE_HTTPS_HZ);
    if(restore)
        shell_error(x->shell, "P4 FILE10 clock restore=%u ret=%d", SFILE_HTTPS_HZ, restore);
    return ret ? ret : restore;
#else
    return sfile10_put_credits(x, first, count, cookie);
#endif
}
#endif
#endif
#if P4_R14_DIAG
/* Called only after DATA has restored PAIR and sfile_end_pair has drained it. */
static void p4_wait_begin(struct sfile_sender *x, uint32_t first, uint32_t blocks, unsigned int round)
{
    struct p4_wait_log *d = x->wait_log;
    const bool offline = x->delivery_command == P4_FILE10_START_SHORT && !x->http &&
                         x->file10_hz == P4_WAIT_TRIAL_HZ;
    if(!d || (!offline && (x->delivery_command != SFILE_START_HTTP || !x->http ||
                           x->http->group_blocks != SFILE_GROUP)) || !x->put_file10 ||
       !p4_wait_rate(x->file10_hz) || x->file10_data_rate != x->file10_hz ||
       x->file10_pair_rate != SFILE_HTTPS_HZ || x->file10_test != P4_FILE10_NORMAL ||
       x->pp_flags || !x->paired || x->half_pair || x->size != P4_GAP_FILE_BYTES ||
       first % SFILE_GROUP || first >= blocks)
        return;
    unsigned int g = first / SFILE_GROUP;
    if(g >= P4_WAIT_GROUPS)
    {
        d->overflow = true;
        return;
    }
    d->eligible = !round && first + SFILE_GROUP < blocks;
    d->active = round ? &d->repair : p4_wait_group(d, g);
    if(round)
        ++d->retries;
    else
        d->count = g + 1u;
}

static void p4_wait_end(struct p4_wait_log *d, int ret)
{
    if(!d || !d->active)
        return;
    if(ret == SFILE_OK)
    {
        if(d->active != &d->repair)
            d->active->ok = 1;
        if(d->start_valid)
            p4_wait_add(d, &d->active->ack_us, k_cyc_to_us_floor32(k_cycle_get_32() - d->start));
    }
    else if(ret == SFILE_MISSING)
        ++d->missing;
    else
    {
        d->control_error = ret;
        d->error_group = d->count;
    }
    d->active = NULL;
    d->eligible = d->query_pending = d->start_valid = false;
}
#endif

/**
 * @brief     以最多 100 个块为一组发送正文，按接收位图补缺。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 所有组通过，-EBADMSG 为补传三轮仍缺块，其余来自数据或控制交换。
 * @note      复制位图后再发后续块，避免接收缓存被覆盖。
 * @note      由 sfile_run_context 在开始命令成功后调用。依据 A：SFILE_DATA_BYTES、SFILE_GROUP_END、sfile_bit。
 * @note      阶段 1 顺序发送一组数据 → 2 按接收位图补缺 → 3 推进已确认组。
 */
/**
 * @brief      按协商组大小发送文件正文，收到缺块位图时按块回补。
 * @param   x  [输入输出] 文件传输会话、源和重试状态。
 * @retval     0 表示全部分组得到确认。其他值由取数、SPI、控制回执或补传步骤返回。
 * @note       组内满批尝试 FILE10，尾块及组确认仍走配对协议。
 */
static int sfile_send_body_groups(struct sfile_sender *x)
{

    /* blocks：对文件字节数向上取整，末块长度另由发送函数限制。 */
    uint32_t blocks = (x->size + SFILE_DATA_BYTES - 1u) / SFILE_DATA_BYTES;
    uint32_t first  = 0;                /* first：第一组从文件的零号块开始。 */
    unsigned int group = x->http && x->http->group_blocks == SFILE_HTTP_GROUP_MAX ? SFILE_HTTP_GROUP_MAX : SFILE_GROUP;

    /* 阶段 1｜顺序发送一组数据。sfile_group_count 将最后一组截到实际块数；组内首次传输调用 sfile_send_data，随后用 sfile_end_pair 填平半对，避免在半对上查询。 */
    while(first < blocks)
    {
#if P4_R14_DIAG
        const bool gap_group = gap_host_matches(x->tid);
        if(gap_group)
            gap_host.current.first = first;
#endif
        /* 暂存本组 ACK 位图，后续 RX 缓冲会被复用。 */
        uint8_t bitmap[SFILE_HTTP_GROUP_BITMAP];

        /* 末组可能小于通常的一百块。 */
        unsigned int count = blocks - first < group ? blocks - first : group;
        unsigned int i, round;          /* 区分组内块号 i 和已经进行的位图修复轮数。 */
        int ret;

#if P4_R14_DIAG
        struct p4pp_host *pp = p4pp_host(x);
        const uint32_t group_start = pp ? k_cycle_get_32() : 0u;
#endif
        i = 0;
#if P4_FILE10_PUT
        /* 先发送可组成满十帧的部分。若切批失败，由会话清理处理，不能直接按双槽继续发剩余字节。 */
        if(x->put_file10 && count >= SFILE10_SLOTS)
        {
            i = count - count % SFILE10_SLOTS;
            ret = sfile10_put_groups_data(x, first, i);
            if(ret)
            {
                /* 已发出的授权可能仍在十槽模式，禁止以 PAIR 猜测取消。 */
                x->link_failed = true;
                return ret;
            }
        }
#endif
        for(; i < count; ++i)
        {
            /* 首发按文件顺序累计 CRC。只在完整授权边界预备两个 DATA。 */
            if(x->pair_tx && x->paired && !x->half_pair && i + 1u < count)
            {
                ret = sfile_send_staged_pair(x, first + i);
                ++i;
            }
            else
            {
                ret = sfile_send_data(x, first + i, false);
            }

            /* 本组任何首发块发送失败便停止，避免用 GROUP 查询未完整发送的一组。 */
            if(ret)
            {
                return ret;
            }
        }
#if P4_R14_DIAG
        if(pp)
            pp->current.span = k_cyc_to_us_floor32(k_cycle_get_32() - group_start);
#endif
        ret = sfile_end_pair(x);        /* 组尾不足一对时先填完流水，再切换到控制命令。 */
        if(ret)                         /* 首发结束时无法补齐配对槽则退出，不能开始查询组位图。 */
        {
            return ret;
        }

#if P4_R14_DIAG
        const uint32_t ack_start = gap_group ? k_cycle_get_32() : 0u;
#endif
        /* 阶段 2｜按接收位图补缺。SFILE_GROUP_END 返回 SFILE_MISSING 时先复制位图，再重读和补发缺块。RX 缓冲会被下次交换覆盖；三轮补发后仍缺块则返回 -EBADMSG。 */
        for(round = 0;; ++round)
        {
            /* 单独计量本轮等待组确认的毫秒数。 */
            uint32_t started = k_uptime_get_32(), waited;

            /* GROUP_END 的应答决定是否需要按位图补发。 */
#if P4_R14_DIAG
            p4_wait_begin(x, first, blocks, round);
#else
#if P4_READER
            x->first_ready = !round && first + SFILE_GROUP < blocks &&
                x->put_file10 && x->delivery_command == SFILE_START_HTTP && x->http &&
                x->http->group_blocks == SFILE_GROUP && x->file10_hz == 8000000u &&
                x->file10_data_rate == x->file10_hz && x->file10_pair_rate == SFILE_HTTPS_HZ &&
                x->file10_test == P4_FILE10_NORMAL && x->paired && !x->half_pair;
#endif
#endif
            ret    = sfile_control(x, SFILE_GROUP_END, first, NULL, 0);
#if P4_R14_DIAG
            p4_wait_end(x->wait_log, ret);
#else
#if P4_READER
            x->first_ready = false;
#endif
#endif

            /* 取同一毫秒时基下的无符号差值。 */
            waited = k_uptime_get_32() - started;

            /* 累加各组及其补传确认的总耗时。 */
            x->group_wait_ms += waited;

            /* 本次确认等待超过历史最长值时更新峰值，累计时长另行维护。 */
            if(waited > x->group_peak_ms)
            {
                /* 记录单次组确认最慢值。 */
                x->group_peak_ms = waited;
            }

            if(ret == SFILE_OK)         /* 组确认返回 SFILE_OK 表示该组完整，进入下一组。 */
            {
                break;
            }

            /* 只对 SFILE_MISSING 按位图修复，其余非成功结果直接交给上层。 */
            if(ret != SFILE_MISSING)
            {
                return ret;
            }

            if(round == 3u)             /* 到达最后一轮仍有缺块时终止，避免在同一组无限补发。 */
            {
                return -EBADMSG;
            }

            /* ACK 在下次交换时覆盖，只保存本组实际需要的位图。 */
            memcpy(bitmap, s_swap_rx + SFILE_HEADER + 2, (count + 7u) / 8u);
            for(i = 0; i < count; ++i)
            {
                /* i 从本组零位起算，例如 i=17 对应 bitmap[2] 的 bit 1；只补零位对应的全局块 first+i。 */
                if(sfile_bit(bitmap, i))
                {
                    continue;
                }

                /* 以相同全局块号重新读源并装 DATA。repair=true 使这个块不会在文件 CRC32 中多算一次。 */
                ret = sfile_send_data(x, first + i, true);
                if(ret)                 /* 位图指定的任一补发块失败时退出，本轮修复未完成。 */
                {
                    return ret;
                }
            }
            ret = sfile_end_pair(x);    /* 缺块数量可能为奇数，重查之前仍需补齐配对。 */
            if(ret)                     /* 补发后若对齐两槽失败，停止下一轮组确认。 */
            {
                return ret;
            }
        }

        /* 阶段 3｜推进已确认组。只有组尾收到 SFILE_OK 才增加组计数并前移 first。遇到传输或对端错误时游标停在原组，由会话层处理。 */
#if P4_R14_DIAG
        p4pp_host_save(pp, x->groups, (blocks - 1u) / SFILE_GROUP);
        if(gap_group)
        {
            uint32_t ack = k_cycle_get_32();
            gap_host_add(GAP_ACK, first, ack - ack_start);
            gap_host.current = (struct gap_host_sample){.previous_ack = ack, .valid = 1u};
        }
#endif
        ++x->groups;                    /* 本组已经得到明确成功。 */

        /* 收到本组 OK 才前移全局块号；48,001 字节的文件在首组 100 块完成后，第二组只剩块 100 的 1 字节。 */
        first += count;
    }
    return 0;                           /* 所有物理数据块已分组确认。 */
}

/**
 * @brief      发送正文，并在 FILE10 DATA 完成后解除临时帧缓存借用。
 * @param   x  [输入输出] 文件发送会话。
 * @retval     0 表示正文与组确认完成，错误向 sfile_run_context() 传播。
 * @note       支持直接流、普通文件分组和 FILE10。
 */
static int sfile_send_body(struct sfile_sender *x)
{
#if P4_V217_QUIET_TRACE
    if(quiet_trial && x == &quiet_trial->sender) {
        /* Synthetic single-group experiment: leave the group result outstanding so
         * the very next READY is consumed by FINISH. The peer still checks its
         * worker's completed length and CRC, and the host still requires FINISH ACK.
         * Never count this GROUP_END as an acknowledged group. */
        int rc = sfile_send_data(x, 0, false);
        if(!rc)
            rc = sfile_end_pair(x);
        if(rc || !x->paired || x->half_pair)
            return rc ? rc : -EPROTO;
        if(++x->request == 0)
            ++x->request;
        sfile_frame(s_swap_tx, SFILE_MASTER, SFILE_GROUP_END, x->tid, 0, x->request, 0);
        rc = sfile_exchange(x);
        if(rc)
            return rc;
        sfile_frame(s_swap_tx, SFILE_MASTER, SFILE_QUERY, x->tid, 0, x->request, 0);
        return sfile_exchange(x);
    }
#endif
#if P4_FILE10_PUT
    if(x->put_file10)
    {
#if P4_R14_DIAG
        struct p4pp_host *pp = p4pp_host(x);
        if(pp)
            memset(pp, 0, sizeof(*pp));
#endif
        int ret = sfile_send_body_groups(x);
#if P4_R14_DIAG
        if(pp)
            p4pp_host_report(x, pp, ret);
#endif
        /* FINISH 之后才开始响应分页。无论正文成功与否，交还空响应区。 */
        x->file10_frames[0][0] = 0;
        x->file10_frames = NULL;
#ifdef CONFIG_P4_W52_TRIM
        shell_print(x->shell, "W52 FILE10 tid=%u cmd=%u skip=%u data=%u pair=%u",
                    x->tid, x->delivery_command, x->first_ready_skips,
                    x->file10_data_rate, x->file10_pair_rate);
#endif
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        const uint32_t data_hz = x->file10_hz ? x->file10_hz : P4_FILE10_DATA_HZ;
#else
        const uint32_t data_hz = P4_FILE10_DATA_HZ;
#endif
#ifdef CONFIG_P4_W52_TRIM
        if(x->delivery_command == P4_FILE10_START_SHORT)
            return ret; /* shell_p4local reports its own terminal, never label it PUT */
#endif
        shell_print(x->shell, "P4 FILE10 PUT tid=%u hz=%u mode=3 credits=%u invalid=%u ret=%d",
                    x->tid, data_hz, x->file10_credits, x->invalid_replies, ret);
#if P4_R14_DIAG
#if P4_FILE10_DATA_HZ != SFILE_HTTPS_HZ
        if(x->file10_data_rate || x->file10_pair_rate)
            shell_print(x->shell, "P4 FILE10 CLOCK tid=%u req=%u data_hosc=%u data_reg=%08x ""pair_hosc=%u pair_reg=%08x ret=%d",
                        x->tid, data_hz, x->file10_data_rate, x->file10_data_reg,
                        x->file10_pair_rate, x->file10_pair_reg, ret);
#endif
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        if(gap_host_matches(x->tid) && x->wait_log)
            shell_print(x->shell, "P4R8 INNER tid=%u burst=%u n=%u nor=%u prep=%u ready=%u dma=%u max=%u",
                        x->tid, x->wait_log->burst, gap_host.later_n, gap_host.later_nor,
                        gap_host.later_prep, gap_host.later_ready, gap_host.later_dma, gap_host.later_max);
        shell_print(x->shell, "P4 PACK HOST tid=%u NOR_us=%u prep_us=%u ready_us=%u dma_us=%u",
                    x->tid, x->file10_read_us, x->file10_prep_us, x->file10_ready_us, x->file10_dma_us);
#endif
#else
#if P4_FILE10_DATA_HZ != SFILE_HTTPS_HZ
        if(!ret && x->file10_credits)
            shell_print(x->shell, "P4 FILE10 CLOCK tid=%u data_hosc=%u pair_hosc=%u",
                        x->tid, data_hz, SFILE_HTTPS_HZ);
#endif
#if P4_FILE10_PACKED_SHORT || P4_FILE10_PACKED_REAL
        shell_print(x->shell, "P4 PACK HOST tid=%u NOR_us=%u prep_us=%u ready_us=%u dma_us=%u",
                    x->tid, x->file10_read_us, x->file10_prep_us, x->file10_ready_us, x->file10_dma_us);
#endif
#endif
        return ret;
    }
#endif
    return sfile_send_body_groups(x);
}

/**
 * @brief          将 HTTP 方法、URL 和头字段描述按偏移分块交给从机。
 * @param  x       [输入输出]当前会话的发送器、计数及链路状态。
 * @param  buffer  [输出]至少 SFILE_DATA_BYTES 字节的暂存区。
 * @retval         0 全部确认，-EIO 为文件短读，其他值来自控制请求。
 */
static int sfile_send_http_spec(struct sfile_sender *x, uint8_t *buffer)
{
    /* 规格来源可为内存或已定位到开头的文件，每段最多 480 字节。 */
    uint32_t offset = 0;                  /* offset：规格偏移从方法行首个字节开始。 */

    while(offset < x->http->spec_size)    /* 只发送规格真实有效长度。 */
    {
        /* 末块按剩余元信息字节数计算。 */
        unsigned int length = x->http->spec_size - offset;
        int ret;

        /* 元数据余量超过一帧时只发送 SFILE_DATA_BYTES 字节，末帧取余量。 */
        if(length > SFILE_DATA_BYTES)
        {
            length = SFILE_DATA_BYTES;    /* 规格每段不超过一份有效载荷的容量。 */
        }

        /* 有内存规格指针就按偏移复制，无指针时改从已打开的规格文件读取。 */
        if(x->http->spec_data)
        {
            /* 通用 P4 直接使用 RAM 中已签好的规格，文件命令从规格文件读取。 */
            memcpy(buffer, x->http->spec_data + offset, length);
        }
        else if(fs_read(&x->http->spec, buffer, length) != (ssize_t)length)
        {
            /* 规格文件的实际读取长度与本帧需求不符就报 -EIO，不发送残缺的元数据。 */
            return -EIO;
        }

        /* META 的 index 是规格内的字节偏移。 */
        ret = sfile_control(x, SFILE_HTTP_META, offset, buffer, length);
        if(ret)                           /* 对端未确认此段 HTTP_META 时结束，不推进偏移。 */
        {
            return ret;
        }

        offset += length;                 /* 只在对端确认后转到下一段。 */
    }
    return 0;                             /* 所有规格数据都已交给对端。 */
}

/**
 * @brief     按页读尽从机保留的 HTTP 响应。
 * @param  x  [输入输出]当前会话的发送器、计数及链路状态。
 * @retval    0 全部已收，-EBADMSG 为页长不匹配，其他值为控制、回调或写文件错误。
 * @note      每次 HTTP_READ 最多取 400 字节，offset 从响应正文开头算起。P4 用 receive 回调拼回业务缓冲，诊断命令可转为串口十六进制或写入文件。
 * @note      由 sfile_run_context 在 FINISH 得到结果总长度后调用。依据 A：SFILE_HTTP_READ、SFILE_HTTP_PAGE_BYTES、p4_spi_receive。
 * @note      阶段 1 请求并核对响应页 → 2 交付本页字节 → 3 标记响应完整。
 */
static int sfile_read_http_result(struct sfile_sender *x)
{
    uint32_t offset = 0;            /* offset：响应从零偏移开始按页回取。 */

    /* 阶段 1｜请求并核对响应页。以 FINISH 公布的 response_size 为界，每次 SFILE_HTTP_READ 最多取 SFILE_HTTP_PAGE_BYTES。ACK 长度不符返回 -EBADMSG，不能交付残页。 */
    while(offset < x->http->response_size)
    {
        /* 末页可能小于协议规定的页长。 */
        unsigned int length = x->http->response_size - offset;
        int ret;

        /* 按单次响应页可容纳的字节数截取余量，避免请求超长页。 */
        if(length > SFILE_HTTP_PAGE_BYTES)
        {
            /* 限制单页正文长度，尾页可不足 400 字节。 */
            length = SFILE_HTTP_PAGE_BYTES;
        }

        /* HTTP_READ 以响应内字节位置标识请求，不携正文。 */
        ret = sfile_control(x, SFILE_HTTP_READ, offset, NULL, 0);
        if(ret)                     /* HTTP_READ 失败时返回错误，不将旧 RX 内容交给应用。 */
        {
            return ret;
        }

        /* 应答长度必须是固定 ACK 加本页请求的字节数；不符就拒绝消费。 */
        if(swap_u16(s_swap_rx + 14) != SFILE_ACK_BYTES + length)
        {
            /* 匹配 ACK 后还须核对具体页长，以免接受截短响应。 */
            return -EBADMSG;
        }

        /* 阶段 2｜交付本页字节。选择 receive、串口十六进制输出或结果文件之一，在下一次交换覆盖 s_swap_rx 前消费本页。回调错误和文件短写立即终止。 */
        if(x->http->receive)
        {
            /* 优先交应用回调，P4 用该回调按顺序拼成有界的 JSON 响应。 */
            ret = x->http->receive(x->http->receive_context, offset, s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES,
                                   length);
            if(ret)                 /* 应用接收回调拒绝当前页时保留原错误，不能再推进分页偏移。 */
            {
                return ret;
            }
        }
        else if(x->http->console_result)
        {
            /* 配置为控制台结果时逐行输出十六进制，其余路径交给回调或写文件。 每行十六进制表示至
             * 多 32 字节，保留二进制及非 ASCII 的响应原貌。
             */
            static const char digits[] = "0123456789abcdef";
            unsigned int at;

            for(at = 0; at < length; at += 32u)
            {
                /* 每行不超过 32 个原始字节，需 64 个十六进制字符和结尾零。 */
                char hex[65];
                unsigned int j, n = length - at;
                if(n > 32u)         /* 一行最多编码 32 字节，对应 64 个十六进制字符和末尾终止符。 */
                {
                    n = 32u;        /* 末行按真实剩余字节截取。 */
                }

                /* 将每个字节拆成两个十六进制字符，保留非文本响应内容。 */
                for(j = 0; j < n; ++j)
                {
                    /* 跳过协议头和 ACK 字段后取本页数据。 */
                    uint8_t b = s_swap_rx[SFILE_HEADER + SFILE_ACK_BYTES + at + j];

                    /* 高半字节放在该字节表示的第一位。 */
                    hex[j * 2u]      = digits[b >> 4];

                    /* 低半字节放在第二位。 */
                    hex[j * 2u + 1u] = digits[b & 15u];
                }
                hex[n * 2u] = 0;    /* 只给用于打印的文本补零，保持原始响应长度。 */
                shell_print(x->shell, "SPI HTTP DATA tid=%u offset=%u hex=%s", x->tid, offset + at, hex);
            }

            /* 没有回调也没有串口输出要求时，将本页原始字节写入结果文件。 */
        }
        else if(fs_write(&x->http->result, s_swap_rx + SFILE_HEADER + SFILE_ACK_BYTES, length) !=
                (ssize_t)length)
        {
            /* 响应文件写入不足整页或出错都报 -EIO，此时不能宣告结果完整。 */
            return -EIO;
        }

        offset += length;           /* 回调、串口或文件输出成功后才推进分页偏移。 */
    }

    /* 阶段 3｜标记响应完整。即使响应为零字节也走到这里；只有全部页成功才置 response_complete，供 p4_spi_request 区分完整响应与中途中断。 */
    shell_print(x->shell, "SPI HTTP tid=%u http=%u bytes=%u", x->tid, (unsigned int)x->http->http_code,
                (unsigned int)x->http->response_size);

    /* 所有页均成功后才将响应标记为完整。 */
    x->http->response_complete = true;
    return 0;                       /* 全部声明长度均已处理。 */
}

/**
 * @brief        在一次唤醒锁内完成主机文件会话、结果回读、链路收尾。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  x     [输入输出]当前会话的发送器、计数及链路状态。
 * @param  name  [输入]从机落盘名，可为 NULL 以选择 RAM 或交付命令。
 * @param  pair  [输入]是否要求配对传输。
 * @param  hz    [输入]SPI 请求时钟，单位 Hz。
 * @retval       0 请求完成且收尾通过，负值为参数、模式、存储、远端状态、握手或驱动失败。
 * @retval       SFILE_DEVICE_QUERY_RESTART 表示旧会话作废，设备查询尚未发送且本次回收完成。
 * @note         P4 一次请求经 START_HTTP、HTTP_META、DATA、GROUP_END、FINISH 传给 503，有响应正文再发 HTTP_READ。FINISH 回执丢失时这笔远端请求结果仍未知。
 * @note         由 sfile_run、p4_spi_request 和 p4_spi_device 同步调用。依据 A：swap_ready_begin_internal、spi_acts_spi2_circular_open、SFILE_GROUP_END、SFILE_FINISH。
 * @note         阶段 1 检查模式并绑定设备 → 2 取得载荷缓冲和唤醒锁 → 3 申请 READY 输入
 *               → 4 打开环形驱动并同步 → 5 编码开始载荷 → 6 交付规格和正文 → 7 判定是否取消请求
 *               → 8 检查恢复和最终授权 → 9 释放硬件和暂存区 → 10 报告交付证据。
 */
static int sfile_run_context(const struct shell *sh, struct sfile_sender *x, const char *name, bool pair,
                             uint32_t hz)
{
    static uint32_t next_id;               /* next_id：跨命令分配不同传输标识，防止匹配旧回复。 */

    /* config 保存本次调用所需的主机 Mode 3、8 位格式和请求时钟，传给环形驱动。 */
    struct spi_config config = {
        /* 以当前事务要求的 Hz 配置 SCK，普通文件和网络交付可使用不同速率。 */
        .frequency = hz,
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA |
                     SPI_WORD_SET(8),      /* 主机模式、模式 3、八位字宽配合对端从机。 */
    };
    uint8_t *params;                       /* params：堆上的控制载荷及元数据临时区。 */

    /* start 是会话开始时的毫秒计数，elapsed 是从该点起算的总耗时。 */
    uint32_t start, elapsed;

    /* name_len：普通落盘名不包含 C 字符串的终止符。 */
    size_t name_len        = name ? strlen(name) : 0;

    /* url_len：只在旧式 URL 交付命令中携带网址本身。 */
    size_t url_len         = x->url ? strlen(x->url) : 0;

    /* param_len：开始载荷默认含四字节正文长度，后接可选的目标文件名。 */
    unsigned int param_len = 4u + name_len;

    /* start_command：根据设备查询、指定交付命令、RAM 或落盘选择开始码。 */
    uint8_t start_command =
        x->delivery_command
            ? x->delivery_command
            : (pair ? SFILE_START_PAIR
                    : (name ? SFILE_START
                            : SFILE_START_RAM));

    /* ret 保存本地事务首错，wire_status 保留对端协议状态，end_ret 临时保存每项收尾结果。 */
    int ret, wire_status = SFILE_OK, end_ret = 0;

    /* opened 记录驱动是否要关闭，finish_sent 标记最终确认已发送，影响能否安全 ABORT。 */
    bool opened = false, finish_sent = false;
#if P4_V220_DONE_RESYNC
    bool resynced = false;
#endif

#ifdef SPI_LINK_BOOT_SYNC

    /* boot 记录是否执行启动握手的状态，供本轮探测与诊断使用。 */
    int boot = 0;

    /* previous_session：记录探测前有无已使用的文件会话，用于区分首次启动和从机重启。 */
    bool previous_session = s_swap_file_used;
    bool restart_device   = false;         /* 记下可重新查询的候选，清理成功后才交给调用方。 */
#if P4_INIT_TRACE
    int diag_sync_ret = -32768;
    bool diag_voided = false;
#endif

    /* 上次驱动停机留下的启动硬故障仍在就拒绝新会话，避免复用状态不明的环。 */
    if(sfile_boot_hard_fault)
    {
        return -EPERM;
    }
#endif

    /* 阶段 1｜检查模式并绑定设备。检查 URL、文件名和此前使用过的 READY 模式，绑定 CONFIG_SPI_2_NAME 并选取非零 tid。参数或模式不兼容时退出，尚未取得时钟和唤醒锁。 */
    if(x->url && (url_len < 10 || url_len > SFILE_HTTPS_URL_MAX))
    {
        return -EINVAL;
    }

    /* 保存本次命令的 Shell 实例，后续状态、超时和首错都输出到这个终端。 */
    x->shell = sh;

    /* 指定了落盘文件名才检查协议字符集和长度，RAM 传输无落盘名。 */
    if(name && !sfile_name_valid((const uint8_t *)name, name_len))
    {
        return -EINVAL;
    }

    /* 链路已进入成对模式时拒绝退回单块，避免两端消费不同数量的槽。 */
    if(sfile_pair_mode && !pair)
    {
        return -EPERM;
    }

    x->paired = sfile_pair_mode;           /* 将跨命令的配对状态带入本次会话。 */

    /* 已用旧版 READY 玩法，或这次之前 READY 已被非文件命令使用，均拒绝混用。 */
    if(s_ready_legacy_used || (s_ready_used && !s_swap_file_used))
    {
        return -EPERM;
    }

    /* 绑定板级已注册的 SPI2 设备。 */
    x->dev = device_get_binding(CONFIG_SPI_2_NAME);

    /* 无法按 CONFIG_SPI_2_NAME 绑定设备时退出，尚未取得请求缓冲和锁。 */
    if(!x->dev)
    {
        return -ENODEV;
    }

    /* 文件原始 CRC32 从全一开始，最终发送前再取反。 */
    x->crc = UINT32_MAX;

    /* 首次使用取当前硬件周期为事务号种子，后续命令从原编号递增。 */
    if(!next_id)
    {
        next_id = k_cycle_get_32();        /* 首次用硬件周期数作为传输号的初始种子。 */
    }

    if(++next_id == 0)                     /* 事务号递增回绕到零时再加一，线上只用非零标识。 */
    {
        ++next_id;                         /* 分配非零传输号，零保留给无身份通知。 */
    }

    x->tid = next_id;                      /* 本次所有控制和数据块共用此传输标识。 */
#if P4_R14_DIAG
    if(x->wait_log)
    {
        memset(&gap_host, 0, sizeof(gap_host));
        gap_host.enabled = true;
    }
    if(gap_host.enabled && !gap_host.attempted && x->put_file10 &&
       !x->pp_flags && x->size == P4_GAP_FILE_BYTES)
    {
        gap_host.attempted = true;
        gap_host.tid = x->tid;
    }
#endif

    /* 阶段 2｜取得载荷缓冲和唤醒锁。params 从 sys_mem_pool 借用到统一清理。网络请求还须用 sfile_entropy_fill 备齐种子，失败从 unlock 擦除并退还缓冲。 */
    params = k_heap_alloc(&sys_mem_pool, SFILE_DATA_BYTES, K_NO_WAIT);

    /* 无法非阻塞分配请求参数区时返回 -ENOMEM，尚未开始硬件握手。 */
    if(!params)
    {
        shell_error(sh, "SPI FILE request allocation failed");
        return -ENOMEM;                    /* 尚未持有唤醒锁或打开外设，内存不足直接返回。 */
    }

    sys_wake_lock(FULL_WAKE_LOCK);         /* 覆盖整个硬件会话，防止低功耗切换占用总线的引脚。 */
    start = k_uptime_get_32();             /* 从持锁后开始统计本次会话耗时。 */

    /* 有 URL 或通用 HTTP 描述才获取 HTTPS 所需的随机种子，普通文件跳过。 */
    if(x->url || x->http)
    {
        /* 在首次发给从机前取得 48 字节硬件 TLS 种子。 */
#if P4_V217_QUIET_TRACE
        if(quiet_trial && x == &quiet_trial->sender && x->http) {
            /* Public test vector. The extra START cookie is rejected by LIVE firmware. */
            memset(params + 4, 0, SFILE_HTTPS_SEED_BYTES);
            ret = 0;
        } else
#endif
        {
        ret = sfile_entropy_fill(params + 4, SFILE_HTTPS_SEED_BYTES);
        shell_print(sh, "SPI HTTPS SEED source=SE_TRNG bytes=%u ret=%d", SFILE_HTTPS_SEED_BYTES, ret);
        }

        /* 熵源失败时不发送无种子的网络请求，unlock 归还唤醒锁和参数缓冲。 */
        if(ret)
        {
            /* 随机源失败，不能打开 SPI 发送不可靠的 TLS 种子。 */
            goto unlock;
        }
    }

    /* 阶段 3｜申请 READY 输入。启动同步构建先无时钟观察启动信标，普通构建直接配置 READY。无法确认状态时按是否取得 GPIO 资源分别走 unlock 或 end_ready。 */
#ifdef SPI_LINK_BOOT_SYNC

    /* 允许在普通故障锁定状态下只观察新启动信标。 */
    ret = swap_ready_begin_internal(true);

    /* 启动探测所需 READY 配置失败便转 unlock，不启动环形驱动。 */
    if(ret)
    {
        goto unlock;
    }

    boot = swap_ready_boot_probe();        /* 初次使用和重启探测均先被动读取 READY。 */

    /* 没有新信标时，只有已建立且未锁定的旧配对才可继续。 */
    if(boot < 0 || (!boot && (s_ready_faulted || !sfile_pair_mode)))
    {
        /* 保留探测的硬件错误，无信标且没有合法旧会话时返回禁止。 */
        ret = boot < 0 ? boot : -EPERM;
        shell_error(sh, "SPI BOOT SYNC unavailable ret=%d; no clocks sent", ret);

        /* 首次会话且 READY 未锁存故障时撤销被动探测的 GPIO 设置，避免留下临时配置。 */
        if(!previous_session && !s_ready_faulted)
        {
            /* 初次探测只采样 GPIO，尚未打开 SPI、发时钟或消耗令牌。清理成功才允许重新探测。
             * 初次被动探测没有消费令牌，只回收临时的 GPIO 配置。 */
            end_ret = swap_ready_end(0);

            /* READY 探测的 GPIO 清理失败时以清理错误作为返回值，并输出现场。 */
            if(end_ret)
            {
                ret = end_ret;             /* 即使尚未发时钟，GPIO 清理失败也必须报告。 */
                shell_error(sh, "SPI BOOT probe GPIO cleanup failed ret=%d", ret);
            }
            else
            {
                /* 首次只探测未发时钟且清理成功，可撤销 READY 占用痕迹。 */
                s_ready_used = false;
                shell_print(sh, "SPI BOOT probe released; retry when peer ready");
            }
            goto unlock;                   /* 此时已处理 READY，只释放堆和唤醒锁。 */
        }

        /* 既有会话发生故障时保留锁存并走正常 READY 收尾。 */
        goto end_ready;
    }
#else

    /* 未启用启动同步时按普通 READY 状态规则开始。 */
    ret = swap_ready_begin();
#endif

    /* 常规 READY 初始化失败时不打开 DMA 环，转 unlock 回收已持资源。 */
    if(ret)
    {
        goto unlock;
    }

    /* 该链路自此已使用文件协议，其他压测不能混入。 */
    s_swap_circular_used = s_swap_file_used = true;
    sfile_probe_regs(x, 0);                /* 记录打开 SPI2 前的硬件状态。 */

    /* 阶段 4｜打开环形驱动并同步。spi_acts_spi2_circular_open 成功后会话持有驱动；检测到启动信标时须重新走挑战握手，对端重启前的事务不能沿用。 */
    ret = spi_acts_spi2_circular_open(x->dev, &config);
    sfile_probe_regs(x, 1);                /* 尝试打开后立即采样，便于与前一快照比较。 */

    /* 驱动开环失败时由 open 处理部分通道，end_ready 撤销 READY 状态。 */
    if(ret)
    {
        /* 打开失败不能关闭未取得的驱动会话，转而处理 READY。 */
        goto end_ready;
    }

    opened = true;                         /* 以此标记要求后续路径关闭已打开的驱动。 */

#ifdef SPI_LINK_BOOT_SYNC

    /* 被动探测指示启动握手时才发启动帧，已有可续用会话跳过。 */
    if(boot)
    {
        ret = sfile_boot_sync(x);          /* 检出新启动信标时一定先验证线上启动握手。 */
#if P4_INIT_TRACE
        diag_sync_ret = ret;
#endif

        /* 启动同步失败时隔离链路并走 close_driver，不进入文件或网络协议。 */
        if(ret < 0)
        {
            x->link_failed = true;         /* 不能确认启动握手时隔离链路。 */
            shell_error(sh, "SPI BOOT SYNC FAIL ret=%d; link quarantined", ret);
            goto close_driver;
        }

        /* 如果此前已有业务会话或本次为重握手，旧业务身份已失效。 */
        if(previous_session || ret == 1)
        {
#if P4_INIT_TRACE
            diag_voided = true;
#endif
            /* 启动握手已通过且旧主机会话存在时，首次 init 可重新发出尚未编码的设备查询。
             * 仍从 close_driver 回收本次驱动、READY 和唤醒锁。其他事务按原错误返回。 */
            restart_device = boot == 1 && previous_session && x->retry_unsent_device &&
                             x->device_info && !x->http && x->delivery_command == SFILE_DEVICE_INFO;
            ret = -EIO;                    /* 即使重建了双方同步，旧任务也不能继续标为成功。 */
            if(!restart_device)
            {
                shell_error(sh, "SPI boot session recovered; current task FAIL, retry same file ID");
            }
            goto close_driver;
        }
    }
#endif

#ifdef P4_SPI_DIAG
    if(x->http && x->http->diag)           /* 只有通用 HTTP 事务挂接诊断区才采集初始寄存器快照。 */
    {
        /* 可选 P4 诊断保存业务开始前的寄存器初值。 */
        sfile_diag_regs(x->http->diag->initial);
    }
#endif

    /* 阶段 5｜编码开始载荷。按 start_command 填长度、种子和规格长度等线字段。对端按 SFILE_START_HTTP 等类型取字段，不能把不同模式的可选参数混用。 */
    memset(s_swap_tx, 0, SWAP_BLOCK_SIZE);
    sfile_put32(params, x->size);          /* 所有开始参数前四字节都编码本次正文长度。 */

    /* 有落盘名才复制精确的名字节数，空名事务不占开始帧的名字区。 */
    if(name_len)
    {
        /* 只有落盘命令才把文件名字节附在长度之后。 */
        memcpy(params + 4, name, name_len);
    }

    /* URL 与通用 HTTP 都在开始帧携带种子，普通交付不填写网络参数。 */
    if(x->url || x->http)
    {
        /* 通用 HTTP 发送规格长度以便后续分段；直接 PUT 则在开始帧携带 URL。 */
        if(x->http)
        {
            /* 通用 HTTP 随种子另带规格总长，后续经 META 分块下发。 */
            uint16_t spec_flags = x->http->spec_size;
#if P4_R14_DIAG
            spec_flags |= x->pp_flags;
#endif
            if(x->http->group_blocks == SFILE_HTTP_GROUP_MAX)
            {
                spec_flags |= SFILE_HTTP_GROUP200_FLAG;
            }
            sfile_put16(params + SFILE_HTTPS_START_FIXED, spec_flags);

            /* 通用 HTTP 的开始载荷比固定部分多一个 16 位元数据长度。 */
            param_len = SFILE_HTTPS_START_FIXED + 2u;
#if P4_V217_QUIET_TRACE
            if(quiet_trial && x == &quiet_trial->sender) {
                sfile_put32(params + param_len, 0x37313251u);
                param_len += 4;
            }
#endif

#ifdef P4_RADIO_TEST
            /* 射频测试模式非零才扩展 START 参数，普通 HTTP 保持标准帧长。 */
            if(x->http->radio_test)
            {
                /* 仅射频验证包附加受控断网场景字节。 */
                params[param_len++] = x->http->radio_test;
            }
#endif
        }
        else
        {
            /* 旧式 HTTPS 直接在种子之后携带目标 URL。 */
            memcpy(params + SFILE_HTTPS_START_FIXED, x->url, url_len);

            /* 旧 HTTPS 的实际载荷长度还包括 URL 字节数。 */
            param_len = SFILE_HTTPS_START_FIXED + url_len;
        }
    }
    else if(x->delivery_command && !x->device_info)
    {
        /* 指定了交付命令且本次不查询设备信息时写入 hold_ms，决定对端保持时长。
         * 交付路径附带接收端消费暂停的毫秒数。 */
        sfile_put32(params + 4, x->hold_ms);
        param_len = 8;                     /* 普通交付控制携带长度和暂停时长两项。 */

#ifdef P4_SPI_SOAK
        /* 压力探针已挂接、请求静默并且是普通组交付时，附带探针约定的 cookie。 */
        if(x->probe && x->probe->quiet && x->delivery_command == SFILE_START_DELIVERY)
        {
            /* 显式 cookie 让对端区分离线静默诊断和普通交付。 */
            sfile_put32(params + 8, SFILE_PROBE_COOKIE);
            param_len = 12;                /* 显式 QUIET 标记使本次开始载荷增加四字节。 */
        }
#endif

        /* 流式交付额外写入 fail_at 字节偏移，供消费者定点模拟失败。 */
        if(x->delivery_command == SFILE_START_STREAM)
        {
            /* 流式压力测试在约定字节偏移处注入失败。 */
            sfile_put32(params + 8, x->fail_at);
            param_len = 12;                /* 流式注入的失败位置同样占用四字节扩展参数。 */
        }
#if P4_FILE10_PACKED_SHORT
        if(x->delivery_command == P4_FILE10_START_SHORT)
        {
            sfile_put32(params + 8, P4_FILE10_SHORT_COOKIE);
            param_len = 12;
        }
#endif
    }

#if P4_R14_DIAG
    if(x->device_info && x->hold_ms == P4_GAP_DUMP_COOKIE)
        sfile_put32(params, P4_GAP_DUMP_COOKIE);
#endif
    /* 阶段 6｜交付规格和正文。开始握手成功才能发 HTTP_META、DATA 和组尾。设备查询走专用应答分支；普通传输由 FINISH 携带最终 CRC，HTTP 响应按声明长度分页回读。 */
    if(pair && !x->paired)
    {
        ret = sfile_pair_begin(x, start_command, params, param_len);
    }
    else
    {
        /* 已同步的配对或普通单块模式直接发送开始控制。 */
        ret = sfile_control(x, start_command, 0, params, param_len);
    }

    /* 200 块仅为主机请求。只有 START ACK 中被识别的授权值可用于选择后续分组和位图大小。 */
    if(x->http && x->http->group_blocks == SFILE_HTTP_GROUP_MAX)
    {
        if(ret == SFILE_INVALID)
        {
            /* 旧从机明确拒绝扩展长度。换事务号以免命中新旧 START 的缓存应答。 */
            if(++next_id == 0)
            {
                ++next_id;
            }
#if P4_R14_DIAG
            if(gap_host_matches(x->tid))
                gap_host.tid = next_id;
#endif
            x->tid = next_id;
            x->http->group_blocks = SFILE_GROUP;
            sfile_put16(params + SFILE_HTTPS_START_FIXED, x->http->spec_size);
            shell_print(sh, "SPI HTTP GROUP fallback=legacy");
            ret = pair && !x->paired ? sfile_pair_begin(x, start_command, params, param_len)
                                     : sfile_control(x, start_command, 0, params, param_len);
        }
        else if(!ret)
        {
            uint8_t granted = s_swap_rx[SFILE_HEADER + 2];
            if(granted == SFILE_GROUP || granted == SFILE_HTTP_GROUP_MAX)
            {
                x->http->group_blocks = granted;
            }
            else
            {
                ret = -EBADMSG;
            }
        }
        if(!ret)
        {
            shell_print(sh, "SPI HTTP GROUP tid=%u requested=%u actual=%u", x->tid,
                        SFILE_HTTP_GROUP_MAX, (unsigned int)x->http->group_blocks);
        }
    }

    /* URL 或 HTTP 的开始帧发送后擦除复用参数区中的种子字节，后续元数据不再需要它。 */
    if(x->url || x->http)
    {
        volatile uint8_t *seed = params + 4;
        unsigned int i;

        for(i = 0; i < SFILE_HTTPS_SEED_BYTES; ++i)
        {
            seed[i] = 0;                   /* 开始命令执行后擦除暂存参数里的种子。 */
        }
    }

    if(!ret && x->http)                    /* 开始命令成功且使用通用 HTTP 才分帧发送请求规格。 */
    {
        /* 通用 HTTP 先传完规格，再开始传正文。 */
        ret = sfile_send_http_spec(x, params);
    }

    /* 前序命令成功且不是纯设备查询才发送正文，失败路径跳过数据段。 */
    if(!ret && !x->device_info)
    {
        /* 设备查询只交换控制信息，其他任务继续按组发送正文。 */
        ret = sfile_send_body(x);
    }

    if(!ret && !x->device_info && !x->source && x->bad_block != UINT32_MAX &&
       !x->repaired_bad_block)             /* 合成坏块测试必须实际看到相应块被补传。 */
    {
        ret = -EBADMSG;                    /* 声称测试成功却没实际修复指定坏块时拒绝通过。 */
    }

    /* 正文无错且非设备查询才记录 FINISH 已发，附上整段 CRC 等待最终状态。 */
    if(!ret && !x->device_info)
    {
        /* 先记住 FINISH 已经发起，之后的超时不能随意取消。 */
        finish_sent = true;

        /* 全部组确认后将累加状态取最终异或，作为整文件 CRC32。 */
        sfile_put32(params, x->crc ^ UINT32_MAX);

        /* FINISH 使用四字节全文件 CRC 请求对端确认提交。 */
        ret = sfile_control(x, SFILE_FINISH, 0, params, 4);

        /* 正返回值是从机的协议状态，单独保存供诊断及决定能否安全 ABORT。 */
        if(ret > 0)
        {
            wire_status = ret;             /* 暂存正的协议状态，后续结果回读失败也能诊断。 */
        }

        /* 通用 HTTP 在成功与 HTTP 失败两种 FINISH 应答下都可以回收分页结果。 */
        if(x->http && (ret == SFILE_OK || ret == SFILE_HTTP_FAILED))
        {
            /* 从机明确给出 HTTP 错误时也可以回读完整错误响应。 */
            int result_ret = sfile_read_http_result(x);

            /* 获取结果页失败就标记传输故障并保留读取错误，不认定响应完整。 */
            if(result_ret)
            {
                /* 响应回读或校验已出错，让上层按传输故障处理。 */
                x->http->transport_fault = true;

                /* 返回实际回读错误，使调用者不会把未验证的响应当作成功。 */
                ret                      = result_ret;
            }
#if P4_V217
            /* R10 保留响应页供重读。切换 CAP 前用同一 tid 释放缓存，未确认时禁止开新通道。 */
            else if(!ret && x->http->release_after_read && x->http->http_code >= 200 &&
                    x->http->http_code < 300 && sfile_control(x, SFILE_ABORT, 0, NULL, 0))
            {
                x->link_failed = true;
                ret = -EIO;
            }
#endif
        }
    }

    /* 设备查询没有正文和 FINISH，显式 ABORT 回收本次上下文。 */
    if(!ret && x->device_info)
    {
        ret = sfile_control(x, SFILE_ABORT, 0, NULL, 0);
    }

    /* 对端对 ABORT 返回正协议状态时另存线状态，并转换为本地 -EIO。 */
    if(ret > 0)
    {
        wire_status = ret;                 /* 保存正的线上状态，再转为主机接口的负错误码。 */
        ret         = -EIO;                /* 文件 API 统一返回负的本地错误，同时另存线上状态。 */
    }

    /* 阶段 7｜判定是否取消请求。FINISH 已发而确认丢失时，服务端可能已提交。只有仍可使用链路且确定允许取消时才发 SFILE_ABORT，避免破坏服务端已保存的结果。 */
    if(x->http && (x->resync_needed || x->link_failed || (ret && !wire_status)))
    {
        /* 留下包装层分类所需的异常标记，避免按普通网络错误重试。 */
        x->http->transport_fault = true;
    }

    /* 只有链路可信且业务尚可安全取消时才发 ABORT。 */
    if(ret && !x->link_failed && !x->resync_needed && (!finish_sent || wire_status))
    {
        /* ABORT 本身失败就标记链路失效，不能假设两端已经释放同一事务。 */
        if(sfile_control(x, SFILE_ABORT, 0, NULL, 0))
        {
            x->link_failed = true;         /* 无法确认取消结果时，链路状态已不可信。 */
        }
    }

    /* 阶段 8｜检查恢复和最终授权。完整配对边界上才可运行 sfile_resync；恢复仅允许下一任务重新查询。硬错误会跳过继续发钟，由统一清理停止驱动。 */
    if(x->resync_needed && !x->link_failed)
    {
        /* 尝试有限重同步只决定后续任务是否可用，保留原任务失败。 */
        int recovery = sfile_resync(x);
#if P4_V220_DONE_RESYNC
        /* Both fresh RESYNC acknowledgements must already have passed. */
        resynced = recovery == 0;
#endif
        if(recovery)                       /* RESYNC 未获确认时隔离链路；清理仍须继续关闭硬件。 */
        {
            x->link_failed = true;         /* 重同步失败将阻止后续普通事务。 */
            shell_error(sh, "SPI RESYNC FAIL ret=%d; link quarantined", recovery);
        }
    }

    /* 链路仍可用才等下一次 READY 以确认收尾位置，失效时直接关环。 */
    if(!x->link_failed)
    {
        /* 清理前观察从机最终重新就绪，不消耗下一命令的令牌。 */
        end_ret = sfile_wait_ready(x);

        /* 收尾等待 READY 失败时标记链路失效，防止下次错误沿用授权。 */
        if(end_ret)
        {
            x->link_failed = true;         /* 最终无法重新就绪是链路故障。 */
        }

        if(!ret)                           /* 仅当前面没有首错时才向上传递最终 READY 错误。 */
        {
            ret = end_ret;                 /* 没有早先错误时返回末次 READY 的失败。 */
        }
    }
#ifdef SPI_LINK_BOOT_SYNC
close_driver:
#endif

    /* 阶段 9｜释放硬件和暂存区。先 close 环形驱动、再恢复 READY 引脚，随后擦除 params、归还堆内存并解唤醒锁。各入口只回收已取得的资源，保留先发生的错误。 */
    sfile_probe_regs(x, 2);

    /* 关闭 SPI2 环形会话并记录两侧寄存器快照。 */
    end_ret = spi_acts_spi2_circular_close(x->dev);
    sfile_probe_regs(x, 3);                /* 采集关闭后的寄存器供独立对照。 */

#ifdef SPI_LINK_BOOT_SYNC
    if(end_ret)                            /* 驱动关闭出错就锁存启动硬故障，后续命令将拒绝开环。 */
    {
        sfile_boot_hard_fault = true;      /* 驱动关闭失败是硬错误，不能依靠新信标解锁。 */
    }
#endif

    /* 驱动无法正常关闭时标记此事务的链路失效，供上层区分业务失败。 */
    if(end_ret)
    {
        /* 即使业务数据确认成功，关闭驱动失败仍属于链路异常。 */
        x->link_failed = true;
    }

    if(!ret)                               /* 传输成功时采用关环结果，已有传输错误则保留首错。 */
    {
        ret = end_ret;                     /* 清理故障仅在没有更早错误时替代返回码。 */
    }
end_ready:

    /* 区分业务错误和不确定的硬件状态，再清理 READY 资源。 */
    end_ret = swap_ready_end(!opened || x->link_failed ? (ret ? ret : -EIO) : 0);

    /* 保留原有事务错误，只有此前成功才把 READY 收尾错误作为最终结果。 */
    if(!ret)
    {
        /* 保留原业务故障，正常业务则仍须确认 READY 清理成功。 */
        ret = end_ret;
    }
unlock: {
    volatile uint8_t *p = params;          /* 通过逐字节写擦除本次控制参数。 */
    unsigned int i;

    for(i = 0; i < SFILE_DATA_BYTES; ++i)
    {
        p[i] = 0;                          /* 擦除整个暂存区后返回应用堆。 */
    }
    k_heap_free(&sys_mem_pool, params);    /* 释放与开启会话前配对取得的常规堆块。 */
}
    sys_wake_unlock(FULL_WAKE_LOCK);       /* 资源和线路操作结束，允许系统恢复正常休眠。 */

    if(x->http)                            /* 只有通用 HTTP 上下文需要回传线状态和链路故障快照。 */
    {
        /* HTTP 适配层通过此字段区分链路故障和网络错误。 */
        x->http->link_failed = x->link_failed;

        /* 原始线上状态留给上层区分交付和 HTTP 失败。 */
        x->http->wire_status = wire_status;
#if P4_V220_DONE_RESYNC
        x->http->resync_confirmed = resynced && opened && !end_ret && !x->link_failed &&
            !x->half_pair && !x->resync_active && !x->resync_needed && !s_ready_faulted;
#endif

        /* 链路已失效、仍待重同步或 READY 收尾出错，任何一种都标记 transport_fault。 */
        if(x->link_failed || x->resync_needed || end_ret)
        {
            /* 若曾重建或清理失败，显式传回上层，不能误判网络可重试。 */
            x->http->transport_fault = true;
        }
    }

    /* 阶段 10｜报告交付证据。区分本地已发送、从机已确认和远端结果未知。诊断计数仅反映本次 tid，遇 FINISH 确认丢失时由上层沿用文件 ID 对账。 */
    elapsed = k_uptime_get_32() - start;
#if P4_INIT_TRACE && defined(SPI_LINK_BOOT_SYNC)
    if(x->device_info)
    {
        shell_print(sh, "P4INIT B tid=%u beacon=%d prior=%u sync=%d void=%u status=%u ret=%d",
                    x->tid, boot, (unsigned int)previous_session, diag_sync_ret,
                    (unsigned int)diag_voided, (unsigned int)wire_status, ret);
    }
#endif

    /* 使用实际有效文件字节数和持续毫秒计算吞吐。 */
    shell_print(sh,
                "SPI FILE tid=%u bytes=%u transfers=%u resent=%u ms=%u Bps=%u ready_us=%llu status=%u ret=%d",
                x->tid, x->size, x->transfers, x->resent, elapsed,
                !ret && elapsed ? (uint32_t)((uint64_t)x->size * 1000u / elapsed)
                                : 0u,
                (unsigned long long)x->ready_us, wire_status, ret);

    /* 无外部数据源表示使用生成器，额外报告校验与测试修复统计。 */
    if(!x->source)
    {
        shell_print(sh, "SPI FILE TEST groups=%u crc32=%08x %s", x->groups, x->crc ^ UINT32_MAX,
                    ret ? "FAIL" : "PASS");

        /* 配置了具体坏块号才输出它和补发结果，哨兵值表示跳过。 */
        if(x->bad_block != UINT32_MAX)
        {
            shell_print(sh, "SPI FILE TEST bad_block=%u repaired=%u", x->bad_block,
                        (unsigned int)x->repaired_bad_block);
        }
    }

    /* 输出最长 READY 等待对应的命令和索引，帮助区分卡在数据、组确认还是远端提交。 */
    shell_print(sh, "SPI FILE READY max_us=%u after_type=%u after_index=%u timeout_ms=%u", x->peak_ready_us,
                x->peak_type, x->peak_index, x->peak_timeout_ms ? x->peak_timeout_ms : SFILE_READY_TIMEOUT_MS);

    /* URL 或通用 HTTP 上传才报告组忙与确认等待，用来观察网络背压。 */
    if(x->url || x->http)
    {
        shell_print(sh, "SPI HTTP FLOW tid=%u group_busy=%u group_wait_ms=%u group_peak_ms=%u groups=%u group_blocks=%u",
                    x->tid, x->group_busy, x->group_wait_ms, x->group_peak_ms, x->groups,
                    x->http && x->http->group_blocks == SFILE_HTTP_GROUP_MAX ? SFILE_HTTP_GROUP_MAX : SFILE_GROUP);
    }

    if(!name)                              /* 未指定落盘名时输出 RAM 交付的正文与控制等待分项。 */
    {
        /* 用全部 READY 等待减去数据等待，得控制等待开销。 */
        shell_print(sh, "SPI RAM READY data_us=%llu control_us=%llu", (unsigned long long)x->data_ready_us,
                    (unsigned long long)(x->ready_us - x->data_ready_us));
    }

    if(pair)                               /* 成对会话才报告完整槽对计数及物理交换块数。 */
    {
        shell_print(sh, "SPI PAIR HOST pairs=%u blocks=%u", x->pairs, x->transfers);
    }

    /* READY 已隔离且结果为超时时，打印等待前最后的帧类型与索引。 */
    if(s_ready_faulted && ret == -ETIMEDOUT)
    {
        shell_warn(sh, "SPI FILE READY timeout after_type=%u after_index=%u", x->last_type, x->last_index);
    }

    /* FINISH 已发送而没有收到明确状态时，远端提交结果未知。 */
    if(finish_sent && ret && !wire_status)
    {
        /* 文件 FINISH 结果不明且有文件名时，提示按对应远端目标核实落盘结果。 */
        if(name)
        {
            shell_warn(sh, "FINISH outcome unknown. Check spi_rx_%s on UMA503.", name);
        }
        else
        {
            shell_warn(sh, "%s FINISH result was not confirmed.", (x->url || x->http) ? "HTTPS" : "RAM");
        }
    }

#ifdef SPI_LINK_BOOT_SYNC
    /* 驱动或 READY 回收失败时保留原链路错。只有确认资源归还，调用方才能取得新事务号。 */
    if(restart_device && !end_ret && !x->link_failed && !s_ready_faulted)
    {
        return SFILE_DEVICE_QUERY_RESTART;
    }
#endif
    return ret;                            /* 返回首个业务、传输或必要清理错误。 */
}

/**
 * @brief        为现有诊断命令按值传入发送状态并执行文件会话。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  x     [输入]按值复制的发送器及其源和回调。
 * @param  name  [输入]可空的目标落盘名。
 * @param  pair  [输入]是否要求配对。
 * @param  hz    [输入]SPI 请求频率，Hz。
 * @retval       0 成功，负值沿用 sfile_run_context 的错误。
 * @note         常规诊断入口按值接收发送器。P4 直接传堆中发送器地址，节省串口 Shell 的栈空间。
 */
static int sfile_run(const struct shell *sh, struct sfile_sender x, const char *name, bool pair, uint32_t hz)
{
    /* 上下文本身是副本，内部所指的文件、回调和响应对象由调用者持有。
     * 将副本地址交由实际发送逻辑，旧诊断调用方式保持一致。 */
    return sfile_run_context(sh, &x, name, pair, hz);
}

#if P4_V217_LIVE || P4_V217_QUIET_TRACE
/* W52 GPIO60 drives MOSI. The caller owns the transfer lock across this exchange. */
static int sfile_run_w52_post(const struct shell *sh, struct sfile_sender *x)
{
    const uint32_t reg = GPION_CTL(60);
    uint32_t original = sys_read32(reg);
    if((original & GPIO_CTL_MFP_MASK) != 3u) /* SPI2 mux */
        return -EBUSY;
    uint32_t active = (original & ~GPIO_CTL_PADDRV_MASK) | GPIO_CTL_PADDRV_LEVEL(1);
    sys_write32(active, reg);
    int ret = -EIO;
    if(sys_read32(reg) == active)
        ret = sfile_run_context(sh, x, NULL, true, 2300000u);
    sys_write32(original, reg);
    if(sys_read32(reg) != original) {
        x->link_failed = true;
        return -EIO;
    }
    return ret;
}
#endif

/**
 * @brief          只读打开本地文件，验证范围后将整个文件或选定字节交付从机。
 * @param  sh      [输入]本次命令的有效 Shell 实例。
 * @param  path    [输入]本地文件路径。
 * @param  name    [输入]普通复制模式的远端名，其他模式可空。
 * @param  url     [输入]旧 HTTPS 命令的 URL，其余模式可空。
 * @param  offset  [输入]本地文件起始字节偏移。
 * @param  length  [输入]网络请求体长度，单位字节。
 * @param  http    [输入输出]可空，通用 HTTP 规格与结果上下文。
 * @retval         0 成功，-EFBIG 或 -EINVAL 表示大小、范围无效，其他值为文件或传输错误。
 * @note           普通文件发送使用整文件；HTTP/HTTPS 使用 offset 和 length 的指定窗口。
 * @note           阶段 1 打开源文件 → 2 核对读取范围 → 3 关闭文件句柄。
 */
static int sfile_send_path(const struct shell *sh, const char *path, const char *name, const char *url,
                           uint32_t offset, uint32_t length, struct sfile_http_files *http)
{
    /* source：记录首读的预期游标，文件定位成功后从这个位置顺序读取。
     * 块号换算成绝对文件位置时，以请求给出的 offset 为起点。 */
    struct sfile_file_source source = {.offset = offset,
                                       .position = offset};

    /* x：先选通用 HTTP，其次选直传 HTTPS；均未提供时走普通文件开始流程。
     * 逐块调用文件读取器；它通过 source 中的句柄和基址寻找正文。 */
    struct sfile_sender x = {.read_block = sfile_read_file,

                             /* 借用本函数栈上的文件状态，在同步传输和补发期间保持有效。 */
                             .source           = &source,

                             /* 旧版 HTTPS 直传时把此 URL 写入开始帧。 */
                             .url              = url,

                             /* 通用 HTTP 模式从这个对象取得请求规格并交回响应；普通文件传输允许为空。 */
                             .http             = http,
                             .delivery_command = http ? SFILE_START_HTTP : (url ? SFILE_START_HTTPS : 0)};
    off_t size;                /* size：使用文件系统的偏移类型读取源文件字节数。 */
    int ret;                   /* ret 保存打开、定位和传输结果，收尾关闭源文件后交还调用者。 */

    /* 阶段 1｜打开源文件。打开源文件并量出大小，检查相对范围后复位到所需位置，再把句柄作为块源。 */
    fs_file_t_init(&source.file);

    /* 只读打开用户指定的本地源。 */
    ret = fs_open(&source.file, path, FS_O_READ);
    if(ret)                    /* 源文件打开失败直接返回文件系统错误，此时无需关闭句柄。 */
    {
        return ret;
    }

    /* 阶段 2｜核对读取范围。通过定位到文件末尾让 fs_tell 返回其长度。 */
    ret = fs_seek(&source.file, 0, FS_SEEK_END);
    if(!ret)                   /* 成功定位末尾才能用 fs_tell 求真实长度并校验选区。 */
    {
        /* 通过文件尾位置获得完整大小，随后验证请求范围。 */
        size = fs_tell(&source.file);

        /* 取长结果为负或超过协议上限，按 -EFBIG 拒绝传输并收尾关文件。 */
        if(size < 0 || (uint64_t)size > SFILE_MAX_SIZE)
        {
            ret = -EFBIG;      /* 负的当前位置或超过 31 位的文件大小无法编码。 */
        }

        /* 用剩余字节数检查长度，避免计算 offset+length 的回绕。 */
        else if(offset > (uint32_t)size ||
                length > (uint32_t)size - offset)
        {
            ret = -EINVAL;     /* 指定窗口超出文件实际范围。 */
        }
        else
        {
            /* 网络模式只发选定范围，普通落盘发送整份文件。 */
            x.size = (url || http) ? length : (uint32_t)size;

            /* 读取正文前必须从选定的绝对偏移开始。 */
            ret    = fs_seek(&source.file, offset, FS_SEEK_SET);

            /* 文件长度、选区和定位均有效才交给 sfile_run；无论结果如何随后关源文件。 */
            if(!ret)
            {
                /* 网络交付选择配对和专用时钟，普通落盘选默认时钟。 */
                ret = sfile_run(sh, x, name, url || http, (url || http) ? SFILE_HTTPS_HZ : SFILE_DEFAULT_HZ);
            }
        }
    }

    /* 阶段 3｜关闭文件句柄。文件一旦打开，定位失败、范围不合法和传输完成都会经过这里；向上层返回此前记录的状态。 */
    fs_close(&source.file);    /* 任一进入文件传输的分支结束后关闭源句柄。 */
    return ret;
}

/**
 * @brief        从本地文件系统读取整文件并在从机按指定名称落盘。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]本地路径、远端文件名。
 * @retval       0 完成，-EINVAL 为参数错误，其他负数为文件或传输错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2file, ...) 分派。
 */
static int shell_spi2file(const struct shell *sh, size_t argc, char *argv[])
{
    /* 使用普通单块文件模式和缺省请求频率。 */
    if(argc != 3)
    {
        return -EINVAL;    /* 文件复制要求本地源路径和远端名两项。 */
    }

    /* 普通落盘命令不设置 URL 和 HTTP 结果上下文。 */
    return sfile_send_path(sh, argv[1], argv[2], NULL, 0, 0, NULL);
}

/**
 * @brief        把本地文件指定字节范围作为 HTTPS PUT 正文。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]本地路径、偏移、长度、目的 URL。
 * @retval       0 完成，负值为参数、文件、传输或远端错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2putfile, ...) 分派。
 */
static int shell_spi2putfile(const struct shell *sh, size_t argc, char *argv[])
{

    /* offset 是源文件内的字节偏移，length 是 PUT 正文的非零字节数。 */
    unsigned long offset, length;

    /* end 指向解析 offset 或 length 后的首个剩余字符，用于拒绝带单位或夹杂文字的输入。 */
    char *end;

    /* 需要命令名、路径、偏移、长度和 URL，偏移与长度首字符也都须为数字。 */
    if(argc != 5 || argv[2][0] < '0' || argv[2][0] > '9' || argv[3][0] < '0' || argv[3][0] > '9')
    {
        return -EINVAL;
    }

    /* 起点和长度分别完整解析，调用层不接受符号或尾随字符。 */
    offset = strtoul(argv[2], &end, 10);

    /* 偏移若含残余字符或超过协议可表示范围则退出，允许从字节零开始。 */
    if(*end || offset > SFILE_MAX_SIZE)
    {
        return -EINVAL;
    }

    length = strtoul(argv[3], &end, 10);    /* 将要求交付的正文长度作为十进制字节数读取。 */

    /* 长度有尾随字符、为零或超过协议容量都拒绝 PUT。 */
    if(*end || !length || length > SFILE_MAX_SIZE)
    {
        return -EINVAL;
    }

    /* 将已核对的范围以及命令传入的目标 URL 交给公共文件源路径。 */
    return sfile_send_path(sh, argv[1], NULL, argv[4], (uint32_t)offset, (uint32_t)length, NULL);
}

/**
 * @brief        从规格文件和源文件范围构建 HTTP 请求，并保存分页响应。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]规格路径、源路径、字节偏移、长度及新结果路径。
 * @retval       0 完成，-EEXIST 为结果已存在，其他负值为参数、文件或传输错误。
 * @note         规格和源文件只读；新结果文件可能已包含故障前写入的响应页。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2http, ...) 分派。
 * @note         阶段 1 校验文件范围 → 2 检查目标并打开规格 → 3 创建结果并发送范围 → 4 关闭规格句柄。
 * @note         请求规格文件包含方法、URL 和原始 HTTP 头，Shell 这里只需要输入本地路径和文件范围。
 */
static int shell_spi2http(const struct shell *sh, size_t argc, char *argv[])
{

    /* http：起始没有结果、回调和诊断标记，只安装后面打开的文件。 */
    struct sfile_http_files http = {0};

    /* existing：用于检查结果路径是否已经存在的文件系统元数据缓存。 */
    struct fs_dirent existing;

    /* offset 是源文件起读的字节偏移，length 是本次 HTTP 正文的字节数。 */
    unsigned long offset, length;

    off_t spec_size;         /* spec_size：规格的文件系统长度先保留原生类型，再核对线上容量。 */
    char *end;               /* end 由 strtoul 返回，供偏移和长度校验检查整个参数是否用尽。 */

    /* ret 保留业务或文件操作错误，close_ret 单独记录关闭结果，以免覆盖前一个错误。 */
    int ret, close_ret;

    /* 阶段 1｜校验文件范围。Shell 的 offset、length 是十进制字节数，拒绝溢出、零长度和尾随字符，再接触文件系统。 */
    if(argc != 6 || argv[3][0] < '0' || argv[3][0] > '9' || argv[4][0] < '0' || argv[4][0] > '9')
    {
        return -EINVAL;
    }

    offset = strtoul(argv[3], &end, 10);

    /* 请求正文偏移必须完整解析且在 SFILE_MAX_SIZE 范围内。 */
    if(*end || offset > SFILE_MAX_SIZE)
    {
        return -EINVAL;
    }

    length = strtoul(argv[4], &end, 10);

    /* 拒绝含尾随内容、为零或超过协议上限的 HTTP 正文长度。 */
    if(*end || !length || length > SFILE_MAX_SIZE)
    {
        return -EINVAL;
    }

    /* 阶段 2｜检查目标并打开规格。结果路径必须不存在，规格长度由 SFILE_HTTP_META_MAX 限制。打开后的定位错误统一走 close_spec。 */
    ret = fs_stat(argv[5], &existing);

    /* 只接受结果路径尚不存在；已存在报 -EEXIST，其他文件系统错误原样返回。 */
    if(ret != -ENOENT)
    {
        return ret ? ret : -EEXIST;
    }

    /* 初始化只读规格句柄。 */
    fs_file_t_init(&http.spec);

    /* 初始化新结果文件句柄。 */
    fs_file_t_init(&http.result);

    /* 以只读方式打开用户指定的规格文件。 */
    ret = fs_open(&http.spec, argv[1], FS_O_READ);
    if(ret)                  /* 无法以只读方式打开规格文件就退出，此时结果文件尚未创建。 */
    {
        return ret;
    }

    /* 定位文件尾以取得元数据总长度。 */
    ret = fs_seek(&http.spec, 0, FS_SEEK_END);
    if(ret)                  /* 规格文件无法定位至尾部时转 close_spec，保留定位错误。 */
    {
        goto close_spec;
    }

    /* 规格文件不能为空或超过传输层元数据总上限。 */
    spec_size = fs_tell(&http.spec);

    /* 规格文件为空、取长失败或超出 SFILE_HTTP_META_MAX 均转 close_spec。 */
    if(spec_size <= 0 || spec_size > (off_t)SFILE_HTTP_META_MAX)
    {
        ret = -EINVAL;
        goto close_spec;
    }

    /* 通过上限检查后规格长度可安全装入线上 16 位字段。 */
    http.spec_size = (uint16_t)spec_size;

    /* 从文件开头顺序传规格，而非从刚测得的文件末尾读。 */
    ret            = fs_seek(&http.spec, 0, FS_SEEK_SET);
    if(ret)                  /* 规格无法回到起始位置就关闭，防止从末尾开始读元数据。 */
    {
        goto close_spec;
    }

    /* 阶段 3｜创建结果并发送范围。结果文件接收 SFILE_HTTP_READ 回读的页。即使传输失败也关闭结果句柄，传输已成功时保留关闭错误。 */
    ret = fs_open(&http.result, argv[5], FS_O_CREATE | FS_O_WRITE);
    if(ret)                  /* 结果文件创建失败时只须由 close_spec 关闭已打开的规格文件。 */
    {
        goto close_spec;
    }

    /* 交付指定源文件范围，结果页交给刚创建的结果文件。 */
    ret       = sfile_send_path(sh, argv[2], NULL, NULL, (uint32_t)offset, (uint32_t)length, &http);

    /* 优先保留传输错误，传输成功时仍检查结果文件收尾。 */
    close_ret = fs_close(&http.result);

    if(!ret)                 /* 传输没有首错才采纳结果文件关闭错误，否则保留传输原因。 */
    {
        ret = close_ret;     /* 正常传输还必须成功关闭结果句柄。 */
    }

    /* 阶段 4｜关闭规格句柄。此标签只在规格已打开后可达；通过同一出口归还句柄，把前面保存的错误交还 Shell。 */
close_spec:
    fs_close(&http.spec);    /* 收尾时也释放只读规格文件。 */
    return ret;
}

/**
 * @brief              校验块数和可选坏块编号，执行生成数据的诊断传输。
 * @param  sh          [输入]本次命令的有效 Shell 实例。
 * @param  blocks_arg  [输入]十进制块数 1～10000。
 * @param  bad_arg     [输入]可空的十进制坏块编号，从零开始。
 * @param  name        [输入]可空的从机落盘名。
 * @param  pair        [输入]是否使用配对。
 * @param  hz          [输入]请求时钟，Hz。
 * @retval             0 成功，-EINVAL 为范围或格式错误，其他负数来自文件会话。
 * @note               阶段 1 校验生成块数 → 2 校验可选损坏块号 → 3 换算正文字节数并启动传输。
 */
static int sfile_run_generated(const struct shell *sh, const char *blocks_arg, const char *bad_arg,
                               const char *name, bool pair, uint32_t hz)
{
    /* 坏块只在首次发送时破坏 CRC，再检查位图是否驱动对应补发。 x：默认没有待破坏的块，只有命令显
     * 式指定时才破坏首次发送。

     * 以块号生成确定性载荷，补发时能重建原块内容。 */
    struct sfile_sender x = {.read_block = sfile_read_generated,
                             .bad_block = UINT32_MAX};

    /* blocks 指定生成多少数据块，bad 是可选坏块的零基编号；有效编号须小于 blocks。 */
    unsigned long blocks, bad;
    int ret;
    char *end;                          /* end 用于核对块数和坏块号是否完整解析成十进制数。 */

    /* 阶段 1｜校验生成块数。生成块数须以数字开头，拒绝空串或有符号前缀。 */
    if(blocks_arg[0] < '0' || blocks_arg[0] > '9')
    {
        return -EINVAL;
    }

    /* 块数为十进制，限制到一万块以控制诊断规模。 */
    blocks = strtoul(blocks_arg, &end, 10);

    /* 块数须完整解析且落在 1～10000，超出不启动生成器。 */
    if(*end || !blocks || blocks > 10000u)
    {
        /* 块数必须在 1 至 10000 以内且不含尾随字符。 */
        return -EINVAL;
    }

    /* 阶段 2｜校验可选损坏块号。 */
    if(bad_arg)                         /* 只有传入坏块号才配置注入，未传时沿用哨兵正常发送。 */
    {
        /* 坏块参数首字符须为数字，禁止把空串或符号当作块零。 */
        if(bad_arg[0] < '0' || bad_arg[0] > '9')
        {
            return -EINVAL;
        }

        /* 解析用户指定的零基坏块号。 */
        bad = strtoul(bad_arg, &end, 10);
        if(*end || bad >= blocks)       /* 坏块号必须解析至末尾且小于总块数，否则没有对应数据块。 */
        {
            return -EINVAL;
        }

        x.bad_block = (uint32_t)bad;    /* 本次发送器只在这个块首次发送时破坏 CRC。 */
    }

    /* 阶段 3｜换算正文字节数并启动传输。生成模式每个数据块都是完整的 480 字节。 */
    x.size = (uint32_t)blocks * SFILE_DATA_BYTES;

#ifdef CONFIG_EPD_SPI3
    static struct epd_ready_samples samples;
    if (pair && !name && blocks == 32 && !bad_arg) {
        samples.count = samples.dropped = 0;
        x.epd_waits = &samples;
    }
#endif
    if(pair && !name && blocks > 1u)
    {
        x.pair_tx = k_heap_alloc(&sys_mem_pool, SWAP_BLOCK_SIZE, K_NO_WAIT);
        if(!x.pair_tx)
        {
            return -ENOMEM;
        }
        memset(x.pair_tx, 0, SWAP_BLOCK_SIZE);
        shell_print(sh, "SPI RAM TX V1.1 staged=2");
    }

    /* Only the explicit diagnostic build changes spi2rampair's acceptance.
     * All output is deferred until sfile_run has closed DMA and released READY. */
#if defined(SPI_LINK_RX_AUDIT) && SPI_LINK_RX_AUDIT
    if(pair && !name)
    {
        struct sfile_rx_audit *a = k_heap_alloc(&sys_mem_pool, sizeof(*a), K_NO_WAIT);
        if(!a)
        {
            if(x.pair_tx) k_heap_free(&sys_mem_pool, x.pair_tx);
            return -ENOMEM;
        }
        memset(a, 0, sizeof(*a));
        x.rx_audit = a;
        shell_print(sh, "SPI RX AUDIT V1 strict=1 first_fault=512 pair_boundary=1");
        ret = sfile_run(sh, x, name, pair, hz);
        shell_print(sh, "SPI RX AUDIT invalid=%u captured=%u ret=%d",
                    a->invalid, (unsigned int)a->captured, ret);
        if(a->captured)
        {
            shell_print(sh, "SPI RX FIRST tid=%u frame=%u half=%u tx_type=%u tx_index=%u",
                        a->tid, a->frame, a->half, a->tx_type, a->tx_index);
            shell_print(sh, "SPI RX CRC len=%u received=%04x calculated=%04x available=%u",
                        a->length, a->received_crc, a->calculated_crc,
                        (unsigned int)a->crc_available);
            shell_print(sh, "SPI RX FIRST raw bytes=512 offsets=hex");
            shell_hexdump(sh, a->rx, sizeof(a->rx));
        }
        memset(a, 0, sizeof(*a));
        k_heap_free(&sys_mem_pool, a);
    }
    else
#endif
    {
        ret = sfile_run(sh, x, name, pair, hz);
    }
    if(x.pair_tx)
    {
        memset(x.pair_tx, 0, SWAP_BLOCK_SIZE);
        k_heap_free(&sys_mem_pool, x.pair_tx);
    }
#ifdef CONFIG_EPD_SPI3
    if (x.epd_waits) {
        shell_print(sh, "EPD11 READY samples=%u dropped=%u ret=%d", samples.count, samples.dropped, ret);
        for (unsigned i = 0; i < samples.count; ++i)
            shell_print(sh, "EPD11 wait index=%u us=%u", i, samples.us[i]);
    }
#endif
    return ret;
}

/**
 * @brief        生成按块可复算的文件用于验证从机写入和缺块补传。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]块数、目标文件名、可选坏块号。
 * @retval       0 成功，负值来自参数或文件会话。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2filetest, ...) 分派。
 */
static int shell_spi2filetest(const struct shell *sh, size_t argc, char *argv[])
{
    /* 远端有文件名，命令可选择一次破坏指定块 CRC。 */
    if(argc != 3 && argc != 4)
    {
        return -EINVAL;
    }

    /* 有目标名时让从机执行落盘诊断。 */
    return sfile_run_generated(sh, argv[1], argc == 4 ? argv[3] : NULL, argv[2], false, SFILE_DEFAULT_HZ);
}

/**
 * @brief        用生成数据验证不落盘的单块授权路径。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]argv[0] 为子命令名；argv[1] 是十进制块数字符串；可选的 argv[2] 是从零起算的注错块号。
 * @retval       0 成功；-EINVAL 表示参数项数、数字格式或范围错误；其他负值来自文件会话。
 * @note         可指定一块首次发送时破坏 CRC，验证接收位图和补传。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2ram, ...) 分派。
 */
static int shell_spi2ram(const struct shell *sh, size_t argc, char *argv[])
{
    /* 输入 app spi2ram 8 时，根命令已被 Shell 消耗，本函数收到两项：spi2ram 和 8。 */
    if(argc != 2 && argc != 3)
    {
        return -EINVAL;
    }

    /* 下层解析并校验十进制参数；省略坏块号时传空，目标文件名为空时对端在 RAM 中接收。
     * 只用从机 RAM 收块，按单块授权。 */
    return sfile_run_generated(sh, argv[1], argc == 3 ? argv[2] : NULL, NULL, false, SFILE_DEFAULT_HZ);
}

/**
 * @brief        用 RAM 数据运行每次授权两块的文件传输。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]块数、可选坏块号及可选 --hz 和频率。
 * @retval       0 成功，负值为参数、链路或远端错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2rampair, ...) 分派。
 */
static int shell_spi2rampair(const struct shell *sh, size_t argc, char *argv[])
{
    /* 可选 --hz 设置请求频率，驱动再检查实际时钟能否满足。 */
    unsigned long hz = SFILE_DEFAULT_HZ;     /* hz：无频率选项时沿用常规文件请求时钟。 */

    /* 参数足够且倒数第二项为 --hz 时消费末尾频率选项；省略则用默认时钟。 */
    if(argc >= 4 && strcmp(argv[argc - 2], "--hz") == 0)
    {
        const char *arg = argv[argc - 1];    /* 可选 --hz 后的最后一项是实际频率文本。 */
        char *end;

        if(arg[0] < '0' || arg[0] > '9')     /* 频率值须以十进制数字开头，否则不启动配对传输。 */
        {
            return -EINVAL;
        }

        hz = strtoul(arg, &end, 10);

        /* RAM 压测允许探索至 12.8 MHz；超过已验证的 8 MHz 需实机验证 DMA/FIFO。
         * 此处限制请求值，实际频率仍由 SPI2 驱动选择不超请求的分频档。 */
        if(*end || hz < 100000u || hz > 12800000u)
        {
            return -EINVAL;
        }

        /* 去掉已解析的两个频率选项，再按普通块数及坏块参数处理。 */
        argc -= 2;
    }

    /* 去掉可选频率后只接受块数和可选坏块号，多余或缺少参数均退出。 */
    if(argc != 2 && argc != 3)
    {
        return -EINVAL;
    }

    if(hz > 8000000u)
    {
        shell_print(sh, "SPI RAM experimental rate request=%u Hz; validated through 8000000 Hz; see SPI2 readback",
                    (unsigned int)hz);
    }

    /* 指定配对模式，每次 READY 提供两个 512 字节槽。 */
    return sfile_run_generated(sh, argv[1], argc == 3 ? argv[2] : NULL, NULL, true, (uint32_t)hz);
}

/**
 * @brief           构造流式或整组交付诊断，在指定延迟和故障位置运行。
 * @param  sh       [输入]本次命令的有效 Shell 实例。
 * @param  argc     [输入]含命令名在内的参数项数。
 * @param  argv     [输入]总字节数、保持毫秒数、可选注入位置。
 * @param  command  [输入]SFILE_START_STREAM 或 SFILE_START_DELIVERY。
 * @retval          0 成功，负值为参数、传输或远端交付错误。
 * @note            两种模式的注入单位不同，流式按字节偏移，普通交付按坏块号。
 * @note            阶段 1 校验长度和保持时间 → 2 检查故障注入位置 → 3 启动交付事务。
 */
static int sfile_run_delivery(const struct shell *sh, size_t argc, char *argv[], uint8_t command)
{
    /* x 是本次生成数据的发送上下文，传给 sfile_run；两个 UINT32_MAX 哨兵默认禁止注入。 */
    struct sfile_sender x = {
        /* 按块号现场生成测试正文，补发时可重新生成相同字节。 */
        .read_block       = sfile_read_generated,

        /* 坏块编号默认超出所有有效块，普通交付按原样发送。 */
        .bad_block        = UINT32_MAX,

        /* 默认不注入写失败；指定后最多写到该字节偏移，下次写入返回失败。 */
        .fail_at          = UINT32_MAX,

        /* 选择本次 START 帧的命令字，让从机区分整组交付与流式消费。 */
        .delivery_command = command,
    };

    /* size 是正文字节数，hold_ms 是对端保持时间（毫秒）；inject 在流式模式表示字节偏移，
     * 普通模式表示块号。
     */
    unsigned long size, hold_ms, inject;

    /* end 指向 strtoul 停止的位置。每次解析都用 *end 检查是否已到字符串结尾。 */
    char *end;

    /* 阶段 1｜校验长度和保持时间。argc 含命令名、正文字节数和保持毫秒数，只能再带一个故障位置。
     * argc 既不是 3 也不是 4 时返回 -EINVAL；参数全部通过才发送 START。
     */
    if(argc != 3 && argc != 4)
    {
        return -EINVAL;
    }

    /* 长度和保持时间的首字符都须为十进制数字；拒绝空串、符号和空格，
     * 避免 strtoul 将其视为有效输入。
     */
    if(argv[1][0] < '0' || argv[1][0] > '9' || argv[2][0] < '0' || argv[2][0] > '9')
    {
        return -EINVAL;
    }

    /* size 按字节计。尾随字符、零长度或超过一万块容量时返回 -EINVAL，不发送 START。 */
    size = strtoul(argv[1], &end, 10);
    if(*end || !size || size > 10000u * SFILE_DATA_BYTES)
    {
        return -EINVAL;
    }

    /* hold_ms 按毫秒计，允许为 0；尾随字符或超过 SFILE_DELIVERY_MAX_HOLD_MS 时返回 -EINVAL。 */
    hold_ms = strtoul(argv[2], &end, 10);
    if(*end || hold_ms > SFILE_DELIVERY_MAX_HOLD_MS)
    {
        return -EINVAL;
    }

    /* 阶段 2｜检查故障注入位置。第四项存在才覆盖默认哨兵，否则正常交付。 */
    if(argc == 4)
    {
        /* 故障位置首字符须是十进制数字，空串或符号不能当成合法的零号位置。 */
        if(argv[3][0] < '0' || argv[3][0] > '9')
        {
            return -EINVAL;
        }

        /* 故障位置必须完整解析；end 指向尾随字符时返回 -EINVAL，不发起交付。 */
        inject = strtoul(argv[3], &end, 10);
        if(*end)
        {
            return -EINVAL;
        }

        /* 命令字为 SFILE_START_STREAM 时按字节设置消费失败点，其余交付按数据块注入损坏。 */
        if(command == SFILE_START_STREAM)
        {
            /* 流式偏移从零计，等于或大于 size 已落在正文之外，拒绝启动。 */
            if(inject >= size)
            {
                return -EINVAL;
            }

            x.fail_at = (uint32_t)inject;      /* 流式模式的失败位置按正文内的字节偏移计算。 */
        }
        else
        {
            /* 普通交付按块计，向上取整包含不足一块的末尾；编号达到总块数就越界。 */
            if(inject >= (size + SFILE_DATA_BYTES - 1u) / SFILE_DATA_BYTES)
            {
                return -EINVAL;
            }

            x.bad_block = (uint32_t)inject;    /* 普通交付的故障位置按块编号计算。 */
        }
    }

    x.size    = (uint32_t)size;                /* 保存本次要交付的正文总字节数。 */
    x.hold_ms = (uint32_t)hold_ms;             /* 保存请求对端暂停消费的毫秒数。 */

    /* 阶段 3｜启动交付事务。sfile_run 以配对模式请求 8 MHz，接收端按 hold_ms 暂停消费；返回值交给 Shell。
     */
    return sfile_run(sh, x, NULL, true, 8000000u);
}

/**
 * @brief        执行整组消费和背压的 RAM 交付诊断。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]总字节数、保持毫秒数、可选坏块号。
 * @retval       0 成功，负值为参数、链路或交付错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2deliver, ...) 分派。
 */
static int shell_spi2deliver(const struct shell *sh, size_t argc, char *argv[])
{
    /* 申请 8 MHz，允许指定组交付保持时间和坏块。 普通交付路径可通过坏块检验位图补发。 */
    return sfile_run_delivery(sh, argc, argv, SFILE_START_DELIVERY);
}

/**
 * @brief        验证按流消费及指定字节位置失败时的错误回传。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]总字节数、保持毫秒数、可选失败字节偏移。
 * @retval       0 成功，负值为参数、链路或远端交付错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2stream, ...) 分派。
 */
static int shell_spi2stream(const struct shell *sh, size_t argc, char *argv[])
{
    /* 申请 8 MHz，保持时限受线上协议约束。 流式交付路径允许模拟消费者在某字节位置失败。 */
    return sfile_run_delivery(sh, argc, argv, SFILE_START_STREAM);
}

/**
 * @brief        生成指定长度正文，通过从机向命令给定的 URL 执行 HTTPS PUT。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]正的正文长度（字节）和 HTTPS URL。
 * @retval       0 成功，负值为大小、链路、设备或远端错误。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2put, ...) 分派。
 */
static int shell_spi2put(const struct shell *sh, size_t argc, char *argv[])
{

    /* x：通过 SFILE_START_HTTPS 将种子和 URL 一起传给从机。 */
    struct sfile_sender x = {
        /* 从块号生成 PUT 请求的正文，主机无需提前保存整份数据。 */
        .read_block       = sfile_read_generated,
        .bad_block        = UINT32_MAX,           /* 使用越界块号关闭测试坏块，保证本次正文完整。 */
        .delivery_command = SFILE_START_HTTPS,    /* 选用携带 URL 的旧式 HTTPS 开始命令。 */
    };

    /* size 记录生成的 PUT 正文长度（字节），通过范围检查后写入 x.size。 */
    unsigned long size;

    /* end 指向十进制长度后的第一个字符，用于拒绝尾随内容。 */
    char *end;

    /* 需要命令名、正文大小和 URL，大小的首字符须为十进制数字。 */
    if(argc != 3 || argv[1][0] < '0' || argv[1][0] > '9')
    {
        return -EINVAL;
    }

    size = strtoul(argv[1], &end, 10);

    /* 正文大小必须完整解析、非零且不超过一万块的容量，避免生成无效请求。 */
    if(*end || !size || size > 10000u * SFILE_DATA_BYTES)
    {
        return -EINVAL;
    }

    x.size = (uint32_t)size;                      /* 本次生成器恰好发送此字节数。 */
    x.url  = argv[2];                             /* 在本次同步 Shell 命令期间借用目标 URL 参数。 */
    return sfile_run(sh, x, NULL, true, SFILE_HTTPS_HZ);
}

#include "spi_link_put_probe.h"    /* 规格分段探针复用本文件已定义的发送器与 HTTP 元数据接口。 */
#ifdef P4_SPI_SOAK
#include "spi_link_soak.h"    /* 仅诊断构建启用三阶段离线 SPI 压测。 */
#endif

#endif
