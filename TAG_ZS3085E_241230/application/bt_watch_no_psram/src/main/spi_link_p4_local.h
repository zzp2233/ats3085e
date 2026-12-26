/* P4 本地文件命令适配层，位于共用 SPI 上传辅助函数之后。 */
#ifdef P4_LOCAL_DEVICE_KEY
#include "p4_local_key.h"
#endif

/* 保留完整请求规格，避免与解析中的服务器响应共用缓存。 */
#if P4_R14_DIAG
#define p4_local_spec r11_storage.spec
#else
static char p4_local_spec[P4_SPEC_MAX + 1];
#endif

/* 本地上传、短样本和离线 SHA 共用此锁，防止同一套上传工作区被交叉使用。 */
static K_MUTEX_DEFINE(p4_local_lock);

#include "p4_local_source.h"

/* 文件源和 SPI 上传任务放在同一对象内，回调借用关系跟随本次 Shell 调用。 */
struct p4_local_job {
    struct p4_spi_job spi;
    struct p4_local_source source;
};

/**
 * @brief                  读取并打印 init 查到的服务端进度，供确认同一录音的续传位置。
 * @param   context        [输入] 持有 Shell 与测试状态的 SPI 上传上下文。
 * @param   uploaded       [输入] 服务端已接收字节数。
 * @param   contiguous     [输入] 服务端连续进度，单位为字节。
 * @param   total          [输入] 录音总字节数。
 * @param   pending_parts  [输入] 剩余的服务器分片数量。
 * @param   done           [输入] 服务端是否已完成。
 * @retval                 0 表示继续。启用受控暂停且等待窗口结束时返回 -ECANCELED。
 */
static int p4_local_init_progress(void *context, uint32_t uploaded, uint32_t contiguous, uint32_t total,
                                  unsigned int pending_parts, bool done)
{
    struct p4_spi_context *spi = context;

    shell_print(spi->shell, "P4 FILE PROGRESS uploaded=%u contiguous=%u total=%u pending=%u done=%u",
                uploaded, contiguous, total, pending_parts, (unsigned int)done);
#ifdef P4_LOCAL_FAULT_TEST
    if(spi->pause_after_part && !done && contiguous && uploaded < total && pending_parts)
    {
        shell_print(spi->shell, "P4 FILE REBOOT_WINDOW ms=30000; resume with the same manifest");
        k_msleep(30000);
        shell_print(spi->shell, "P4 FILE REBOOT_WINDOW expired; upload stopped");
        return -ECANCELED;
    }
#endif
    return 0;
}

#if P4_R14_DIAG
#include "p4_r14_shell.h"
#else
#if P4_FILE10_PACKED_SHORT
/**
 * @brief         执行 app p4packed，使用 NOR 文件前缀验证 4 MHz 或 12.8 MHz 的短样本。
 * @param   sh    [输入] Shell 实例。
 * @param   argc  [输入] 参数总数。
 * @param   argv  [输入] 模式、4 或 12.8 MHz、样本类型及可选 crc 注入。
 * @retval        0 表示文件与协议判据通过。参数、堆、文件或传输异常返回负值。
 * @note          阶段 1 选择样本 → 2 绑定文件 → 3 验证结果并释放资源。
 */
static int shell_p4packed(const struct shell *sh, size_t argc, char *argv[])
{
    /* 两档 SCK 使用同一文件和帧布局，只按样本选取不同长度的文件前缀。 */
    /* 阶段 1｜由 SCK、样本名和 crc 选项确定短样本边界。只有包含故障块的样本才接受注入。 */
    if(argc < 3u || argc > 4u || (strcmp(argv[1], "4") && strcmp(argv[1], "12.8")) ||
       (argc == 4u && strcmp(argv[3], "crc")))
        return -EINVAL;
    uint32_t size;
    if(!strcmp(argv[2], "first"))
        size = 10u * SFILE_DATA_BYTES;
    else if(!strcmp(argv[2], "tail"))
        size = 20u * SFILE_DATA_BYTES + 386u;
    else if(!strcmp(argv[2], "groups"))
        size = 120u * SFILE_DATA_BYTES + 386u;
    else
        return -EINVAL;
    if(argc == 4u && size < 18u * SFILE_DATA_BYTES)
        return -EINVAL;

    /* 串行占用本地工作区。取不到锁时直接向 Shell 报忙。 */
    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
        return -EBUSY;
    struct p4_local_job *job = k_heap_alloc(&sys_mem_pool, sizeof(*job), K_NO_WAIT);
    if(!job)
    {
        k_mutex_unlock(&p4_local_lock);
        return -ENOMEM;
    }

    /* 阶段 2｜把已分配工作区和 NOR 源绑定到传输。短样本分支复用缓冲承载满批 FILE10 数据。 */
    p4_spi_bind(&job->spi, sh);
    fs_file_t_init(&job->source.file);
    int ret = fs_open(&job->source.file, "/NOR:/p4pack.bin", FS_O_READ);
    if(!ret)
    {
        job->source.position = 0;
        struct p4_record *record = &job->spi.record;
        record->size = size;
        record->source = &job->source;
        record->read = p4_local_read;
        job->source.size = size;
        struct p4_spi_context *c = &job->spi.context;
        c->source.record = record;
        struct sfile_sender *sender = &c->sender;
        sender->delivery_command = P4_FILE10_START_SHORT;
        sender->size = size;
        sender->source = &c->source;
        sender->read_block = p4_spi_read;
        sender->bad_block = UINT32_MAX;
        sender->put_file10 = true;
        sender->file10_hz = !strcmp(argv[1], "4") ? SFILE_HTTPS_HZ : P4_FILE10_DATA_HZ;
        sender->file10_frames = (uint8_t (*)[SWAP_BLOCK_SIZE])job->spi.work.response;
        sender->file10_test = argc == 4u ? P4_FILE10_BAD_DATA : P4_FILE10_NORMAL;
        ret = sfile_run_context(sh, sender, NULL, true, SFILE_HTTPS_HZ);
        const int closed = fs_close(&job->source.file);
        if(!ret && argc == 4u && (!sender->file10_test_fired || sender->resent != 1u))
            ret = -EBADMSG;
        if(!ret)
            ret = closed;
        shell_print(sh, "P4 PACK SHORT tid=%u hz=%u bytes=%u groups=%u credits=%u resent=%u crc32=%08x ret=%d %s",
                    sender->tid, sender->file10_hz, size, sender->groups, sender->file10_credits, sender->resent,
                    sender->crc ^ UINT32_MAX, ret, ret ? "FAIL" : "PASS");
    }
    else
    {
        shell_error(sh, "P4 PACK SHORT /NOR:/p4pack.bin ret=%d", ret);
    }

    /* 阶段 3｜关掉文件后擦除短样本工作区并解锁，调用方可开始下一轮。 */
    p4_clear_memory(job, sizeof(*job));
    k_heap_free(&sys_mem_pool, job);
    k_mutex_unlock(&p4_local_lock);
    return ret;
}
#endif

/**
 * @brief         执行 app p4uploadfile，读取清单和 NOR 录音并走 P4 上传及服务端对账。
 * @param   sh    [输入] Shell 实例。
 * @param   argc  [输入] 参数总数。
 * @param   argv  [输入] 命令、录音路径、清单路径及构建支持的可选模式。
 * @retval        0 表示完成业务。参数错误、源文件不符、传输或服务端错误向 Shell 返回。
 * @note          阶段 1 校验参数 → 2 检查配置和建立任务 → 3 验证录音并上传 → 4 关闭文件及回收。
 */
static int shell_p4uploadfile(const struct shell *sh, size_t argc, char *argv[])
{
#if P4_INIT_TRACE
    const uint32_t command_uptime_ms = k_uptime_get_32();
#endif
    /* 阶段 1｜按构建支持的可选参数选择组大小、DATA 试验或分档时钟。 */
    bool group200 = argc == 4u && !strcmp(argv[3], "--group200");
    bool file10_test_arg = false;
    bool rate_arg = false;
#if P4_FILE10_PACKED_REAL
    uint32_t packed_hz = P4_FILE10_DATA_HZ;
#if !P4_READER
    if(argc == 4u)
    {
        if(!strcmp(argv[3], "--packed4"))
        {
            rate_arg = true;
            packed_hz = SFILE_HTTPS_HZ;
        }
        else if(!strcmp(argv[3], "--packed12"))
            rate_arg = true;
    }
#endif
#endif
#if P4_FILE10_PUT
    enum p4_file10_test file10_test = P4_FILE10_NORMAL;
#if !P4_READER
    if(argc == 4u)
    {
        if(!strcmp(argv[3], "--file10-crc"))
            file10_test = P4_FILE10_BAD_DATA;
        else if(!strcmp(argv[3], "--file10-ack"))
            file10_test = P4_FILE10_DROP_ACK;
        else if(!strcmp(argv[3], "--file10-stall"))
            file10_test = P4_FILE10_STALL;
    }
#endif
    file10_test_arg = file10_test != P4_FILE10_NORMAL;
    if(group200)
    {
        shell_error(sh, "P4B1 requires 100-block groups");
        return -EINVAL;
    }
#endif
#ifdef P4_LOCAL_FAULT_TEST
    bool pause = argc == 4u && !strcmp(argv[3], "pause-after-part");
    int fault = argc == 4u && !pause && !group200 && !file10_test_arg && !rate_arg ? p4_fault_mode(argv[3]) : 0;
    if(argc < 3u || argc > 4u ||
       (argc == 4u && !pause && !group200 && !file10_test_arg && !rate_arg &&
        fault != P4_FAULT_PUT_BEFORE && fault != P4_FAULT_PUT_LOST &&
        fault != P4_FAULT_COMPLETE_LOST))
    {
        shell_error(sh, "Usage: app p4uploadfile <m4a path> <manifest path> "
                        "[--group200|put-before|put-lost|complete-lost|pause-after-part]");
        return -EINVAL;
    }
#else
    if(argc != 3u && !group200 && !file10_test_arg && !rate_arg)
    {
        shell_error(sh, "Usage: app p4uploadfile <m4a path> <manifest path> [--group200]");
        return -EINVAL;
    }
#endif

    /* 阶段 2｜串行占用本地工作区。取不到锁时直接向 Shell 报忙。 */
    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
    {
        shell_error(sh, "P4 FILE upload already running");
        return -EBUSY;
    }

    struct p4_local_job *job = k_heap_alloc(&sys_mem_pool, sizeof(*job), K_NO_WAIT);
    if(!job)
    {
        k_mutex_unlock(&p4_local_lock);
        shell_error(sh, "P4 FILE work allocation failed need=%u ret=%d", (unsigned int)sizeof(*job), -ENOMEM);
        return -ENOMEM;
    }

    /* 阶段 2｜绑定上传任务和协商选项。清单校验完成后才打开录音文件。 */
    p4_spi_bind(&job->spi, sh);
    job->spi.context.group200 = group200;
#if P4_FILE10_PUT
    job->spi.context.file10_test = file10_test;
#if P4_FILE10_PACKED_REAL
    job->spi.context.file10_hz = packed_hz;
#endif
#endif
    job->spi.io.init_progress = p4_local_init_progress;
#ifdef P4_LOCAL_FAULT_TEST
    job->spi.context.pause_after_part = pause;
    if(fault)
    {
        job->spi.context.fault.mode = (unsigned int)fault;
        job->spi.io.request = p4_spi_test_request;
    }
#endif
    int ret = p4_local_manifest(&job->source, &job->spi.record, argv[2], job->spi.work.response);
    if(ret)
    {
        shell_error(sh, "P4 FILE manifest ret=%d", ret);
        goto release;
    }

    /* 阶段 3｜核对录音实际长度并从头读取。SHA 核验与签名、上传及服务端进度对账交给 p4_upload_run()。 */
    fs_file_t_init(&job->source.file);
    ret = fs_open(&job->source.file, argv[1], FS_O_READ);
    if(ret)
    {
        shell_error(sh, "P4 FILE source open ret=%d", ret);
        goto release;
    }
    struct p4_record *record = &job->spi.record;
    ret = fs_seek(&job->source.file, 0, FS_SEEK_END);
    if(!ret && fs_tell(&job->source.file) != (off_t)record->size)
    {
        shell_error(sh, "P4 FILE source size differs from manifest");
        ret = P4_ERR_SOURCE;
    }
    if(!ret)
    {
        ret = fs_seek(&job->source.file, 0, FS_SEEK_SET);
    }
    if(!ret)
    {
        job->source.position = 0;
        shell_print(sh, "P4 FILE begin id=%s bytes=%u part_size=%u", record->local_id,
                    record->size, record->part_size);
#if P4_INIT_TRACE
        shell_print(sh, "P4INIT T id=%s host_uptime_ms=%u", record->local_id, command_uptime_ms);
#endif
#ifdef P4_LOCAL_FAULT_TEST
        if(fault)
        {
            shell_print(sh, "P4 FILE INJECT armed=%u mode=%s", (unsigned int)fault, argv[3]);
        }
#endif
#if defined(P4_LOCAL_DEVICE_KEY)
        ret = p4_upload_run(&job->spi.work, p4_local_spec, record, p4_local_key, sizeof(p4_local_key), &job->spi.io);
#elif defined(P4_EMBEDDED_VALIDATION)
        ret = p4_upload_run(&job->spi.work, p4_local_spec, record, p4_fixture_key, p4_fixture_key_size, &job->spi.io);
#else
        shell_error(sh, "P4 FILE device key missing in this build (P4_DEVICE_KEY_FILE)");
        ret = -EACCES;
#endif
#ifdef P4_LOCAL_FAULT_TEST
        if(pause && !ret)
        {
            shell_error(sh, "P4 FILE REBOOT_WINDOW not reached; server must confirm a partial upload");
            ret = -ENODATA;
        }
        if(fault)
        {
            unsigned int fired = job->spi.context.fault.fired;
            shell_print(sh, "P4 FILE INJECT armed=%u fired=%u upload_ret=%d", (unsigned int)fault, fired, ret);
            if(!ret && fired != (unsigned int)fault)
            {
                ret = -ENODATA;
            }
        }
#endif
#if P4_FILE10_PUT
        if(!ret && file10_test_arg && !job->spi.context.file10_test_fired)
        {
            shell_error(sh, "P4B1 requested fault did not run");
            ret = -ENODATA;
        }
#endif
    }
    int closed = fs_close(&job->source.file);
    if(closed)
    {
        shell_error(sh, "P4 FILE source close ret=%d", closed);
    }
    shell_print(sh, "P4 FILE result id=%s bytes=%u ret=%d %s", record->local_id,
                record->size, ret, ret ? "FAIL" : "PASS");

release:

    /* 阶段 4｜释放前擦除借用的请求规格和任务缓冲。释放任务后才解锁，避免下一轮碰到未清理的数据。 */
    p4_clear_memory(p4_local_spec, sizeof(p4_local_spec));
    p4_clear_memory(job, sizeof(*job));
    k_heap_free(&sys_mem_pool, job);
    k_mutex_unlock(&p4_local_lock);
    return ret;
}
#endif
