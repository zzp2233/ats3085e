/* P4 熵源诊断。诊断构建适配层在 FILE 取 SE 锁的接口之后包含此文件。
 * 通过工作队列受控持锁，区分自然争用与单次注入。 */
#ifndef P4_ENTROPY_DIAG_H
#define P4_ENTROPY_DIAG_H

#include <sys/atomic.h>

enum p4_entropy_kind { P4_ENT_NONCE, P4_ENT_SEED, P4_ENT_COUNT };
static const char *const p4_entropy_name[] = {"nonce", "seed"};

/* 自然争用和主动注入分开计数。数组索引与 p4_entropy_kind 一致。 */
static atomic_t p4_entropy_busy[P4_ENT_COUNT], p4_entropy_forced_busy[P4_ENT_COUNT];

/* 只允许当前设置的诊断线程触发注入，普通工作线程继续走原取熵路径。 */
static atomic_ptr_t p4_entropy_probe_thread;
static enum p4_entropy_kind p4_entropy_target;
static bool p4_entropy_fired;
static int p4_entropy_holder_rc, p4_entropy_probe_rc, p4_entropy_released;

/* locked 表示工作项已尝试拿锁，release 表示探测线程已结束请求，可以归还锁。 */
static K_SEM_DEFINE(p4_entropy_locked, 0, 1);
static K_SEM_DEFINE(p4_entropy_release, 0, 1);

/**
 * @brief         在系统工作队列中尝试占用 SE 互斥锁并通知诊断线程。
 * @param   work  [输入] k_work 回调参数，本函数无需读取。
 * @retval        无
 * @note          取得锁后等释放通知最多 100 ms，随后归还 SE 锁。
 */
static void p4_entropy_hold(struct k_work *work)
{
    (void)work;
    p4_entropy_holder_rc = k_mutex_lock(&SFILE_SE_LOCK, K_NO_WAIT);
    k_sem_give(&p4_entropy_locked);
    if(!p4_entropy_holder_rc)
    {
        p4_entropy_released = k_sem_take(&p4_entropy_release, K_MSEC(100));
        k_mutex_unlock(&SFILE_SE_LOCK);
    }
}

static K_WORK_DEFINE(p4_entropy_holder, p4_entropy_hold);

/**
 * @brief         令一次熵请求与工作队列持锁重叠，检查无等待的争用返回。
 * @param   out   [输出] 熵缓冲区，注入前清零。
 * @param   size  [输入] 缓冲长度，单位为字节。
 * @retval        -EBUSY 表示确认触发争用。-EIO 表示未形成预期现场，提交错误直接上送。
 */
static int p4_entropy_contend(uint8_t *out, size_t size)
{
    /* 清空上轮握手状态。提交后须等工作项退出，避免下一轮重复使用尚未归还的锁与信号量。 */
    struct k_work_sync sync;
    k_sem_reset(&p4_entropy_locked);
    k_sem_reset(&p4_entropy_release);
    p4_entropy_holder_rc = -EINPROGRESS;
    p4_entropy_released = -EINPROGRESS;
    memset(out, 0, size);
    int ret = k_work_submit(&p4_entropy_holder);
    if(ret <= 0)
        return ret ? ret : -EALREADY;
    ret = k_sem_take(&p4_entropy_locked, K_MSEC(100));
    if(!ret)
        ret = p4_entropy_holder_rc;
    if(!ret)
        ret = sfile_entropy_fill(out, size);
    k_sem_give(&p4_entropy_release);
    k_work_flush(&p4_entropy_holder, &sync);
    /* 工作项超时也要结束本次注入，只有确认争用及释放均发生才接受 -EBUSY。 */
    return ret == -EBUSY && !p4_entropy_holder_rc && !p4_entropy_released ? ret : -EIO;
}

/**
 * @brief         从 SE TRNG 取得熵，并按调用线程与阶段选择是否注入一次争用。
 * @param   kind  [输入] 签名 nonce 或 TLS seed 对应的诊断索引。
 * @param   out   [输出] 写入熵的缓冲区。
 * @param   size  [输入] 需要的字节数。
 * @retval        正常时返回 TRNG 状态。诊断重复触发返回 -ECANCELED。
 */
static int p4_entropy_diag_take(enum p4_entropy_kind kind, uint8_t *out, size_t size)
{
    /* 以线程身份和 nonce/seed 阶段双重匹配，避免由其他 SE 调用误触发探针。 */
    const bool probe = atomic_ptr_get(&p4_entropy_probe_thread) == k_current_get() &&
                       kind == p4_entropy_target;
    int ret;
    if(probe)
    {
        /* 该轮只允许注入一次。若同一请求再次取此类熵，直接终止。 */
        if(p4_entropy_fired)
            return -ECANCELED;
        p4_entropy_fired = true;
        ret = p4_entropy_probe_rc = p4_entropy_contend(out, size);
    }
    else
        ret = sfile_entropy_fill(out, size);
    if(ret == -EBUSY)
    {
        atomic_t *counter = probe ? &p4_entropy_forced_busy[kind] : &p4_entropy_busy[kind];
        const atomic_val_t count = atomic_inc(counter) + 1;
        printk("P4ENT BUSY kind=%s raw_rc=%d probe=%u count=%u\n",
               p4_entropy_name[kind], ret, probe, (unsigned int)count);
    }
    return ret;
}

#endif
