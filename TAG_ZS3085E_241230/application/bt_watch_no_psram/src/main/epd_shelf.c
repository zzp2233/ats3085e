/* 点阵书架、TXT 书目和双槽阅读进度。缓冲由单一 EPD worker 持有，目录加载会覆盖上一次的内存书单。 */
#include "epd_shelf.h"
#include <errno.h>
#include <kernel.h>
#include <string.h>
#include <sys/printk.h>
#include <sys/crc.h>
#include <tinycrypt/sha256.h>

#define BOOK_DIR "/NOR:/books/"    /* BIN 点阵书目与 A/B 进度文件的固定 NOR 目录。 */
#define TITLE_BYTES 64             /* 书名的最大 UTF-8 字节数。 */
#define LINE_BYTES 176             /* 书单行缓冲容量，含字符串终止符。 */
#define SNAP_MAGIC 0x31475052u     /* ATS 小端写盘后字节顺序为 RPG1，标记书架进度格式。 */
#define SNAP_VERSION 1             /* 快照结构当前版本号。 */

struct entry
{
    uint32_t id, pages;                       /* id 为稳定书目号，pages 为 BIN 页数或 TXT 文件字节数。 */
    char file[13], title[TITLE_BYTES + 1];    /* file 保存 8.3 短文件名，title 保存终止的 UTF-8 书名。 */
    uint8_t digest[32];                       /* digest 保存书单给出的 32 字节 SHA-256。 */
};

/* 记录按 ATS 小端写入固定宽度字段，无指针。CRC32 覆盖 crc 字段之前的磁盘内容。 */
struct position
{
    uint32_t id, page;     /* id 为稳定书号，page 为保存的 1 基页码；id=0 表示空项。 */
    uint8_t digest[32];    /* 文件内容散列用于识别同书号的旧版本。 */
};

struct snapshot
{
    uint32_t magic, version, sequence, recent;    /* magic 和 version 标记格式，sequence 判新旧，recent 记录最近保存书号。 */
    struct position entries[SHELF_LIMIT];         /* 固定容量的进度表，废弃空项用 id=0 识别。 */
    uint32_t crc;                                 /* CRC32 位于末尾，保护它之前的字段。 */
};

BUILD_ASSERT(sizeof(struct snapshot) == 340);    /* 校验 C 结构与现有 340 B 磁盘布局一致。 */

static const char *const slots[] = { BOOK_DIR "RDPG_A.DAT", BOOK_DIR "RDPG_B.DAT" };    /* A/B 进度文件的路径，写入时选择当前有效槽的另一侧。 */
static struct entry catalog[SHELF_LIMIT];                                               /* 逐次加载的书架目录，worker 独占，可在下一次加载时覆盖。 */
static unsigned count;                                                                  /* 已通过解析的目录条目数。 */
static const char *txt_dir;                                                             /* TXT 文件目录指向 EPD8 或回退使用的 EPD7。 */
static struct snapshot saved, scratch;                                                  /* saved 保存当前进度表，scratch 接收候选槽或回读校验数据。 */
static int active_slot;                                                                 /* 当前可用进度槽下标，-1 表示尚无有效槽。 */
static uint8_t io[512];                                                                 /* 供目录流式读取和散列校验复用的 512 B 暂存。 */
static char line[LINE_BYTES];                                                           /* 逐字节组装的单行目录，原地分隔字段。 */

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

/**
 * @brief        原地解析目录行，并登记已验证的条目。
 * @param   s    [输入输出] 可写且 NUL 结束的一行。
 * @param   txt  [输入] true 解释为 TXT，false 解释为 BIN。
 * @retval       0 成功，负值表示字段、容量或文件错误。
 * @note         阶段 1 拆分字段并校验格式 → 2 登记候选目录项 → 3 核对源文件。
 */
static int add_entry(char *s, bool txt)
{
    /* 阶段 1｜拆分字段并校验格式。id、类型、标题、文件名和散列必须符合目录行约定，坏行不占槽。 */
    char *fields[5] = { s };                                                           /* fields 缓存五个字段的起始位置，第一项为行首。 */
    for(int i = 1; i < 5; i++)                                                         /* 从第二个字段开始寻找前项分隔符，直到收齐五项。 */
    {
        char *end = strchr(fields[i - 1], '|');                                        /* end 指向上一字段内出现的第一个竖线。 */

        /* 缺分隔符时拒绝整行。 */
        if(!end)
        {
            return -EINVAL;
        }

        *end      = 0;                                                                 /* 把分隔符改为 NUL，实现原地分字段。 */
        fields[i] = end + 1;                                                           /* 下一字段从原分隔符后一字节开始。 */
    }

    uint32_t id = 0;                                                                   /* id 从 0 累加解析为无符号 32 位书号。 */
    for(; *s; ++s)                                                                     /* 遍历已经截断的书号字段。 */
    {
        /* 非十进制字符使该书单行无效。 */
        if(*s < '0' || *s > '9')
        {
            return -EINVAL;
        }

        unsigned digit = *s - '0';                                                     /* digit 为当前十进制数位。 */

        /* 乘 10 和加 digit 前检查溢出。 */
        if(id > (UINT32_MAX - digit) / 10)
        {
            return -ERANGE;
        }

        id = 10 * id + digit;                                                          /* 合入当前数位。 */
    }

    /* 依次检查非零 id、书型、标题 UTF-8、对应后缀以及 64 个十六进制字符的散列；失败返回 -EINVAL。 */
    if(!id || strcmp(fields[1], txt ? "TXT" : "BIN") || !title_valid((unsigned char *)fields[2]) ||
       !filename_valid(fields[3], txt ? ".TXT" : ".BIN") || strlen(fields[4]) != 64)
    {
        return -EINVAL;                                                                /* 任一字段无效时不登记书目。 */
    }

    /* 阶段 2｜登记候选目录项。先检查唯一性和容量，再解析散列；非法散列不会增加 count。 */
    for(unsigned i = 0; i < count; ++i)                                                /* 扫描已登记条目，拒绝重复书号。 */
    {
        /* 相同 id 会混淆持久进度，拒绝本行。 */
        if(catalog[i].id == id)
        {
            return -EEXIST;
        }
    }

    /* 达到目录上限时不写越界，也不占新槽。 */
    if(count >= SHELF_LIMIT)
    {
        return -ENOSPC;
    }

    struct entry *e = &catalog[count];                                                 /* e 指向待填充的下一槽，成功之前 count 不变。 */
    for(unsigned i = 0; i < 32; i++)                                                   /* 两个十六进制字符还原一个散列字节，共 32 B。 */
    {
        int hi = hex_digit(fields[4][2 * i]), lo = hex_digit(fields[4][2 * i + 1]);    /* hi 和 lo 分别是该字节的高、低半字节。 */

        /* 任一半字节无效时放弃候选条目。 */
        if(hi < 0 || lo < 0)
        {
            return -EINVAL;
        }

        e->digest[i] = hi * 16 + lo;                                                   /* 以高位乘 16 加低位得到原始字节。 */
    }

    strcpy(e->file, fields[3]);                                                        /* 保存已验证的短文件名。 */
    strcpy(e->title, fields[2]);                                                       /* 保存已验证的 UTF-8 标题。 */
    e->id = id;                                                                        /* 登记从目录解析出的稳定书号。 */

    /* 阶段 3｜核对源文件。TXT 按字节、BIN 按页，成功才发布目录项。 */
    char path[sizeof(BOOK_DIR) + 12];                                                  /* path 容纳目录前缀、短文件名和 NUL。 */
    strcpy(path, txt ? txt_dir : BOOK_DIR);                                            /* TXT 取本轮目录，BIN 取 BOOK_DIR。 */
    strcat(path, e->file);                                                             /* 拼接短文件名形成 NOR 全路径。 */
    int err;                                                                           /* err 保存下面按书型核对源文件的结果。 */
    if(txt)                                                                            /* TXT 记录源文件字节数，用于流式排版。 */
    {
        struct fs_dirent info;                                                         /* info 接收 TXT 文件目录项。 */
        err = fs_stat(path, &info);                                                    /* 取得源文类型与大小，失败时目录项不用。 */
        if(!err && (info.type != FS_DIR_ENTRY_FILE || !info.size || info.size > INT32_MAX))
        {
            err = -EINVAL;                                                             /* TXT 必须是非空普通文件，长度上限为 INT32_MAX。 */
        }

        /* TXT 的 pages 字段复用为源文件字节数。 */
        if(!err)
        {
            e->pages = info.size;
        }
    }
    else
    {
        err = shelf_pages(path, &e->pages);                                            /* BIN 按 54,000 B 整页验证并记录页数。 */
    }

    /* 只有文件和书单字段都通过才增加有效条目数。 */
    if(!err)
    {
        ++count;
    }

    return err;                                                                        /* 返回本行结果，调用方记录坏行并继续扫描。 */
}

/**
 * @brief        从 NOR 加载 TXT 或 BIN 目录并逐行验证。
 * @param   txt  [输入] true 选择 TXT 并允许目录回退。
 * @retval       0 到达 EOF 并关闭成功，负值为目录打开、读取或关闭失败。
 * @note         阶段 1 打开对应书单 → 2 流式解析目录 → 3 释放书单句柄。
 */
static int read_catalog(bool txt)
{
    /* 阶段 1｜打开对应书单。TXT 优先使用 EPD8，且只有 -ENOENT 时尝试 EPD7。 */
    struct fs_file_t file;                                                                       /* file 为本次只读目录句柄。 */
    fs_file_t_init(&file);                                                                       /* 初始化文件结构以便打开与失败回退。 */
    count = 0;                                                                                   /* 每次读取从空目录开始，避免保留旧条目。 */
    int err = fs_open(&file, txt ? "/NOR:/EPD8/BOOKS.TXT" : BOOK_DIR "books.txt", FS_O_READ);    /* TXT 优先尝试 EPD8，BIN 读取 BOOK_DIR 下的目录。 */
    txt_dir = "/NOR:/EPD8/";                                                                     /* TXT 源文件默认与 EPD8 书单同目录。 */
    if(txt && err == -ENOENT)                                                                    /* 仅 TXT 主目录缺失时回退；其他错误照常上报。 */
    {
        txt_dir = "/NOR:/EPD7/";                                                                 /* 源文件路径随回退书单改用 EPD7。 */
        err     = fs_open(&file, "/NOR:/EPD7/BOOKS.TXT", FS_O_READ);                             /* 尝试打开 EPD7 的 TXT 书单。 */
    }

    /* 两种允许的打开路径都失败时不进入读取。 */
    if(err)
    {
        return err;
    }

    /* 阶段 2｜流式解析目录。坏行跳过，读盘出错保留首错，剩余行不再处理。 */
    size_t len = 0;                                                                              /* len 为当前已缓存的非换行字节数，初始为零。 */
    unsigned row = 1;                                                                            /* row 是日志所用的物理行号，从 1 起。 */
    bool invalid = false;                                                                        /* invalid 记录本行出现 NUL 或过长，等待行末丢弃。 */
    for(;;)                                                                                      /* 按固定大小流式读取直至 EOF 或 I/O 失败。 */
    {
        int n = fs_read(&file, io, sizeof(io));                                                  /* n 为实读字节数，负值为文件系统错误。 */

        /* 读盘失败时记录原错误并转到统一关闭。 */
        if(n < 0)
        {
            err = n;
            break;
        }

        for(int i = 0; i < n || (!n && i == 0); i++)                                             /* 遍历实读字节；EOF 时处理一次虚拟换行以提交未终止行。 */
        {
            char c = n ? io[i] : '\n';                                                           /* 从缓冲取字节；EOF 用换行触发末行处理。 */
            if(c == '\n')                                                                        /* 换行标志一行结束，随后校验并清空行状态。 */
            {
                /* CRLF 时去掉尾部 CR，单 LF 直接处理。 */
                if(len && line[len - 1] == '\r')
                {
                    --len;
                }

                line[len] = 0;                                                                   /* 添加终止符供原地字段解析。 */
                int problem = invalid ? -EINVAL : (len ? add_entry(line, txt) : 0);              /* 已标坏的行返回 -EINVAL，非空行解析，空行略过。 */

                /* 输出坏行和原因，保留同一文件的其余合法记录。 */
                if(problem)
                {
                    printk("Shelf skip line=%u err=%d\n", row, problem);
                }

                ++row;                                                                           /* 行号前进，供下一条诊断使用。 */
                len     = 0;                                                                     /* 清空行长以开始下一行。 */
                invalid = false;                                                                 /* 清除坏行标志，下行重新验证。 */
            }
            else if(!c || len == sizeof(line) - 1)                                               /* 嵌入 NUL 或容量只剩终止符时丢弃本行。 */
            {
                invalid = true;                                                                  /* 错误状态保持到行末，不发布部分字段。 */
            }
            else
            {
                line[len++] = c;                                                                 /* 合法字节并入缓冲并推进写位置。 */
            }
        }

        /* 实际 EOF 已完成最后一行，退出文件循环。 */
        if(!n)
        {
            break;
        }
    }

    /* 阶段 3｜释放书单句柄。已打开的文件在 EOF 和读错两条路径都归还。 */
    return finish(&file, err);                                                                   /* 归还目录句柄，保留读盘或关文件的首错。 */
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

/**
 * @brief         读取并校验一个持久进度槽。
 * @param   slot  [输入] 0 为 A，1 为 B。
 * @param   dst   [输出] 非空，可写一份快照。
 * @retval        0 校验通过，-ENOENT 缺失，-EBADMSG 损坏，其他负值为读盘错误。
 */
static int read_slot(unsigned slot, struct snapshot *dst)
{
    /* 从目标槽读取固定宽度快照，尾部多余或缺字节都视为可识别损坏。 */
    struct fs_file_t file;                               /* file 仅在本次进度槽校验期间打开。 */
    fs_file_t_init(&file);                               /* 初始化句柄供只读打开。 */
    int err = fs_open(&file, slots[slot], FS_O_READ);    /* 按槽号选择磁盘文件。 */

    /* 打开失败时原样返回，调用者区分缺失和硬错误。 */
    if(err)
    {
        return err;
    }

    int n = fs_read(&file, dst, sizeof(*dst));           /* 一次读取完整的固定大小快照。 */
    if(n == sizeof(*dst))                                /* 长度达到结构大小后再读一字节，确认没有多余尾部。 */
    {
        uint8_t extra;                                   /* extra 用于探测记录之后是否还有数据。 */
        n = fs_read(&file, &extra, 1);                   /* n 为额外字节数，0 才是正常 EOF。 */

        /* 发现尾部多余数据时标记记录不合法。 */
        if(n > 0)
        {
            n = -EBADMSG;
        }
    }
    else if(n >= 0)
    {
        n = -EBADMSG;                                    /* 结构长度不足时判损坏，负的读盘错误保留。 */
    }

    err = finish(&file, n);                              /* 校验长度后总是关闭，优先保留读取错误。 */

    /* 读取或关闭失败时不使用快照。 */
    if(err)
    {
        return err;
    }

    /* 依次检查 magic、version 和 crc；非法快照由 load_progress() 跳过。 */
    if(dst->magic != SNAP_MAGIC || dst->version != SNAP_VERSION ||
       dst->crc != checksum(dst))
    {
        return -EBADMSG;                                 /* 魔数、版本或 CRC 不符时按损坏处理。 */
    }

    return 0;
}

/**
 * @brief   取得 A/B 槽中较新的有效阅读进度。
 * @param   无
 * @retval  0 可继续操作，其他负值为真实读盘故障。
 */
static int load_progress(void)
{
    /* 按槽选择有效进度。比较相对序列计数时使用有符号差，读取硬错误直接交给上层。 */
    active_slot = -1;                                                              /* 尚未确定可用槽时用 -1。 */
    memset(&saved, 0, sizeof(saved));                                              /* 从空进度表开始，避免读取失败后沿用旧数据。 */
    for(int i = 0; i < 2; ++i)                                                     /* 依次验证 A 和 B 两个槽。 */
    {
        int err = read_slot(i, &scratch);                                          /* 将候选槽内容放入 scratch 再决定是否采用。 */

        /* 槽缺失允许继续检查另一侧。 */
        if(err == -ENOENT)
        {
            continue;
        }

        /* 损坏槽只记日志，可继续读取另一侧有效副本。 */
        if(err == -EBADMSG)
        {
            printk("Shelf corrupt slot=%c\n", 'A' + i);
            continue;
        }

        /* 其他 I/O 错误中止，后续保存不会覆盖故障槽。 */
        if(err)
        {
            return err;
        }

        if(active_slot < 0 || (int32_t)(scratch.sequence - saved.sequence) > 0)    /* 首个有效槽或序列较新的有效槽成为当前副本。 */
        {
            saved       = scratch;                                                 /* 复制完整的候选表。 */
            active_slot = i;                                                       /* 保留对应槽位，保存时写另一侧。 */
        }
    }

    return 0;
}

/**
 * @brief       在指定进度表中查找稳定书号或空项。
 * @param   s   [输入输出] 非空表，返回值指向其成员。
 * @param   id  [输入] 书号；0 用于查找空项。
 * @retval      匹配的位置指针或 NULL。
 */
static struct position *lookup(struct snapshot *s, uint32_t id)
{
    /* 按稳定书号查找进度；空项可用于登记新书。 */
    for(unsigned i = 0; i < SHELF_LIMIT; ++i)    /* 从首条到容量上限扫描固定进度表。 */
    {
        /* 相同 id 时返回该项地址，id=0 可查空项。 */
        if(s->entries[i].id == id)
        {
            return &s->entries[i];
        }
    }

    return NULL;                                 /* 表中找不到对应记录。 */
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

/**
 * @brief   装载 BIN 书目与双槽阅读记录。
 * @param   无
 * @retval  0 已装载，负值为加载错误。
 */
static int read_library(void)
{
    /* 为 BIN 书架建立目录与进度表，任何实际读取错误均返回调用层。 */
    int err = read_catalog(false);    /* 加载 BIN 目录作为固定点阵书架。 */

    /* 目录读出失败时不再装载进度。 */
    if(err)
    {
        return err;
    }

    /* 没有有效书单行时输出空书架提示。 */
    if(!count)
    {
        printk("Shelf empty (no usable entries)\n");
    }

    return load_progress();           /* 加载持久进度，让书单按当前盘上记录显示。 */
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

/**
 * @brief           选择点阵书目并填充待显示状态。
 * @param   index   [输入] 1 基目录序号，resume 时忽略。
 * @param   resume  [输入] true 选择最近保存的书。
 * @param   next    [输入输出] 非空候选状态。
 * @retval          0 成功，-ENOENT 无最近书，-ERANGE 序号越界，-ENOSPC 无空进度项，其余为加载错误。
 */
int shelf_select(unsigned index, bool resume, struct epd_reader_status *next)
{
    /* 确定目标书目和恢复页；设备有历史容量限制，新书装不下时在刷屏前拒绝。 */
    int err = read_library();                                                       /* 重新加载书单和双槽进度。 */

    /* 目录或持久记录 I/O 失败时不准备候选书。 */
    if(err)
    {
        return err;
    }

    if(resume)                                                                      /* resume 为真时改用最近保存的稳定书号。 */
    {
        index = 0;                                                                  /* 默认无匹配书目，找到后写入可见序号。 */
        for(unsigned i = 0; i < count; i++)                                         /* 遍历书单将最近书号转换成当前序号。 */
        {
            /* 匹配时写入从 1 开始的序号。 */
            if(catalog[i].id == saved.recent)
            {
                index = i + 1;
            }
        }

        if(!index)                                                                  /* 最近书号缺失或刚开始尚未保存时拒绝恢复。 */
        {
            printk("Shelf recent id=%u missing or never saved\n", saved.recent);    /* 输出缺失记录的书号供诊断。 */
            return -ENOENT;                                                         /* 本次无法定位恢复目标。 */
        }
    }

    /* 序号须从 1 开始且不超过有效目录项数。 */
    if(!index || index > count)
    {
        return -ERANGE;
    }

    const struct entry *e = &catalog[index - 1];                                    /* 根据 1 基序号索引当前目录项。 */

    /* 新书号且无空进度槽时在刷新前直接拒绝。 */
    if(!lookup(&saved, e->id) && !lookup(&saved, 0))
    {
        return -ENOSPC;
    }

    uint32_t page = saved_page(e);                                                  /* page 保存经过书号、散列和页界校验的进度。 */
    next->saved_page = page;                                                        /* saved_page 保存已落盘页，0 表示无有效进度。 */
    next->page       = page ? page : 1;                                             /* 目标页取有效进度，首次阅读从 1 开始。 */
    next->pages      = e->pages;                                                    /* 复制点阵文件总页数，供后续翻页校验。 */
    next->id         = e->id;                                                       /* 复制稳定书号，供保存与显示候选对账。 */
    memcpy(next->digest, e->digest, 32);                                            /* 复制 32 B 散列，供读出文件验证版本。 */
    strcpy(next->path, BOOK_DIR);                                                   /* 从固定 BIN 书目录开始构建路径。 */
    strcat(next->path, e->file);                                                    /* 追加当前条目的短文件名。 */
    return 0;
}

/**
 * @brief          更新界面所需的 TXT 书单。
 * @param   items  [输出] 非空，接收可用书目数。
 * @retval         0 成功，负值为读取错误。
 */
int shelf_ui_catalog(unsigned *items)
{
    /* 刷新 TXT 书架列表，调用者仅在成功时使用目录名称和计数。 */
    int err = read_catalog(true);    /* 刷新 TXT 书单，失败时不报告旧数量。 */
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

/**
 * @brief          按序号选取 TXT 文件和其身份信息。
 * @param   index  [输入] 1 基书目序号。
 * @param   out    [输出] 非空，接收路径、字节数、书号和散列。
 * @retval         0 成功，-ERANGE 越界，其他负值为目录读取失败。
 */
int shelf_txt_source(unsigned index, struct epd_reader_status *out)
{
    /* 将 UI 的 1 基书号解析为 TXT 路径、字节数和预期散列；失败时上报给 flow。 */
    int err = read_catalog(true);                   /* 选 TXT 源之前重新加载有效书单。 */

    /* 失败时不写调用方的源文件状态。 */
    if(err)
    {
        return err;
    }

    /* 只接受已登记条目的 1 基序号。 */
    if(!index || index > count)
    {
        return -ERANGE;
    }

    const struct entry *e = &catalog[index - 1];    /* e 指向对应 TXT 书目。 */
    out->id    = e->id;                             /* 保存稳定书号，匹配恢复记录的键。 */
    out->pages = e->pages;                          /* 复制源文件字节数，供长文排版限定范围。 */
    memcpy(out->digest, e->digest, 32);             /* 复制源文 SHA-256，定位前校验内容身份。 */
    strcpy(out->path, txt_dir);                     /* 保存本轮 TXT 书单所在目录。 */
    strcat(out->path, e->file);                     /* 拼接文件名得到只读排版输入路径。 */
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

/**
 * @brief            将成功显示的点阵进度保存到另一个槽并回读。
 * @param   current  [输入输出] 非空，成功后更新 saved_page 和 dirty。
 * @retval           0 已确认保存或无需保存，-ENOSPC 记录已满，其他负值为 I/O 或回读错误。
 * @note             阶段 1 选择候选保存槽 → 2 组装快照 → 3 写入并落盘 → 4 核对回读并公布结果。
 */
int shelf_save(struct epd_reader_status *current)
{
    /* 阶段 1｜选择候选保存槽。读取并校验原快照，定位本书槽位；I/O 错误或容量不足时不写盘。 */
    /* 没有待落盘的页变更时跳过磁盘写入。 */
    if(!current->dirty)
    {
        return 0;
    }

    int err = load_progress();                                                                                 /* 每次保存前重新确定有效进度槽。 */

    /* 读取进度有硬错误时停止，保护磁盘副本。 */
    if(err)
    {
        return err;
    }

    struct position *p = lookup(&saved, current->id);                                                          /* 优先更新当前书号已使用的进度项。 */

    /* 新书号改用空项，已有表项保留。 */
    if(!p)
    {
        p = lookup(&saved, 0);
    }

    /* 进度表没有空位置时明确返回容量不足。 */
    if(!p)
    {
        return -ENOSPC;
    }

    /* 阶段 2｜组装快照。更新书号、页码与散列后再计算 CRC，供启动时识别旧版或半写记录。 */
    p->id   = current->id;                                                                                     /* 登记当前书的稳定 id。 */
    p->page = current->page;                                                                                   /* 记录最后成功显示的页。 */
    memcpy(p->digest, current->digest, 32);                                                                    /* 绑定当前内容散列，供下次按版本恢复。 */
    saved.magic   = SNAP_MAGIC;                                                                                /* 设置书架快照魔数。 */
    saved.version = SNAP_VERSION;                                                                              /* 标记当前格式版本。 */
    ++saved.sequence;                                                                                          /* 将快照序列号加一，重启时选择较新槽。 */
    saved.recent = current->id;                                                                                /* 保存最近使用的稳定书号。 */
    saved.crc    = checksum(&saved);                                                                           /* 最后计算结构前缀 CRC32。 */

    /* 阶段 3｜写入并落盘。保留原先有效槽，目标槽依次写、截尾、同步和关闭；出现失败仍保留内存进度。 */
    unsigned target = active_slot == 0 ? 1 : 0;                                                                /* 选另一个槽位写入，无有效副本时选 A。 */
    struct fs_file_t file;                                                                                     /* file 只在写入目标槽期间持有。 */
    fs_file_t_init(&file);                                                                                     /* 初始化临时文件对象。 */
    err = fs_open(&file, slots[target], FS_O_WRITE | FS_O_CREATE);                                             /* 打开或新建目标进度槽。 */

    /* 打开失败保留现有槽及 dirty 状态。 */
    if(err)
    {
        return err;
    }

    /* 输出即将写入的槽位和记录版本，便于断电后定位保留的一侧。 */
    printk("Shelf writing slot=%c seq=%u id=%u page=%u\n", 'A' + target, saved.sequence, p->id, p->page);
    int n = fs_write(&file, &saved, sizeof(saved));                                                            /* 写入固定长度的候选快照。 */

    /* 短写转 -EIO，负值保留后端错误。 */
    if(n != sizeof(saved))
    {
        err = n < 0 ? n : -EIO;
    }

    /* 写满后截掉旧文件可能留下的尾部。 */
    if(!err)
    {
        err = fs_truncate(&file, sizeof(saved));
    }

    /* 截断成功再同步数据与文件系统元数据。 */
    if(!err)
    {
        err = fs_sync(&file);
    }

    err = finish(&file, err);                                                                                  /* 所有已打开路径都释放文件，保留写入、同步或关闭首错。 */

    /* 阶段 4｜核对回读并公布结果。只有磁盘数据与候选一致才清除 dirty，否则交由 worker 报告并重试。 */
    /* 成功完成写入后重新打开验证长度、版本与 CRC。 */
    if(!err)
    {
        err = read_slot(target, &scratch);
    }

    /* 回读必须与本次提交的整条快照完全一致。 */
    if(!err && memcmp(&saved, &scratch, sizeof(saved)))
    {
        err = -EIO;
    }

    if(!err)                                                                                                   /* 只有回读验证成功才公开落盘结果。 */
    {
        current->dirty      = false;                                                                           /* 清除待保存标志，后续空闲无需重复保存。 */
        current->saved_page = current->page;                                                                   /* 用最后成功显示页更新当前快照的已保存页。 */
        printk("Shelf saved slot=%c seq=%u id=%u page=%u\n", 'A' + target, saved.sequence, p->id, p->page);    /* 输出已验证的持久槽、序列号、书号与页码。 */
    }

    return err;                                                                                                /* 将 I/O 或回读错误交给 worker，未成功时仍可重试。 */
}
