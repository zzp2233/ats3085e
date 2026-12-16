/* 单页 TXT 绘制接口和共享有效区帧。 */
#ifndef EPD_TXT_PAGE_H    /* 避免重复声明 TXT 点阵接口。 */
#define EPD_TXT_PAGE_H    /* 标记本翻译单元已包含该接口。 */

#include <stdint.h>    /* 提供点阵单字节类型 uint8_t。 */

/* worker 独占的 540 列点阵，每列 800 位、100 字节，按控制器 Source 列序输出。 */
extern uint8_t epd_txt_frame[540 * 100];

/**
 * @brief   读取固定 NOR 文本和字库，生成一页有效区点阵。
 * @param   无
 * @retval  0 成功，-EFBIG 超出单页限制，-EINVAL 文件为空或格式不符，其他负值为读取或绘制失败。
 */
int epd_txt_render(void);
#endif    /* 结束 TXT 点阵头文件保护。 */
