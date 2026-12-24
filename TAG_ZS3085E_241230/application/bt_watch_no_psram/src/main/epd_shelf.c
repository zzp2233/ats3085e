/* 书单解析和进度持久化。EPD worker 独占临时缓冲区。 */
#include "epd_shelf.h"
#include <errno.h>
#include <kernel.h>
#include <string.h>
#include <sys/printk.h>
#include <sys/crc.h>
#include <tinycrypt/sha256.h>

#define BOOK_DIR "/NOR:/books/"    /* BIN 点阵书目与 A/B 进度文件的固定 NOR 目录。 */
#define EPUB_DIR "/NOR:/EPD10/"
#ifdef CONFIG_EPD_W52_READER
#include "epd_native_pdf.h"
#define LIBRARY_DIR EPD_READER_DIR
#else
#define LIBRARY_DIR EPUB_DIR
#endif
#define TXT_DIR "/NOR:/EPD8/"
#define TITLE_BYTES 64    /* 书名的最大 UTF-8 字节数。 */
#define LINE_BYTES 176    /* 书单行缓冲容量，含字符串终止符。 */
#define SNAP_MAGIC 0x31475052u /* RPG1 in little-endian order on ATS */
#define SNAP_VERSION 1    /* 快照结构当前版本号。 */

struct entry {
    uint32_t id, pages;
    bool epub, bitmap;
    char file[13], title[TITLE_BYTES + 1];    /* file 保存 8.3 短文件名，title 保存终止的 UTF-8 书名。 */
    uint8_t digest[32];    /* digest 保存书单给出的 32 字节 SHA-256。 */
};

/* Fixed-width LE words, no pointers. CRC covers every byte before crc. */
struct position {
    uint32_t id, page;    /* id 为稳定书号，page 为保存的 1 基页码；id=0 表示空项。 */
    uint8_t digest[32];    /* 文件内容散列用于识别同书号的旧版本。 */
};
struct snapshot {
    uint32_t magic, version, sequence, recent;    /* magic 和 version 标记格式，sequence 判新旧，recent 记录最近保存书号。 */
    struct position entries[SHELF_LIMIT];    /* 固定容量的进度表，废弃空项用 id=0 识别。 */
    uint32_t crc;    /* CRC32 位于末尾，保护它之前的字段。 */
};
BUILD_ASSERT(sizeof(struct snapshot) == 340);    /* 校验 C 结构与现有 340 B 磁盘布局一致。 */
static const char *const slots[] = {BOOK_DIR "RDPG_A.DAT", BOOK_DIR "RDPG_B.DAT"};
/* Same record layout, separate recent book and slots for the mixed shelf. */
static const char *const pdf_slots[] = {LIBRARY_DIR "PDF_A.DAT", LIBRARY_DIR "PDF_B.DAT"};
static struct entry catalog[SHELF_LIMIT];    /* 逐次加载的书架目录，worker 独占，可在下一次加载时覆盖。 */
static unsigned count;    /* 已通过解析的目录条目数。 */
static const char *txt_dir;    /* TXT 文件目录指向 EPD8 或回退使用的 EPD7。 */
static struct snapshot saved, scratch;    /* saved 保存当前进度表，scratch 接收候选槽或回读校验数据。 */
static int active_slot;    /* 当前可用进度槽下标，-1 表示尚无有效槽。 */
static uint8_t io[512];    /* 供目录流式读取和散列校验复用的 512 B 暂存。 */
static char line[LINE_BYTES];    /* 逐字节组装的单行目录，原地分隔字段。 */

/**
 * @brief          关闭临时文件并合并首个错误。
 * @param   file   [输入输出] 已打开的临时文件。
 * @param   error  [输入] 先前操作的状态码，0 为成功。
 * @retval         先前负值优先，否则返回 fs_close() 的结果。
 */
static int finish(struct fs_file_t *file, int error)
{
    /* 统一归还文件句柄。保留较早的操作错误以定位真正失败步骤。 */
    int close_error = fs_close(file);      /* close_error 单独记下释放句柄的结果。 */
    return error ? error : close_error;    /* 保留原操作错误，原操作成功时才采用关闭结果。 */
}

/**
 * @brief          查询定帧点阵文件的有效页数。
 * @param   path   [输入] 非空且以 NUL 结尾的路径。
 * @param   pages  [输出] 非空，接收总页数。
 * @retval         0 成功，-EINVAL 文件格式无效，其他负值为 stat 错误。
 */
int shelf_pages(const char *path, uint32_t *pages)
{
    /* 校验点阵文件可按固定步长定位；无效目录项不会产生页数。 */
    struct fs_dirent info;                    /* info 接收目录项类型和总字节数。 */
    int err = fs_stat(path, &info);           /* stat 返回 0 时 info 可用，否则保持文件系统错误。 */

    /* 目录项不可读时提前退出。 */
    if(err)
    {
        return err;
    }

    /* 依次拒绝非普通文件、空文件、超过 INT32_MAX 及长度不是单页整数倍。 */
    if(info.type != FS_DIR_ENTRY_FILE || !info.size || info.size > INT32_MAX ||
       info.size % SHELF_PAGE_BYTES)
    {
        return -EINVAL;                       /* 格式不满足整页存储约定时拒绝打开。 */
    }

    *pages = info.size / SHELF_PAGE_BYTES;    /* 按定长 54,000 B 换算有效页数。 */
    return 0;
}

/**
 * @brief      确认标题可用作 UTF-8 书架名。
 * @param   p  [输入] 以 NUL 结束的 UTF-8 字节串。
 * @retval     true 符合标题限制，false 拒绝该行。
 */
static bool title_valid(const unsigned char *p)
{
    /* 校验标题长度及其 UTF-8 结构，禁止控制字符进入界面文案。 */
    size_t n = strlen((const char *)p);                         /* n 为 UTF-8 标题字节数，终止符不计入。 */

    /* 空标题或超过容量时拒绝该书单行。 */
    if(!n || n > TITLE_BYTES)
    {
        return false;
    }

    while(*p)                                                   /* 尚未到 NUL 终止符时解析下一个编码单元。 */
    {
        unsigned c = *p++;                                      /* c 保存本字符首字节，并前移暂存指针。 */
        if(c < 0x80)                                            /* ASCII 字符只占 1 B，无需读续字节。 */
        {
            /* ASCII 控制字符和 DEL 不允许进入标题。 */
            if(c < 32 || c == 127)
            {
                return false;
            }

            continue;                                           /* 单字节已检查完，继续下一个字符。 */
        }

        /* C2～F4 以外的多字节首字节非法。 */
        if(c < 0xc2 || c > 0xf4)
        {
            return false;
        }

        /* 排除 E0 的过长三字节、ED 的代理区、F0 的过长四字节以及 F4 中超过 U+10FFFF 的码点。 */
        if((c == 0xe0 && *p < 0xa0) || (c == 0xed && *p >= 0xa0) ||
           (c == 0xf0 && *p < 0x90) || (c == 0xf4 && *p >= 0x90))
        {
            return false;
        }

        unsigned remain = c < 0xe0 ? 1 : (c < 0xf0 ? 2 : 3);    /* remain 是首字节对应的 1～3 个续字节。 */
        while(remain--)                                         /* 逐个校验本字符剩余字节。 */
        {
            /* 续字节必须以二进制 10 开头，含遇到 NUL 的截断情形。 */
            if((*p & 0xc0) != 0x80)
            {
                return false;
            }

            ++p;                                                /* 确认后推进到下一字节。 */
        }
    }

    return true;                                                /* 全部字节满足标题限制。 */
}

/**
 * @brief        校验短文件名及书型后缀。
 * @param   s    [输入] NUL 结束的文件名。
 * @param   ext  [输入] 含点号的四字节后缀。
 * @retval       true 合法，false 拒绝该条。
 */
static bool filename_valid(const char *s, const char *ext)
{
    /* 检查 DOS 8.3 书名约定，避免目录字段被解释成嵌套文件路径。 */
    size_t n = strlen(s);                /* n 包含点号和三字节扩展名。 */

    /* 长度须覆盖 1～8 字节主名和 4 字节后缀，后缀需与书型一致。 */
    if(n < 5 || n > 12 || strcmp(s + n - 4, ext))
    {
        return false;
    }

    for(size_t i = 0; i < n - 4; i++)    /* 只遍历后缀之前的短文件名。 */
    {
        char c = s[i];                   /* c 保存主名当前字节。 */

        /* 主名只接受大写 ASCII、十进制数字和下划线。 */
        if(!(c >= 'A' && c <= 'Z') && !(c >= '0' && c <= '9') && c != '_')
        {
            return false;
        }
    }

    return true;                         /* 主名和后缀均已通过。 */
}

/**
 * @brief      将十六进制数字转换为数值。
 * @param   c  [输入] 单个 ASCII 字符。
 * @retval     0～15 为有效半字节，-1 为非法字符。
 */
static int hex_digit(char c)
{
    /* 将 0–9、a–f、A–F 解码为半字节，其他字节由调用方拒绝。 */
    /* 数字字符直接映射到 0～9。 */
    if(c >= '0' && c <= '9')
    {
        return c - '0';
    }

    /* 小写十六进制字母映射到 10～15。 */
    if(c >= 'a' && c <= 'f')
    {
        return 10 + c - 'a';
    }

    /* 大写十六进制字母也映射到 10～15。 */
    if(c >= 'A' && c <= 'F')
    {
        return 10 + c - 'A';
    }

    return -1;    /* 其他字节向目录解析报告无效。 */
}

static int add_entry(char *s, bool txt)
{
    char *fields[5] = {s};
    for (int i = 1; i < 5; i++) {
        char *end = strchr(fields[i-1], '|');
        if (!end) return -EINVAL;
        *end = 0;
        fields[i] = end + 1;    /* 下一字段从原分隔符后一字节开始。 */
    }
    uint32_t id = 0;    /* id 从 0 累加解析为无符号 32 位书号。 */
    for (; *s; ++s) {
        if (*s < '0' || *s > '9') return -EINVAL;
        unsigned digit = *s - '0';
        if (id > (UINT32_MAX - digit) / 10) return -ERANGE;
        id = 10 * id + digit;
    }
    /* Mixed catalog BIN rows append a frame count to the five legacy fields.
     * The short name is relative to the NOR root, so no sample is duplicated. */
    bool pdf = false;
#ifdef CONFIG_EPD_W52_READER
    pdf = txt && !strcmp(fields[1], "PDF");
#endif
    /* Fixed-page rows share navigation and persistence, not the file format. */
    bool bitmap = pdf || (txt && !strcmp(fields[1], "BIN"));
    uint32_t frames = 0;
    if (bitmap) {
        char *p = strchr(fields[4], '|');
        if (!p) return -EINVAL;
        *p++ = 0;
        for (; *p; ++p) {
            if (*p < '0' || *p > '9' || frames > INT32_MAX / SHELF_PAGE_BYTES)
                return -EINVAL;
            frames = frames * 10 + (*p - '0');
        }
        if (!frames || frames > INT32_MAX / SHELF_PAGE_BYTES) return -EINVAL;
    }
    bool epub = txt && !strcmp(fields[1], "EPUB");
    const char *dir = epub ? EPUB_DIR : txt ? txt_dir : BOOK_DIR;
    if (!id || strcmp(fields[1], epub ? "EPUB" : txt && !bitmap ? "TXT" : pdf ? "PDF" : "BIN") ||
        !title_valid((unsigned char *)fields[2]) ||
        !filename_valid(fields[3], epub ? ".EPB" : txt && !bitmap ? ".TXT" : pdf ? ".PDF" : ".BIN") ||
        strlen(fields[4]) != 64) return -EINVAL;
    for (unsigned i = 0; i < count; ++i)
        if (catalog[i].id == id) return -EEXIST;
    if (count >= SHELF_LIMIT) return -ENOSPC;
    struct entry *e = &catalog[count];
    for (unsigned i = 0; i < 32; i++) {
        int hi = hex_digit(fields[4][2*i]), lo = hex_digit(fields[4][2*i+1]);
        if (hi < 0 || lo < 0) return -EINVAL;
        e->digest[i] = hi * 16 + lo;
    }
#ifdef CONFIG_EPD_W52_READER
    if (pdf && !epd_pdf_profile_matches(fields[3], e->digest, frames)) return -ENOTSUP;
#endif
    strcpy(e->file, fields[3]);    /* 保存已验证的短文件名。 */
    strcpy(e->title, fields[2]);    /* 保存已验证的 UTF-8 标题。 */
    e->id = id;    /* 登记从目录解析出的稳定书号。 */
    char path[sizeof(BOOK_DIR) + 12];    /* path 容纳目录前缀、短文件名和 NUL。 */
    e->epub = epub;
    e->bitmap = bitmap;
    strcpy(path, dir);
    strcat(path, e->file);
    int err;
    if (bitmap) {
        /* Validate on selection. A rejected entry must leave the shelf visible. */
        e->pages = frames;
        err = 0;
    } else if (txt) {
        struct fs_dirent info;
        err = fs_stat(path, &info);
        if (!err && (info.type != FS_DIR_ENTRY_FILE || !info.size || info.size > INT32_MAX))
            err = -EINVAL;
        if (!err) e->pages = info.size; /* TXT catalog unit is source bytes. */
    } else {
        err = shelf_pages(path, &e->pages);
    }
    if (!err) ++count;
    return err;    /* 返回本行结果，调用方记录坏行并继续扫描。 */
}

static int read_catalog(bool txt)
{
    struct fs_file_t file;    /* file 为本次只读目录句柄。 */
    fs_file_t_init(&file);    /* 初始化文件结构以便打开与失败回退。 */
    count = 0;    /* 每次读取从空目录开始，避免保留旧条目。 */
    int err = fs_open(&file, txt ? LIBRARY_DIR "BOOKS.TXT" : BOOK_DIR "books.txt", FS_O_READ);
    txt_dir = TXT_DIR;
#ifndef CONFIG_EPD_W52_READER
    if (txt && err == -ENOENT) err = fs_open(&file, TXT_DIR "BOOKS.TXT", FS_O_READ);
    if (txt && err == -ENOENT) {
        txt_dir = "/NOR:/EPD7/";
        err = fs_open(&file, "/NOR:/EPD7/BOOKS.TXT", FS_O_READ);
    }
#endif
    if (err) return err;
    size_t len = 0;    /* len 为当前已缓存的非换行字节数，初始为零。 */
    unsigned row = 1;    /* row 是日志所用的物理行号，从 1 起。 */
    bool invalid = false;    /* invalid 记录本行出现 NUL 或过长，等待行末丢弃。 */
    for (;;) {
        int n = fs_read(&file, io, sizeof(io));
        if (n < 0) { err = n; break; }
        for (int i = 0; i < n || (!n && i == 0); i++) {
            char c = n ? io[i] : '\n';
            if (c == '\n') {
                if (len && line[len-1] == '\r') --len;
                line[len] = 0;
                int problem = invalid ? -EINVAL : (len ? add_entry(line, txt) : 0);
                if (problem) printk("Shelf skip line=%u err=%d\n", row, problem);
                ++row;
                len = 0;
                invalid = false;
            } else if (!c || len == sizeof(line)-1) {
                invalid = true;
            } else {
                line[len++] = c;    /* 合法字节并入缓冲并推进写位置。 */
            }
        }
        if (!n) break;
    }
    return finish(&file, err);    /* 归还目录句柄，保留读盘或关文件的首错。 */
}

/**
 * @brief      计算固定进度快照的 CRC32。
 * @param   s  [输入] 非空，待校验快照。
 * @retval     crc 字段之前所有字节的 IEEE CRC32。
 */
static uint32_t checksum(const struct snapshot *s)
{
    /* 计算快照前缀校验值，读回时用同一字节范围检测损坏。 */
    return crc32_ieee((const uint8_t *)s, offsetof(struct snapshot, crc));    /* 从结构起点到 crc 字段之前计算 CRC32，crc 自身排除。 */
}

static int read_slot(const char *slot, struct snapshot *dst)
{
    struct fs_file_t file;    /* file 仅在本次进度槽校验期间打开。 */
    fs_file_t_init(&file);    /* 初始化句柄供只读打开。 */
    int err = fs_open(&file, slot, FS_O_READ);
    if (err) return err;
    int n = fs_read(&file, dst, sizeof(*dst));
    if (n == sizeof(*dst)) {
        uint8_t extra;
        n = fs_read(&file, &extra, 1);
        if (n > 0) n = -EBADMSG;
    } else if (n >= 0) n = -EBADMSG;
    err = finish(&file, n);
    if (err) return err;
    if (dst->magic != SNAP_MAGIC || dst->version != SNAP_VERSION ||
        dst->crc != checksum(dst)) return -EBADMSG;
    return 0;
}

/* Reload at every operation that needs the durable table. A hard I/O error is
 * distinct from a missing or demonstrably corrupt slot: do not overwrite it. */
static int load_progress(const char *const paths[])
{
    active_slot = -1;    /* 尚未确定可用槽时用 -1。 */
    memset(&saved, 0, sizeof(saved));    /* 从空进度表开始，避免读取失败后沿用旧数据。 */
    for (int i = 0; i < 2; ++i) {
        int err = read_slot(paths[i], &scratch);
        if (err == -ENOENT) continue;
        if (err == -EBADMSG) { printk("Shelf corrupt slot=%c\n", 'A'+i); continue; }
        if (err) return err;
        if (active_slot < 0 || (int32_t)(scratch.sequence - saved.sequence) > 0) {
            saved = scratch;
            active_slot = i;    /* 保留对应槽位，保存时写另一侧。 */
        }
    }
    return 0;
}

static struct position *lookup(struct snapshot *s, uint32_t id)
{
    for (unsigned i = 0; i < SHELF_LIMIT; ++i)
        if (s->entries[i].id == id) return &s->entries[i];
    return NULL;    /* 表中找不到对应记录。 */
}

/**
 * @brief      根据源文件版本取得可恢复的 BIN 页码。
 * @param   e  [输入] 当前书目。
 * @retval     有效的 1 基页码，或 0 表示从头开始。
 */
static uint32_t saved_page(const struct entry *e)
{
    /* 绑定保存页与当前文件版本；版本不一致或页码越界则从第一页开始。 */
    struct position *p = lookup(&saved, e->id);                                              /* p 指向相同稳定书号的已读进度项。 */

    /* 未找到进度时用 0 表示应从第一页开始。 */
    if(!p)
    {
        return 0;
    }

    if(memcmp(p->digest, e->digest, 32))                                                     /* 散列变化时旧页和当前点阵版本不匹配。 */
    {
        printk("Shelf id=%u version changed; start page 1\n", e->id);                        /* 记录被替换的书号及回退行为。 */
        return 0;                                                                            /* 以无可恢复页返回。 */
    }

    if(!p->page || p->page > e->pages)                                                       /* 页码为 0 或大于当前有效页数时拒绝旧位置。 */
    {
        printk("Shelf id=%u saved page=%u out of range; start page 1\n", e->id, p->page);    /* 记录非法页码便于对照重新导入的内容。 */
        return 0;                                                                            /* 以无可恢复页返回。 */
    }

    return p->page;                                                                          /* 返回有效的 1 基保存页。 */
}

static int read_library(void)
{
    int err = read_catalog(false);    /* 加载 BIN 目录作为固定点阵书架。 */
    if (err) return err;
    if (!count) printk("Shelf empty (no usable entries)\n");
    return load_progress(slots);
}

/**
 * @brief            输出 BIN 书架和已保存进度供串口检查。
 * @param   current  [输入] 非空，当前阅读状态。
 * @retval           0 已输出，负值为目录或进度 I/O 错误。
 */
int shelf_list(const struct epd_reader_status *current)
{
    /* 装载目录和进度后报告有效书目；读取失败时返回错误，显示中的会话保持原状。 */
    int err = read_library();                   /* 重新读取 BIN 书单和持久记录，非零时不列书。 */

    /* 向 worker 返回刷新目录或进度的错误。 */
    if(err)
    {
        return err;
    }

    for(unsigned i = 0; i < count; ++i)         /* 顺序列出每条合法书目。 */
    {
        const struct entry *e = &catalog[i];    /* e 指向本行所显示的目录项。 */

        /* 输出书单序号与持久页，只有稳定书号和散列都一致时才显示当前会话页码。 */
        printk("Shelf %u id=%u title=%s pages=%u saved=%u displayed=%u\n",
               i + 1, e->id, e->title, e->pages, saved_page(e),
               current->id == e->id && !memcmp(current->digest, e->digest, 32) ? current->page : 0);
    }

    return 0;
}

int shelf_select(unsigned index, bool resume, struct epd_reader_status *next)
{
    int err = read_library();    /* 重新加载书单和双槽进度。 */
    if (err) return err;
    if (resume) {
        index = 0;
        for (unsigned i = 0; i < count; i++)
            if (catalog[i].id == saved.recent) index = i+1;
        if (!index) {
            printk("Shelf recent id=%u missing or never saved\n", saved.recent);    /* 输出缺失记录的书号供诊断。 */
            return -ENOENT;    /* 本次无法定位恢复目标。 */
        }
    }
    if (!index || index > count) return -ERANGE;
    const struct entry *e = &catalog[index-1];
    /* If all history slots are occupied, refuse a new ID before drawing. */
    if (!lookup(&saved,e->id) && !lookup(&saved,0)) return -ENOSPC;
    uint32_t page = saved_page(e);
    next->ui_bitmap = false;
    next->saved_page = page;
    next->page = page ? page : 1;
    next->pages = e->pages;
    next->id = e->id;
    memcpy(next->digest, e->digest, 32);    /* 复制 32 B 散列，供读出文件验证版本。 */
    strcpy(next->path, BOOK_DIR);    /* 从固定 BIN 书目录开始构建路径。 */
    strcat(next->path, e->file);    /* 追加当前条目的短文件名。 */
    return 0;
}

/**
 * @brief          更新界面所需的阅读书单。
 * @param   items  [输出] 非空，接收可用书目数。
 * @retval         0 成功，负值为读取错误。
 */
int shelf_ui_catalog(unsigned *items)
{
    /* 刷新阅读书架列表，调用者仅在成功时使用目录名称和计数。 */
    int err = read_catalog(true);    /* 刷新阅读书单，失败时不报告旧数量。 */
    *items = err ? 0 : count;        /* 成功发布合法条目数，失败置零。 */
    return err;                      /* 将书单打开或读取失败交给 UI 调用方。 */
}

/**
 * @brief          借用当前书单的标题。
 * @param   index  [输入] 0 基条目下标。
 * @retval         有效标题或空字符串。
 */
const char *shelf_ui_title(unsigned index)
{
    /* 按 0 基索引借用当前目录标题，下一次目录加载后内容可能变化。 */
    return index < count ? catalog[index].title : "";    /* 有效下标返回当前目录中的标题指针，越界给空字符串。 */
}

/* Return 0 for a text/EPUB row, 1 for a staged bitmap, negative on error. */
int shelf_ui_select(unsigned index, bool resume, struct epd_reader_status *out)
{
    int err = read_catalog(true);
    if (err) return err;
    if (!index || index > count) return -ERANGE;
    const struct entry *e = &catalog[index - 1];
    if (!e->bitmap) return 0;

    strcpy(out->path, "/NOR:/");
    strcat(out->path, e->file);
    struct fs_dirent info;
    err = fs_stat(out->path, &info);
    if (err) return err;
    bool raw = true;
#ifdef CONFIG_EPD_W52_READER
    raw = strcmp(out->path, EPD_PDF_PATH) != 0;
#endif
    if (info.type != FS_DIR_ENTRY_FILE || (raw && info.size != e->pages * SHELF_PAGE_BYTES)) {
        printk("PDF reject length id=%u bytes=%u expected=%u\n",
               e->id, (unsigned)info.size, e->pages * SHELF_PAGE_BYTES);
        return -EINVAL;
    }
    err = load_progress(pdf_slots);
    if (err) return err;
    if (!lookup(&saved, e->id) && !lookup(&saved, 0)) return -ENOSPC;
    out->saved_page = saved_page(e);
    out->page = resume && out->saved_page ? out->saved_page : 1;
    out->pages = e->pages;
    out->id = e->id;
    out->ui_bitmap = true;
    memcpy(out->digest, e->digest, sizeof(out->digest));
    printk("PDF select id=%u resume=%u saved=%u target=%u\n",
           e->id, resume, out->saved_page, out->page);
    return 1;
}

int shelf_flow_source(unsigned index, struct epd_reader_status *out, bool *epub)
{
    int err = read_catalog(true);
    if (err) return err;
    if (!index || index > count) return -ERANGE;
    const struct entry *e = &catalog[index - 1];
    if (e->bitmap) return -EINVAL;
    out->id = e->id;
    out->pages = e->pages;
    memcpy(out->digest, e->digest, 32);
    *epub = e->epub;
    strcpy(out->path, e->epub ? EPUB_DIR : txt_dir);
    strcat(out->path, e->file);    /* 拼接文件名得到只读排版输入路径。 */
    return 0;
}

/**
 * @brief              校验已打开读源的总长度与 SHA-256。
 * @param   file       [输入输出] 已打开且位于文件首，读完后由调用方关闭或重新定位。
 * @param   next       [输入] 非空，提供预期散列和书号。
 * @param   remaining  [输入] 预期总字节数。
 * @retval             0 一致，-EBADMSG 散列或文件尾不符，-EIO 短读或计算失败，其他负值为 FS 错误。
 */
int shelf_verify_bytes(struct fs_file_t *file, const struct epd_reader_status *next,
                       uint32_t remaining)
{
    /* 以目录声明的长度流式计算文件 SHA-256，最后检查 EOF；短读或不一致时调用者回收文件并拒绝显示。 */
    struct tc_sha256_state_struct sha;                       /* sha 为本次 TinyCrypt 散列计算上下文。 */
    uint8_t digest[32];                                      /* digest 接收 32 字节最终散列。 */
    uint32_t start = k_uptime_get_32();                      /* 开始记录整文件校验耗时，单位 ms。 */

    /* 上下文初始化失败时停止，文件由调用者关闭。 */
    if(!tc_sha256_init(&sha))
    {
        return -EIO;
    }

    while(remaining)                                         /* 读取到声明的总字节数为止。 */
    {
        unsigned len = MIN(remaining, sizeof(io));           /* len 是本批长度，取剩余字节和缓冲容量较小值。 */
        int n = fs_read(file, io, len);                      /* 读取本批到 worker 独占的 SHA 暂存。 */

        /* 必须读满声明长度；短读为 -EIO，原 FS 错误保留。 */
        if(n != len)
        {
            return n < 0 ? n : -EIO;
        }

        /* 将完整一批并入 SHA，上下文失败时终止。 */
        if(!tc_sha256_update(&sha, io, n))
        {
            return -EIO;
        }

        remaining -= n;                                      /* 按实读字节数缩减待校验长度。 */
    }

    int n = fs_read(file, io, 1);                            /* 预期长度读完后再读一字节验证 EOF。 */

    /* EOF 探测 I/O 失败时保留后端错误。 */
    if(n < 0)
    {
        return n;
    }

    /* 完成散列并写到 digest，失败时不比较。 */
    if(!tc_sha256_final(digest, &sha))
    {
        return -EIO;
    }

    bool match = !n && !memcmp(next->digest, digest, 32);    /* 只在确认 EOF 且散列一致时验收。 */

    /* 输出书号和校验毫秒数；文件变动时提示重新导入书目。 */
    printk("Shelf verify id=%u sha_ms=%u %s\n", next->id, k_uptime_get_32() - start,
           match ? "OK" : "SHA mismatch; reimport book");
    return match ? 0 : -EBADMSG;                             /* 非精确 EOF 或散列不一致均视为坏文件，由调用方停止刷新。 */
}

/**
 * @brief         按点阵总页数验证完整 BIN 文件。
 * @param   file  [输入输出] 位于文件首的只读句柄。
 * @param   next  [输入] 非空，提供页数和预期散列。
 * @retval        与 shelf_verify_bytes() 相同。
 */
int shelf_verify(struct fs_file_t *file, const struct epd_reader_status *next)
{
    /* 复用完整文件校验，点阵长度由固定页长决定。 */
    return shelf_verify_bytes(file, next, next->pages * SHELF_PAGE_BYTES);    /* 将 BIN 页数乘以单页字节数，再校验整个文件。 */
}

int shelf_save(struct epd_reader_status *current)
{
    if (!current->dirty) return 0;
    const char *const *paths = current->ui_bitmap ? pdf_slots : slots;
    int err = load_progress(paths);
    if (err) return err;
    struct position *p = lookup(&saved, current->id);
    if (!p) p = lookup(&saved, 0);
    if (!p) return -ENOSPC;
    p->id = current->id;
    p->page = current->page;
    memcpy(p->digest,current->digest,32);
    saved.magic = SNAP_MAGIC;
    saved.version = SNAP_VERSION;    /* 标记当前格式版本。 */
    ++saved.sequence;    /* 将快照序列号加一，重启时选择较新槽。 */
    saved.recent = current->id;    /* 保存最近使用的稳定书号。 */
    saved.crc = checksum(&saved);
    unsigned target = active_slot == 0 ? 1 : 0;    /* 选另一个槽位写入，无有效副本时选 A。 */
    struct fs_file_t file;    /* file 只在写入目标槽期间持有。 */
    fs_file_t_init(&file);    /* 初始化临时文件对象。 */
    err = fs_open(&file,paths[target], FS_O_WRITE | FS_O_CREATE);
    if (err) return err;
    printk("Shelf writing slot=%c seq=%u id=%u page=%u\n",'A'+target,saved.sequence,p->id,p->page);
    int n = fs_write(&file,&saved,sizeof(saved));
    if (n != sizeof(saved)) err = n < 0 ? n : -EIO;
    if (!err) err = fs_truncate(&file,sizeof(saved));
    if (!err) err = fs_sync(&file);
    err = finish(&file,err);
    if (!err) err = read_slot(paths[target],&scratch);
    if (!err && memcmp(&saved,&scratch,sizeof(saved))) err = -EIO;
    if (!err) {
        current->dirty = false;
        current->saved_page = current->page;
        printk("Shelf saved slot=%c seq=%u id=%u page=%u\n",'A'+target,saved.sequence,p->id,p->page);
    }
    return err;    /* 将 I/O 或回读错误交给 worker，未成功时仍可重试。 */
}
