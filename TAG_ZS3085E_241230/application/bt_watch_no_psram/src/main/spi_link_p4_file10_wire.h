#ifndef SPI_LINK_P4_FILE10_WIRE_H
#define SPI_LINK_P4_FILE10_WIRE_H

/* 复用 FILE10 信封和批次常量。文件控制帧的基础校验仍来自原 FILE 协议。 */
#include "spi_link_file_batch_protocol.h"

/* BOOT 和 HTTP 控制保留原命令。额外两对用于 100 块组内的 DATA 授权切换。 */
#define P4_FILE10_ARM 21u
#define P4_FILE10_COMMIT 22u
#define P4_FILE10_START_SHORT 23u
/* 短样本命令用独立标记。STALL cookie 用于受控卡住授权的诊断。 */
#define P4_FILE10_SHORT_COOKIE 0x53503130u
#define P4_FILE10_STALL_COOKIE (SFILE10_COOKIE ^ 0x00010000u)

/* 实验模式分别覆盖正常、DATA CRC 损坏、丢弃组 ACK 和授权停滞。 */
enum p4_file10_test {
    P4_FILE10_NORMAL, P4_FILE10_BAD_DATA, P4_FILE10_DROP_ACK, P4_FILE10_STALL
};

/**
 * @brief              核对交接帧是否属于当前 P4 FILE10 切换请求。
 * @param   p          [输入] 可读的完整 512 字节线帧。
 * @param   direction  [输入] 预期帧方向。
 * @param   command    [输入] 预期控制命令。
 * @param   tid        [输入] 当前文件会话号。
 * @param   first      [输入] 当前组第一个 DATA 块编号。
 * @param   request    [输入] 控制请求序号。
 * @param   cookie     [输入] 当前切换模式的标记。
 * @retval             true 表示方向、CRC、命令、会话、组首块、请求和 cookie 全部匹配。
 * @note               先校验帧再解读字段，要求控制载荷正好 4 字节。
 */
static inline bool p4_file10_control_valid(const uint8_t *p, uint8_t direction, uint8_t command,
                                          uint32_t tid, uint32_t first, uint16_t request, uint32_t cookie)
{
    return sfile_valid(p, direction) && p[2] == command &&
           sfile_u32(p + 4) == tid && sfile_u32(p + 8) == first &&
           swap_u16(p + 12) == request && swap_u16(p + 14) == 4u &&
           sfile_u32(p + SFILE_HEADER) == cookie;
}

#endif
