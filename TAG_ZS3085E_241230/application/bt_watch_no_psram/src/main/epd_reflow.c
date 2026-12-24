/* TXT 与 EPUB 重排共用阅读状态和两个点阵缓存槽，由 EPD worker 独占。 */
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include <sys/crc.h>
#include <sys/printk.h>
#include "epd_reflow.h"
#include "epd_epub.h"
#include "epd_shelf.h"
#include "epd_txt_page.h"

#include "reader_utf8/reader_utf8.h"

#define FIXTURES "/NOR:/EPD8/"    /* 资源测试和当前 TXT 书目优先使用的 NOR 目录。 */
static const char *base;    /* 当前书的字体、目录缓存和进度记录所在目录。 */
#define NO_MARK UINT32_MAX    /* 书签未设置时使用的偏移哨兵。 */
#define MAX_CHAPTERS 128    /* 目录索引允许保存的最大章节数。 */
#define PAGE_HISTORY 128    /* 最多记住 128 个排版页边界。 */
#define CRC_OF(obj) crc32_ieee((const uint8_t *)&(obj), offsetof(__typeof__(obj), crc))    /* IEEE CRC32 从结构开头覆盖到 crc 字段之前。 */

struct source_key {
    uint32_t id, bytes;    /* id 为稳定书号，bytes 是原文总字节数。 */
    uint8_t sha[32];    /* 32 B SHA-256，用来区分同一书号的不同内容。 */
};
struct position_record {
    uint32_t format, version, sequence;    /* format 标识 TXT1，version 为布局版本，sequence 用于恢复时选择新槽。 */
    struct source_key source;    /* 绑定正文的书号、长度及散列。 */
    uint32_t anchor, mark, size, crc;    /* anchor 是阅读锚点，mark 是书签偏移，size 是字号像素数，crc 验证记录完整性。 */
};
struct chapter_index {
    uint32_t version;    /* 1 为有效版本，0 表示待重新加载或扫描。 */
    struct source_key source;    /* 目录索引绑定源文身份。 */
    uint32_t count, offsets[MAX_CHAPTERS], crc;    /* count 是章节数，offsets 保存各章字节起点，crc 检测磁盘内容损坏。 */
};
struct page {
    uint32_t start, end, size;
};
struct cached_page {
    struct page page;    /* 保存与点阵对应的页首、页尾和字号。 */
    uint8_t frame[sizeof(epd_txt_frame)];    /* 该槽独占保存一帧有效区线序点阵。 */
};
static struct cached_page cache[2];    /* 两个槽保存最近绘制的正文页，worker 独占访问。 */
static struct page history[PAGE_HISTORY], shown, candidate;    /* history 记页边界，shown 是已显示页，candidate 是待刷页。 */
static unsigned victim, history_next;    /* victim 指向下一替换槽，history_next 循环写入页边界。 */
static struct epd_reader_status source;    /* source 保存已选书目身份、路径及原文字节数。 */
static struct position_record position;    /* position 是当前阅读锚点、字号和书签记录。 */
static struct chapter_index chapters;    /* chapters 保存与源文绑定的章节起点，不随字号变化。 */
static uint32_t pending_anchor;    /* 候选帧成功后要发布的字节锚点。 */
#define HIT_LIMIT 16    /* 搜索只保留前 16 个命中偏移。 */
static uint32_t offsets[HIT_LIMIT], hit_count, page_hits, page_peak;    /* offsets 为命中偏移表，hit_count 为可跳转个数，page_hits 和 page_peak 记录帧缓存诊断。 */
static int active_slot;    /* 当前进度槽，-1 表示没有有效磁盘记录。 */
static bool active, dirty;    /* active 表示正文已提交，dirty 表示阅读进度待写盘。 */

bool flow_active(void) { return active || epub_active(); }

/**
 * @brief        关闭已打开的临时文件并保留首错。
 * @param   f    [输入输出] 已初始化文件对象，可尚未打开。
 * @param   err  [输入] 已有操作错误或 0。
 * @retval       原错误或关闭结果。
 */
static int finish(struct fs_file_t *f, int err)
{
    /* 关闭可选句柄。文件打开失败时 mp 为空；读写首错优先于关闭错误。 */
    /* 尚无挂载引用时无需释放，保留传入结果。 */
    if(!f->mp)
    {
        return err;
    }

    int close_err = fs_close(f);     /* close_err 记录文件系统的关闭结果。 */
    return err ? err : close_err;    /* 优先向调用者保留读写或排版首错。 */
}

static void data_path(char path[32], const char *extension)
{
#ifdef CONFIG_EPD_W52_READER
    const char *dir = EPD_READER_DIR;
#else
    const char *dir = base;
#endif
    snprintk(path, 32, "%s%08X.%s", dir, (unsigned)source.id, extension);
}

int flow_read_record(const char *path, void *data, size_t size)
{
    struct fs_file_t f;
    fs_file_t_init(&f);
    int err = fs_open(&f, path, FS_O_READ);
    if (err) return err;
    int n = fs_read(&f, data, size);
    if (n == size) {
        uint8_t extra;    /* extra 只用于检查无附加尾部。 */
        n = fs_read(&f, &extra, 1);    /* 正常记录在此读到 EOF。 */
        return finish(&f, n > 0 ? -EBADMSG : n);    /* 多余内容标记损坏，0 或负值由关闭辅助函数合并。 */
    }
    return finish(&f, n < 0 ? n : -EBADMSG);    /* 负值是 I/O 错误，其他未读够的结果标记损坏。 */
}

int flow_write_record(const char *path, const void *data, size_t size)
{
    struct fs_file_t f;
    fs_file_t_init(&f);
    int err = fs_open(&f, path, FS_O_CREATE | FS_O_WRITE);
    if (err) return err;
    int n = fs_write(&f, data, size);
    if (n != size) err = n < 0 ? n : -EIO;
    if (!err) err = fs_truncate(&f, size);
    if (!err) err = fs_sync(&f);
    return finish(&f, err);
}

static int read_record(const char *ext, void *data, size_t size)
{
    char path[32];
    data_path(path, ext);
    return flow_read_record(path, data, size);
}

static int write_record(const char *ext, const void *data, size_t size)
{
    char path[32];
    data_path(path, ext);
    return flow_write_record(path, data, size);
}

/**
 * @brief        将当前正文身份写入持久记录。
 * @param   key  [输出] 非空，接收书号、长度和散列。
 * @retval       无
 */
static void set_key(struct source_key *key)
{
    /* 从当前书单提取用于匹配磁盘记录的身份键。 */
    key->id    = source.id;                               /* 保存稳定书号。 */
    key->bytes = source.pages;                            /* 保存源文总字节数，TXT 使用 source.pages 存储。 */
    memcpy(key->sha, source.digest, sizeof(key->sha));    /* 保存 32 字节内容指纹。 */
}

/**
 * @brief        判断磁盘记录是否属于当前原文。
 * @param   key  [输入] 非空，持久记录中的身份。
 * @retval       true 三项全部匹配，false 需重建或回退。
 */
static bool current_key(const struct source_key *key)
{
    /* 校验书号、字节数和 32 B SHA 三项一致，防止旧书的偏移被用于已替换内容。 */
    return key->id == source.id && key->bytes == source.pages &&
           !memcmp(key->sha, source.digest, sizeof(key->sha));
}

/**
 * @brief      判断候选进度是否可恢复。
 * @param   r  [输入] 非空，已完整读出的记录。
 * @retval     true 格式、身份、偏移、字号与 CRC 都有效。
 */
static bool valid_record(const struct position_record *r)
{
    /* 依次校验 TXT1 魔数、版本、源文身份、锚点、书签、字号和记录 CRC；失败时恢复层忽略该候选。 */
    return r->format == 0x31545854 && r->version == 1 && current_key(&r->source) &&
           r->anchor < source.pages && (r->mark == NO_MARK || r->mark < source.pages) &&
           (r->size == 24 || r->size == 32) && r->crc == CRC_OF(*r);
}

/**
 * @brief   恢复当前正文的持久锚点和书签。
 * @param   无
 * @retval  0 已完成加载或采用默认值，负值为硬读盘错误。
 */
static int restore(void)
{
    /* 装载同一源文的有效双槽记录；损坏槽允许回退，硬错误向上传递以避免盲写。 */
    active_slot = -1;                                                                                 /* 初始无可恢复槽位。 */
    memset(&position, 0, sizeof(position));                                                           /* 清零整个记录，锚点与序列都从 0 起步。 */
    position.format  = 0x31545854;                                                                    /* 设置 ATS 小端 TXT1 魔数。 */
    position.version = 1;                                                                             /* 使用当前持久记录版本。 */
    position.mark    = NO_MARK;                                                                       /* 默认未设置书签。 */
    position.size    = 32;                                                                            /* 无恢复记录时用 32 像素字号。 */
    set_key(&position.source);                                                                        /* 将默认记录绑定当前正文文件。 */
    for(int i = 0; i < 2; ++i)                                                                        /* 双槽独立读取和校验。 */
    {
        struct position_record r;                                                                     /* r 是当前槽的独立候选缓冲。 */
        int err = read_record(i ? "B" : "A", &r, sizeof(r));                                          /* 0 对应 A 记录，1 对应 B 记录。 */

        /* 缺失或尺寸损坏可尝试另一侧。 */
        if(err == -ENOENT || err == -EBADMSG)
        {
            continue;
        }

        /* I/O 硬错误上报，禁止依据不完整的槽信息继续。 */
        if(err)
        {
            return err;
        }

        if(valid_record(&r) && (active_slot < 0 || (int32_t)(r.sequence - position.sequence) > 0))    /* 通过内容与 CRC 校验且序列更新时采用该槽。 */
        {
            position    = r;                                                                          /* 保存校验过的正文锚点和字型。 */
            active_slot = i;                                                                          /* 记住槽位，下一次持久化写另一侧。 */
        }
    }

    return 0;
}

static int persist(const struct position_record *value)
{
    struct position_record next = *value, check;    /* next 是准备写入的副本，check 是磁盘回读缓冲。 */
    int target = active_slot == 0 ? 1 : 0;    /* 选择当前有效槽的另一侧，没有有效槽时用 A。 */
    const char *ext = target ? "B" : "A";    /* 把槽号换成文件扩展名。 */
    ++next.sequence;    /* 序列号前进一位，供下次恢复比较。 */
    next.crc = CRC_OF(next);    /* 序列变化后重新计算整个记录前缀的 CRC32。 */
    int err = write_record(ext, &next, sizeof(next));    /* 写入非活动槽，保留先前有效副本。 */
    if (!err) err = read_record(ext, &check, sizeof(check));
    if (!err && (!valid_record(&check) || memcmp(&next, &check, sizeof(next)))) err = -EIO;
    if (!err) {
        position = next;
        active_slot = target;
        dirty = false;
        printk("Flow saved slot=%s seq=%u id=%u anchor=%u mark=%u px=%u\n",
               ext, next.sequence, source.id, next.anchor, next.mark, next.size);
    }
    return err;    /* 保留未通过阶段的错误，调用者可重试保存。 */
}

unsigned flow_size(void) { return epub_active() ? epub_size() : position.size; }

int flow_save(void)
{
    if (epub_active()) return epub_save();
    return active && dirty ? persist(&position) : 0;    /* 仅活动且已修改的会话写持久槽。 */
}

int flow_close(void)
{
    int err = flow_save();    /* 关闭前先保存未落盘的进度。 */
    if (!err) {
        epub_close();
        active = false;
        hit_count = 0;
        cache[0].page.size = cache[1].page.size = 0;    /* 两张正文缓存都标为无效。 */
        flow_glyph_clear();    /* 作废加载字体的字模槽。 */
    }
    return err;    /* 保存结果交给 worker 决定是否关闭会话。 */
}

static bool valid_index(void)
{
    if (chapters.version != 1 || !current_key(&chapters.source) ||
        chapters.count > MAX_CHAPTERS || chapters.crc != CRC_OF(chapters)) return false;
    for (unsigned i = 0; i < chapters.count; ++i)
        if (chapters.offsets[i] >= source.pages ||
            (i && chapters.offsets[i] <= chapters.offsets[i-1])) return false;
    return true;    /* 磁盘目录符合当前书和索引格式。 */
}

/* Chapters start with "# " at a physical line start. Stream the directory on
 * first demand; it is independent of point size and contains source offsets. */
static int ensure_chapters(struct fs_file_t *f)
{
    if (chapters.version == 1) return 0;
    int err = read_record("IDX", &chapters, sizeof(chapters));
    if (!err && valid_index()) return 0;
    memset(&chapters, 0, sizeof(chapters));
    if (err && err != -ENOENT && err != -EBADMSG) return err;
    err = fs_seek(f, 0, FS_SEEK_SET);    /* 从字节 0 开始流式遍历正文。 */
    bool line_start = true, hash = false;    /* line_start 初始为真，hash 暂记上一字节是否为行首井号。 */
    uint8_t block[256];    /* block 暂存至多 256 B 的正文。 */
    for (uint32_t pos = 0; !err && pos < source.pages;) {
        int n = fs_read(f, block, MIN(sizeof(block),source.pages - pos));
        if (n <= 0) return n < 0 ? n : -EIO;
        for (int i = 0; i < n; ++i, ++pos) {
            uint8_t c = block[i];
            if (pos == 0 && n >= 3 && !memcmp(block, "\xef\xbb\xbf", 3)) {
                i += 2; pos += 2;
                continue;
            }
            if (hash && c == ' ') {
                if (chapters.count == MAX_CHAPTERS) return -E2BIG;
                chapters.offsets[chapters.count++] = pos - 1;
            }
            hash = line_start && c == '#';
            line_start = c == '\r' || c == '\n';    /* CR 与 LF 都建立下一字节的行首状态。 */
        }
    }
    if (err) return err;
    chapters.version = 1;    /* 完整扫描后标为当前索引版本。 */
    set_key(&chapters.source);    /* 在索引中写入正文的身份键。 */
    chapters.crc = CRC_OF(chapters);    /* 用相同固定字节范围生成 CRC。 */
    err = write_record("IDX", &chapters, sizeof(chapters));
    if (err) chapters.version = 0;
    return err;    /* 保留写记录结果供调用者决定是否进入目录。 */
}

int flow_chapter_title(unsigned index, unsigned *count, char *title, size_t capacity)
{
    if (epub_active()) return epub_title(false, index, count, title, capacity);
    if (!active || capacity < 2) return -EINVAL;
    struct fs_file_t f;    /* f 是用于读取单条标题的临时正文句柄。 */
    fs_file_t_init(&f);    /* 初始化对象以便统一关闭。 */
    int err = fs_open(&f, source.path, FS_O_READ);    /* 重新以只读方式打开当前源文。 */
    if (!err) err = ensure_chapters(&f);
    if (!err) {
        *count = chapters.count;
        if (index >= chapters.count) err = -ERANGE;
    }
    if (!err) err = fs_seek(&f, chapters.offsets[index], FS_SEEK_SET);
    if (!err) {
        int n = fs_read(&f, title, capacity - 1);
        if (n <= 0) err = n ? n : -EIO;
        else {
            title[n] = 0;    /* 在实读字节后添加 NUL。 */
            title[strcspn(title, "\r\n")] = 0;    /* 将首个 CR/LF 改为 NUL，仅保留标题所在物理行。 */
        }
    }
    return finish(&f, err);    /* 结束读取并合并关闭错误。 */
}

int flow_control(enum epd_request op)
{
    if (epub_active()) return epub_control(op);
    if (!active) return -EBADF;
    if (op == EPD_FLOW_LINKS) return -ENOTSUP;
    if (op == EPD_FLOW_MARK) {
        struct position_record next = position;    /* next 是已提交锚点记录的候选副本。 */
        next.mark = next.anchor;    /* 保存当前正文锚点供回书签使用。 */
        return persist(&next);    /* 写入并回读新记录后才生效。 */
    }
    struct fs_file_t f;    /* f 用于逐条查读标题。 */
    fs_file_t_init(&f);    /* 初始化正文句柄以便收尾。 */
    int err = fs_open(&f, source.path, FS_O_READ);    /* 重新打开当前书并保留原始错误。 */
    if (!err) err = ensure_chapters(&f);
    for (unsigned i = 0; !err && i < chapters.count; ++i) {
        char title[80];
        err = fs_seek(&f, chapters.offsets[i], FS_SEEK_SET);
        if (err) break;
        int n = fs_read(&f, title, sizeof(title)-1);
        if (n <= 0) { err = n < 0 ? n : -EIO; break; }
        title[n] = 0;
        for (int j = 0; j < n; ++j)
            if (title[j] == '\r' || title[j] == '\n') { title[j] = 0; break; }
        printk("Flow chapter=%u offset=%u %s\n", i+1, chapters.offsets[i], title);
    }
    return finish(&f, err);    /* 关闭本次打开的正文，保持首个错误。 */
}

static int load_source(struct fs_file_t *txt)
{
    base = !strncmp(source.path, FIXTURES, sizeof(FIXTURES)-1) ? FIXTURES : "/NOR:/EPD7/";
    int err = fs_open(txt, source.path, FS_O_READ);
    if (!err) err = shelf_verify_bytes(txt, &source, source.pages);
    if (!err) err = restore();
    if (err) return err;
    memset(history, 0, sizeof(history));
    chapters.version = 0;
    cache[0].page.size = cache[1].page.size = 0;
    history_next = victim = 0;
    printk("Flow source=%s id=%u bytes=%u format=TXT position_v=1 seq=%u\n",
           source.path, source.id, source.pages, position.sequence);
    return 0;
}

/**
 * @brief          复用缓存或计算指定 TXT 页。
 * @param   txt    [输入输出] 已打开的正文。
 * @param   font   [输入输出] 已装载 FP32 索引的字库。
 * @param   px     [输入] 字号像素数。
 * @param   start  [输入] 起始字节偏移。
 * @param   draw   [输入] true 填完整线序帧，false 仅计算边界。
 * @param   out    [输出] 非空，接收页区间和字号。
 * @param   hit    [输出] 非空，帧命中时置 true。
 * @retval         0 成功，负值为流式排版错误。
 * @note           阶段 1 按用途找缓存 → 2 在未命中时排版。
 */
static int get_page(struct fs_file_t *txt, struct fs_file_t *font, unsigned px,
                    uint32_t start, bool draw, struct page *out, bool *hit)
{
    /* 阶段 1｜按用途找缓存。画图需恢复完整帧，探测页界只读边界；均按字号和起点匹配。 */
    if(draw)                                                                       /* 实际绘图先查两槽点阵缓存，探测页边界走轻量历史。 */
    {
        for(unsigned i = 0; i < ARRAY_SIZE(cache); ++i)                            /* 遍历固定数量的正文帧槽。 */
        {
            if(cache[i].page.size == px && cache[i].page.start == start)           /* 字号与页首偏移都一致才命中同一帧。 */
            {
                *out = cache[i].page;                                              /* 将已缓存页的元数据复制给调用方。 */
                memcpy(epd_txt_frame, cache[i].frame, sizeof(epd_txt_frame));      /* 将已保存的线序帧复制到面板候选缓冲。 */
                victim = 1 - i;                                                    /* 下一次换入选择另一槽，留下刚命中的一帧。 */
                ++page_hits;                                                       /* 计入点阵命中统计。 */
                *hit = true;                                                       /* 标记本轮复用了点阵，用于查询排版耗时。 */
                return 0;                                                          /* 命中则立即返回，无需读取正文。 */
            }
        }
    }
    else                                                                           /* 只探测页界时可直接取轻量历史项。 */
    {
        for(unsigned i = 0; i < PAGE_HISTORY; ++i)                                 /* 遍历页界环的固定容量。 */
        {
            if(history[i].size == px && history[i].start == start)                 /* 字号与起点都相同时复用结束偏移。 */
            {
                *out = history[i];                                                 /* 返回历史元数据，不动候选帧。 */
                return 0;                                                          /* 页界已获得，结束查找。 */
            }
        }
    }

    /* 阶段 2｜在未命中时排版。成功后保留页界，画图请求还换入一个完整帧；失败不污染缓存。 */
    *out = (struct page){ .start = start, .size = px };                            /* 未命中时先写将要计算的字节起点和字号。 */
    int err = flow_layout(txt, font, px, source.pages, start, draw, &out->end);    /* 读取正文并按 draw 计算页尾或绘制帧。 */

    /* 排版失败时不登记任何页界或缓存。 */
    if(err)
    {
        return err;
    }

    history[history_next++ % PAGE_HISTORY] = *out;                                 /* 将成功的边界追加到循环历史。 */
    if(draw)                                                                       /* 只有成功绘制的完整帧才可写回双槽缓存。 */
    {
        cache[victim].page = *out;                                                 /* 写入被替换槽的页范围和字号。 */
        memcpy(cache[victim].frame, epd_txt_frame, sizeof(epd_txt_frame));         /* 把当前候选点阵复制到该槽独占缓冲。 */
        victim    = 1 - victim;                                                    /* 下一次换入另一槽。 */
        page_peak = MAX(page_peak, (unsigned)(1 + !!cache[victim].page.size));     /* 统计有效帧缓存占用峰值。 */
    }

    return 0;
}

/* Find the canonical page containing the anchor. For prev, probe the byte
 * before the current page, but only publish a decoded page-start offset. */
static int locate(struct fs_file_t *txt, struct fs_file_t *font, unsigned px,
                  uint32_t anchor, uint32_t *start)
{
    for (unsigned i = 0; i < PAGE_HISTORY; ++i) {
        struct page *p = &history[i];
        if (p->size == px && p->start <= anchor && anchor < p->end) {
            *start = p->start;    /* 只返回合法的页首字节位置。 */
            return 0;    /* 已知精确页边界，不用再次排版。 */
        }
    }
    int err = ensure_chapters(txt);    /* 缓存未命中时装载章节跳转点。 */
    if (err) return err;
    uint32_t at = 0;
    for (unsigned i = 0; i < chapters.count && chapters.offsets[i] <= anchor; ++i)
        at = chapters.offsets[i];
    if (at == 3 && chapters.count && chapters.offsets[0] == 3) at = 0;
    while (at < anchor) {
        struct page p;    /* p 接收本轮探测的页首、页尾和字号。 */
        bool hit = false;    /* hit 初始化为 false，探测不用点阵缓存。 */
        err = get_page(txt, font, px, at, false, &p, &hit);    /* 只算边界，不覆盖候选帧。 */
        if (err) return err;
        if (anchor < p.end) break;
        at = p.end;    /* 锚点在本页之后时以页尾作为下一起点。 */
    }
    *start = at;    /* 返回对应页的首字节偏移，锚点可能位于该页内部。 */
    return 0;
}

int flow_prepare(enum epd_request op, unsigned value)
{
    bool opening = op == EPD_FLOW_OPEN || op == EPD_FLOW_RESUME;    /* opening 区分新读/恢复与已打开正文内的动作。 */
    if (opening) {
        struct epd_reader_status selection = {0};
        bool epub;
        int err = shelf_flow_source(value, &selection, &epub);
        if (err) return err;
        if (epub) {
            err = flow_save();
            if (err) return err;
            return epub_prepare(op, value, &selection);
        }
        if (flow_active()) return -EBUSY;
        source = selection;
    } else if (epub_active()) {
        return epub_prepare(op, value, NULL);
    } else if (!active) {
        return -EBADF;
    }
    struct fs_file_t txt, font;    /* txt 和 font 是本轮短生命周期的正文、字库句柄。 */
    fs_file_t_init(&txt);    /* 初始化正文句柄供打开与统一关闭。 */
    fs_file_t_init(&font);    /* 初始化字体句柄，未打开时 cleanup 可以跳过关闭。 */
    int err = opening ? load_source(&txt) : fs_open(&txt, source.path, FS_O_READ);
    unsigned px = op == EPD_FLOW_OPEN ? 32 : position.size;    /* 从头读固定 32 px，恢复和编辑先沿用持久记录。 */
    uint32_t start = 0, anchor = 0;    /* start 为排版页首，anchor 为定位目标，默认都是源文开头。 */
    bool seek_anchor = false, hit = false;    /* seek_anchor 标记需把锚点换算成页首，hit 供报告点阵命中。 */
    uint32_t began = k_uptime_get_32();    /* 开始记录候选页准备耗时。 */
    if (err) goto done;
    switch (op) {
    case EPD_FLOW_OPEN: break;
    case EPD_FLOW_RESUME:
#ifdef CONFIG_EPD_W52_READER
        /* restore() initializes a new book at byte zero with a 32 px font. */
        if (active_slot < 0) break;
#else
        if (active_slot < 0) { err = -ENOENT; goto done; }
#endif
        anchor = position.anchor; seek_anchor = true; break;
    case EPD_FLOW_SIZE:
        px = value; anchor = position.anchor; seek_anchor = true; break;
    case EPD_FLOW_HIT:
        if (!value || value > hit_count) { err = -ERANGE; goto done; }
        anchor = offsets[value-1]; seek_anchor = true; break;
    case EPD_FLOW_BACK:
        if (position.mark == NO_MARK) { err = -ENOENT; goto done; }
        anchor = position.mark; seek_anchor = true; break;
    case EPD_FLOW_NEXT: start = shown.end; break;
    case EPD_FLOW_PREV:
        if (!shown.start) { err = -ERANGE; goto done; }
        anchor = shown.start - 1; seek_anchor = true; break;
    case EPD_FLOW_CHAPTER:
        err = ensure_chapters(&txt);
        if (err) goto done;
        if (!value || value > chapters.count) { err = -ERANGE; goto done; }
        start = chapters.offsets[value-1];
        break;
    default: err = -EINVAL; goto done;
    }
    if (px != 24 && px != 32) { err = -EINVAL; goto done; }
    if (seek_anchor && op != EPD_FLOW_PREV) {
        uint8_t lead;
        err = fs_seek(&txt, anchor, FS_SEEK_SET);
        if (!err) {
            int n = fs_read(&txt, &lead, 1);
            if (n != 1) err = n < 0 ? n : -EIO;
            else if ((lead & 0xc0) == 0x80) err = -EBADMSG;
        }
        if (err) goto done;
    }
    char path[32];    /* path 容纳按字号拼接的字库全路径。 */
    snprintk(path, sizeof(path), "%sF%u.BIN", base, px);    /* 以当前书目录和两个字号之一形成 F24.BIN 或 F32.BIN。 */
    err = flow_font_index(&font, path);    /* 打开字体并构建索引；失败时由结束阶段关闭。 */
    if (!err && seek_anchor) err = locate(&txt, &font, px, anchor, &start);
    if (!err) err = get_page(&txt, &font, px, start, true, &candidate, &hit);
    if (!err) {
        pending_anchor = seek_anchor && op != EPD_FLOW_PREV ? anchor : start;
        printk("Flow layout_ms=%u cache=%s cache_B=%u history_B=%u chapter_B=%u\n",
               k_uptime_get_32()-began, hit ? "hit" : "miss", (unsigned)sizeof(cache),
               (unsigned)sizeof(history), (unsigned)sizeof(chapters));
    }
done:
    err = finish(&font, err);    /* 归还字体句柄并保留最先发生的错误。 */
    return finish(&txt, err);    /* 最后归还源文句柄，worker 据结果决定是否刷新。 */
}

void flow_commit(void)
{
    if (epub_commit()) {
        active = false;
        hit_count = 0;
        return;
    }
    shown = candidate;
    position.anchor = pending_anchor;
    position.size = shown.size;
    dirty = active = true;
    printk("Flow committed id=%u anchor=%u start=%u end=%u px=%u\n",
           source.id, position.anchor, shown.start, shown.end, shown.size);
}

/* A KMP prefix survives a NOR read boundary. Keep the first sixteen offsets
 * and count every match, including overlaps, through EOF. */
#define FIND_WINDOW 256    /* 每次读取 NOR 搜索窗口最大为 256 B。 */
#define TERM_MAX 40    /* 字面或十六进制解码后的词长上限为 40 B。 */
static struct {
    uint8_t block[FIND_WINDOW], term[TERM_MAX], prefix[TERM_MAX];    /* block 为输入窗口，term 是关键词，prefix 保存 KMP 失配回退长度。 */
} search;
static unsigned search_peak, offsets_peak;    /* search_peak 记录扫描暂存峰值，offsets_peak 记录已保存命中数的峰值。 */
extern void epd_fat_file_usage(unsigned *used, unsigned *peak);    /* 查询 FatFs FIL 内存池的当前占用和历史高水位。 */

/**
 * @brief       把单个十六进制字符转换为数值。
 * @param   ch  [输入] 单个字符。
 * @retval      0～15 为十六进制数值，-1 为无效。
 */
static int nibble(char ch)
{
    /* 识别一位十六进制字符，非法字符由 decode_term() 拒绝。 */
    /* ASCII 数字映射到半字节 0～9。 */
    if(ch >= '0' && ch <= '9')
    {
        return ch - '0';
    }

    /* 小写十六进制字母映射到 10～15。 */
    if(ch >= 'a' && ch <= 'f')
    {
        return ch - 'a' + 10;
    }

    /* 大写字母采用相同数值。 */
    if(ch >= 'A' && ch <= 'F')
    {
        return ch - 'A' + 10;
    }

    return -1;    /* 其他字符不构成半字节。 */
}

/**
 * @brief        将命令关键词转为合法 UTF-8 字节串。
 * @param   arg  [输入] NUL 结束的字面串或 hex: 十六进制文本。
 * @retval       正值为字节数，-E2BIG 超过容量，-EINVAL 格式不合法。
 */
static int decode_term(const char *arg)
{
    /* 规范化搜索词。hex: 以两字符表示一字节；写入后逐字符验证 UTF-8 与控制字符限制。 */
    size_t size = strlen(arg);                                           /* size 初始为命令字符串长度，解码后改为字节数。 */
    if(!strncmp(arg, "hex:", 4))                                         /* hex: 前缀表示之后按十六进制解码。 */
    {
        arg += 4;                                                        /* 将输入指针推进到第一个数位。 */
        size -= 4;                                                       /* 从长度中排除四字节前缀。 */

        /* 奇数个数位遗漏半个字节，拒绝输入。 */
        if(size % 2)
        {
            return -EINVAL;
        }

        size /= 2;                                                       /* 两个十六进制数位组成一个搜索字节。 */

        /* 解码结果超限时不写关键词缓冲。 */
        if(size > TERM_MAX)
        {
            return -E2BIG;
        }

        for(unsigned i = 0; i < size; ++i)                               /* 每两个字符生成一个 term 字节。 */
        {
            int hi = nibble(arg[2 * i]), lo = nibble(arg[2 * i + 1]);    /* hi 和 lo 接收高位和低位。 */

            /* 任一数位非法时拒绝整个词。 */
            if(hi < 0 || lo < 0)
            {
                return -EINVAL;
            }

            search.term[i] = hi * 16 + lo;                               /* 组合高低半字节。 */
        }
    }
    else                                                                 /* 无前缀时直接使用字面 UTF-8。 */
    {
        /* 字面串也受 TERM_MAX 字节限制。 */
        if(size > TERM_MAX)
        {
            return -E2BIG;
        }

        memcpy(search.term, arg, size);                                  /* 保存准确字节数，不依赖 term 内部 NUL 终止。 */
    }

    /* 空词不参与 KMP 扫描。 */
    if(!size)
    {
        return -EINVAL;
    }

    for(unsigned i = 0; i < size;)                                       /* 按实际消耗字节数逐个验收码点。 */
    {
        uint32_t cp;                                                     /* cp 接收当前标量值。 */
        size_t n = reader_utf8_next(search.term + i, size - i, &cp);     /* 解码范围严格限制在关键词剩余长度内。 */

        /* 拒绝无进展、低控制码、DEL，或由坏序列产生的 U+FFFD；正常 EF BF BD 允许搜索。 */
        if(!n || cp < 32 || cp == 127 ||
           (cp == 0xfffd && (n != 3 || memcmp(search.term + i, "\xef\xbf\xbd", 3))))
        {
            return -EINVAL;                                              /* 含控制字符、无进展或解码替代值异常时拒绝。 */
        }

        i += n;                                                          /* 消费当前合法标量的完整字节序列。 */
    }

    return size;                                                         /* 返回正的关键词字节数供搜索使用。 */
}

static int find_text(const char *arg, bool interrupt)
{
    hit_count = 0;    /* 清空可用结果，只有完整扫描后才重新发布。 */
    int size = decode_term(arg);    /* size 取得解码后的有效关键词长度。 */
    if (size < 0) return size;
    search.prefix[0] = 0;
    for (int i = 1, matched = 0; i < size; ++i) {
        while (matched && search.term[i] != search.term[matched])
            matched = search.prefix[matched-1];
        if (search.term[i] == search.term[matched]) ++matched;
        search.prefix[i] = matched;    /* 存下该位置的最大有效前缀长度。 */
    }
    struct fs_file_t txt;    /* txt 是本轮流式扫描句柄。 */
    fs_file_t_init(&txt);    /* 初始化句柄以便成功或失败统一回收。 */
    int err = fs_open(&txt, source.path, FS_O_READ);    /* 按当前书路径只读打开；错误会阻止读取循环。 */
    uint32_t pos = 0, total = 0;    /* pos 是已扫描字节位置，total 计所有匹配，含重叠。 */
    unsigned matched = 0;    /* matched 在读取块之间保留前缀长度。 */
    while (!err && pos < source.pages) {
        unsigned want = MIN(source.pages-pos, FIND_WINDOW);
        int n = interrupt && pos >= FIND_WINDOW ? -EIO : fs_read(&txt, search.block, want);
        if (n < 0 || (unsigned)n != want) { err = n < 0 ? n : -EIO; break; }
        search_peak = MAX(search_peak, (unsigned)n + 2*size);
        for (int i = 0; i < n; ++i, ++pos) {
            uint8_t ch = search.block[i];
            while (matched && ch != search.term[matched]) matched = search.prefix[matched-1];
            if (ch == search.term[matched]) ++matched;
            if (matched == size) {
                if (total < HIT_LIMIT) offsets[total] = pos+1-size;
                ++total;
                matched = search.prefix[matched-1];
            }
        }
    }
    err = finish(&txt, err);    /* 关闭正文；失败时也保留扫描错误。 */
    if (!err) {
        hit_count = MIN(total, HIT_LIMIT);
        offsets_peak = MAX(offsets_peak, hit_count);
        for (unsigned i = 0; i < hit_count; ++i)
            printk("Search hit=%u offset=%u\n", i+1, offsets[i]);
    }
    printk("Search scanned=%u total=%u stored=%u window=%u injected=%u err=%d\n",
           pos, total, hit_count, FIND_WINDOW, interrupt, err);
    return err;    /* 返回完整扫描结果；失败时 hit_count 仍为 0。 */
}

/**
 * @brief   输出 NOR 和阅读器缓存的资源统计。
 * @param   无
 * @retval  0 已打印，负值为文件系统容量查询错误。
 */
static int report_resources(void)
{
    /* 查询文件系统可用空间与缓存用量，读取失败时跳过依赖该统计的输出。 */
    struct fs_statvfs st;                                            /* st 接收 NOR 文件系统容量统计。 */
    int err = fs_statvfs("/NOR:", &st);                              /* 查询当前挂载的 NOR 卷。 */

    /* 查询失败时不读 st 字段，向 Shell 报告错误。 */
    if(err)
    {
        return err;
    }

    unsigned used, peak;                                             /* used 和 peak 接收 FatFs 文件对象用量与高水位。 */
    epd_fat_file_usage(&used, &peak);                                /* 同一临界区读取两个 FIL 池统计值。 */
    unsigned pages = !!cache[0].page.size + !!cache[1].page.size;    /* 字号非零代表该正文帧槽当前有效。 */

    /* 从空闲簇数和分配单元字节数计算剩余空间，并打印 FIL 当前/上限/峰值。 */
    printk("NOR free_clusters=%u frsize=%u free_B=%u FIL=%u/%u peak=%u\n",
           (unsigned)st.f_bfree, (unsigned)st.f_frsize, (unsigned)(st.f_bfree * st.f_frsize),
           used, CONFIG_FS_FATFS_NUM_FILES, peak);

    /* 输出已显示页范围、字号与两个点阵槽的统计。 */
    printk("Resource active=%u anchor=%u start=%u end=%u px=%u pages=%u/2 peak=%u hits=%u frame_B=%u\n",
           active, position.anchor, shown.start, shown.end, shown.size, pages, page_peak, page_hits,
           (unsigned)sizeof(struct cached_page));

    /* 输出搜索缓冲峰值、静态容量和结果数。 */
    printk("Search scratch_active_B=0 peak_B=%u limit_B=%u results=%u/%u peak=%u\n",
           search_peak, (unsigned)sizeof(search), hit_count, HIT_LIMIT, offsets_peak);
    flow_glyph_stats();                                              /* 同时输出字库索引和字模缓存诊断。 */
    return 0;
}

static int probe_text(const char *path)
{
    struct fs_dirent info;    /* info 保存故障夹具的目录项大小。 */
    struct fs_file_t txt, font;    /* txt 与 font 分别持有诊断本文和字体。 */
    fs_file_t_init(&txt);    /* 初始化正文文件对象，未打开时统一关闭会跳过。 */
    fs_file_t_init(&font);    /* 初始化字体文件对象。 */
    int err = fs_stat(path, &info);    /* 查询夹具长度供单页探测使用。 */
    if (!err) err = fs_open(&txt, path, FS_O_READ);
    if (!err) err = flow_font_index(&font, FIXTURES "F32.BIN");
    uint32_t end;
    if (!err) err = flow_layout(&txt, &font, 32, info.size, 0, false, &end);
    printk("Fault fixture=%s layout_err=%d\n", path, err);    /* 输出故障夹具路径与排版错误。 */
    err = finish(&font, err);    /* 归还字库，优先保留探测错误。 */
    flow_glyph_clear();    /* 清除诊断字库产生的字模缓存键。 */
    return finish(&txt, err);    /* 归还正文并返回诊断结果。 */
}

static int probe_handles(void)
{
    struct fs_file_t files[CONFIG_FS_FATFS_NUM_FILES+1];
    unsigned held = 0;
    int err = 0;
    while (held < ARRAY_SIZE(files)) {
        fs_file_t_init(&files[held]);
        err = fs_open(&files[held], source.path, FS_O_READ);
        if (err) break;
        ++held;    /* 成功后增加需要清理的句柄计数。 */
    }
    unsigned used, peak;    /* used 与 peak 接收量测时的池占用和峰值。 */
    epd_fat_file_usage(&used, &peak);    /* 在释放前读取池的实际占用。 */
    printk("Fault handles held=%u pool_used=%u peak=%u open_err=%d\n", held, used, peak, err);    /* 输出已取得数量、池用量和预期的打开失败。 */
    while (held) {
        int closed = fs_close(&files[--held]);
        if (closed) err = closed;
    }
    return err;    /* 返回耗尽或关闭失败，便于诊断确认。 */
}

/**
 * @brief   在独占测试路径检查 NOR 空间耗尽和清理。
 * @param   无
 * @retval  -ENOSPC 或底层写错表示空间耗尽，其他负值为前置、清理或复核错误。
 * @note    阶段 1 核对试验前提 → 2 扩大临时文件验证空间不足 → 3 清理并复核。
 */
static int probe_space(void)
{
    /* 阶段 1｜核对试验前提。目标是本轮专用临时文件，已有同名文件时拒绝覆盖。 */
    const char *path = FIXTURES "SPACE.TMP";                   /* path 固定为故障测试目录内的临时文件。 */
    struct fs_dirent info;                                     /* info 用于检查临时目标是否已存在。 */
    struct fs_statvfs before, full, after;                     /* before/full/after 分别记录创建前、填满后和清理后容量。 */
    int err = fs_stat(path, &info);                            /* 检查目标路径，只有明确缺失才允许创建。 */

    /* 已存在则返回 -EEXIST，其他 stat 错误直接上报。 */
    if(err != -ENOENT)
    {
        return err ? err : -EEXIST;
    }

    err = fs_statvfs("/NOR:", &before);                        /* 保存试验之前的 NOR 空闲量。 */

    /* 基准无法读取时停止试验。 */
    if(err)
    {
        return err;
    }

    /* 阶段 2｜扩大临时文件验证空间不足。以空闲容量加一簇构造请求量，记录实际分配和写结果。 */
    struct fs_file_t f;                                        /* f 只持有本轮创建的 SPACE.TMP。 */
    fs_file_t_init(&f);                                        /* 初始化文件对象。 */
    err = fs_open(&f, path, FS_O_CREATE | FS_O_WRITE);         /* 创建测试文件并打开写端。 */

    /* 创建失败时不进入填盘与清理逻辑。 */
    if(err)
    {
        return err;
    }

    unsigned want = (before.f_bfree + 1) * before.f_frsize;    /* 请求比当前可用空间多一个分配单元的字节数。 */
    err = fs_truncate(&f, want);                               /* 尝试扩容，让 FatFs 暴露空间不足或实际分配长度。 */
    int allocated = fs_tell(&f);                               /* 记录截断调用后的文件位置供诊断。 */
    int space_err = fs_statvfs("/NOR:", &full);                /* 获取填盘之后、清理之前的空闲量。 */
    int written = err ? err : fs_write(&f, "X", 1);            /* 截断成功时再尝试写一字节确认无空间。 */

    /* 输出扩容前容量、请求与实际位置、填满后容量以及写出与截断错误。 */
    printk("Fault space before=%u request=%u allocated=%d full_free=%u write=%d truncate=%d\n",
           (unsigned)(before.f_bfree * before.f_frsize), want, allocated,
           space_err ? (unsigned)UINT32_MAX : (unsigned)(full.f_bfree * full.f_frsize), written, err);

    /* 阶段 3｜清理并复核。关闭、删除临时文件，再确认可用空间恢复；清理失败优先上报。 */
    err = finish(&f, space_err);                               /* 归还临时文件句柄，同时保留容量查询错误。 */
    int removed = fs_unlink(path);                             /* 删除本轮测试文件以释放占用簇。 */
    int stat = fs_statvfs("/NOR:", &after);                    /* 再读卷状态确认清理后的可用容量。 */

    /* 输出删除、容量查询及清理后字节数。 */
    printk("Fault cleanup unlink=%d stat=%d after=%u\n", removed, stat,
           stat ? (unsigned)UINT32_MAX : (unsigned)(after.f_bfree * after.f_frsize));

    /* 删除、复查或关文件失败时按顺序报告。 */
    if(removed || stat || err)
    {
        return removed ? removed : stat ? stat
                                        : err;
    }

    /* 复查容量恢复、填满后的空闲簇、文件位置和写入结果；任一指标异常即报告 -EIO。 */
    if(before.f_bfree != after.f_bfree || full.f_bfree || allocated < 0 || written > 0)
    {
        return -EIO;                                           /* 清理后容量不复原或仍能写入时按行为不符上报。 */
    }

    return written < 0 ? written : -ENOSPC;                    /* 预期路径返回底层写错，或综合判定为 -ENOSPC。 */
}

/**
 * @brief             分派 TXT 搜索和资源诊断请求。
 * @param   op        [输入] FIND、STATS 或 FAULT。
 * @param   argument  [输入] 词或夹具名称，STATS 时忽略。
 * @retval            0 成功，-EBADF 无活动正文，-EINVAL 参数无效，其余沿用各诊断结果。
 */
int flow_resource(enum epd_request op, const char *argument)
{
    /* 分派诊断任务。统计可独立运行，搜索和故障夹具需要有活动正文。 */
    /* 资源统计不依赖打开 TXT，直接查询和输出。 */
    if(op == EPD_FLOW_STATS)
    {
        return report_resources();
    }

    /* 文本搜索与故障夹具需要活动会话。 */
    if(!active)
    {
        return -EBADF;
    }

    /* FIND 执行正常流式扫描，不注入读错误。 */
    if(op == EPD_FLOW_FIND)
    {
        return find_text(argument, false);
    }

    /* bad 测不合法的 UTF-8 文本。 */
    if(!strcmp(argument, "bad"))
    {
        return probe_text(FIXTURES "BAD.TXT");
    }

    /* glyph 测正文在字库中缺字。 */
    if(!strcmp(argument, "glyph"))
    {
        return probe_text(FIXTURES "GAP.TXT");
    }

    /* handles 测 FatFs 句柄池用尽和清理。 */
    if(!strcmp(argument, "handles"))
    {
        return probe_handles();
    }

    /* space 测 NOR 容量不足与临时文件回收。 */
    if(!strcmp(argument, "space"))
    {
        return probe_space();
    }

    /* read 复用搜索路径在第二个输入块模拟读盘失败。 */
    if(!strcmp(argument, "read"))
    {
        return find_text("#", true);
    }

    return -EINVAL;    /* 未知测试名称拒绝执行。 */
}
