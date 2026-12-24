/* UTF-8 排版、字模绘制和共享点阵。排线朝下，两种屏的坐标映射由 epd_panel.h 定义。 */
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include <fs/fs.h>
#include <sys/byteorder.h>
#include <sys/printk.h>
#include "epd_txt_page.h"
#include "epd_reflow.h"
#include "reader_utf8/reader_utf8.h"

#define TEXT_PATH "/NOR:/books/PAGE.TXT"    /* 单页文本入口的固定 NOR 文件。 */
#define FONT_PATH "/NOR:/books/FONT32.BIN"    /* 单页模式所用的 32 像素字库路径。 */
#define MAX_TEXT 2048    /* 文本读取上限 2048 B，缓冲区另留 1 B 检测超长。 */
#define MAX_GLYPHS 4096    /* FP32 索引在静态内存中最多容纳 4096 项。 */
#define GLYPH_SLOTS 16    /* 字模数据最多缓存 16 个槽，由 worker 循环换入。 */
#define GLYPH_ROWS 40    /* 每个字模固定 40 行。 */
#define GLYPH_BYTES (GLYPH_ROWS * 4)    /* 每行 32 位即 4 B，整字模占 160 B。 */
#define LEFT EPD_MARGIN_X    /* 有效绘制区左边界 30 px。 */
#define RIGHT (EPD_WIDTH - LEFT)    /* 右侧排除同样的 30 px 边距，RIGHT 为开区间。 */
#define LINE_STEP 52    /* 32 像素模式的行距为 52 px。 */

/* FP32 index and raster quantities are little-endian on ATS3085E. Each
 * 32 x 40 glyph is row-major, MSB first, 1 for ink. Only index stays in RAM. */
struct glyph_entry {
    uint32_t scalar;    /* Unicode 标量值，索引必须严格递增。 */
    uint8_t advance;    /* 字符绘制后笔位前进的像素数，允许 1～32。 */
    uint8_t reserved[3];    /* FP32 索引保留字节，当前不解释。 */
};
BUILD_ASSERT(sizeof(struct glyph_entry) == 8);    /* 保证磁盘记录步长和编译后的结构都为 8 字节。 */
static struct glyph_entry index_table[MAX_GLYPHS];    /* 当前字库的有序索引，加载成功后供二分查找。 */
static unsigned glyph_count;    /* 有效索引数量，加载中为 0。 */
struct glyph_slot {
    int index;    /* 当前字库内的字形索引，是槽命中的键。 */
    uint8_t bits[GLYPH_BYTES];    /* 此槽的原始行序字模，黑点在源字模中记为 1。 */
};
static struct glyph_slot glyphs[GLYPH_SLOTS];    /* 字模定长缓存；字体重新加载时作废其中的键。 */
static unsigned glyph_used, glyph_victim, glyph_peak, glyph_hits, missing;    /* glyph_used 为有效槽数，glyph_victim 为下一换入位置，glyph_peak、glyph_hits、missing 记录观测统计。 */

/**
 * @brief   作废当前字库的字模缓存。
 * @param   无
 * @retval  无
 * @note    worker 更换字体和关闭 TXT 时调用，累计诊断统计继续保留。
 */
void flow_glyph_clear(void)
{
    /* 作废字模映射。槽号与当前字体绑定，换字体后复用旧项会画错字。 */
    glyph_used = glyph_victim = 0;    /* 同时清缓存有效数和替换位置，累计统计供诊断保留。 */
}

/**
 * @brief   输出字库资源统计供 Shell 诊断。
 * @param   无
 * @retval  无
 */
void flow_glyph_stats(void)
{
    /* 输出字库索引、缓存命中和缺字统计，供 flow stats 判断资源占用。 */
    printk("Glyph slots=%u/%u peak=%u hits=%u missing=%u slot_B=%u index=%u/%u\n",
           glyph_used, GLYPH_SLOTS, glyph_peak, glyph_hits, missing,
           (unsigned)sizeof(struct glyph_slot), glyph_count, MAX_GLYPHS);
}
static uint8_t text[MAX_TEXT + 1];    /* 文本暂存区由单页读取或长文排版窗口填充。 */
uint8_t epd_txt_frame[EPD_PAGE_BYTES];    /* worker 共享的有效区帧，按 Source 列组织；旧屏驱动追加白列，W52 按有效区原长发送。 */

/**
 * @brief         从已定位文件准确读取指定长度。
 * @param   f     [输入输出] 已打开的文件，读取推进游标。
 * @param   dst   [输出] 至少 size 字节可写。
 * @param   size  [输入] 所需字节数。
 * @retval        0 读满，-EIO 短读，其他负值沿用文件系统。
 */
static int read_exact(struct fs_file_t *f, void *dst, size_t size)
{
    /* 读取确定长度的文件段，文件尾不足时按 I/O 失败处理。 */
    ssize_t n = fs_read(f, dst, size);                    /* n 是 fs_read() 实际读到的字节数，负值由文件后端提供。 */
    return n < 0 ? n : ((size_t)n == size ? 0 : -EIO);    /* 文件错误原样上报，提前到文件尾的短读转为 -EIO。 */
}

/**
 * @brief              装载并校验 FP32 字库索引。
 * @param   f          [输入输出] 已打开且位于文件首的字库。
 * @param   file_size  [输入] 文件总字节数。
 * @retval             0 成功，-EINVAL 格式无效，其他负值为读取错误。
 */
static int load_index(struct fs_file_t *f, size_t file_size)
{
    /* 作废旧索引并验证 FP32 布局。失败时保持 glyph_count 为 0。 */
    flow_glyph_clear();                                                /* 换字体后旧索引号失效，因此先作废字模缓存。 */
    glyph_count = 0;                                                   /* 索引未通过校验前保持无有效字形。 */
    uint8_t header[8];                                                 /* header 接收 FP32 头，含签名、条目数和字模尺寸。 */
    int err = read_exact(f, header, sizeof(header));                   /* 精确读取 8 B 文件头，短读直接失败。 */

    /* 文件头不可读时保留原错误并退出。 */
    if(err)
    {
        return err;
    }

    unsigned count = sys_get_le16(header + 4);                         /* 从第 4、5 字节按小端解码索引条目数。 */

    /* 按顺序验证 ① FP32 签名、② 32 位点阵宽、③ GLYPH_ROWS 高、④ 非零索引数、⑤ 索引容量、⑥ 文件总长与索引及点阵大小一致。 */
    if(memcmp(header, "FP32", 4) || header[6] != 32 || header[7] != GLYPH_ROWS ||
       !count || count > MAX_GLYPHS ||
       file_size != 8 + count * (sizeof(*index_table) + GLYPH_BYTES))
    {
        return -EINVAL;                                                /* 文件布局不匹配时拒绝后续字模读出。 */
    }

    err = read_exact(f, index_table, count * sizeof(*index_table));    /* 按索引记录实际步长读取整张有序表。 */

    /* 错误上送，glyph_count 仍为 0。 */
    if(err)
    {
        return err;
    }

    for(unsigned i = 0; i < count; ++i)                                /* 依磁盘顺序验证笔位和标量值。 */
    {
        /* 验证每条 advance 在 1～32 且码位严格递增；任何一项不符即拒绝整张索引。 */
        if(!index_table[i].advance || index_table[i].advance > 32 ||
           (i && index_table[i].scalar <= index_table[i - 1].scalar))
        {
            return -EINVAL;                                            /* 索引内容破坏二分查找前提时拒绝使用。 */
        }
    }

    glyph_count = count;                                               /* 索引全通过后发布有效条目数。 */
    return 0;
}

static int glyph_index(uint32_t scalar)
{
    unsigned lo = 0, hi = glyph_count;    /* lo 是闭区间下界，hi 是开区间上界，初始覆盖全部索引。 */
    while (lo < hi) {
        unsigned mid = (lo + hi) / 2;
        if (index_table[mid].scalar == scalar) return mid;
        if (index_table[mid].scalar < scalar) lo = mid + 1;
        else hi = mid;
    }
    return -ENOENT;
}

static int glyph_lookup(uint32_t scalar)
{
    int index = glyph_index(scalar);
    if (index < 0) {
        ++missing;
        printk("Glyph missing U+%04x\n", scalar);
    }
    return index;
}

int epd_glyph_advance(uint32_t scalar)
{
    int index = glyph_index(scalar);
    return index < 0 ? index : index_table[index].advance;
}

/* Chinese punctuation subset of CrossMux lib/Epub/Epub/CjkBreaks.cpp,
 * MIT (reader_utf8/LICENSE.crossmux). Prefer word breaks for Latin text. */

/**
 * @brief          检查相邻字符之间能否软换行。
 * @param   left   [输入] 断点左侧标量。
 * @param   right  [输入] 断点右侧标量。
 * @retval         true 可断行，false 需尝试其他断点。
 */
static bool break_before(uint32_t left, uint32_t right)
{
    /* 检查是否可软换行。依据 A：本文件的两组 switch 按开闭标点限制断点；英文优先在空格换行。 */
    switch(right)                                         /* 先检查右侧字符，禁止指定闭合标点出现在行首。 */
    {
    case 0xff0c:
    case 0x3002:
    case 0xff01:
    case 0xff1f:
    case 0xff1a:
    case 0xff1b:
    case 0x3001:
    case 0x201d:
    case 0x2019:
    case 0xff09:
    case 0x300b:
    case 0x3011:
        return false;                                     /* 右侧标点必须与其前一个字符同行。 */
    }

    switch(left)                                          /* 再检查左侧字符，禁止指定起始标点出现在行末。 */
    {
    case 0x201c:
    case 0x2018:
    case 0xff08:
    case 0x300a:
    case 0x3010:
        return false;                                     /* 左侧起始标点必须跟随右侧字符。 */
    }

    return left == ' ' || left >= 128 || right >= 128;    /* 空格之后可断行；有非 ASCII 码位时可按字符断行。 */
}

int epd_draw_text(struct fs_file_t *f, const uint8_t *bytes, size_t length,
                  int x, int y, unsigned px, unsigned native_px, bool substitute_missing)
{
    unsigned width = 32 * px / native_px;
    unsigned height = GLYPH_ROWS * px / native_px;
    size_t begin = 0;
    while (begin < length && x < RIGHT) {
        uint32_t cp;
        size_t used = reader_utf8_next(bytes + begin, length - begin, &cp);
        if (!used) return -EILSEQ;
        begin += used;
        int i = glyph_index(cp);
        if (i < 0 && substitute_missing) i = glyph_index('?'); /* fallback for EPUB prose */
        if (i < 0) return glyph_lookup(cp);
        unsigned slot = 0;
        while (slot < glyph_used && glyphs[slot].index != i) ++slot;
        if (slot == glyph_used) {
            slot = glyph_victim;    /* 选择下一轮替换槽，缓存未满时它指向下一个空槽。 */
            off_t offset = 8 + glyph_count * sizeof(*index_table) + i * GLYPH_BYTES;    /* 文件偏移由 8 B 头、索引表字节数和字模序号共同确定。 */
            int err = fs_seek(f, offset, FS_SEEK_SET);    /* 定位到字模的首字节，失败时不读取。 */
            if (!err) err = read_exact(f, glyphs[slot].bits, GLYPH_BYTES);
            if (err) { flow_glyph_clear(); return err; }
            glyphs[slot].index = i;
            glyph_victim = (slot + 1) % GLYPH_SLOTS;
            if (glyph_used < GLYPH_SLOTS) ++glyph_used;
            glyph_peak = MAX(glyph_peak, glyph_used);
        } else {
            ++glyph_hits;    /* 已命中缓存时累计命中次数，避免再读 NOR。 */
        }
        const uint8_t *bits = glyphs[slot].bits;    /* bits 指向当前槽中的行序字模，绘制期间由 worker 独占。 */
        for (unsigned row = 0; row < height; ++row) {
            int py = y + (int)row;
            if (py < 0 || py >= EPD_HEIGHT) continue;

            unsigned src_row = px == native_px ? row : row * native_px / px;
            for (unsigned col = 0; col < width; ++col) {
                int screen_x = x + (int)col;
                if (screen_x < 0 || screen_x >= RIGHT) continue;
                unsigned src_col = px == native_px ? col : col * native_px / px;
                if (bits[src_row * 4 + src_col / 8] & (0x80 >> (src_col % 8)))
                    epd_pixel(epd_txt_frame, screen_x, py, 1);
            }
        }
        x += MAX(1u, ((unsigned)index_table[i].advance * px + native_px / 2) / native_px);
    }
    return 0;
}

static int draw_span(struct fs_file_t *f, const uint8_t *bytes, size_t begin, size_t end, unsigned y)
{
    return epd_draw_text(f, bytes + begin, end - begin, LEFT, y, 32, 32, false);
}

/**
 * @brief          在候选菜单帧绘制一行指定标签。
 * @param   font   [输入输出] 已打开并装载索引的字库。
 * @param   row    [输入] 0～12 的行号。
 * @param   label  [输入] 非空、以 NUL 结束的 UTF-8 文本。
 * @retval         0 成功，-ERANGE 行号越界，其余为绘制错误。
 */
int epd_ui_line(struct fs_file_t *font, unsigned row, const char *label)
{
    /* 将列表行号换算为安全的 y 坐标，越界时保持候选帧其余区域。 */
    /* 固定界面只有 0～12 行，超出时避免把字形写到画面下沿之外。 */
    if(row > 12)
    {
        return -ERANGE;
    }

    return draw_span(font, (const uint8_t *)label, 0, strlen(label), 32 + row * 54);    /* 使用 UTF-8 字符串长度绘制整行，起点为 32 px，行距为 54 px。 */
}

/**
 * @brief          用当前文本窗口的内容绘制一行。
 * @param   f      [输入输出] 已打开的字库。
 * @param   begin  [输入] 行首的窗口字节偏移。
 * @param   end    [输入] 行尾的窗口字节偏移。
 * @param   y      [输入] 顶部像素坐标。
 * @retval         0 成功，负值沿用 draw_span()。
 */
static int draw_line(struct fs_file_t *f, size_t begin, size_t end, unsigned y)
{
    /* 让单页与长文共享字模绘制路径，绘制失败由页生成调用者处理。 */
    return draw_span(f, text, begin, end, y);    /* 从共享文本缓存选取 [begin,end) 字节范围绘制一行。 */
}

static int wrap_line(size_t begin, size_t length, size_t *end)
{
    size_t pos = begin, last_break = begin;    /* pos 为扫描位置，last_break 初始为行首，更新为最近合法断点。 */
    uint32_t previous = 0;    /* previous 为上一字符，首字符前无相邻字符。 */
    unsigned width = 0;    /* width 为累计字符前进量，单位像素。 */
    while (pos < length && text[pos] != '\r' && text[pos] != '\n') {
        uint32_t cp;
        size_t n = reader_utf8_next(text + pos, length - pos, &cp);
        if (!n || (cp == 0xfffd && (n != 3 || memcmp(text+pos, "\xef\xbf\xbd", 3)))) {
            printk("TXT invalid UTF8 buffer_offset=%u lead=%02x\n", (unsigned)pos, text[pos]);    /* 输出缓冲相对偏移和首字节定位非法编码。 */
            return -EILSEQ;    /* 终止该页排版，避免把候选结果送屏。 */
        }
        int i = glyph_lookup(cp);
        if (i < 0) return i;
        if (pos > begin && break_before(previous, cp)) last_break = pos;
        width += index_table[i].advance;
        if (width > RIGHT - LEFT) {
            if (last_break > begin) pos = last_break;
            break;    /* 停止计算本行。 */
        }
        pos += n;    /* 已纳入本行的字符按其完整 UTF-8 字节数推进。 */
        previous = cp;    /* 记住本字符供下一轮判断断点。 */
    }
    *end = pos;    /* 输出本行结束的缓冲偏移，供绘制和下一行复用。 */
    return 0;
}

static int layout(struct fs_file_t *f, size_t length, unsigned *lines)
{
    size_t pos = length >= 3 && !memcmp(text, "\xef\xbb\xbf", 3) ? 3 : 0;    /* 跳过文件开头完整的 UTF-8 BOM，其余内容从字节 0 开始。 */
    memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));    /* 清白整页供后续逐字清位。 */
    while (pos < length) {
        size_t begin = pos;
        unsigned y = 40 + *lines * LINE_STEP;
        if (y + GLYPH_ROWS > EPD_HEIGHT) return -EFBIG;
        int err = wrap_line(begin, length, &pos);
        if (err) return err;
        err = draw_line(f, begin, pos, y);
        if (err) return err;
        ++*lines;
        if (pos < length && text[pos] == '\r') ++pos;
        if (pos < length && text[pos] == '\n') ++pos;
    }
    return *lines ? 0 : -EINVAL;    /* 至少要产生一行；BOM 后空文本按无效处理。 */
}

int epd_txt_render(void)
{
    struct fs_file_t f;    /* f 依次用于源文本和字库，两次打开之间关闭并初始化。 */
    fs_file_t_init(&f);    /* 初始化本次文件对象以满足 fs_open() 要求。 */
    uint32_t start = k_uptime_get_32();    /* 开始计单页文件读出耗时，单位 ms。 */
    int err = fs_open(&f, TEXT_PATH, FS_O_READ);    /* 打开固定单页 TXT，失败时跳过读取。 */
    ssize_t length = 0;    /* length 在成功读取前为 0，之后保存字节数或负错误。 */
    if (!err) {
        length = fs_read(&f, text, sizeof(text));
        err = fs_close(&f);
        if (length < 0) err = length;
        else if (length > MAX_TEXT) err = -EFBIG;
        else if (length == 0) err = -EINVAL;
    }
    printk("TXT path=%s bytes=%d read_ms=%u err=%d\n", TEXT_PATH, (int)length,
           k_uptime_get_32() - start, err);
    if (err) return err;

    struct fs_dirent info;    /* info 接收字库文件大小供 FP32 校验。 */
    unsigned lines = 0;    /* lines 初始为 0，布局成功画完一行后递增。 */
    start = k_uptime_get_32();    /* 重置起始时间，分开记录字库加载和排版耗时。 */
    err = fs_stat(FONT_PATH, &info);
    size_t size = err ? 0 : info.size;
    fs_file_t_init(&f);
    if (!err) err = fs_open(&f, FONT_PATH, FS_O_READ);
    if (!err) {
        err = load_index(&f, size);
        if (!err) err = layout(&f, length, &lines);
        int closed = fs_close(&f);
        if (!err) err = closed;
    }
    printk("TXT font=%s bytes=%u lines=%u layout_ms=%u err=%d\n", FONT_PATH,
           (unsigned)size, lines, k_uptime_get_32() - start, err);
    return err;    /* 将完整生成结果交给 worker，失败帧不会提交。 */
}

int flow_font_index(struct fs_file_t *f, const char *path)
{
    struct fs_dirent info;    /* info 提供校验 FP32 总大小所需的字节数。 */
    int err = fs_stat(path, &info);    /* 字库 stat 失败时停止打开。 */
    if (!err) err = fs_open(f, path, FS_O_READ);
    if (!err) err = load_index(f, info.size);
    return err;    /* 将文件系统和索引错误原样交回调用方。 */
}

int flow_layout(struct fs_file_t *txt, struct fs_file_t *font, unsigned size,
                uint32_t length, uint32_t start, bool draw, uint32_t *end)
{
    uint32_t pos = start, base = start, limit = start;    /* pos 是当前绝对偏移，base 和 limit 描述文本窗口的起止，初始窗口为空。 */
    unsigned step = size == 24 ? 40 : LINE_STEP;    /* 24 px 模式行距 40 px，32 px 模式用 LINE_STEP。 */
    if (start >= length) return -ERANGE;
    if (draw) memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));
    for (unsigned y = 40; y + GLYPH_ROWS <= EPD_HEIGHT && pos < length; y += step) {
        /* At most 480 one-pixel advances, four bytes per scalar plus lookahead.
         * Refill from a known line boundary; no scalar is split on consumption. */
        if (limit < length && limit - pos < 4 * (RIGHT - LEFT + 2)) {
            base = pos;    /* 让新窗口从当前行起点开始，保持绝对偏移可换算。 */
            unsigned n = MIN((uint32_t)MAX_TEXT, length - pos);    /* n 为本次读取字节数，限制在缓存容量和剩余正文内。 */
            int err = fs_seek(txt, pos, FS_SEEK_SET);    /* 从源文件起点计算 pos 的绝对定位，失败时停止排版。 */
            if (!err) err = read_exact(txt, text, n);
            if (err) return err;
            limit = base + n;    /* 更新已读窗口的绝对上界。 */
        }
        size_t begin = pos - base, stop = begin;    /* begin 是行首的窗口内偏移，stop 后续接收行尾。 */
        if (pos == 0 && limit >= 3 && !memcmp(text, "\xef\xbb\xbf", 3)) begin += 3;
        if (pos != start && limit - pos >= 2 && text[begin] == '#' && text[begin+1] == ' ') {
            /* A heading starts a paragraph, not a soft-wrapped line. */
            uint8_t prev;
            int err = fs_seek(txt, pos - 1, FS_SEEK_SET);
            if (!err) err = read_exact(txt, &prev, 1);
            if (err) return err;
            if (prev == '\n' || prev == '\r') break;
        }
        int err = wrap_line(begin, limit - base, &stop);
        if (!err && draw) err = draw_line(font, begin, stop, y);
        if (err) return err;
        if (stop < limit - base && text[stop] == '\r') ++stop;
        if (stop < limit - base && text[stop] == '\n') ++stop;
        pos = base + stop;    /* 将下一行窗口内偏移换算为源文件绝对偏移。 */
    }
    *end = pos;    /* 返回下一页起始位置，或等于文件大小表示末页。 */
    return pos > start ? 0 : -EINVAL;    /* 未消费任何字节时判失败，避免翻页无进展。 */
}
