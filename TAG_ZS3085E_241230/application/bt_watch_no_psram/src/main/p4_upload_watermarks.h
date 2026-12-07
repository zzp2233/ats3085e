/* 每次真实上传结束时采样一次内存，采样时任务工作区仍占用堆。 */
#include "os/heap.h"

/**
 * @brief       在释放当前上传对象前输出系统堆和当前 Shell 的栈使用统计。
 * @param   sh  [输入] 输出统计的 Shell 实例。
 * @param   id  [输入] 用于同次上传对账的录音 ID。
 * @retval      无
 * @note        在堆自旋锁内复制统计数据，释放锁后再做栈扫描和串口输出。
 */
static void p4_upload_watermarks(const struct shell *sh, const char *id)
{
    /* 堆的已用块数和峰值可能由其他线程更新。只在锁内取得同一口径的快照。 */
    const k_spinlock_key_t key = k_spin_lock(&sys_mem_pool.lock);
    struct z_heap *heap = sys_mem_pool.heap.heap;
    const struct z_heap_stats stats = *heap_get_stats(heap);
    const size_t total = heap->end_chunk * CHUNK_UNIT + chunk_header_bytes(heap);
    k_spin_unlock(&sys_mem_pool.lock, key);

    /* 栈剩余字节由 Zephyr 返回。stack_rc 非零时，日志中的 unused 不代表有效样本。 */
    size_t unused = 0;
    const int stack_rc = k_thread_stack_space_get(k_current_get(), &unused);
    shell_print(sh, "P4 MEMORY id=%s heap_free=%u heap_low_since_boot=%u shell_unused=%u stack_rc=%d",
                id, (unsigned int)(total - stats.used_chunks * CHUNK_UNIT),
                (unsigned int)(total - stats.peak_chunks * CHUNK_UNIT),
                (unsigned int)unused, stack_rc);
}
