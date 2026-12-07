/* 离线 SHA 命令复用上传用的清单解析和 NOR 数据源读取回调。 */
#include "p4_sha_offline.h"
#include "os/heap.h"

static K_SEM_DEFINE(p4_sha_probe_done, 0, 1);
static int p4_sha_probe_nonce, p4_sha_probe_seed;

/**
 * @brief             分别请求 nonce 和 TLS seed 长度的熵，取样后擦除临时数据。
 * @param   nonce_rc  [输出] nonce 长度请求的返回码。
 * @param   seed_rc   [输出] TLS seed 长度请求的返回码。
 * @retval            无
 */
static void p4_sha_entropy(int *nonce_rc, int *seed_rc)
{
    uint8_t nonce[16], seed[SFILE_HTTPS_SEED_BYTES];
    *nonce_rc = sfile_entropy_fill(nonce, sizeof(nonce));
    *seed_rc = sfile_entropy_fill(seed, sizeof(seed));
    /* 通过 volatile 指针擦除诊断请求产生的字节，避免擦除被编译器优化。 */
    volatile uint8_t *n = nonce, *s = seed;
    for(unsigned int i = 0; i < sizeof(nonce); ++i)
        n[i] = 0;
    for(unsigned int i = 0; i < sizeof(seed); ++i)
        s[i] = 0;
}

/**
 * @brief         在工作队列中执行熵请求，然后唤醒等待方。
 * @param   work  [输入] 工作队列传入的回调对象，此处忽略。
 * @retval        无
 */
static void p4_sha_probe_entropy(struct k_work *work)
{
    (void)work;
    p4_sha_entropy(&p4_sha_probe_nonce, &p4_sha_probe_seed);
    k_sem_give(&p4_sha_probe_done);
}

static K_WORK_DEFINE(p4_sha_probe, p4_sha_probe_entropy);

/**
 * @brief     在 SHA 持有 SE 锁时，从另一线程验证 nonce 和 seed 都能报告争用。
 * @param     无
 * @retval    0 表示两种取熵都返回 -EBUSY。执行异常或结果不符返回负值。
 */
static int p4_sha_contention(void)
{
    k_sem_reset(&p4_sha_probe_done);
    int ret = k_work_submit(&p4_sha_probe);
    if(ret > 0)
        ret = k_sem_take(&p4_sha_probe_done, K_MSEC(100));
    else
        ret = ret < 0 ? ret : -EALREADY;
    if(ret)
    {
        struct k_work_sync sync;
        k_work_cancel_sync(&p4_sha_probe, &sync);
        printk("P4SHA CONTEND worker_rc=%d\n", ret);
        return ret;
    }
    printk("P4SHA CONTEND nonce=%d seed=%d\n", p4_sha_probe_nonce, p4_sha_probe_seed);
    return p4_sha_probe_nonce == -EBUSY && p4_sha_probe_seed == -EBUSY ? 0 : -EIO;
}

/**
 * @brief          记录一次系统堆总量、可用量和启动以来最低余量。
 * @param   point  [输入] 样本时点。
 * @param   pass   [输入] 关联的测试轮次。
 * @retval         无
 */
static void p4_sha_heap(const char *point, unsigned int pass)
{
    k_spinlock_key_t key = k_spin_lock(&sys_mem_pool.lock);
    struct z_heap *heap = sys_mem_pool.heap.heap;
    const struct z_heap_stats stats = *heap_get_stats(heap);
    const unsigned int total = heap->end_chunk * CHUNK_UNIT + chunk_header_bytes(heap);
    k_spin_unlock(&sys_mem_pool.lock, key);
    printk("P4SHA HEAP point=%s pass=%u total=%u free=%u low_since_boot=%u\n",
           point, pass, total, total - stats.used_chunks * CHUNK_UNIT,
           total - stats.peak_chunks * CHUNK_UNIT);
}

struct p4_sha_file {
    uint8_t buffer[P4_SHA_READ_4096];
    struct p4_local_source source;
    struct p4_record record;
};

/**
 * @brief         执行 app p4sha 的离线验源、故障对照或摘要对照。
 * @param   sh    [输入] Shell 实例。
 * @param   argc  [输入] 包含命令在内的参数数目。
 * @param   argv  [输入] 命令、录音路径、清单路径及测试模式。
 * @retval        0 表示所选模式通过，负值表示参数、文件、硬件或诊断失败。
 * @note          阶段 1 解析模式并拿锁 → 2 建立源 → 3 运行测试 → 4 回收资源。
 */
static int shell_p4sha(const struct shell *sh, size_t argc, char *argv[])
{
    /* 阶段 1｜按参数选择测试，只允许一个本地文件任务同时使用共用的 SE 诊断和源对象。 */
    static const char *const modes[] = {
        [P4_SHA_HW768] = "hw768", [P4_SHA_HW4096] = "hw4096",
        [P4_SHA_NO_CHANNEL] = "no-channel", [P4_SHA_DMA_TIMEOUT] = "dma-timeout",
        [P4_SHA_DONE_TIMEOUT] = "done-timeout", [P4_SHA_CONTEND] = "contend", [P4_SHA_KAT] = "kat",
    };
    size_t mode = 0;
    if(argc != 4)
        return -EINVAL;
    while(mode < ARRAY_SIZE(modes) && strcmp(argv[3], modes[mode]))
        ++mode;
    if(mode == ARRAY_SIZE(modes))
        return -EINVAL;
    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
        return -EBUSY;
    p4_sha_heap("before", 0);
    struct p4_sha_file *job = k_heap_alloc(&sys_mem_pool, sizeof(*job), K_NO_WAIT);
    bool quarantine = false;
    bool opened = false;
    int ret = -ENOMEM;
    if(!job)
        goto done;

    /* 阶段 2｜复用 DMA 暂存区读清单，再打开录音并核对文件实际长度。清单缓冲用完才送给 DMA。 */
    uint8_t *buffer = job->buffer;
    fs_file_t_init(&job->source.file);
    job->source.position = 0;
    ret = p4_local_manifest(&job->source, &job->record, argv[2], (char *)buffer);
    if(ret)
        goto done;
    ret = fs_open(&job->source.file, argv[1], FS_O_READ);
    if(ret)
        goto done;
    opened = true;
    ret = fs_seek(&job->source.file, 0, FS_SEEK_END);
    if(ret || fs_tell(&job->source.file) != job->record.size ||
       (ret = fs_seek(&job->source.file, 0, FS_SEEK_SET)))
    {
        ret = P4_ERR_SOURCE;
        goto done;
    }

    /* 阶段 3｜持唤醒锁运行离线测量。普通硬件模式重复三轮，注入和 KAT 按各自通过条件结束。 */
    sys_wake_lock(FULL_WAKE_LOCK);
    printk("P4SHA BEGIN rev=3 id=%s mode=%s bytes=%u block=%u buffer=%p buffer_bytes=%u job_bytes=%u\n",
           job->record.local_id, modes[mode], job->record.size,
           mode == P4_SHA_HW4096 || mode == P4_SHA_KAT ? P4_SHA_READ_4096 : P4_SHA_READ_768,
           buffer, P4_SHA_READ_4096, (unsigned int)sizeof(*job));
    p4_sha_heap("ready", 0);
    if(mode == P4_SHA_KAT)
        ret = p4_sha_offline_kat(buffer, &quarantine);
    else
    {
        for(unsigned int pass = 1; pass <= 3; ++pass)
        {
            ret = p4_sha_offline_run(&job->record, buffer, mode, pass,
                                    mode == P4_SHA_CONTEND ? p4_sha_contention : NULL, &quarantine);
            int nonce_rc, seed_rc;
            p4_sha_entropy(&nonce_rc, &seed_rc);
            printk("P4SHA ENTROPY pass=%u nonce=%d seed=%d\n", pass, nonce_rc, seed_rc);
            p4_sha_heap("pass", pass);
            if(ret || nonce_rc || seed_rc)
            {
                if(!ret)
                    ret = -EIO;
                break;
            }
            if(mode != P4_SHA_HW768 && mode != P4_SHA_HW4096)
                break;
        }
    }
    sys_wake_unlock(FULL_WAKE_LOCK);

/* 阶段 4｜关闭打开的录音并归还互斥。DMA 停机未确认时保留分配，避免源缓冲被复用。 */
done:
    if(opened)
        fs_close(&job->source.file);
    if(job && !quarantine)
        k_heap_free(&sys_mem_pool, job);
    p4_sha_heap("released", 0);
    k_mutex_unlock(&p4_local_lock);
    shell_print(sh, "P4SHA RESULT mode=%s rc=%d quarantine=%u %s",
                modes[mode], ret, quarantine, ret ? "FAIL" : "PASS");
    return ret;
}

#if P4_ENTROPY_DIAG
static K_MUTEX_DEFINE(p4_entropy_command_lock);

/**
 * @brief     输出 nonce 与 seed 的自然争用次数和主动注入次数。
 * @param     无
 * @retval    无
 */
static void p4_entropy_stats(void)
{
    printk("P4ENT STATS nonce_busy=%u seed_busy=%u nonce_probe_busy=%u seed_probe_busy=%u\n",
           (unsigned int)atomic_get(&p4_entropy_busy[P4_ENT_NONCE]),
           (unsigned int)atomic_get(&p4_entropy_busy[P4_ENT_SEED]),
           (unsigned int)atomic_get(&p4_entropy_forced_busy[P4_ENT_NONCE]),
           (unsigned int)atomic_get(&p4_entropy_forced_busy[P4_ENT_SEED]));
}

/**
 * @brief         处理 app p4ent 的计数查询或单次熵源争用注入。
 * @param   sh    [输入] Shell 实例。
 * @param   argc  [输入] 包含命令的参数个数。
 * @param   argv  [输入] stats，或录音路径、清单路径与 nonce/seed。
 * @retval        0 表示读到统计或满足注入和恢复判据。否则返回输入、互斥或执行错误。
 * @note          阶段 1 解析与互斥 → 2 在当前线程下触发上传 → 3 解除注入并复验两类熵。
 */
static int shell_p4ent(const struct shell *sh, size_t argc, char *argv[])
{
    /* 阶段 1｜stats 只读计数。注入模式必须给源、清单和目标熵类型，测试互斥避免两个注入重叠。 */
    if(argc == 2 && !strcmp(argv[1], "stats"))
    {
        p4_entropy_stats();
        return 0;
    }
    if(argc != 4)
        return -EINVAL;
    enum p4_entropy_kind kind;
    if(!strcmp(argv[3], "nonce"))
        kind = P4_ENT_NONCE;
    else if(!strcmp(argv[3], "seed"))
        kind = P4_ENT_SEED;
    else
        return -EINVAL;
    if(k_mutex_lock(&p4_entropy_command_lock, K_NO_WAIT))
        return -EBUSY;
    p4_entropy_target = kind;
    p4_entropy_fired = false;
    p4_entropy_probe_rc = -EINPROGRESS;
    p4_entropy_holder_rc = p4_entropy_released = -EINPROGRESS;

    /* 阶段 2｜先绑定当前线程，再借用正常上传入口命中 nonce 或 seed 的一次请求。 */
    atomic_ptr_set(&p4_entropy_probe_thread, k_current_get());
    char *upload[] = {"p4uploadfile", argv[1], argv[2], "--pp-off"};
    const int upload_rc = shell_p4uploadfile(sh, ARRAY_SIZE(upload), upload);

    /* 阶段 3｜解除线程绑定后复测两类取熵。只接受目标分支返回预期错误且 SE 已可继续使用。 */
    atomic_ptr_clear(&p4_entropy_probe_thread);
    int nonce_rc, seed_rc;
    p4_sha_entropy(&nonce_rc, &seed_rc);
    const int expected = kind == P4_ENT_NONCE ? P4_ERR_LOCAL : P4_ERR_LINK;
    const bool ok = p4_entropy_fired && p4_entropy_probe_rc == -EBUSY &&
                    upload_rc == expected && !nonce_rc && !seed_rc;
    printk("P4ENT RESULT kind=%s fired=%u raw_rc=%d upload_rc=%d holder_rc=%d release_rc=%d "
           "post_nonce=%d post_seed=%d %s\n", p4_entropy_name[kind], p4_entropy_fired,
           p4_entropy_probe_rc, upload_rc, p4_entropy_holder_rc, p4_entropy_released,
           nonce_rc, seed_rc, ok ? "PASS" : "FAIL");
    p4_entropy_stats();
    k_mutex_unlock(&p4_entropy_command_lock);
    return ok ? 0 : -EIO;
}
#endif
