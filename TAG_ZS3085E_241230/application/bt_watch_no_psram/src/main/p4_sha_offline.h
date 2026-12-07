#ifndef P4_SHA_OFFLINE_H
#define P4_SHA_OFFLINE_H

/* 分块模式用于测速。资源、等待与争用模式用于验证诊断和清理路径。 */
enum p4_sha_mode {
    P4_SHA_HW768, P4_SHA_HW4096, P4_SHA_NO_CHANNEL, P4_SHA_DMA_TIMEOUT,
    P4_SHA_DONE_TIMEOUT, P4_SHA_CONTEND, P4_SHA_KAT
};

/* 读取分块大小以字节计，两个值均为 SHA-256 的 64 字节块长的整数倍。 */
enum { P4_SHA_READ_768 = 768, P4_SHA_READ_4096 = 4096 };

/* 保留验源返回约定。若 quarantine 置位且 DMA 停机未确认，调用方须保留源缓冲。 */
/**
 * @brief               执行一轮硬件 SHA-256 验源或受控故障对照。
 * @param   record      [输入] 录音长度、回调及期望摘要。
 * @param   buffer      [输入输出] 可供 DMA 读取的 SRAM 暂存区，至少容纳选定分块大小。
 * @param   mode        [输入] 分块长度或注入模式。
 * @param   pass        [输入] 输出日志使用的轮次。
 * @param   contend     [输入] 可空的争用探针回调。
 * @param   quarantine  [输出] 为 true 时禁止释放 DMA 源缓冲。
 * @retval              0 表示通过当前模式判据。源错误、未达到注入判据和底层失败向调用方返回。
 */
int p4_sha_offline_run(const struct p4_record *record, uint8_t *buffer,
                       enum p4_sha_mode mode, unsigned int pass,
                       int (*contend)(void), bool *quarantine);
/**
 * @brief               用已知生成数据对照硬件 SHA 与 TinyCrypt，覆盖末块填充边界。
 * @param   buffer      [输入输出] 至少 4096 字节的 SRAM 暂存区。
 * @param   quarantine  [输出] 为 true 时禁止释放 DMA 源缓冲。
 * @retval              0 表示全部长度样本一致，其他值为底层错误或摘要不一致。
 */
int p4_sha_offline_kat(uint8_t *buffer, bool *quarantine);

#endif
