/* 单页 TXT 绘制接口和共享有效区帧。 */
#ifndef EPD_TXT_PAGE_H    /* 避免重复声明 TXT 点阵接口。 */
#define EPD_TXT_PAGE_H    /* 标记本翻译单元已包含该接口。 */

#include "epd_panel.h"
#include <stdint.h>    /* 提供点阵单字节类型 uint8_t。 */

#include <stddef.h>
#include <stdbool.h>

struct fs_file_t;
int epd_glyph_advance(uint32_t scalar);
int epd_draw_text(struct fs_file_t *font, const uint8_t *bytes, size_t length,
                  int x, int y, unsigned px, unsigned native_px, bool substitute_missing);

/* worker 独占一页有效区，所有格式共用。 */
extern uint8_t epd_txt_frame[EPD_PAGE_BYTES];

/**
 * @brief   读取固定 NOR 文本和字库，生成一页有效区点阵。
 * @param   无
 * @retval  0 成功，-EFBIG 超出单页限制，-EINVAL 文件为空或格式不符，其他负值为读取或绘制失败。
 */
int epd_txt_render(void);
#endif    /* 结束 TXT 点阵头文件保护。 */
