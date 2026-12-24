/* 固件和电脑打包工具共同读取以下型号尺寸。逻辑页不含控制器的补列。
 * W52 依据屏厂 V0.2 第 4 页。旧屏的 RAM 列数来自方向 2 的原厂例程。
 */
#ifndef EPD_PANEL_H
#define EPD_PANEL_H

#include <stdint.h>

#define EPD_SE0390NQZ02_WIDTH  540
#define EPD_SE0390NQZ02_HEIGHT 800
#define EPD_SE0368NQW52_WIDTH  528
#define EPD_SE0368NQW52_HEIGHT 792

#if defined(CONFIG_EPD_SE0368NQW52_PREVIEW) || defined(CONFIG_EPD_SE0368NQW52)
#define EPD_MODEL       "SE0368NQW52"
#define EPD_WIDTH       EPD_SE0368NQW52_WIDTH
#define EPD_HEIGHT      EPD_SE0368NQW52_HEIGHT
#ifdef CONFIG_EPD_SE0368NQW52
/* 厂例 DisplayBW 和 EPD_Clear 按 792 × 528 / 8 原长写，不追加白列。 */
#define EPD_RAM_COLUMNS EPD_WIDTH
#endif
#else
#define EPD_MODEL       "SE0390NQZ02"
#define EPD_WIDTH       EPD_SE0390NQZ02_WIDTH
#define EPD_HEIGHT      EPD_SE0390NQZ02_HEIGHT
#define EPD_RAM_COLUMNS 600
#endif
#ifdef EPD_RAM_COLUMNS
#define EPD_WIRE_BYTES  (EPD_RAM_COLUMNS * EPD_COLUMN_BYTES)
#endif

#if EPD_HEIGHT % 8 != 0 || EPD_WIDTH <= 0 || EPD_HEIGHT <= 0
#error "The column-major 1bpp format requires whole bytes per column"
#endif
#define EPD_COLUMN_BYTES (EPD_HEIGHT / 8)
#define EPD_PAGE_BYTES   (EPD_WIDTH * EPD_COLUMN_BYTES * 1u)
/* 原生 PDF 曾用至 59,292 B。预览与实屏共用相同的独立容量上限。 */
#define EPD_PDF_WORK_BYTES 60000u
#ifdef CONFIG_EPD_W52_READER
/* Separate catalog and checkpoints. The full-size fonts and books stay in place. */
#define EPD_READER_DIR "/NOR:/EPD15/"
#endif
#define EPD_MARGIN_X     30
#define EPD_MARGIN_Y     32
#define EPD_CONTENT_W    (EPD_WIDTH - 2 * EPD_MARGIN_X)
#define EPD_CONTENT_H    (EPD_HEIGHT - 2 * EPD_MARGIN_Y)

/* 预览以左上角为原点。文件从左往右逐列存储，每列从下往上，高位在前。
 * 上层始终使用屏幕坐标。负坐标转成无符号数后也会被边界判断拦截。
 */
static inline void epd_pixel(uint8_t *frame, unsigned x, unsigned y, int black)
{
    if (x >= EPD_WIDTH || y >= EPD_HEIGHT) return;
    unsigned gate = EPD_HEIGHT - 1u - y;
    uint8_t *cell = frame + x * EPD_COLUMN_BYTES + gate / 8;
    uint8_t mask = (uint8_t)(0x80u >> (gate % 8));

    if (black) *cell &= (uint8_t)~mask;
    else *cell |= mask;
}

#endif
