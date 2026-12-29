/* 将板端资源文件、片上随机源及 UMA503 的设备查询和 HTTP 服务绑定到 P4 状态机；仅诊断资源构建启用。
 * Shell 由 shell_p4upload 进入上传业务，io.request 经 p4_spi_request 下沉至 sfile_run_context，再由 p4_spi_receive 回收响应。 */
#ifndef SPI_LINK_P4_H
#define SPI_LINK_P4_H
#if defined(P4_EMBEDDED_VALIDATION) || defined(P4_LOCAL_UPLOAD)
#include "p4_upload.h"     /* 业务状态机、录音描述及平台回调约定。 */
#ifdef P4_EMBEDDED_VALIDATION
#include "p4_fixture.h"    /* 配套构建提供录音元数据与设备签名所需配置。 */
#include <sdfs.h>          /* 通过 SDFS 读取 NOR 资源分区内的录音。 */
#endif
#if defined(P4_EMBEDDED_VALIDATION) || defined(P4_LOCAL_FAULT_TEST)
#include "p4_fault.h"      /* 每次命令独立的测试模式与触发位图。 */
#endif

/* P4 验证包可选择时钟对照；默认 4 MHz，请求 2.3 MHz 时使用 32 MHz HOSC 的 /14（约 2.286 MHz）。 */
#ifndef P4_SPI_TEST_HZ
#define P4_SPI_TEST_HZ SFILE_HTTPS_HZ
#endif

/* 拒绝未经此 P4 时钟对照路径支持的其他请求频率。 */
#if P4_SPI_TEST_HZ != 2300000u && P4_SPI_TEST_HZ != 4000000u
#error Unsupported P4 SPI test clock
#endif
#if P4_FILE10_DATA_HZ != SFILE_HTTPS_HZ && P4_SPI_TEST_HZ != SFILE_HTTPS_HZ
#error Fast FILE10 DATA requires 4 MHz PAIR controls
#endif

#if P4_V220_SCLK2
#if !P4_V217_LIVE || !P4_V220_RECOVERY || P4_V218_MEASURE || P4_V220_RESPONSE_LOSS
#error W52 SCLK trial requires a guarded live profile with no measurement or response injection
#endif
/* Caller holds the SPI lock. Change only the SCLK pad, never the mux or
 * clock divider. The nested POST helper still owns the MOSI pad. */
static int p4_w52_post_sclk2(const struct shell *sh, struct sfile_sender *x)
{
    const uint32_t reg = GPION_CTL(58);
    const uint32_t original = sys_read32(reg);
    if ((original & GPIO_CTL_MFP_MASK) != 3u)
        return -EBUSY;
    const uint32_t active = (original & ~GPIO_CTL_PADDRV_MASK) | GPIO_CTL_PADDRV_LEVEL(2);
    int ret = -EIO;
    sys_write32(active, reg);
    if (sys_read32(reg) == active)
        ret = sfile_run_w52_post(sh, x);
    sys_write32(original, reg);
    if (sys_read32(reg) != original) {
        x->link_failed = true;
        return -EIO;
    }
    return ret;
}
#endif

    /* 此适配层同步运行在串口 Shell 线程，与 P3 诊断串行执行，避免另分配常驻任务栈。 */
    struct p4_spi_source {
        const uint8_t *body;               /* 内存型 POST 的正文；录音 PUT 从 record 回读。 */
        const struct p4_record *record;    /* 指向可重读的源录音或选定分片。 */
        bool failed;                       /* 一旦底层读取失败，退出时按源错误分类。 */
    };
    struct p4_spi_context {
        const struct shell *shell;      /* 当前执行命令的串口 Shell。 */
#ifdef P4_LOCAL_UPLOAD
        bool group200;                 /* 只对本地录音的 PUT 请求扩大 SPI 分组。 */
#if P4_V217
        bool ats_tls;
#endif
#endif
#if P4_FILE10_PUT
        /* 本地命令选择的 PUT 注入类型。fired 在同一次 P4 上传的多次请求之间保留。 */
        enum p4_file10_test file10_test;
#if P4_R14_DIAG
        uint16_t pp_flags;
#endif
        bool file10_test_fired;
#if P4_FILE10_PACKED_REAL
        /* 本地 PUT 的 DATA SCK 请求值，单位 Hz。控制帧仍按 PAIR 节拍发送。 */
        uint32_t file10_hz;
#if P4_R14_DIAG
        struct p4_wait_log *wait_log;
#endif
#endif
#endif
        char *response;                 /* 由业务层提供的响应收集空间。 */
        unsigned int capacity, used;    /* 容量与已按连续偏移接收的字节数。 */
        bool response_error;            /* 回调发现乱序、重复、越界时置位。 */
#if defined(P4_EMBEDDED_VALIDATION) || defined(P4_LOCAL_FAULT_TEST)
#ifdef P4_LOCAL_FAULT_TEST
        bool pause_after_part;          /* 服务端确认首段后，留出手动重启窗口。 */
#endif
        struct p4_fault fault;          /* 当前命令的故障配置及一次性触发记录。 */
#endif
#ifdef P4_EMBEDDED_VALIDATION
        bool radio_sent;                /* 避免结果不明确时重复要求从机断开射频。 */
#endif

#ifdef P4_SPI_WITNESS_TEST
        bool witness_once;    /* 仅在专用验证构建破坏一次设备查询配对的见证字。 */
#endif

        /* 与 P4 工作区同在堆上，避免把传输上下文压入 2 KiB Shell 栈。 */
        struct p4_spi_source source;     /* 当前业务请求的数据源，供文件协议按块回读。 */
        struct sfile_http_files http;    /* 当前 HTTP 规格、状态和响应回调。 */
        struct sfile_sender sender;      /* 指针形式复用文件发送器，减少深调用栈中的副本。 */

        /* 设备查询的定长 20 字节临时响应。 */
        uint8_t device_info[SFILE_DEVICE_INFO_BYTES];
    };

/**
 * @brief         在开启栈初始化和栈信息时查询当前 Shell 线程剩余栈。
 * @param  c      [输入]包含 Shell 实例的任务上下文。
 * @param  stage  [输入]当前业务阶段名。
 * @retval        无。
 * @note          使用的是 SDK 的栈水位统计；未启用相应配置时无输出。
 */
#if !P4_R14_DIAG
static void p4_spi_stack(struct p4_spi_context *c, const char *stage)
{
    /* 两个栈统计选项均开启时才查询当前线程的剩余栈，查询成功才按 stage 打印；上传流程不依赖此诊断结果。 */
#if defined(CONFIG_INIT_STACKS) && defined(CONFIG_THREAD_STACK_INFO)
    size_t unused;    /* unused：在当前任务栈中仍未使用的字节数。 */
    /* 只有内核成功返回剩余栈字节数才打印。 */
    if(!k_thread_stack_space_get(k_current_get(), &unused))
    {
        shell_print(c->shell, "P4 STACK %s unused=%u", stage, (unsigned int)unused);
    }
#else
    (void)c;
    (void)stage;      /* 未配置水位检测时无需访问运行线程。 */
#endif
}
#endif

/**
 * @brief           将一页响应按连续偏移放入 P4 响应缓冲。
 * @param  context  [输入输出]本次请求的 p4_spi_context。
 * @param  offset   [输入]HTTP_READ 读回的响应正文偏移，必须等于已收字节数 used。
 * @param  data     [输入]至少 size 字节的分页数据。
 * @param  size     [输入]页内字节数。
 * @retval          0 成功，-EFBIG 为页偏移不连续或容量不足。
 */
static int p4_spi_receive(void *context, uint32_t offset, const uint8_t *data, unsigned int size)
{
    /* 503 向主机分页返回同一笔 HTTP 响应。调用者在 capacity 之外预留一字节补零，交给 JSON 解析器的字节数始终以 used 为准。 */
    struct p4_spi_context *c = context;          /* c：取回保存响应缓冲和游标的适配上下文。 */

    /* 只接受从 used 开始的下一页，减法检查剩余容量。 */
    if(offset != c->used || offset > c->capacity || size > c->capacity - offset)
    {
        c->response_error = true;                /* 锁存分页协议错误，避免被传输层状态覆盖。 */
        return -EFBIG;                           /* 拒绝重复、乱序或超长页面。 */
    }

    memcpy(c->response + offset, data, size);    /* 复制当前页到已检查的连续区间。 */
    c->used += size;                             /* 记录接收进度，供下一页核对起点。 */
    c->response[c->used] = 0;                    /* 每页收完都保留结尾零，实际数据长度仍看 used。 */
    return 0;                                    /* 此页已成功交给 P4 引擎的响应区。 */
}

/**
 * @brief           根据 SPI 协议块号回读当前 POST 正文或 PUT 分片。
 * @param  context  [输入输出]保存内存正文或录音描述的源上下文。
 * @param  index    [输入]本次 HTTP 正文内的零基 SPI 块号，每块至多 480 字节。
 * @param  data     [输出]至少 size 字节的缓冲。
 * @param  size     [输入]本块实际字节数。
 * @param  repair   [输入]补传标志，读取位置与首发相同。
 * @retval          0 成功，-EINVAL 为读取范围越界，其他失败来自录音回调。
 */
static int p4_spi_read(void *context, uint32_t index, uint8_t *data, unsigned int size, bool repair)
{
    /* PUT 先用块号算出分片内偏移，再由 part_read 加上云端指定的分片起点。补传沿同一路径重读，源读取失败会置 source.failed。
     * 补发回读同一位置，因此无需为 repair 单设数据源。 */
    (void)repair;
    struct p4_spi_source *source = context;    /* 识别当前请求是内存 POST 还是录音分片。 */

    /* 有 record 时由录音读取回调按块定位，否则从内存正文复制本块。 */
    if(source->record)
    {
        /* SPI 文件队列给的是块号，先按每块 480 字节折算偏移。 */
        uint32_t offset = index * SFILE_DATA_BYTES;
        int ret;                               /* 记录源范围检查或读取回调的结果。 */

        /* 起点越过录音末尾或本块长度超过剩余字节时拒绝回读，锁存源错误。 */
        if(offset > source->record->size || size > source->record->size - offset)
        {
            ret = -EINVAL;                     /* 使用剩余字节数判断本块是否超出所选分片。 */
        }
        else
        {
            /* 录音可由资源文件或分片窗口提供，通过其回调读取。 */
            ret = source->record->read(source->record->source, offset, data, size);
        }

        /* 范围校验或读取回调出错就锁存 failed，上层据此区分源文件和链路故障。 */
        if(ret)
        {
            source->failed = true;             /* 让传输层退出时能够上报源错误。 */
        }

        return ret;                            /* 保留本次范围读取的具体结果。 */
    }

    /* 内存型 POST 在同步调用期间保持有效，直接复制相应块。 */
    memcpy(data, source->body + index * SFILE_DATA_BYTES, size);
    return 0;                                  /* 内存正文的指定片段已拷进发送缓冲。 */
}

/**
 * @brief             把一次 P4 请求映射为文件协议 HTTP 事务，并区分源、协议、链路和网络错误。
 * @param  context    [输入输出]调用期间有效的 p4_spi_context。
 * @param  spec       [输入]以零结束的方法、URL 和头字段规格。
 * @param  body       [输入]内存正文；采用录音回读时为 NULL。
 * @param  record     [输入]可重复回读的录音分片；内存正文时为 NULL。
 * @param  length     [输入]正文长度，单位字节。
 * @param  response   [输出]至少 capacity+1 字节的响应目标，额外一字节用于补零。
 * @param  capacity   [输入]可接收的响应字节数，不含结尾零。
 * @param  received   [输出]实际接收字节数。
 * @param  http_code  [输出]HTTP 状态码，未获得时为零。
 * @retval            0 表示完整 2xx 响应及正常收尾，负 P4_ERR_* 表示错误类别。
 * @note              不在 SPI 适配层重放请求。已恢复的 CRC/RESYNC 故障仍使本次业务失败。
 * @note              由 shell_p4upload 绑定到 job->io.request，业务引擎经 io->request 间接调用。依据 A：SFILE_START_HTTP、p4_spi_read、p4_spi_receive。
 * @note              阶段 1 准备本次请求视图 → 2 绑定 SPI 数据回调 → 3 运行文件协议会话 → 4 核对完整性并归类。
 */
static int p4_spi_request(void *context, const char *spec, const uint8_t *body, const struct p4_record *record,
                          uint32_t length, char *response, unsigned int capacity, unsigned int *received,
                          unsigned int *http_code)
{
    /* 这一层把一笔云端 HTTP 请求拆为板间 SPI 交换，网络连接和服务器响应由 UMA503 处理。 */
    /* c：回调持有终端、响应收集区和文件传输适配对象。 */
    struct p4_spi_context *c      = context;

    /* http：通用 HTTP 描述存放在任务工作区，避免在栈上复制。 */
    struct sfile_http_files *http = &c->http;

    /* x：获取同一任务持有的发送器，以指针传至底层。 */
    struct sfile_sender *x        = &c->sender;

    /* ret 承接本次 SPI 文件会话结果；响应完整性及来源故障在返回前再分类。 */
    int ret;

    /* 阶段 1｜准备本次请求视图。长度和规格先受 SFILE_HTTP_META_MAX 等约束，再借用调用者的正文或录音、响应缓冲。回调同步完成后借用才结束。 */
    if(!length || strlen(spec) > SFILE_HTTP_META_MAX)
    {
        return P4_ERR_LOCAL;             /* 请求体须非空，规格必须能放入从机约定的元数据区。 */
    }

    /* 重置上一次 HTTP 传输的规格、发送器和源视图，回调在同一 Shell 线程同步执行。 */
    memset(http, 0, sizeof(*http));
#if P4_V217
    static const char init_prefix[] = "POST\n" P4_ORIGIN P4_INIT_PATH "\n";
    http->release_after_read = c->ats_tls && !record && !strncmp(spec, init_prefix, sizeof(init_prefix) - 1);
#endif
#ifdef P4_LOCAL_UPLOAD
    if(c->group200 && record)
    {
        http->group_blocks = SFILE_HTTP_GROUP_MAX;
    }
#endif
    memset(x, 0, sizeof(*x));            /* 清除上一次控制交换与配对诊断计数。 */

    /* 使之前的录音回读故障不遗留到本次请求。 */
    memset(&c->source, 0, sizeof(c->source));

    /* 保存内存正文字节的首地址，p4_spi_read 通过它取 JSON 等连续数据。 */
    c->source.body = body;

    /* 保存正文来源，调用者保证本次同步传输期间数据有效。 */
    c->source.record = record;           /* 保存录音数据源；分片 PUT 可经其 read 回调按偏移回读。 */

    /* 借用请求规格文本，SFILE 把方法、URL 和请求头分块发给从机。 */
    http->spec_data  = (const uint8_t *)spec;
    http->spec_size  = strlen(spec);     /* 规格长度只包括有效文本字节。 */

#ifdef P4_RADIO_TEST
    /* 只在本次任务尚未下发射频控制时注入。64 匹配 init 的 POST 路径，128 匹配 PUT 请求；
     * 其余请求照常发送。
     */
    if(!c->radio_sent &&
       ((c->fault.mode == 64u && !strncmp(spec, "POST\n" P4_ORIGIN P4_INIT_PATH "\n",
                                          sizeof("POST\n" P4_ORIGIN P4_INIT_PATH "\n") - 1)) ||
        (c->fault.mode == 128u && !strncmp(spec, "PUT\n", 4))))
    {
        /* 仅为这笔匹配的业务请求附加射频场景字节。 */
        http->radio_test = c->fault.mode == 64u ? 1u : 2u;
        c->radio_sent    = true;         /* 只下发一次射频诊断，I/O 结果未知时也不自动重复触发。 */
        shell_print(c->shell, "P4 RADIO request mode=%u; check COM6 for actual RF state", http->radio_test);
    }
#endif

    /* 阶段 2｜绑定 SPI 数据回调。p4_spi_read 供 sfile_send_data 取正文；p4_spi_receive 按连续偏
     * 移拼接响应页。读取源和写入响应的错误分别记录。 从机分段返回响应时，用 p4_spi_receive 检查
     * 偏移并拼接实收字节。
     */
    http->receive         = p4_spi_receive;
    http->receive_context = c;           /* 回调通过本次上下文找到目标缓冲、容量和写入进度。 */

    /* 让发送器从 http 对象取请求规格，并把 HTTP 状态与响应大小写回此处。 */
    x->http               = http;

    /* 将本次正文数据源交给 read_block，内存正文和录音文件共用取块路径。 */
    x->source             = &c->source;

    /* 每个正文数据块通过 p4_spi_read 从源获得。 绑定块读取入口，发送器按块号和有效长度向
     * p4_spi_read 索取正文。
     */
    x->read_block = p4_spi_read;

    /* 正常 P4 请求采用通用 HTTP 命令并关闭合成坏块。 */
    x->size             = length;        /* 规定从机应接收的正文字节数，末块可短于整帧载荷。 */
    x->bad_block        = UINT32_MAX;    /* 关闭合成坏块注入，正常上传不会主动破坏帧校验。 */

    /* 使用通用 HTTP 开始命令，把方法和目标地址交由请求规格描述。 */
    x->delivery_command = SFILE_START_HTTP;
#if P4_FILE10_PUT
    /* 分片回读仅用于预签 PUT。三个 POST 和设备查询始终使用 PAIR。 */
    x->put_file10 = record && !body && !strncmp(spec, "PUT\n", 4);

    /* 仅真实文件 PUT 借用响应区做十帧备帧缓冲。控制规格和响应区独立，避免准备 DATA 时覆盖待发请求。 */
    if(x->put_file10)
    {
        if(capacity < SFILE10_SLOTS * SWAP_BLOCK_SIZE)
            return P4_ERR_LOCAL;
        /* 请求规格已独立保存。响应区在正文阶段由发送器独占，FINISH 前归还。 */
        x->file10_frames = (uint8_t (*)[SWAP_BLOCK_SIZE])response;
        http->group_blocks = SFILE_GROUP;
        x->file10_test = c->file10_test;
#if P4_R14_DIAG
        BUILD_ASSERT(P4_RESPONSE_MAX >= SFILE10_SLOTS * SWAP_BLOCK_SIZE + sizeof(struct p4pp_host));
        BUILD_ASSERT((offsetof(struct p4_work, response) + SFILE10_SLOTS * SWAP_BLOCK_SIZE) %
                     __alignof__(struct p4pp_host) == 0);
        if(length > SFILE_GROUP * SFILE_DATA_BYTES)
        {
            if(c->pp_flags && capacity < SFILE10_SLOTS * SWAP_BLOCK_SIZE + sizeof(struct p4pp_host))
                return P4_ERR_LOCAL;
            x->pp_flags = c->pp_flags;
        }
#endif
        x->file10_test_fired = c->file10_test_fired;
#if P4_FILE10_PACKED_REAL
        x->file10_hz = c->file10_hz;
#if P4_R14_DIAG
        if(c->wait_log && length == P4_GAP_FILE_BYTES && record->size == length &&
           record->sha256 && !strcmp(record->sha256,
               "60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631") &&
           !strncmp(spec, "PUT\nhttps://", 12) && !c->pp_flags && p4_wait_rate(x->file10_hz))
        {
            x->wait_log = c->wait_log;
            /* The command owns the allocation and the selected mode.
             * Neither half of the last attempt is a retry accumulator. */
            const bool candidate = x->wait_log->candidate;
            const bool burst = x->wait_log->burst;
            memset(p4_wait_static, 0, sizeof(p4_wait_static));
            memset(x->wait_log, 0, sizeof(*x->wait_log));
            x->wait_log->candidate = candidate;
            x->wait_log->burst = burst;
        }
#endif
#endif
    }
#endif
    c->response         = response;      /* 保存业务提供的响应缓冲，后续响应页写入这里。 */
    c->capacity         = capacity;      /* 记录响应缓冲可写字节数，接收回调据此拒绝越界页。 */

    /* 新响应从偏移零开始累计，used 同时作为下一页的预期起点。 */
    c->used             = 0;
    c->response_error   = false;         /* 新请求尚未出现响应顺序或容量错误。 */
    response[0]         = 0;             /* 响应区初始为空字符串，实际长度按 used 更新。 */

#ifdef P4_SPI_DIAG

    /* 诊断快照从堆即时申请，内存不足时不开始 SPI 事务。 */
    http->diag = k_heap_alloc(&sys_mem_pool, sizeof(*http->diag), K_NO_WAIT);
    if(!http->diag)                      /* 无法分配诊断区时返回本地错误，此时尚未启动 SPI 事务。 */
    {
        return P4_ERR_LOCAL;
    }

    /* 清零快照有效计数，区分未采集的槽位。 */
    memset(http->diag, 0, sizeof(*http->diag));
#endif

    /* 阶段 3｜运行文件协议会话。sfile_run_context 负责驱动、READY 和远端 FINISH；可选诊断快照在会话结束后输出并释放，避免串口输出扰动时序。
     * 设备交付必须走配对文件协议，时钟由验证构建参数给出。 */
#if P4_V217_LIVE
    /* The signed control exchange is the same on both PUT routes.
     * Keep the W52 POST pad and clock profile for legacy uploads too. */
    if(body && !record && !strncmp(spec, "POST\n", 5))
#if P4_V220_SCLK2
        ret = p4_w52_post_sclk2(c->shell, x);
#else
        ret = sfile_run_w52_post(c->shell, x);
#endif
    else
#endif
        ret = sfile_run_context(c->shell, x, NULL, true, P4_SPI_TEST_HZ);
#if P4_FILE10_PUT
    if(x->put_file10)
        c->file10_test_fired = x->file10_test_fired;
#endif

#ifdef P4_SPI_DIAG
    {
        unsigned int i;

        /* 先查看 SPI 开始时的时钟、状态与引脚快照。 */
        const uint32_t *r = http->diag->initial;

        shell_print(c->shell, "P4 DIAG initial clk=%x ctrl=%x sta=%x pins=%x/%x/%x/%x", r[0], r[1], r[2], r[3],
                    r[4], r[5], r[6]);

        /* 事务已经结束，此时逐个打印保留下来的寄存器及帧头，不扰动现场的片选时序。 */
        for(i = 0; i < http->diag->count; ++i)
        {
            /* 每个样本对应长等待后的一次物理交换。 */
            const struct sfile_diag_sample *s = &http->diag->samples[i];

            r = s->regs;                 /* 接着解释该样本处的寄存器状态。 */
            shell_print(
                c->shell,
                "P4 DIAG pair=%u wait_us=%u transfer_us=%u cmd=%u clk=%x ctrl=%x sta=%x pins=%x/%x/%x/%x", i,
                http->diag->waited_us, s->transfer_us, s->command, r[0], r[1], r[2], r[3], r[4], r[5], r[6]);
            shell_print(c->shell, "P4 DIAG tx=%08x/%08x/%08x/%08x rx=%08x/%08x/%08x/%08x", s->tx[0], s->tx[1],
                        s->tx[2], s->tx[3], s->rx[0], s->rx[1], s->rx[2], s->rx[3]);
        }

        /* 打印完成后释放当前诊断包独享的快照。 */
        k_heap_free(&sys_mem_pool, http->diag);
        http->diag = NULL;               /* 释放后移除快照地址，避免下次请求使用失效对象。 */
    }
#endif

    /* 阶段 4｜核对完整性并归类。只有 response_complete 且累计字节与声明相同才算完整；源、协议、链路错误各自上报，仅远端网络错误交给业务退避。 */
    *received = c->used;

    /* 两项分别是主机已收的正文长度和 503 报告的 HTTP 状态，函数返回值另行反映本次传输结果。 */
    *http_code = http->http_code;

    /* 传输本身成功后仍须确认响应已收全，且累计字节与响应长度一致，否则报坏消息。 */
    if(!ret && (!http->response_complete || c->used != http->response_size))
    {
        ret = -EBADMSG;                  /* 即使传输返回正常，也必须收到所有声明的响应页。 */
    }

#if P4_R14_DIAG
    if(c->wait_log && x->put_file10)
    {
        struct p4_wait_log *d = x->wait_log;
        const bool ok = !ret && !c->source.failed && !c->response_error &&
                        !http->link_failed && !http->transport_fault &&
                        !http->wire_status && *http_code >= 200 && *http_code < 300;
        const char *stage = ok ? "OK" : c->source.failed ? "SOURCE" :
            c->response_error ? "RESPONSE" : http->transport_fault || http->link_failed ? "LINK" :
            http->wire_status == SFILE_SEND_FAILED ? "PEER_SEND" :
            http->wire_status == SFILE_HTTP_FAILED ? "PEER_HTTP" :
            d && d->control_error ? "GROUP_END" : ret ? "TRANSFER" : "HTTP";
        ++p4_put.attempts;
        if(ok)
            p4_put.success = x->tid;
        else if(!p4_put.first_failed)
            p4_put.first_failed = x->tid;
        p4_put.wait_tid = d ? x->tid : 0;
        if(d)
        {
            d->tid = x->tid;
            d->put_error = ret;
            x->wait_log = NULL;
        }
        /* Only the peer knows HTTPS sent. Count confirmed groups separately
         * from completed ten-slot DATA batches (neither includes repairs). */
        shell_print(c->shell, "P4R PUT n=%u tid=%u tracked=%u stage=%s ret=%d wire=%u http=%u",
                    p4_put.attempts, x->tid, d != NULL, stage, ret, http->wire_status, *http_code);
        shell_print(c->shell, "P4R BYTES tid=%u packed=%u acked=%u control=%d g=%u",
                    x->tid, x->file10_credits * SFILE10_SLOTS * SFILE_DATA_BYTES,
                    MIN(x->size, x->groups * SFILE_GROUP * SFILE_DATA_BYTES),
                    d ? d->control_error : 0, d ? d->error_group : 0);
    }
#endif
    shell_print(c->shell, "P4 HTTP http=%u bytes=%u complete=%u link_failed=%u ret=%d", *http_code, *received,
                http->response_complete, http->link_failed, ret);

    /* 在 HTTP 会话退出后观察实际 Shell 栈余量。 */
#if !P4_R14_DIAG
    p4_spi_stack(c, "HTTP");
#endif

    /* 只有链路正常且明确来自对端网络阶段的故障才可能重试。READY 超时、CRC 错及恢复过的链路均结束本次任务。 */
    if(c->source.failed)
    {
        return P4_ERR_SOURCE;            /* 先区分本地文件或分片读取失败。 */
    }

    if(c->response_error)                /* 响应拼接或消费已失败时向业务层返回协议错误。 */
    {
        return P4_ERR_PROTOCOL;
    }

    /* transport_fault 或 link_failed 表示两板间的传输失败，交由上传器按链路错误处理。 */
#if P4_V220_DONE_RESYNC
    if(ret == -EBADMSG && http->resync_confirmed && http->transport_fault &&
       !http->link_failed && !x->link_failed && !s_ready_faulted && !sfile_boot_hard_fault &&
       !http->response_complete && !*received && !*http_code && !http->wire_status &&
       body && !record && !strncmp(spec, init_prefix, sizeof(init_prefix) - 1))
        return P4_INIT_RESYNCED;
#endif
    if(http->transport_fault || http->link_failed)
    {
        return P4_ERR_LINK;
    }

    /* 对端报告发送失败或 HTTP 失败时，有明确的非 2xx 状态就报 HTTP 错，否则归为网络错。 */
    if(http->wire_status == SFILE_SEND_FAILED || http->wire_status == SFILE_HTTP_FAILED)
    {
        return http->http_code && (http->http_code < 200 || http->http_code >= 300) ? P4_ERR_HTTP : P4_ERR_NETWORK;
    }

    /* 已知远端错误均处理后，其他本地失败保守归入链路错误。 */
    return ret ? P4_ERR_LINK : 0;
}

/**
 * @brief            为显式故障测试包裹真实请求，分别处理发送前及响应后注入。
 * @param  context   [输入输出]调用期间有效的 p4_spi_context。
 * @param  spec      [输入]以零结束的方法、URL 和头字段规格。
 * @param  body      [输入]内存正文；采用录音回读时为 NULL。
 * @param  record    [输入]可重复回读的录音分片；内存正文时为 NULL。
 * @param  length    [输入]正文长度，单位字节。
 * @param  response  [输出]至少 capacity+1 字节的响应目标，额外一字节用于补零。
 * @param  capacity  [输入]可接收的响应字节数，不含结尾零。
 * @param  received  [输出]实际接收字节数。
 * @param  http      [输出]HTTP 状态码，未获得时为零。
 * @retval           0 表示真实成功，负值来自真实适配或一次性模拟的 P4 错误。
 * @note             仅在命令明确指定业务 I/O 注入模式时绑定此包装回调。
 */
#if defined(P4_EMBEDDED_VALIDATION) || defined(P4_LOCAL_FAULT_TEST)
static int p4_spi_test_request(void *context, const char *spec, const uint8_t *body,
                               const struct p4_record *record, uint32_t length, char *response,
                               unsigned int capacity, unsigned int *received, unsigned int *http)
{
    /* 若首次注入在发送前命中，跳过真实请求；仅记录本次新置位标记。 */
    struct p4_spi_context *c = context;    /* c：读取本命令保存的模式和一次性注入计数。 */

    /* previous：保存原位图，以便只报告此调用新增的故障。 */
    unsigned int previous    = c->fault.fired;

    /* ret 记录故障包装器或实际 SPI 请求的结果，供请求前后两次注入判定。 */
    int ret;

    *received = *http = 0;
    response[0] = 0;

    /* 命中发送前注入就直接返回模拟结果。 */
    ret = p4_fault_apply(&c->fault, spec, false, 0, response, received, http);

    /* 发送前没有触发时才允许真实 SPI/HTTP 事务。 */
    if(!ret)
    {
        /* 真实传输结果作为发送后模拟判断的前提。 */
        ret = p4_spi_request(context, spec, body, record, length, response, capacity, received, http);

        /* 在真实传输之后应用一次性结果丢失规则。 */
        ret = p4_fault_apply(&c->fault, spec, true, ret, response, received, http);
    }

    if(c->fault.fired != previous)         /* 仅有新位触发时打印诊断事件。 */
    {
        /* 异或位图只指出本次新增的注入类型。 */
        shell_print(c->shell, "P4 INJECT fired=%u simulated_ret=%d http=%u; next action must INIT",
                    c->fault.fired ^ previous, ret, *http);
    }

    return ret;
}
#endif

/**
 * @brief           通过文件协议设备信息命令读取 UMA503 的标识和当前 UTC。
 * @param  context  [输入输出]调用期间有效的 p4_spi_context。
 * @param  imei     [输出]可写 16 字节，接收 15 位 IMEI 和结尾零。
 * @param  utc      [输出]非空，UTC 整秒。
 * @param  restart  [输入]此次未发设备查询能否在同步并清理后返回重新查询的原因。
 * @retval          0 成功，P4_ERR_LINK 为事务失败或验证注入，P4_ERR_PROTOCOL 为版本不符。
 * @retval          SFILE_DEVICE_QUERY_RESTART 仅首次 init 启用，旧事务由 sfile_run_context 回收完毕。
 * @note            20 字节载荷含版本、4 字节小端 UTC 及 15 位 IMEI，日志仅输出后四位。
 * @note            阶段 1 准备独立查询 → 2 执行配对查询 → 3 解码身份与时钟。
 */
static int p4_spi_query_device(void *context, char imei[16], uint32_t *utc, bool restart)
{
    struct p4_spi_context *c = context;           /* c：使用本次上传独有的设备信息查询上下文。 */
    uint8_t *info            = c->device_info;    /* info：借用堆对象中的 20 字节输出区。 */

    /* x：设备查询也使用实际主机发送器，不新建小栈上的副本。 */
    struct sfile_sender *x   = &c->sender;

    /* ret 承接取得设备信息的 SPI 事务结果，决定能否解析设备标识。 */
    int ret;

    /* 阶段 1｜准备独立查询。用专门的设备查询事务取时钟和身份，复用同一配对及 READY 验证路径。 */
    memset(info, 0, sizeof(c->device_info));

    /* 以前的 HTTP 与文件收发状态不能影响独立的设备查询。 */
    memset(x, 0, sizeof(*x));

    /* 接收固定格式的设备信息，返回后才能从中读取 IMEI 和 UTC。 */
    x->device_info      = info;
    x->retry_unsent_device = restart;             /* 此标记只随本次查询发送器存活。 */

    /* 请求设备身份和时间，使从机按设备查询而非文件上传应答。 */
    x->delivery_command = SFILE_DEVICE_INFO;
    x->bad_block        = UINT32_MAX;             /* 禁用坏块注入，查询设备信息不产生测试故障。 */

#ifdef P4_SPI_WITNESS_TEST
    x->witness_once = c->witness_once;            /* 把此次诊断命令的注入要求带入设备查询传输。 */
#endif

    /* 阶段 2｜执行配对查询。启动同步、READY 和双槽校验复用实际文件传输主路径。 */
    ret = sfile_run_context(c->shell, x, NULL, true, P4_SPI_TEST_HZ);

#ifdef P4_SPI_WITNESS_TEST

    /* 仅在本轮注入见证字故障时检查是否完成预期恢复，普通查询跳过此验证。 */
    if(x->witness_once)
    {
        /* 原注入故障须被识别，且重同步已完成、链路和 READY 锁均未留故障才计作恢复。 */
        bool recovered =
            ret == -EBADMSG && x->witness_notice && !x->resync_needed && !x->link_failed &&
            !s_ready_faulted;

        shell_print(c->shell, "P4 WITNESS %s tid=%u frames=%u notice=%u link_ret=%d",
                    recovered ? "RECOVERED" : "UNVERIFIED", x->tid, (unsigned int)x->witness_frames,
                    (unsigned int)x->witness_notice, ret);
        return P4_ERR_LINK;                       /* 在首次 HTTP 请求之前结束本次验证任务。 */
    }
#endif

    /* 只透传启动恢复专用原因。SPI 层已经归还旧事务资源，首次 init 方可决定再查。 */
    if(ret == SFILE_DEVICE_QUERY_RESTART)
    {
        return ret;
    }

    /* 设备信息事务失败时按链路错误返回，不能继续使用应答中的标识。 */
    if(ret)
    {
        /* 文件链路查询未能完成，上层不可使用设备标识或 UTC。 */
#if P4_INIT_TRACE
        shell_print(c->shell, "P4INIT L tid=%u device_spi=%d p4_device=%d signed_post_http=0",
                    x->tid, ret, P4_ERR_LINK);
#endif
        return P4_ERR_LINK;
    }

    /* 阶段 3｜解码身份与时钟。仅接受版本 1 的设备信息；成功后按线上字段布局交付 UTC 与带终止符的 IMEI。 */
    if(info[0] != 1)
    {
        /* 回包格式版本不匹配，即使 CRC 正确也不能解读字段。 */
        return P4_ERR_PROTOCOL;
    }

    *utc = sfile_u32(info + 1);                   /* 承接协议小端 32 位 UTC 整秒。 */
    memcpy(imei, info + 5, 15);

    /* 原始 IMEI 没有终止符，复制十五字节后在本地补零。 */
    imei[15] = 0;
#if P4_V217
    shell_print(c->shell, "P4 DEVICE utc=%u", *utc);
#else
    shell_print(c->shell, "P4 DEVICE utc=%u imei_suffix=%.4s", *utc, imei + 11);
#endif
#if !P4_R14_DIAG
    p4_spi_stack(c, "DEVICE");                    /* 在设备查询结束而接近签名路径时记录栈余量。 */
#endif
    return 0;                                     /* IMEI 和 UTC 已取出，内容格式由签名方再校验。 */
}

/**
 * @brief           为对账 init 或 complete 查询一次设备身份和时钟。
 * @param  context  [输入输出]本次上传独占的 p4_spi_context。
 * @param  imei     [输出]可写 16 字节，保存设备标识及末尾零字节。
 * @param  utc      [输出]非空，接收 UTC 整秒。
 * @retval          0 成功，其余为设备查询或协议错误，SPI 层负责回收事务。
 */
static int p4_spi_device(void *context, char imei[16], uint32_t *utc)
{
    return p4_spi_query_device(context, imei, utc, false);
}

/**
 * @brief           为首次 init 查询设备身份，必要时用新事务号重新查询一次。
 * @param  context  [输入输出]本次上传独占的 p4_spi_context。
 * @param  imei     [输出]可写 16 字节，保存设备标识及末尾零字节。
 * @param  utc      [输出]非空，接收 UTC 整秒。
 * @retval          0 成功，其余为设备查询或协议错误，失败按原路径退出。
 * @note            先查询，再识别 SPI 层已回收且未发送的旧事务。第二次调用关闭许可，进入前即用掉预算。
 */
static int p4_spi_first_device(void *context, char imei[16], uint32_t *utc)
{
    struct p4_spi_context *c = context;                               /* 本次上传独占的发送器和日志端口。 */
    int ret                  = p4_spi_query_device(c, imei, utc, true); /* 首次查询返回结果或启动恢复原因。 */

    /* 仅已回收的启动恢复事务需要再查，普通链路错、设备拒绝和协议错直接返回。 */
    if(ret != SFILE_DEVICE_QUERY_RESTART)
    {
        return ret;
    }

    /* 原事务已结束。先保存旧号，再调用无重试许可的查询，SPI 层为新查询分号并负责收尾。 */
    const uint32_t old_tid = c->sender.tid;
    ret                    = p4_spi_device(c, imei, utc);
    shell_print(c->shell, "P4 DEVICE RETRY old_tid=%u new_tid=%u ret=%d", old_tid, c->sender.tid, ret);
    return ret;
}

/**
 * @brief           调用片上 TRNG 为签名提供随机字节。
 * @param  context  [输入]回调上下文，本函数忽略。
 * @param  out      [输出]可写 size 字节的缓冲。
 * @param  size     [输入]所需随机字节数。
 * @retval          0 成功，负值为长度、互斥、超时或采样错误。
 */
static int p4_spi_random(void *context, uint8_t *out, unsigned int size)
{
    /* 接口使用硬件随机源，长度必须为正的八字节倍数。
     * 随机源为芯片全局 SE，当前上传上下文不参与取数。 */
    (void)context;
#if P4_R14_DIAG
    const int ret = sfile_entropy_fill(out, size);
    if(ret)
        printk("P4 ENTROPY kind=nonce raw_rc=%d\n", ret);
    return ret;    /* 随机数来源与 TLS 种子共用 SE 的互斥和采样时限。 */
#else
    return sfile_entropy_fill(out, size);    /* 随机数来源与 TLS 种子共用 SE 的互斥和采样时限。 */
#endif
}

/**
 * @brief           将业务引擎的阶段事件送往当前 UART Shell。
 * @param  context  [输入输出]调用期间有效的 p4_spi_context。
 * @param  stage    [输入]事件或阶段名称。
 * @param  code     [输入]阶段错误码、状态或计数。
 * @param  value    [输入]随事件记录的字节数、时间或偏移等数值。
 * @retval          无。
 */
static void p4_spi_event(void *context, const char *stage, int code, uint32_t value)
{
    /* 只记录传入的阶段、码和值，含义由触发点决定。 */
    struct p4_spi_context *c = context;    /* c：由回调上下文定位当前命令的输出端。 */

#if P4_R14_DIAG
    if(c->wait_log && !strcmp(stage, "RETRY_INIT"))
        p4_put.retried = true;
#endif
    shell_print(c->shell, "P4 STAGE %s code=%d value=%u", stage, code, value);
}

/**
 * @brief                将业务重试等待映射为当前线程的毫秒休眠。
 * @param  context       [输入]回调上下文，此函数忽略。
 * @param  milliseconds  [输入]休眠毫秒数。
 * @retval               无。
 */
static void p4_spi_sleep(void *context, uint32_t milliseconds)
{
    /* 用于任务上下文，让出处理器等待后续同 ID 查询。 */
    (void)context;             /* 休眠作用于当前运行线程，无需私有设备上下文。 */
    k_msleep(milliseconds);    /* 在 Shell 线程中让出 CPU 到指定时限。 */
}

/**
 * @brief           为网络恢复窗口读取系统单调运行时间。
 * @param  context  [输入]回调上下文，此函数忽略。
 * @retval          32 位毫秒计数，按无符号数回绕。
 */
static uint32_t p4_spi_now(void *context)
{
    /* 与签名用 UTC 分开，计算等待时间使用两个计数的差。 */
    (void)context;               /* 单调时基由内核提供，与某笔上传任务无关。 */
    return k_uptime_get_32();    /* 返回单调毫秒计数，供网络期限和退避计算。 */
}

/* 工作区、SPI 上下文、记录和回调的生命周期一致，回调只在此对象仍存活时使用。 */
struct p4_spi_job {
    struct p4_work work;
    struct p4_spi_context context;
    struct p4_record record;
    struct p4_io io;
};

/**
 * @brief        清空上传工作区并绑定 P4 状态机所需的 SPI、取熵和时间回调。
 * @param   job  [输入输出] 本次 Shell 独占的上传对象。
 * @param   sh   [输入] 本次事件日志的 Shell 实例。
 * @retval       无
 */
static void p4_spi_bind(struct p4_spi_job *job, const struct shell *sh)
{
    memset(job, 0, sizeof(*job));
    job->context.shell = sh;
    job->io = (struct p4_io){
        .context = &job->context,
        .device = p4_spi_device,
        .first_device = p4_spi_first_device,    /* 仅此次上传首次 init 使用的设备查询入口。 */
        .random = p4_spi_random,
        .request = p4_spi_request,
        .event = p4_spi_event,
        .sleep_ms = p4_spi_sleep,
        .now_ms = p4_spi_now,
    };
}

/**
 * @brief           逐字节擦除上传工作区中的暂存数据。
 * @param   buffer  [输入输出] 可写的暂存区。
 * @param   size    [输入] 要擦除的字节数。
 * @retval          无
 * @note            经 volatile 指针写入，保留归还堆前的擦除动作。
 */
static void p4_clear_memory(void *buffer, size_t size)
{
    volatile uint8_t *bytes = buffer;

    /* 归还工作区前擦除签名请求头、URL 与响应内容。 */
    for(size_t i = 0; i < size; ++i)
    {
        bytes[i] = 0;
    }
}

#ifdef P4_LOCAL_UPLOAD
#include "spi_link_p4_local.h"
#endif

#ifdef P4_EMBEDDED_VALIDATION
struct p4_embedded_job {
    struct p4_spi_job spi;
    char spec[P4_SPEC_MAX + 1];
};

/**
 * @brief           按绝对偏移回读 NOR 资源分区中的录音。
 * @param  context  [输入输出]已打开的 sd_file。
 * @param  offset   [输入]从文件首字节起的偏移。
 * @param  data     [输出]至少 size 个字节。
 * @param  size     [输入]读取字节数。
 * @retval          0 足量读出，-EIO 为定位失败或读取字节数不符。
 */
static int p4_resource_read(void *context, uint32_t offset, uint8_t *data, unsigned int size)
{
    /* P4 验证使用可按绝对偏移反复读取的内置录音资源，重试时能取回完全相同的文件区间。 */
    /* 要求句柄在整个上传期间有效，每次先定位，支持分片和补读。回读对象实际绑定为 NOR 上的
     * sd_file。 file 是 context 中借用的 NOR 录音句柄，在同一打开实例上先定位再读取。
     */
    struct sd_file *file = context;

    /* 源文件无法定位到 offset 时报告 -EIO，跳过读操作；命令收尾统一关闭句柄。 */
    if(sd_fseek(file, (int)offset, FS_SEEK_SET))
    {
        return -EIO;
    }

    /* 短读即失败，不能将部分数据当完整源块。 */
    return sd_fread(file, data, (int)size) == (int)size ? 0 : -EIO;
}
/**
 * @brief        打开 NOR 录音、绑定平台回调并同步执行 P4 上传和对账。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]可选十四位测试 ID、分片提示 128/4096 KiB、可选故障模式。
 * @retval       0 源文件和云端最终状态均通过，负数为参数、资源、链路或业务引擎错误。
 * @note         大工作区从堆一次分配，退出前擦除。相同录音重试需沿用同一 localFileId。
 * @note         由 system_app_shell.c 的 SHELL_CMD(p4upload, ...) 分派。
 * @note         阶段 1 解析验证参数 → 2 取得录音和任务内存 → 3 绑定业务回调 → 4 运行上传并回收。
 */
static int shell_p4upload(const struct shell *sh, size_t argc, char *argv[])
{
    /* Shell 命令准备录音资源和板间传输接口，随后由上传状态机进行校验与云端对账。 */
    struct p4_record *record;           /* record 指向 job 内的录音元数据。 */

    /* local_id 默认取配套录音的业务 ID。 */
    const char *local_id = p4_fixture.local_id;

    /* part_size 为 init 提示的分片字节数。 */
    uint32_t part_size   = p4_fixture.part_size;
    struct sd_file *file;               /* file 持有 NOR 录音，上传结束后关闭。 */
    int ret;                            /* ret 保存业务引擎结果，收尾后返回。 */
    int fault = 0;                      /* fault 为零表示正常上传。 */

    /* 阶段 1｜解析验证参数。先核查 14 位 localFileId、允许的分片提示与故障模式。输入有误时直接向 Shell 返回，尚未打开录音。 */
    if(argc < 1 || argc > 4)
    {
        shell_error(sh, "Usage: app p4upload [14-digit test localFileId [128|4096 part KiB [fault]]]");
        return -EINVAL;
    }

    /* 给出第二项时校验自选的十四位 ID；未给则保留录音资源随附的 localFileId。 */
    if(argc >= 2)
    {
        unsigned int i;                 /* i 是 localFileId 中待检查的数字位置。 */

        if(strlen(argv[1]) != 14)       /* 测试 ID 长度须与业务约定相符。 */
        {
            shell_error(sh, "P4 localFileId must be 14 digits; no request sent");
            return -EINVAL;
        }

        for(i = 0; i < 14; ++i)
        {
            /* 每一位都检查为数字，拒绝符号、空格和路径字符。 */
            if(argv[1][i] < '0' || argv[1][i] > '9')
            {
                shell_error(sh, "P4 localFileId must be 14 digits; no request sent");
                return -EINVAL;
            }
        }

        /* Shell 在同步上传期间保持 argv[1] 有效；重新运行要用同一 ID 才能对账。 */
        local_id = argv[1];
    }

    /* 提供第三项才覆盖分片提示；省略时沿用 p4_fixture.part_size。 */
    if(argc >= 3)
    {
        /* “128”请求较小分片；实际传输范围仍以 init 回包为准。 */
        if(!strcmp(argv[2], "128"))
        {
            part_size = 128u * 1024u;
        }
        else if(!strcmp(argv[2], "4096"))
        {
            /* 请求 4 MiB；其余值由下一分支拒绝。 */
            part_size = P4_PART_SIZE;
        }
        else
        {
            shell_error(sh, "P4 part KiB must be 128 or 4096; no request sent");
            return -EINVAL;
        }
    }
#ifdef P4_SPI_WITNESS_TEST

    /* 仅用于整条 SPI 恢复链路的见证字注入分支。 */
    bool witness_once = argc == 4 && !strcmp(argv[3], "witness-once");

    if(witness_once)                    /* 识别见证字错误后不再按普通业务故障名解析。 */
    {
        shell_print(sh, "P4 WITNESS armed device pair");
    }
    else
#endif

    /* 仅在给出第四项时解析故障名，p4_fault_mode 返回负值则拒绝；省略按正常上传执行。 */
    if(argc == 4 && (fault = p4_fault_mode(argv[3])) < 0)
    {
#ifdef P4_RADIO_TEST
        shell_error(
            sh,
            "P4 fault: put-before|put-lost|complete-before|complete-lost|both-lost|put-403|init-503|radio-before|radio-mid");
#else
        shell_error(sh, "P4 fault: put-before|put-lost|complete-before|complete-lost|both-lost|put-403|init-503");
#endif

        return -EINVAL;
    }

    /* 阶段 2｜取得录音和任务内存。按 p4_fixture 的大小核对 NOR 资源，sys_mem_pool 容纳一次同步任务。分配失败由此处关闭已打开的文件。 */
    file = sd_fopen("/NOR:A/p4.m4a");

    /* 打不开配套 NOR 录音时返回 -ENOENT，此时未分配任务也未发送网络请求。 */
    if(!file)
    {
        shell_error(sh, "P4 source missing; flash the matching resource image");
        return -ENOENT;                 /* 打开失败通常需要核对是否烧录了对应资源镜像。 */
    }

    /* 实际录音字节数与 p4_fixture.size 不符就关闭句柄，拒绝用不匹配的元数据上传。 */
    if((uint32_t)file->size != p4_fixture.size)
    {
        sd_fclose(file);
        return -EBADMSG;                /* 实物资源大小须与本次配套的元数据吻合。 */
    }

    /* 一次从系统堆申请整个任务工作区，不占 Shell 的小栈。 */
    struct p4_embedded_job *storage = k_heap_alloc(&sys_mem_pool, sizeof(*storage), K_NO_WAIT);

    /* 无法从 sys_mem_pool 取得完整任务时关闭已经打开的录音，返回 -ENOMEM。 */
    if(!storage)
    {
        sd_fclose(file);                /* 堆申请失败，立即关闭已经取得的资源。 */
        shell_error(sh, "P4 FAIL memory need=%u; no network request sent", (unsigned int)sizeof(*storage));
        return -ENOMEM;                 /* 明确返回内存不足，设备端此时还没有发请求。 */
    }

    struct p4_spi_job *job = &storage->spi;
    p4_spi_bind(job, sh);

#ifdef P4_SPI_WITNESS_TEST

    /* 只给显式要求该场景的本次任务启用破坏见证字。 */
    job->context.witness_once = witness_once;
#endif

    /* 阶段 3｜绑定业务回调。record 借用文件，io->request 指向 p4_spi_request，其余回调提供模组身
     * 份、随机数和单调时钟；故障测试可再包一层请求回调。 保存命令选择的故障位，包装回调据此选择
     * 触发时机。
     */
    job->context.fault.mode = (unsigned int)fault;

    /* 对堆中副本安装动态元数据，不改资源包中原始描述。 */
    record                  = &job->record;
    *record = p4_fixture;               /* 保留验证资源中的文件名、长度及预期摘要等属性。 */
    record->source    = file;           /* 借用打开的录音文件；业务引擎返回后由命令处理函数关闭。 */

    /* 将资源句柄绑定到支持绝对偏移回读的本机实现。 */
    record->read      = p4_resource_read;
    record->local_id  = local_id;       /* 保存本次选定的本地录音 ID，重试和服务端对账沿用它。 */

    /* 保存发给服务器的分片大小提示，实际发送范围取自 init 响应。 */
    record->part_size = part_size;

    /* 指定故障模式才安装相应注入操作；为零时沿用正常 SPI 请求回调。 */
    if(fault)
    {
#ifdef P4_RADIO_TEST

        /* 两种射频场景由真实从机无线控制处理，走正常 SPI 请求回调。 */
        if(fault == 64 || fault == 128)
        {
            shell_print(sh, "P4 RADIO armed=%s; real RF control, automatic restore on 503", argv[3]);
        }
        else
#endif
        {
            /* 仅模拟业务 I/O 的故障以包装回调替换普通传输回调。 */
            job->io.request = p4_spi_test_request;
            shell_print(sh,
                        "P4 INJECT armed=%u mode=%s; synthetic business IO fault, not physical network loss",
                        (unsigned int)fault, argv[3]);
        }
    }

    shell_print(sh, "P4 BEGIN id=%s file=%s bytes=%u duration_ms=%u sha256=%s", record->local_id,
                record->filename, record->size, record->duration_ms, record->sha256);
    shell_print(sh, "P4 SPI requested_hz=%u", (unsigned int)P4_SPI_TEST_HZ);
    shell_print(sh, "P4 MULTIPART part_size=%u requests_max=%u retries_without_progress=%u",
                part_size ? part_size : P4_PART_SIZE, P4_REQUEST_LIMIT,
                P4_RETRY_LIMIT);        /* 输出本次实际分片提示和全局限额，便于核对构建参数。 */
    shell_print(sh, "P4 NETWORK window_ms=%u backoff_max_ms=%u; resume via INIT", P4_NETWORK_WINDOW_MS,
                P4_NETWORK_BACKOFF_MAX_MS);

    /* 阶段 4｜运行上传并回收。p4_upload_run 同步完成才关闭录音，随后核对故障是否命中、擦除工作区并归还堆；最终 Shell 状态反映这次任务。 */
    ret = p4_upload_run(&job->work, storage->spec, record, p4_fixture_key, p4_fixture_key_size, &job->io);
    sd_fclose(file);                    /* 业务引擎已退出，才能释放录音资源句柄。 */

    /* 两种射频场景只报告指令是否已下发，对端实际断网与恢复需查看 503 侧结果。 */
    if(fault == 64 || fault == 128)
    {
        /* 是否下发过射频指令和对端是否实际完成断网是两个验收观察点。 */
        shell_print(sh,
                    "P4 RADIO RESULT %s; COM6 verifies trigger/restoration, upload PASS alone is insufficient",
                    job->context.radio_sent ? "REQUESTED" : "NOT_REQUESTED");
    }
    else if(fault)
    {
        /* 其余非零故障模式核对 fired 和目标位图；无注入的上传跳过这条诊断。
         * 可用已触发位图核对全部预期模拟场景是否都发生过。 */
        shell_print(sh, "P4 INJECT RESULT %s armed=%u fired=%u",
                    job->context.fault.fired == (unsigned int)fault ? "TRIGGERED" : "NOT_FULLY_TRIGGERED",
                    (unsigned int)fault, job->context.fault.fired);
    }
    p4_clear_memory(storage, sizeof(*storage));
    k_heap_free(&sys_mem_pool, storage);
    shell_print(sh, "P4 RESULT %s bytes=%u id=%s", ret ? "FAIL" : "PASS", p4_fixture.size, local_id);
    return ret;
}
#endif
#endif
#endif
