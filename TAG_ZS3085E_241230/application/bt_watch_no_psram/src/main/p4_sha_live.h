/* P4 在线验源诊断接口，由上传流程、熵源和 SPI2 驱动共同记录时序。 */
#ifndef P4_SHA_LIVE_H
#define P4_SHA_LIVE_H

#include <zephyr.h>

/* 区分业务 nonce 与 TLS seed，两者分别统计。 */
enum p4_live_entropy { P4_LIVE_NONCE, P4_LIVE_SEED, P4_LIVE_ENTROPY_COUNT };

/* 取熵开始时保存代际和轮次，结束回调据此归属样本。 */
struct p4_live_attempt {
    uint64_t start;
    uint32_t generation, round;
    bool active, locked;
};

/**
 * @brief       开始当前上传的在线诊断并建立新的样本轮次。
 * @param   id  [输入] 录音 ID，用于关联本轮日志。
 * @retval      无
 * @note        由本地文件上传入口调用。
 */
void p4_live_begin(const char *id);
/**
 * @brief       结束本轮在线诊断并输出计数。
 * @param   rc  [输入] 当前上传的返回码。
 * @retval      无
 */
void p4_live_end(int rc);
/**
 * @brief     记录一次取熵开始时的诊断轮次与时间。
 * @param     无
 * @retval    供 p4_live_entropy_end() 使用的快照。
 */
struct p4_live_attempt p4_live_entropy_begin(void);
/**
 * @brief             按熵类型登记一次取熵的结果和耗时。
 * @param   attempt   [输入] 同一次调用开始时的快照。
 * @param   kind      [输入] nonce 或 TLS seed。
 * @param   raw_rc    [输入] 底层熵源返回码。
 * @param   injected  [输入] 本次是否由诊断注入。
 * @retval            无
 */
void p4_live_entropy_end(struct p4_live_attempt attempt, enum p4_live_entropy kind,
                         int raw_rc, bool injected);
/**
 * @brief     登记 SPI2 事务开始，用于统计与 SHA 持锁窗口的重叠。
 * @param     无
 * @retval    无
 */
void p4_live_spi2_begin(void);
/**
 * @brief       结算一次 SPI2 事务的在线诊断计数。
 * @param   rc  [输入] 驱动本次事务返回码。
 * @retval      无
 */
void p4_live_spi2_end(int rc);

#endif
