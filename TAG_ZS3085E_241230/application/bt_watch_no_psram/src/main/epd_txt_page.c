/* SE0390NQZ02 墨水屏的 UTF-8 排版与字模绘制。worker 负责源文、字库和共享点阵的写入时序，面板线序见 epd_se0390nqz02.c。 */
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include <fs/fs.h>
#include <sys/byteorder.h>
#include <sys/printk.h>
#include "epd_txt_page.h"
#include "epd_reflow.h"
#include "reader_utf8/reader_utf8.h"

#define TEXT_PATH "/NOR:/books/PAGE.TXT"      /* 单页文本入口的固定 NOR 文件。 */
#define FONT_PATH "/NOR:/books/FONT32.BIN"    /* 单页模式所用的 32 像素字库路径。 */
#define MAX_TEXT 2048                         /* 文本读取上限 2048 B，缓冲区另留 1 B 检测超长。 */
#define MAX_GLYPHS 4096                       /* FP32 索引在静态内存中最多容纳 4096 项。 */
#define GLYPH_SLOTS 16                        /* 字模数据最多缓存 16 个槽，由 worker 循环换入。 */
#define GLYPH_ROWS 40                         /* 每个字模固定 40 行。 */
#define GLYPH_BYTES (GLYPH_ROWS * 4)          /* 每行 32 位即 4 B，整字模占 160 B。 */
#define LEFT 30                               /* 有效绘制区左边界 30 px。 */
#define RIGHT (540 - LEFT)                    /* 右侧排除同样的 30 px 边距，RIGHT 为开区间。 */
#define LINE_STEP 52                          /* 32 像素模式的行距为 52 px。 */

/* FP32 文件头和索引的多字节量为小端，ATS3085E 直接读取索引量。每个 32×40 字模按行保存，高位在先，1 表示墨点。 */
struct glyph_entry
{
    uint32_t scalar;        /* Unicode 标量值，索引必须严格递增。 */
    uint8_t advance;        /* 字符绘制后笔位前进的像素数，允许 1～32。 */
    uint8_t reserved[3];    /* FP32 索引保留字节，当前不解释。 */
};

BUILD_ASSERT(sizeof(struct glyph_entry) == 8);    /* 保证磁盘记录步长和编译后的结构都为 8 字节。 */

static struct glyph_entry index_table[MAX_GLYPHS];    /* 当前字库的有序索引，加载成功后供二分查找。 */
static unsigned glyph_count;                          /* 有效索引数量，加载中为 0。 */

struct glyph_slot
{
    int index;                    /* 当前字库内的字形索引，是槽命中的键。 */
    uint8_t bits[GLYPH_BYTES];    /* 此槽的原始行序字模，黑点在源字模中记为 1。 */
};

static struct glyph_slot glyphs[GLYPH_SLOTS];                                 /* 字模定长缓存；字体重新加载时作废其中的键。 */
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
uint8_t epd_txt_frame[540 * 100];     /* worker 共享的有效区帧，按 Source 列组织；显示驱动追加白色控制器列。 */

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

/**
 * @brief           查找字体索引中指定 Unicode 标量的位置。
 * @param   scalar  [输入] Unicode 标量值。
 * @retval          非负值为索引号，-ENOENT 表示缺字。
 */
static int glyph_index(uint32_t scalar)
{
    /* 在有序码位表中二分。缺字报告码位，调用方据此拒绝候选页。 */
    unsigned lo = 0, hi = glyph_count;           /* lo 是闭区间下界，hi 是开区间上界，初始覆盖全部索引。 */
    while(lo < hi)                               /* 搜索区间非空时继续二分。 */
    {
        unsigned mid = (lo + hi) / 2;            /* mid 取中间的索引号。 */

        /* 标量值相等时返回该字模的索引。 */
        if(index_table[mid].scalar == scalar)
        {
            return mid;
        }

        /* 当前键偏小则丢弃中间项及其左侧。 */
        if(index_table[mid].scalar < scalar)
        {
            lo = mid + 1;
        }
        else
        {
            hi = mid;                            /* 当前键偏大则缩小右侧范围。 */
        }
    }

    ++missing;                                   /* 缺字计入累计诊断，用于确认字库覆盖。 */
    printk("Glyph missing U+%04x\n", scalar);    /* 输出具体 Unicode 码位，便于补全字库。 */
    return -ENOENT;                              /* 未找到字形时由排版调用方停止生成该页。 */
}

/* 标点禁则取 CrossMux lib/Epub/Epub/CjkBreaks.cpp 的中文子集，授权见 reader_utf8/LICENSE.crossmux（MIT）。 */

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

/**
 * @brief          把指定字节范围画入有效区帧。
 * @param   f      [输入输出] 已装载索引的字库句柄。
 * @param   bytes  [输入] 能读到 end 的 UTF-8 缓冲。
 * @param   begin  [输入] 起始字节偏移。
 * @param   end    [输入] 开区间末尾的字节偏移。
 * @param   y      [输入] 字形顶部的屏幕行，单位像素。
 * @retval         0 画完或到达右边界，负值表示编码、缺字或读盘错误。
 * @note           阶段 1 解码并取字模 → 2 转换点阵线序；这两个步骤按字符重复。
 */
static int draw_span(struct fs_file_t *f, const uint8_t *bytes, size_t begin, size_t end, unsigned y)
{
    /* 阶段 1｜沿屏幕有效行解码文本，读取 advance 并按需填充字模槽；缺字或读短立即返回。 */
    unsigned x = LEFT;                                                                     /* x 从可见区左边距开始，按字形 advance 前进。 */
    while(begin < end && x < RIGHT)                                                        /* 还有未处理文本且 x 未到右边界时绘制下一字符。 */
    {
        uint32_t cp;                                                                       /* cp 接收本轮解码得到的 Unicode 标量。 */
        size_t used = reader_utf8_next(bytes + begin, end - begin, &cp);                   /* used 是解码消耗的字节数，用于从 begin 前移。 */

        /* 解码没有推进时停止，避免在相同字节上循环。 */
        if(!used)
        {
            return -EILSEQ;
        }

        begin += used;                                                                     /* 移动到下一字符起点。 */
        int i = glyph_index(cp);                                                           /* i 是当前标量在字体索引中的位置。 */

        /* 字库缺字时停止绘制并上送错误。 */
        if(i < 0)
        {
            return i;
        }

        unsigned slot = 0;                                                                 /* slot 从第一个有效槽开始查找。 */

        /* 按索引号匹配字模缓存，到有效槽末尾仍未命中则换入。 */
        while(slot < glyph_used && glyphs[slot].index != i)
        {
            ++slot;
        }

        if(slot == glyph_used)                                                             /* 没有命中时从文件加载两个维度的字模点阵。 */
        {
            slot = glyph_victim;                                                           /* 选择下一轮替换槽，缓存未满时它指向下一个空槽。 */
            off_t offset = 8 + glyph_count * sizeof(*index_table) + i * GLYPH_BYTES;       /* 文件偏移由 8 B 头、索引表字节数和字模序号共同确定。 */
            int err = fs_seek(f, offset, FS_SEEK_SET);                                     /* 定位到字模的首字节，失败时不读取。 */

            /* 定位成功后必须读满完整字模。 */
            if(!err)
            {
                err = read_exact(f, glyphs[slot].bits, GLYPH_BYTES);
            }

            /* 字模读取失败时清除缓存索引，避免使用部分覆盖的字模。 */
            if(err)
            {
                flow_glyph_clear();
                return err;
            }

            glyphs[slot].index = i;                                                        /* 完整读出后把该槽绑定到本字形索引。 */
            glyph_victim       = (slot + 1) % GLYPH_SLOTS;                                 /* 循环推进替换槽，最后一槽之后回到 0。 */

            /* 有效槽数未达上限时增加一项。 */
            if(glyph_used < GLYPH_SLOTS)
            {
                ++glyph_used;
            }

            glyph_peak = MAX(glyph_peak, glyph_used);                                      /* 保存历史最大占用，用于字模诊断。 */
        }
        else
        {
            ++glyph_hits;                                                                  /* 已命中缓存时累计命中次数，避免再读 NOR。 */
        }

        /* 阶段 2｜把字模转成面板线序。文件按行且 1 为墨点，帧按列且 0 为黑；只在有效列内写入。 */
        const uint8_t *bits = glyphs[slot].bits;                                           /* bits 指向当前槽中的行序字模，绘制期间由 worker 独占。 */
        for(unsigned row = 0; row < GLYPH_ROWS; ++row)                                     /* 逐行遍历 40 行字模。 */
        {
            unsigned gate = 799 - y - row;                                                 /* FPC 朝下显示的第 y+row 行对应控制器 Gate 799−y−row。 */
            for(unsigned col = 0; col < 32 && x + col < RIGHT; ++col)                      /* 遍历源字模最多 32 列，超过右边距的部分跳过。 */
            {
                if(bits[row * 4 + col / 8] & (0x80 >> (col % 8)))
                {
                    epd_txt_frame[(x + col) * 100 + gate / 8] &= ~(0x80 >> (gate % 8));    /* 将行序字模的黑点转换为列序帧中的低位值 0。 */
                }
            }
        }

        x += index_table[i].advance;                                                       /* 根据索引中的 advance 推进画笔，保留实际字符间距。 */
    }

    return 0;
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
    /* 固定界面只有 0～12 行，超出时避免把字形写到第 800 行之后。 */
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

/**
 * @brief           以字形宽度和标点禁则确定一行的终点。
 * @param   begin   [输入] 行首的窗口字节偏移。
 * @param   length  [输入] 该窗口有效字节数。
 * @param   end     [输出] 非空，接收本行结束偏移。
 * @retval          0 成功，-EILSEQ 编码无效，缺字时返回 -ENOENT。
 */
static int wrap_line(size_t begin, size_t length, size_t *end)
{
    /* 扫描一行字符，在像素上限内记录合法软换行点；编码和字形缺失分别上报。 */
    size_t pos = begin, last_break = begin;                                                       /* pos 为扫描位置，last_break 初始为行首，更新为最近合法断点。 */
    uint32_t previous = 0;                                                                        /* previous 为上一字符，首字符前无相邻字符。 */
    unsigned width = 0;                                                                           /* width 为累计字符前进量，单位像素。 */
    while(pos < length && text[pos] != '\r' && text[pos] != '\n')                                 /* 扫到窗口尾或 CR/LF 时结束本行。 */
    {
        uint32_t cp;                                                                              /* cp 接收当前标量。 */
        size_t n = reader_utf8_next(text + pos, length - pos, &cp);                               /* n 是本字符消耗字节数，用于记录下一个边界。 */

        /* 解码返回 0 或返回 U+FFFD 却未消费真实 EF BF BD 时视为非法输入。 */
        if(!n || (cp == 0xfffd && (n != 3 || memcmp(text + pos, "\xef\xbf\xbd", 3))))
        {
            printk("TXT invalid UTF8 buffer_offset=%u lead=%02x\n", (unsigned)pos, text[pos]);    /* 输出缓冲相对偏移和首字节定位非法编码。 */
            return -EILSEQ;                                                                       /* 终止该页排版，避免把候选结果送屏。 */
        }

        int i = glyph_index(cp);                                                                  /* 取得对应字形的 advance，用于计算宽度。 */

        /* 缺字时返回查找错误，由页调用方停止。 */
        if(i < 0)
        {
            return i;
        }

        /* 行首之后才记录符合标点禁则的断点。 */
        if(pos > begin && break_before(previous, cp))
        {
            last_break = pos;
        }

        width += index_table[i].advance;                                                          /* 把本字符的 advance 加入累计行宽。 */
        if(width > RIGHT - LEFT)                                                                  /* 超过可绘制宽度时立即选择软换行。 */
        {
            /* 有更早的合法断点则退回，否则保留当前字符起点。 */
            if(last_break > begin)
            {
                pos = last_break;
            }
            break;                                                                                /* 停止计算本行。 */
        }

        pos += n;                                                                                 /* 已纳入本行的字符按其完整 UTF-8 字节数推进。 */
        previous = cp;                                                                            /* 记住本字符供下一轮判断断点。 */
    }

    *end = pos;                                                                                   /* 输出本行结束的缓冲偏移，供绘制和下一行复用。 */
    return 0;
}

/**
 * @brief           将整个单页文本缓冲排版成点阵。
 * @param   f       [输入输出] 已加载索引的字库。
 * @param   length  [输入] 文本缓冲内的字节数。
 * @param   lines   [输入输出] 非空，初始为 0，成功画一行就递增。
 * @retval          0 成功；超高、空文本、缺字或读盘失败时返回负值。
 */
static int layout(struct fs_file_t *f, size_t length, unsigned *lines)
{
    /* 绘制单页 TXT；逐行消费源文本并映射到固定屏高，放不下时拒绝整页。 */
    size_t pos = length >= 3 && !memcmp(text, "\xef\xbb\xbf", 3) ? 3 : 0;    /* 跳过文件开头完整的 UTF-8 BOM，其余内容从字节 0 开始。 */
    memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));                      /* 清白整页供后续逐字清位。 */
    while(pos < length)                                                      /* 到文本末尾结束，不强制补空白行。 */
    {
        size_t begin = pos;                                                  /* 保存当前行的开始位置供 draw_line() 使用。 */
        unsigned y = 40 + *lines * LINE_STEP;                                /* 以 40 px 顶边距加固定行距计算线序映射所需的 y。 */

        /* 字模下沿超出 800 px 时整页拒绝，避免写出点阵范围。 */
        if(y + GLYPH_ROWS > 800)
        {
            return -EFBIG;
        }

        int err = wrap_line(begin, length, &pos);                            /* 选出当前行可容纳的字符并更新 pos。 */

        /* 编码、缺字等检查失败时不绘制残页。 */
        if(err)
        {
            return err;
        }

        err = draw_line(f, begin, pos, y);                                   /* 按算好的 [begin,pos) 在该行画字。 */

        /* 字库读取或绘制失败时把错误交给 worker。 */
        if(err)
        {
            return err;
        }

        ++*lines;                                                            /* 记录已经排版的行数，用于纵向布局和 Shell 输出。 */

        /* 吞掉行末 CR，兼容 CRLF 和单 CR。 */
        if(pos < length && text[pos] == '\r')
        {
            ++pos;
        }

        /* 继续吞掉行末 LF，兼容 CRLF 和单 LF。 */
        if(pos < length && text[pos] == '\n')
        {
            ++pos;
        }
    }

    return *lines ? 0 : -EINVAL;                                             /* 至少要产生一行；BOM 后空文本按无效处理。 */
}

/**
 * @brief   读取固定 NOR 文本和字库，生成一页有效区点阵。
 * @param   无
 * @retval  0 成功，-EFBIG 超出单页限制，-EINVAL 文件为空或格式不符，其他负值为读取或绘制失败。
 * @note    阶段 1 读取单页正文 → 2 装载字库并排版。
 */
int epd_txt_render(void)
{
    /* 阶段 1｜读取单页正文。文本必须在 MAX_TEXT 限制内，句柄用完随即关闭；短内容的布局在后一步校验。 */
    struct fs_file_t f;                              /* f 依次用于源文本和字库，两次打开之间关闭并初始化。 */
    fs_file_t_init(&f);                              /* 初始化本次文件对象以满足 fs_open() 要求。 */
    uint32_t start = k_uptime_get_32();              /* 开始计单页文件读出耗时，单位 ms。 */
    int err = fs_open(&f, TEXT_PATH, FS_O_READ);     /* 打开固定单页 TXT，失败时跳过读取。 */
    ssize_t length = 0;                              /* length 在成功读取前为 0，之后保存字节数或负错误。 */
    if(!err)                                         /* 只有文件打开成功才使用文件对象读取文本。 */
    {
        length = fs_read(&f, text, sizeof(text));    /* 请求多读 1 B 以检测超上限输入。 */
        err    = fs_close(&f);                       /* 读完立即关闭文本句柄，保留关闭错误。 */

        /* 读取失败时优先采用读取错误。 */
        if(length < 0)
        {
            err = length;
        }
        else if(length > MAX_TEXT)
        {
            err = -EFBIG;                            /* 多读出第 2049 B 即判定超长。 */
        }
        else if(length == 0)
        {
            err = -EINVAL;                           /* 空文件无法排版，返回 -EINVAL。 */
        }
    }

    /* 打印输入路径、实际读长、耗时与失败码，便于识别超长或读盘失败。 */
    printk("TXT path=%s bytes=%d read_ms=%u err=%d\n", TEXT_PATH, (int)length,
           k_uptime_get_32() - start, err);

    /* 文本未完整准备时不加载字体。 */
    if(err)
    {
        return err;
    }

    /* 阶段 2｜装载字库并排版。失败时释放字库并交由 worker 跳过刷新。 */
    struct fs_dirent info;                           /* info 接收字库文件大小供 FP32 校验。 */
    unsigned lines = 0;                              /* lines 初始为 0，布局成功画完一行后递增。 */
    start = k_uptime_get_32();                       /* 重置起始时间，分开记录字库加载和排版耗时。 */
    err   = fs_stat(FONT_PATH, &info);               /* 从目录项取得字库尺寸；错误时跳过打开。 */
    size_t size = err ? 0 : info.size;               /* stat 成功后才引用 info.size，失败时日志报 0。 */
    fs_file_t_init(&f);                              /* 重置已用于文本文件的句柄对象。 */

    /* 字库路径查询成功后才尝试只读打开。 */
    if(!err)
    {
        err = fs_open(&f, FONT_PATH, FS_O_READ);
    }

    if(!err)                                         /* 文件成功打开后同步载入索引、排版并关闭。 */
    {
        err = load_index(&f, size);                  /* 验证并读取字库索引，失败时不绘制。 */

        /* 索引有效时才把 TXT 画成一帧。 */
        if(!err)
        {
            err = layout(&f, length, &lines);
        }

        int closed = fs_close(&f);                   /* 归还临时字库对象，即使排版失败也须关闭。 */

        /* 原有排版成功时才采用关闭结果。 */
        if(!err)
        {
            err = closed;
        }
    }

    /* 打印字库字节数、已排版行数、第二阶段耗时与错误。 */
    printk("TXT font=%s bytes=%u lines=%u layout_ms=%u err=%d\n", FONT_PATH,
           (unsigned)size, lines, k_uptime_get_32() - start, err);
    return err;                                      /* 将完整生成结果交给 worker，失败帧不会提交。 */
}

/**
 * @brief         打开给定字体并建立其字形索引。
 * @param   f     [输入输出] 已初始化的文件对象，打开成功时由调用方关闭。
 * @param   path  [输入] 非空、以 NUL 结束的字库路径。
 * @retval        0 成功，负值为路径或 FP32 校验失败。
 */
int flow_font_index(struct fs_file_t *f, const char *path)
{
    /* 装载指定外置字体索引。依据 A：load_index()；失败时调用方也要检查已打开的文件对象。 */
    struct fs_dirent info;             /* info 提供校验 FP32 总大小所需的字节数。 */
    int err = fs_stat(path, &info);    /* 字库 stat 失败时停止打开。 */

    /* 目录查询成功后才把字库关联到调用方的文件对象。 */
    if(!err)
    {
        err = fs_open(f, path, FS_O_READ);
    }

    /* 已打开才读取索引；调用方负责关闭已打开的句柄。 */
    if(!err)
    {
        err = load_index(f, info.size);
    }

    return err;                        /* 将文件系统和索引错误原样交回调用方。 */
}

/**
 * @brief           从 TXT 字节锚点计算一页边界，并按需要绘制。
 * @param   txt     [输入输出] 已打开的源文句柄。
 * @param   font    [输入输出] 已打开且索引已加载的字体。
 * @param   size    [输入] 字号 24 或 32 像素。
 * @param   length  [输入] 源文总字节数。
 * @param   start   [输入] 页首的绝对字节偏移。
 * @param   draw    [输入] true 写共享帧，false 仅计算页尾。
 * @param   end     [输出] 非空，接收页尾绝对偏移。
 * @retval          0 成功；-ERANGE 起点越界，-EINVAL 无进展，其余为排版或读盘错误。
 * @note            阶段 1 建立排版窗口和画布 → 2 扫描源文逐行断行 → 3 发布页尾偏移。
 */
int flow_layout(struct fs_file_t *txt, struct fs_file_t *font, unsigned size,
                uint32_t length, uint32_t start, bool draw, uint32_t *end)
{
    /* 阶段 1｜建立排版窗口和画布。txt 与 font 由调用方持有，失败由调用方关闭。 */
    uint32_t pos = start, base = start, limit = start;                        /* pos 是当前绝对偏移，base 和 limit 描述文本窗口的起止，初始窗口为空。 */
    unsigned step = size == 24 ? 40 : LINE_STEP;                              /* 24 px 模式行距 40 px，32 px 模式用 LINE_STEP。 */

    /* 起点到达或超过源文本尾时拒绝生成空页。 */
    if(start >= length)
    {
        return -ERANGE;
    }

    /* 只有实际绘制才清空共享帧，探测页界时保留该帧。 */
    if(draw)
    {
        memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));
    }

    /* 阶段 2｜扫描源文逐行断行。行窗口最大 2048 B，消耗位置始终落在字符边界；章节从物理行首开始。 */
    for(unsigned y = 40; y + GLYPH_ROWS <= 800 && pos < length; y += step)    /* 从顶部 40 px 开始处理可放入字模的行，到源文结尾或页满为止。 */
    {
        if(limit < length && limit - pos < 4 * (RIGHT - LEFT + 2))            /* 文件中还有数据且窗口余量不足以覆盖一行时补充窗口。 */
        {
            base = pos;                                                       /* 让新窗口从当前行起点开始，保持绝对偏移可换算。 */
            unsigned n = MIN((uint32_t)MAX_TEXT, length - pos);               /* n 为本次读取字节数，限制在缓存容量和剩余正文内。 */
            int err = fs_seek(txt, pos, FS_SEEK_SET);                         /* 从源文件起点计算 pos 的绝对定位，失败时停止排版。 */

            /* 游标定位成功后读满 n 字节，否则返回错误。 */
            if(!err)
            {
                err = read_exact(txt, text, n);
            }

            /* 文件出错时停止该候选页，调用方回收文件。 */
            if(err)
            {
                return err;
            }

            limit = base + n;                                                 /* 更新已读窗口的绝对上界。 */
        }

        size_t begin = pos - base, stop = begin;                              /* begin 是行首的窗口内偏移，stop 后续接收行尾。 */

        /* 只在文件第一个窗口识别并跳过完整 BOM。 */
        if(pos == 0 && limit >= 3 && !memcmp(text, "\xef\xbb\xbf", 3))
        {
            begin += 3;
        }

        /* 当前页首之外的“# ”可能是章节标记，需检查前一字节才能区分物理换行与软折行。 */
        if(pos != start && limit - pos >= 2 && text[begin] == '#' && text[begin + 1] == ' ')
        {
            /* 确认标题位于物理行首。排版软断行后的“# ”仍属于当前段落。 */
            uint8_t prev;                                                     /* prev 用于确认 # 前的字节是换行符。 */
            int err = fs_seek(txt, pos - 1, FS_SEEK_SET);                     /* 从当前 # 之前一字节确认实际物理行界。 */

            /* 定位成功才读取上一字节。 */
            if(!err)
            {
                err = read_exact(txt, &prev, 1);
            }

            /* 无法验证章节边界时放弃本页。 */
            if(err)
            {
                return err;
            }

            /* 目标是物理行首的章节时在它之前结束本页。 */
            if(prev == '\n' || prev == '\r')
            {
                break;
            }
        }

        int err = wrap_line(begin, limit - base, &stop);                      /* 按有效缓存上界计算软换行位置。 */

        /* 行界有效且调用者请求画图时写入该行。 */
        if(!err && draw)
        {
            err = draw_line(font, begin, stop, y);
        }

        /* 断行或绘制失败都上报，文件由调用者关闭。 */
        if(err)
        {
            return err;
        }

        /* 消费可见文本之后的 CR。 */
        if(stop < limit - base && text[stop] == '\r')
        {
            ++stop;
        }

        /* 消费可见文本之后的 LF。 */
        if(stop < limit - base && text[stop] == '\n')
        {
            ++stop;
        }

        pos = base + stop;                                                    /* 将下一行窗口内偏移换算为源文件绝对偏移。 */
    }

    /* 阶段 3｜发布页尾偏移。调用方用于下一页且要求偏移严格前进，防止重复生成同一页。 */
    *end = pos;                                                               /* 返回下一页起始位置，或等于文件大小表示末页。 */
    return pos > start ? 0 : -EINVAL;                                         /* 未消费任何字节时判失败，避免翻页无进展。 */
}
