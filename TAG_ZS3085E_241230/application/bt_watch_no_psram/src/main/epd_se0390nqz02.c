/* SE0390NQZ02 墨水屏的板端诊断与阅读驱动。电场把黑白带电粒子移到可见面，停止驱动后图像仍可保留。
 * Shell 通过 epd_submit()/epd_reader_open() 交付请求，worker 独占面板与 NOR 书籍文件句柄。
 *
 * 数据格式：有效图像为 540×800、每点 1 bit，黑为 0、白为 1。每页无页头，按 Source 列连续排列，
 * 每列 100 B，Gate 像素先发高位。排线（FPC）朝下的预览行号为 799−Gate；控制器帧另填 60 个白列。
 * 首次显示先复位、等空闲并填白旧图 RAM。每次刷新先选波形并写图，再发 AUTO（0x17 A5），等 BUSY# 拉低再回高。
 * GPIO 模拟 SPI（串行外设接口）只写出。CS# 为低有效片选，DC=0 为命令、DC=1 为参数或点阵。
 * BUSY#（忙信号）是独立输入，低为正在处理，高为已空闲。
 *
 * LUT（波形查找表）规定逐阶段驱动像素的时序。GC（全刷新）用于首开及重建底图；DU（直接更新）是原厂
 * 较短的黑白更新波形，本驱动仍传全帧。DU 连用达到软件上限后用 GC 清底；残影和反相表现以实测为准。
 * 写帧中途失败会跳过 AUTO；BUSY 超时由 worker 发布 FAULT。已有画面可能受影响时作废 DU 历史。
 * 依据 A：SE0390NQZ02小说阅读与DU翻页执行方案、EPD3_V1_3_READER_ABA_RESULT。
 * 依据 B：原厂 3.9_SE0390NQZ02_UC8279d 540x800.c 的方向 2 初始化、LUTGC()、LUTDU() 和 EPD_sleep()。
 */
#include <errno.h>              /* 提供 GPIO、校验和读页失败时向 Shell 上报的 errno 值。 */
#include <string.h>             /* 提供路径比较、路径复制和点阵填充接口。 */
#include <kernel.h>             /* 提供线程、信号量、互斥锁与计时接口。 */
#include <board.h>              /* 由当前板型提供 EPD 引脚及 GPIO 设备名。 */
#include <drivers/gpio.h>       /* 提供物理电平访问与 BUSY 下降沿回调接口。 */
#include <fs/fs.h>              /* 提供 NOR 挂载点上的文件元数据查询、只读打开、定位和读取。 */
#include <sys_wakelock.h>       /* 提供阻止操作中自动休眠的完整唤醒锁接口。 */
#include "epd_se0390nqz02.h"    /* 提供请求枚举及对外发布的状态类型。 */

/* 几何依据 A：《SE0390NQZ02 墨水屏移植方案》及图库打包约定。有效像素 540×800，控制器每帧写 600×800 bit。 */
#define ACTIVE_COLUMNS  540                                /* 有效 Source 列数，取自面板点阵规格。 */
#define RAM_COLUMNS     600                                /* 每帧写入的控制器 RAM 列数，含最后 60 个白列。 */
#define GATE_PIXELS     800                                /* 每个 Source 列中的 Gate 像素数。 */
#define COLUMN_BYTES    (GATE_PIXELS / 8)                  /* 每字节 8 个单色像素，一列占 100 B。 */
#define BLOCK_COLUMNS   4                                  /* 每次暂存四列，软件缓冲为 400 B。 */
#define PAGE_BYTES      (ACTIVE_COLUMNS * COLUMN_BYTES)    /* NOR 文件无页头，每页有效点阵占 54,000 B。 */
#define DU_LIMIT        10                                 /* 连续成功 DU 的软件上限，取自阅读执行方案，达到后下一次翻页选 GC。 */

/* 超时单位为毫秒，取自 Kconfig 的 BUSY_READY_MS/ASSERT_MS；默认的 5000/200 用作固件诊断预算。 */
#define READY_MS   CONFIG_EPD_SE0390NQZ02_BUSY_READY_MS     /* BUSY# 回高的预算，Kconfig 单位为 ms。 */
#define ASSERT_MS  CONFIG_EPD_SE0390NQZ02_BUSY_ASSERT_MS    /* 发 AUTO 至 BUSY# 下降的预算，Kconfig 单位为 ms。 */

/* CMake 根据已经按控制器列序打包的 .bin 生成 include，数组为只读源。固件用前 540 列，余 60 列现场填白。 */
static const uint8_t epd_moon[] = {
#include "epd_moon.inc"     /* 由 CMake 从月下信使点阵生成有效区字节。 */
};
static const uint8_t epd_cat[] = {
#include "epd_cat.inc"      /* 由 CMake 从鲷鱼烧小猫点阵生成有效区字节。 */
};
static const uint8_t epd_train[] = {
#include "epd_train.inc"    /* 由 CMake 从暮色电车点阵生成有效区字节。 */
};

/* 编译期核对每张图恰好 54,000 B，避免填列时读出不完整或越界点阵。 */
BUILD_ASSERT(sizeof(epd_moon) == ACTIVE_COLUMNS * COLUMN_BYTES);
BUILD_ASSERT(sizeof(epd_cat) == ACTIVE_COLUMNS * COLUMN_BYTES);
BUILD_ASSERT(sizeof(epd_train) == ACTIVE_COLUMNS * COLUMN_BYTES);

/* 原厂 GC 全刷波形表 LUT_GC，共 5 组，每组 42 B，未显式初始化的尾部由 C 填零。
 * 依据 B：原厂 demo LUT_GC 与 LUTGC()。各组完整送入 0x20～0x24，不按非零字节截断。 */
static const uint8_t gc_lut[5][42] = {
    { 0x01,0x18,0x04,0x0e,0x0a,0x01,0x01, 0x01,0x0a,0,0,0,1,1, 1 },    /* 0x20 VCOM（公共电极）波形。 */
    { 0x01,0x58,0x04,0x8e,0x8a,0x01,0x01, 0x01,0x0a,0,0,0,1,1, 1 },    /* 0x21 WW（白到白）波形。 */
    { 0x01,0x18,0x04,0x8e,0x8a,0x01,0x01, 0x01,0x0a,0,0,0,1,1, 1 },    /* 0x22 BW（黑到白）波形。 */
    { 0x01,0x18,0x04,0x4e,0x0a,0x01,0x01, 0x01,0x4a,0,0,0,1,1, 1 },    /* 0x23 WB（白到黑）波形。 */
    { 0x01,0x98,0x04,0x4e,0x0a,0x01,0x01, 0x01,0x4a,0,0,0,1,1, 1 },    /* 0x24 BB（黑到黑）波形。 */
};

/* 依据 B：原厂例程 LUT_DU 与 LUTDU()。取例程实际发送的前 210 B，
 * 按 VCOM、WW、BW、WB、BB 顺序写 0x20～0x24，每组 42 B，包含 27 B 零尾。 */
static const uint8_t du_lut[5][42] = {
    {1,0x06,1,0x06,0x06,1,1, 1,0x04,1,1,0,1,1, 1},          /* 0x20 VCOM（公共电极）波形。 */
    {1,0x06,0x81,0x06,0x06,1,1, 1,0x04,1,1,0,1,1, 1},       /* 0x21 WW（白到白）波形。 */
    {1,0x86,0x81,0x86,0x86,1,1, 1,0x84,0x81,1,0,1,1, 1},    /* 0x22 BW（黑到白）波形。 */
    {1,0x46,0x41,0x46,0x46,1,1, 1,0x44,0x41,1,0,1,1, 1},    /* 0x23 WB（白到黑）波形。 */
    {1,0x06,1,0x06,0x06,1,1, 1,0x04,1,0x41,0,1,1, 1},       /* 0x24 BB（黑到黑）波形。 */
};

/* 原厂方向 2 初始化表（依据 B：3.9_SE0390NQZ02_UC8279d 540x800.c）。cmd 为命令，size 为有效参数数；data 尾部零填充不额外发送。未核实的电源/扫描位保持原厂字节。 */
static const struct {
    uint8_t cmd, size, data[9];    /* 命令码、有效参数数、最多九个参数。 */
} init_sequence[] = {
    { 0x00, 2, { 0x3b, 0x4a } },                /* 0x00 面板设置，3B 4A 与原厂方向 2 一致。 */
    { 0x91, 0, { 0 } },                         /* 0x91 进入窗口模式，参数长度为 0。 */

    /* 0x90 写入原厂方向 2 的九字节窗口参数，端点为 799 和 539。
     * 末字节 01 沿用厂家值，具体位定义未核实。
     */
    { 0x90, 9, { 0, 0, 0x03, 0x1f, 0, 0, 0x02, 0x1b, 1 } },
    { 0x03, 1, { 0x20 } },                      /* 0x03 保留原厂内部设置 20，具体位定义未核实。 */
    { 0x01, 5, { 3, 0, 0x78, 0x78, 0x17 } },    /* 0x01 写入五字节原厂电源设置。 */
    { 0x06, 3, { 0x25, 0x25, 0x3c } },          /* 0x06 写入三字节原厂升压设置。 */
    { 0x82, 1, { 0x20 } },                      /* 0x82 写入 VCOM 电压编码 20。 */
    { 0x30, 1, { 0x0f } },                      /* 0x30 写入原厂帧频编码 0F，对应 80 Hz。 */
    { 0x50, 1, { 0xb7 } },                      /* 0x50 写入初始化所用的边框参数 B7。 */
    { 0xe1, 1, { 2 } },                         /* 0xE1 写入 Gate 扫描模式原厂值 02。 */
};

/* GPIO0～31 对应 A 组，32～63 对应 B 组（依据 A：board_cfg.h 的 CONFIG_GPIO_PIN2NAME）。 */
static const struct device *ports[2];

/* worker 独占的 4 列 × 100 B 暂存。transfer() 同步发送返回后才覆盖，避免分配整帧 RAM。 */
static uint8_t image_block[BLOCK_COLUMNS * COLUMN_BYTES];

/* GPIO 端口持有回调节点，节点需在线程和中断的整个使用期间保持有效。 */
static struct gpio_callback busy_callback;    /* busy_callback 存放注册到 GPIO 端口链表的回调节点。 */
static bool callback_added;                   /* callback_added 初始为 false；注册成功后置位，避免重复插入同一节点。 */

/* BUSY 下降沿用信号量通知，发生时刻单独经原子变量从中断交给 worker。 */
static atomic_t busy_asserted_at;             /* busy_asserted_at 由 ISR 写入下降沿的 uptime 低 32 位，单位 ms。 */
static K_SEM_DEFINE(busy_falling, 0, 1);      /* busy_falling 初始为 0，最大为 1，每次 AUTO 单独观察一次下降沿。 */

/* 请求槽和对外快照共用一个临界区，接纳检查与状态发布由同一把锁串行化。 */
static K_SEM_DEFINE(request_pending, 0, 1);                                         /* request_pending 初始为 0，最大为 1，发布单条请求后唤醒 worker。 */
static K_MUTEX_DEFINE(status_lock);                                                 /* status_lock 同时保护入队参数和对外状态。 */

/* COLD 尚未初始化，READY 可发新操作，ASLEEP 为深睡，FAULT 须复位重建；有效阅读请求自动恢复。 */
enum panel_state { COLD, READY, ASLEEP, FAULT };
static enum panel_state panel_state = COLD;                                         /* panel_state 初始为 COLD，未发面板初始化。 */
static const char *const state_names[] = { "cold", "ready", "asleep", "fault" };    /* state_names 按 panel_state 枚举顺序提供静态日志文本。 */
static enum epd_request pending;                                                    /* pending 保存已接纳的操作，worker 依据 request_pending 消费。 */
static struct epd_status status = { .phase = "idle" };                              /* status 初始阶段为 idle，未运行且计时、错误字段清零。 */
static struct epd_reader_status book;                                               /* book 初始全零，尚无已发布书籍或页码。 */
static char pending_path[EPD_BOOK_PATH_SIZE];                                       /* pending_path 保存路径副本，Shell 回调返回后仍有效。 */
static uint32_t queued_at;                                                          /* queued_at 保存入队 uptime 低 32 位，单位 ms。 */
static struct fs_file_t book_file;                                                  /* book_file 由 worker 独占，文件系统通过该句柄维护读游标。 */

/**
 * @brief          在同一把锁内取得阅读和面板快照。
 * @param   out    [输出] 非空，接收书籍、页码、波形和历史状态。
 * @param   panel  [输出] 非空，接收本轮阶段、结果和计时。
 * @retval         无
 * @note           供 epd reader status 使用，两份快照对应同一个发布时点。
 */
void epd_reader_get_status(struct epd_reader_status *out, struct epd_status *panel)
{
    /* 取得同一发布时点的两份快照，避免将新页码和旧刷新结果拼在一起。 */
    k_mutex_lock(&status_lock, K_FOREVER);      /* 持有 status_lock 后读取书籍和面板的同一份发布状态。 */
    *out         = book;                        /* out 接收书名路径、成功页和历史标志等完整阅读记录。 */
    *panel       = status;                      /* panel 接收运行阶段、错误码及最近一次操作的计时。 */
    panel->state = state_names[panel_state];    /* 以同一锁内的面板枚举选择静态状态名，填入面板快照。 */

    k_mutex_unlock(&status_lock);               /* 两份快照复制完后释放状态锁，允许入队或发布下一阶段。 */
}

/**
 * @brief        在状态锁内复制面板状态和最近一次操作的计时。
 * @param   out  [输出] 非空，接收完整 epd_status 快照。
 * @retval       无
 * @note         供 epd status 使用。返回的状态和阶段字符串均为静态文本。
 */
void epd_get_status(struct epd_status *out)
{
    /* 复制面板快照。将枚举翻译为状态名也在锁内完成，保证同一次查询的字段一致。 */
    k_mutex_lock(&status_lock, K_FOREVER);    /* 持有 status_lock，避免在 worker 更新计时时读到中间值。 */
    *out       = status;                      /* out 接收请求阶段、错误码以及面板操作计时。 */
    out->state = state_names[panel_state];    /* 用同一锁内的 panel_state 补入静态状态名。 */

    k_mutex_unlock(&status_lock);             /* 快照复制完即放锁，Shell 可在锁外打印。 */
}

/**
 * @brief            校验面板状态并发布单条异步请求。
 * @param   request  [输入] 待执行操作。
 * @param   path     [输入] 仅打开书籍时提供，经长度校验后复制，其他操作传 NULL。
 * @retval           0 已入队；-EINVAL 请求无效；-EBUSY 操作在途；-EACCES 须初始化；-EALREADY 已深睡。
 * @note             阶段 1 校验请求与面板状态 → 2 发布已接纳请求。
 */
static int enqueue(enum epd_request request, const char *path)
{
    int err = 0;                                                               /* err 默认表示已接纳，以下拒绝条件将它替换成各自的错误码。 */

    /* 阶段 1｜校验请求与面板状态。检查枚举和单槽占用，再按电源状态决定是否允许操作。
     * 下面 -EACCES 分支按顺序校验：① 会访问面板的枚举范围；② 排除显式 INIT；③ COLD，或 FAULT 且不是读页。
     */
    k_mutex_lock(&status_lock, K_FOREVER);                                     /* 持有 status_lock，令状态校验和发布请求成为一个临界区。 */

    if(request < EPD_INIT || request >= EPD_REQUEST_COUNT)                     /* 枚举小于首个操作 EPD_INIT 或达到上界 EPD_REQUEST_COUNT 时拒绝。 */
    {
        err = -EINVAL;                                                         /* 禁止未定义的枚举进入 worker。 */
    }
    else if(status.running)                                                    /* running 覆盖已排队至执行结束；为 true 时不得替换 pending 或路径。 */
    {
        err = -EBUSY;                                                          /* 通知调用方当前请求仍在途。 */
    }
    else if(request < EPD_BOOK_CLOSE && request != EPD_INIT &&
            (panel_state == COLD || (panel_state == FAULT && request < EPD_BOOK_OPEN)))
    {
        err = -EACCES;                                                         /* 请求不满足初始化前提；FAULT 中的读页请求仍可由 worker 复位恢复。 */
    }
    else if(request == EPD_SLEEP && panel_state == ASLEEP)                     /* 仅当请求为 SLEEP 且面板已是 ASLEEP 时拒绝重复深睡。 */
    {
        err = -EALREADY;                                                       /* 面板已深睡，维持当前状态。 */
    }
    else                                                                       /* 请求通过全部校验，继续发布至待处理槽位。 */
    {
        /* 阶段 2｜发布已接纳请求。把参数和 queued 状态写入单槽后通知 worker，防止线程看到半条请求。 */
        if(path)                                                               /* 只有打开请求提供路径；无路径的请求跳过复制。 */
        {
            strcpy(pending_path, path);                                        /* 复制经 epd_reader_open() 验长的路径，切断与 Shell 参数缓冲的生命周期关联。 */
        }

        pending = request;                                                     /* pending 保存本轮操作码，唤醒后由 worker 取走。 */
        queued_at = k_uptime_get_32();                                         /* queued_at 记录入队毫秒时间，worker 用于计算总耗时。 */
        status = (struct epd_status){ .phase = "queued", .running = true };    /* phase 标记 queued，running 锁住本轮槽位，其余字段清零以开始本轮计时。 */

        k_sem_give(&request_pending);                                          /* 在参数全部写好后释放信号量；worker 拿到状态锁后才读取。 */
    }

    k_mutex_unlock(&status_lock);                                              /* 一并结束校验或提交的临界区，允许 worker 或查询方取状态。 */
    return err;                                                                /* 返回请求接纳结果；被拒绝的请求未修改槽位，也未唤醒 worker。 */
}

/**
 * @brief            将无需路径的操作交给 worker。
 * @param   request  [输入] 有效 epd_request，打开书籍使用 epd_reader_open()。
 * @retval           0 已排队，-EINVAL 请求无效，-EBUSY 有请求在途。
 *                   -EACCES 须先初始化，-EALREADY 已深睡。
 * @note             入队成功后查看 epd status 或 epd reader status 确认执行结果。
 */
int epd_submit(enum epd_request request)
{
    /* 从无路径入口分派公共请求，防止 OPEN 在缺少文件名时进入读页流程。 */
    return request == EPD_BOOK_OPEN ? -EINVAL : enqueue(request, NULL);    /* OPEN 缺路径时返回 -EINVAL；其余用 NULL 路径交给 enqueue() 校验并接纳。 */
}

/**
 * @brief         检查 NOR 书籍路径并将打开请求交给 worker。
 * @param   path  [输入] 以空字符终止的 /NOR:/ 路径，含文件名，入队时复制。
 * @retval        0 表示已排队，-EINVAL 表示路径无效，-ENAMETOOLONG 表示路径太长；其他接纳错误见 epd_submit()。
 * @note          文件检查、打开和以 GC 显示第一页由 worker 执行。换成另一条路径前先关闭当前书。
 */
int epd_reader_open(const char *path)
{
    /* 检查输入是否指向 NOR 挂载点中的文件；文件类型和可读性由 worker 验证。 */
    if(!path || strncmp(path, "/NOR:/", 6) || !path[6])    /* 路径须非空、以 6 字节的 /NOR:/ 开头且前缀后有文件名，否则立即拒绝。 */
    {
        return -EINVAL;                                    /* 路径参数无效，未写入待处理缓冲。 */
    }

    /* 校验复制容量。路径加结尾空字符必须装入 pending_path，超长时直接返回。 */
    if(strlen(path) >= sizeof(pending_path))               /* strlen 不计空字符，因此达到缓冲总容量即无法保留终止符。 */
    {
        return -ENAMETOOLONG;                              /* 拒绝装不下的路径，避免 worker 使用截断的文件名。 */
    }

    return enqueue(EPD_BOOK_OPEN, path);                   /* 请求通过路径校验后交给 enqueue()，由它复制路径并决定是否接纳。 */
}

/**
 * @brief         在状态锁内更新当前操作阶段。
 * @param   name  [输入] 静态阶段字符串，后续 status 会借用此指针。
 * @retval        无
 * @note          调用方为 worker 及其同步子流程。
 */
static void phase(const char *name)
{
    /* 更新当前阶段。查询必须看到完整的阶段指针，锁只覆盖这次写入。 */
    k_mutex_lock(&status_lock, K_FOREVER);    /* 取得 status_lock，和状态查询及各阶段计时的更新互斥。 */
    status.phase = name;                      /* 发布静态阶段名，出错时可据此定位最后进入的步骤。 */
    k_mutex_unlock(&status_lock);             /* 指针更新完毕即放锁，BUSY 等待与传输仍在锁外。 */
}

/**
 * @brief          按芯片绝对 GPIO 编号驱动一个 EPD 输出信号。
 * @param   gpio   [输入] 板级定义的绝对引脚号，已由 configure() 配置。
 * @param   level  [输入] 0 为物理低电平，非零为物理高电平。
 * @retval         0 表示写出成功，负值由 GPIO API 返回。
 * @note           依据 A：gpio_pin_set_raw() 通过 gpio_acts_api 的端口置位/清零入口操作锁存。
 */
static int drive(unsigned int gpio, int level)
{
    /* 经 gpio_pin_set_raw() 更新端口输出锁存。GPIO 返回负值时原样交给传输层收尾。 */
    return gpio_pin_set_raw(ports[gpio / 32], gpio % 32, level);    /* 取绝对编号除 32 的端口和余数对应的组内脚，直接写 level 的物理电平。 */
}

/**
 * @brief   读取墨水屏 BUSY# 的原始输入电平。
 * @param   无
 * @retval  0 表示忙，1 表示空闲，负值为 GPIO 读取错误。
 * @note    依据 A：EPD_BUSY_GPIO 和 gpio_pin_get_raw()；电平约定见移植方案接线表。
 */
static int busy_level(void)
{
    /* 读取 BUSY# 独立输入。依据 A：board_cfg.h 的 EPD_BUSY_GPIO 与 gpio_pin_get_raw()；读失败由等待路径上报。 */
    return gpio_pin_get_raw(ports[EPD_BUSY_GPIO / 32], EPD_BUSY_GPIO % 32);    /* 从 EPD_BUSY_GPIO 所属端口读组内物理电平，0 为忙、1 为空闲，负值表示读失败。 */
}

/**
 * @brief         在 BUSY# 下降沿回调中记录起始时刻并通知刷新线程。
 * @param   dev   [输入] 产生 GPIO 中断的设备，本函数未使用。
 * @param   cb    [输入] 注册的回调对象，本函数未使用。
 * @param   pins  [输入] 触发引脚位图，本函数未使用。
 * @retval        无
 * @note          由 configure() 注册 gpio_init_callback()，refresh() 临时开启下降沿中断。中断内只保存时间并释放信号量。
 */
static void busy_irq(const struct device *dev, struct gpio_callback *cb, uint32_t pins)
{
    /* 先写时间戳再通知等待方，防止 worker 醒来后读到上一轮的下降沿时刻。 */
    atomic_set(&busy_asserted_at, k_uptime_get_32());    /* 保存下降沿 uptime 的低 32 位，refresh() 以毫秒差值判断是否超期。 */
    k_sem_give(&busy_falling);                           /* 放出本次下降沿信号，唤醒等待 AUTO 响应的 worker。 */
}

/**
 * @brief   绑定 GPIOA/B，配置五路输出和一路 BUSY 输入，并注册下降沿回调。
 * @param   无
 * @retval  0 表示准备完成，-ENODEV 表示端口未绑定，其他负值为 GPIO 配置或注册失败。
 * @note    阶段 1 绑定 GPIO 并定义六线初值 → 2 逐脚初始化 → 3 登记下降沿回调。失败由 worker() 标为 FAULT，重新 init 时再次配置。
 */
static int configure(void)
{
    /* 阶段 1｜绑定 GPIO 并定义六线初值。依据 A：board_cfg.h 的 EPD_*_GPIO 与 CONFIG_GPIO_PIN2NAME。 */
    static const struct {
        uint8_t gpio;                                                                /* gpio 是板级绝对 GPIO 编号，后续拆成端口与组内脚。 */
        gpio_flags_t flags;                                                          /* flags 指定输入输出方向和输出引脚的初始物理电平。 */
    } pins[] = {
        { EPD_CS_GPIO, GPIO_OUTPUT_HIGH }, { EPD_RST_GPIO, GPIO_OUTPUT_HIGH },       /* CS# 初始高为未选中，RST# 初始高为释放复位。 */
        { EPD_CLK_GPIO, GPIO_OUTPUT_LOW }, { EPD_SDI_GPIO, GPIO_OUTPUT_LOW },        /* CLK 初始低与 Mode 0 空闲极性一致，SDI 从低电平开始。 */
        { EPD_DC_GPIO, GPIO_OUTPUT_HIGH }, { EPD_BUSY_GPIO, GPIO_INPUT },            /* DC 初始高选数据，BUSY# 配为独立输入。 */
    };

    ports[0] = device_get_binding(CONFIG_GPIO_A_NAME);                               /* ports[0] 保存 GPIOA，覆盖绝对编号 0～31。 */
    ports[1] = device_get_binding(CONFIG_GPIO_B_NAME);                               /* ports[1] 保存 GPIOB，覆盖绝对编号 32～63。 */
    if(!ports[0] || !ports[1])                                                       /* GPIOA 或 GPIOB 任一缺失时无法配置完整六线。 */
    {
        return -ENODEV;                                                              /* 返回端口未绑定，initialize() 停止，worker 发布 FAULT。 */
    }

    /* 阶段 2｜逐脚初始化。依据 A：gpio_acts_config() 预装输出初值，再设置 GPIO_CTL 方向和复用；失败时由 worker 标记故障。 */
    for(size_t i = 0; i < ARRAY_SIZE(pins); i++)                                     /* 按引脚表逐脚配置；任一脚失败就退出本次配置。 */
    {
        uint8_t gpio = pins[i].gpio;                                                 /* gpio 保存本表项的绝对编号，用于定位端口和组内脚。 */

        int err = gpio_pin_configure(ports[gpio / 32], gpio % 32, pins[i].flags);    /* 0 表示本脚按表配置成功；err 为负时交由下一分支上送。 */

        if(err)                                                                      /* 单脚方向或初始电平设置失败时，不配置后续引脚。 */
        {
            return err;                                                              /* 保留首个 GPIO 配置错误，worker 可在下一次 INIT 重试。 */
        }
    }

    /* 阶段 3｜登记下降沿回调。短暂屏蔽中断，保护回调链更新；未登记成功就无法可靠观测 AUTO 后的 BUSY 下降沿。 */
    if(!callback_added)                                                              /* callback_added 为 false 时尚未登记回调，已登记则直接复用。 */
    {
        gpio_init_callback(&busy_callback, busy_irq, BIT(EPD_BUSY_GPIO % 32));       /* 配置回调对象及 BUSY# 组内位掩码，由 busy_irq() 接收事件。 */
        unsigned int key = irq_lock();                                               /* key 保存入临界区前的中断状态，以便登记后准确恢复。 */
        int err = gpio_add_callback(ports[EPD_BUSY_GPIO / 32], &busy_callback);      /* 将回调节点挂到 BUSY# 所属端口；0 为成功，负值在恢复中断后上报。 */
        irq_unlock(key);                                                             /* 恢复原中断状态，防止后续等待期间 GPIO 中断持续被屏蔽。 */

        if(err)                                                                      /* 登记失败时保留 callback_added 为 false，下一次允许重试。 */
        {
            return err;                                                              /* 上送回调登记错误，initialize() 不继续复位。 */
        }

        callback_added = true;                                                       /* 回调已登记，后续复位不再重复插入。 */
    }
    return 0;
}

/**
 * @brief         通过 GPIO 模拟 SPI Mode 0，以最高位先发写出一个字节。
 * @param   data  [输入] 待发送的命令或数据字节。
 * @retval        0 表示八位发完，负值为 GPIO 写入失败。
 * @note          CS 与 DC 由 transfer() 管理。依据 A：drive()、k_busy_wait()；实际 SCLK 还含 GPIO 调用开销和调度。
 */
static int write_byte(uint8_t data)
{
    /* 逐位发送命令或点阵。Mode 0 先稳定 SDI，再拉高 CLK 采样，回低后才开始下一位；错误由 transfer() 收尾。 */
    for(uint8_t mask = 0x80; mask; mask >>= 1)         /* mask 从 0x80 的 bit7 移到 bit0，移出最后一位变 0 时发送完本字节。 */
    {
        int err = drive(EPD_SDI_GPIO, data & mask);    /* 依据当前掩码写出 SDI，err 为 0 时可产生下一条采样沿。 */
        if(err)                                        /* SDI 写入失败时继续拉高时钟会采错位，立即退出。 */
        {
            return err;                                /* 上送 SDI 错误，由 transfer() 尝试释放 CS#。 */
        }

        k_busy_wait(2);                                /* SDI 改值后留 2 µs 软件建立时间。 */
        err = drive(EPD_CLK_GPIO, 1);                  /* 拉高 CLK 形成采样沿；0 表示成功，负值表示 GPIO 写失败。 */

        if(err)                                        /* 采样沿生成失败时停止本字节。 */
        {
            return err;                                /* 上送 CLK 拉高错误，由传输层释放片选。 */
        }

        k_busy_wait(2);                                /* 维持 CLK 高电平 2 µs，由软件忙等待提供。 */
        err = drive(EPD_CLK_GPIO, 0);                  /* 拉低 CLK 回到 Mode 0 空闲；负值阻止继续发送下一位。 */

        if(err)                                        /* CLK 无法拉低时后续采样沿无法保证，立即退出。 */
        {
            return err;                                /* 上送 CLK 拉低错误，由传输层释放片选。 */
        }
    }
    return 0;
}

/**
 * @brief           选定命令/数据电平，将缓冲区分段写到面板。
 * @param   data    [输入] false 选命令 DC=0，true 选数据 DC=1。
 * @param   bytes   [输入] 至少 length 字节的只读缓冲。
 * @param   length  [输入] 发送长度，单位字节，0 时不发送字节。
 * @retval          0 表示段内发送和释放 CS 成功，负值为首个 GPIO 或写出错误。
 * @note            依据 A：CONFIG_EPD_SE0390NQZ02_BYTE_CS；默认每段共用一次片选，诊断项启用时每字节释放片选。
 */
static int transfer(bool data, const uint8_t *bytes, size_t length)
{
    /* 先选 DC 电平再处理片选，避免控制器将参数当命令。设置失败时原样上送 GPIO 错误。 */
    int err = drive(EPD_DC_GPIO, data);                                            /* err 承载 DC 设置结果，0 可开始传输，负值跳过片选和写字节。 */
    while(!err && length)                                                          /* DC 设置成功且还有 length 字节待发才继续分段。 */
    {
        /* 选择片选粒度。逐字节模式供诊断对照；默认同段共用 CS#，一段结束再切换。 */
        size_t count = IS_ENABLED(CONFIG_EPD_SE0390NQZ02_BYTE_CS) ? 1 : length;    /* count 为本段字节数；BYTE_CS 打开时取 1，否则一次用完剩余字节。 */

        err = drive(EPD_CS_GPIO, 0);                                               /* 拉低 CS# 选中控制器；失败时跳过写字节，仍尝试释放片选。 */
        for(size_t i = 0; !err && i < count; i++)                                  /* i 从本段首字节走到 count；选中或发送出错会终止循环。 */
        {
            err = write_byte(*bytes++);                                            /* 同步发送 bytes 当前字节后推进输入指针；首个负值使循环退出。 */
        }

        /* 结束本段并释放 CS#。传输失败也走此处；释放失败会交由 worker 再尝试收尾。 */
        int deselect = drive(EPD_CS_GPIO, 1);                                      /* deselect 单独记录释放 CS# 的结果，保留前一次设置或发送错误。 */
        if(!err)                                                                   /* 先前无错时才采用释放片选的结果。 */
        {
            err = deselect;                                                        /* 成功解除片选保持 0；失败则记录 GPIO 错误以终止后续分段。 */
        }

        length -= count;                                                           /* 去掉本段计划发送的字节数，err 非零时外循环退出。 */
    }

    return err;                                                                    /* 返回首次失败或完整发送成功，调用方据此决定是否继续写帧。 */
}

/**
 * @brief           先发一个控制器命令，再按 DC=1 发送其参数。
 * @param   cmd     [输入] UC8279D 命令字节。
 * @param   params  [输入] 可读参数缓冲，length=0 时可为空。
 * @param   length  [输入] 参数字节数。
 * @retval          0 表示命令及参数发送成功，负值由 transfer() 返回。
 * @note            面板为单向写入，无 MISO 回读，返回成功代表 GPIO 发送完成。
 */
static int command(uint8_t cmd, const uint8_t *params, size_t length)
{
    /* 写控制器命令及参数。以 DC 分隔两种字节；命令失败时整组参数不再发送。 */
    int err = transfer(false, &cmd, 1);          /* err 记录 DC=0 下写出单个命令字节的结果，0 时才能跟随参数。 */
    if(!err && length)                           /* 命令发送成功且 length 非零才切换到参数传输。 */
    {
        err = transfer(true, params, length);    /* DC=1 送 length 字节参数，返回首个 GPIO 错误或 0。 */
    }
    return err;                                  /* 将整条命令结果交回调用方，用于阻止失败后的下一条命令。 */
}

/**
 * @brief             轮询 BUSY#，直至屏空闲或达到绝对截止时间。
 * @param   stage     [输入] 对应等待阶段的静态日志标签。
 * @param   deadline  [输入] k_uptime_get() 时间基准上的截止毫秒。
 * @retval            0 表示 BUSY# 高，负值为 GPIO 错误，-ETIMEDOUT 表示到期仍忙。
 * @note              每次忙采样后睡眠 1 ms，让系统任务运行。超时由 worker() 将本轮置为 FAULT。
 */
static int wait_high(const char *stage, int64_t deadline)
{
    /* 轮询独立 BUSY# 输入，避免在控制器仍忙时写下一条命令。GPIO 读取失败或截止时仍忙都会终止调用方的操作。 */
    phase(stage);                            /* 发布本次 BUSY# 等待的阶段名，超时日志可定位等待发生在哪一步。 */
    while(k_uptime_get() <= deadline)        /* uptime 未超过截止毫秒才采样，逾期退出等待。 */
    {
        int level = busy_level();            /* level 保存 BUSY# 的物理输入，0 表示忙，1 表示空闲，负值表示 GPIO 错误。 */
        if(level != 0)                       /* 读到 1 或负值即结束轮询，为 0 才休眠后继续。 */
        {
            return level < 0 ? level : 0;    /* 空闲时返回 0；负值保留读取错误，由当前面板操作终止。 */
        }

        k_msleep(1);                         /* BUSY# 仍低时让出 CPU 约 1 ms，下一轮沿用原截止时间。 */
    }

    return -ETIMEDOUT;                       /* 期限内未确认空闲，向 worker 上送超时并停止面板操作。 */
}

/**
 * @brief      判断控制器坐标是否落在边框或四个大小不同的角标上。
 * @param   x  [输入] 有效 Source 列编号 0～539。
 * @param   y  [输入] Gate 像素编号 0～799。
 * @retval     true 为黑点，false 为白点。
 * @note       四角不对称，便于识别方向、镜像和宽高转置。
 */
static bool border_ink(unsigned int x, unsigned int y)
{
    /* 标定有效区边界。连续两点黑边衬出有效画面，缺边可用于排查裁切或错位。 */
    if(x < 2 || x >= ACTIVE_COLUMNS - 2 || y < 2 || y >= GATE_PIXELS - 2)    /* Source 前两列、后两列、Gate 前两点或后两点都属于外围黑边。 */
    {
        return true;                                                         /* 边沿直接判为黑，供 fill_column() 清除相应像素位。 */
    }

    /* 选择两侧非对称角标。依据 A：FPC 朝下的预览行号为 799−Gate；不同尺寸用于区分镜像和转置。 */
    if(x < ACTIVE_COLUMNS / 2)                                               /* 前半 Source 范围选左侧两角，后半范围走后面的右侧条件。 */
    {
        return (x < 12 && y < 16) || (x < 36 && y >= GATE_PIXELS - 32);      /* 左侧低 Gate 端用 12×16；高 Gate 端用 36×32，任一矩形内为黑。 */
    }

    /* 右侧低 Gate 端用 24×24，高 Gate 端用 48×40。
     * 落在任一矩形内为黑，其余为白。
     */
    return (x >= ACTIVE_COLUMNS - 24 && y < 24) ||
           (x >= ACTIVE_COLUMNS - 48 && y >= GATE_PIXELS - 40);
}

/**
 * @brief            把一种测试图案或内置图库的一列转换为 1 bpp 线序字节。
 * @param   pattern  [输入] 由 epd_submit() 校验过的显示请求。
 * @param   x        [输入] 控制器 Source 列号 0～599。
 * @param   column   [输出] 可写 COLUMN_BYTES 字节的缓冲。
 * @retval           无
 * @note             依据 A：《二次元图库/执行方案》，黑 0 白 1；每列 100 B，Gate 先高位。尾部 60 列恒白。
 */
static void fill_column(enum epd_request pattern, unsigned int x, uint8_t *column)
{
    /* 映射内置图源。未指定的请求项由 C 初始化为 NULL，落入对应的测试图案路径。 */
    static const uint8_t *const picture[EPD_REQUEST_COUNT] = {
        [EPD_MOON] = epd_moon, [EPD_CAT] = epd_cat, [EPD_TRAIN] = epd_train,                    /* 三个图库请求分别选择对应的只读点阵首地址。 */
    };

    /* 生成纯色和填充列。控制器 RAM 比实屏多 60 列，超出有效区的黑图也必须填白。 */
    if(pattern == EPD_WHITE || pattern == EPD_BLACK || x >= ACTIVE_COLUMNS)                     /* 纯白、纯黑或 x 已到有效区之外时无需查点阵。 */
    {
        memset(column, pattern == EPD_BLACK && x < ACTIVE_COLUMNS ? 0 : 0xff, COLUMN_BYTES);    /* 只有有效区内的纯黑写 0；纯白和补齐列写 0xff。 */
        return;                                                                                 /* 整列已由统一颜色填满，结束本列。 */
    }

    /* 复制图库点阵。打包阶段已按 Source 和 Gate 位序组织，可直接取对应列；列上界已在前一块拦截。 */
    if(picture[pattern])                                                                        /* 当前枚举有内置图地址时走直接复制，否则生成测试图案。 */
    {
        memcpy(column, picture[pattern] + x * COLUMN_BYTES, COLUMN_BYTES);                      /* 从第 x 列的 x×100 字节偏移复制整列。 */
        return;                                                                                 /* 只读点阵已给出完整线序，本列无需再逐点生成。 */
    }

    /* 生成诊断图案。棋盘格边界对齐整字节，边框和角标需逐位构造；位序写反会改变图案在屏上的位置。 */
    for(unsigned int i = 0; i < COLUMN_BYTES; i++)                                              /* i 遍历当前 Source 列的 100 个字节，每次处理 8 个相邻 Gate。 */
    {
        if(pattern == EPD_CHECKER)                                                              /* CHECKER 用横纵方格的奇偶决定整字节颜色，其他请求走边框算法。 */
        {
            column[i] = ((x / 32 + i / 4) % 2) ? 0 : 0xff;                                      /* x 每 32 列变一格，i 每 4 B 变一格，奇数填黑、偶数填白。 */
        }
        else                                                                                    /* 非棋盘请求在此生成边框与角标。 */
        {
            uint8_t value = 0xff;                                                               /* value 初始为全白，下面仅清掉黑点对应的位。 */

            for(unsigned int bit = 0; bit < 8; bit++)                                           /* bit 从该字节最先发送的高位走到低位，共覆盖 8 个 Gate。 */
            {
                if(border_ink(x, i * 8 + bit))                                                  /* 当前坐标落在诊断边框或角标时置为黑点，其余保持白。 */
                {
                    value &= ~(0x80 >> bit);                                                    /* 把 0x80 右移到目标位并清零，黑点编码为 0。 */
                }
            }
            column[i] = value;                                                                  /* 将八个 Gate 的结果提交到该列的第 i 个字节。 */
        }
    }
}

/**
 * @brief            发送 RAM 写命令，并逐批写满控制器的 60,000 字节帧。
 * @param   ram_cmd  [输入] 0x10 旧图 RAM 或 0x13 新图 RAM。
 * @param   pattern  [输入] 本帧图案或阅读操作，阅读时用于生成白色填充列。
 * @param   file     [输入输出] 已定位到页首的只读文件句柄；传 NULL 时从内置图案生成。
 * @retval           0 表示全帧写完；短读为 -EIO；GPIO 和文件系统负值原样上送。
 * @note             阶段 1 选择旧图或新图 RAM → 2 分块取数并写出 → 3 记录帧发送耗时。只写 RAM，刷新由 operate() 单独触发。
 */
static int send_frame(uint8_t ram_cmd, enum epd_request pattern, struct fs_file_t *file)
{
    /* 阶段 1｜选择旧图或新图 RAM。依据 B：原厂例程 DTM1/DTM2 写帧序列；命令失败时不写帧字节。 */
    uint32_t start = k_uptime_get_32();                                         /* start 记录 RAM 命令前的 uptime 低 32 位，单位 ms。 */
    int err = command(ram_cmd, NULL, 0);                                        /* 发送无参数的 RAM 写命令；err 非零时跳过点阵循环。 */

    BUILD_ASSERT(RAM_COLUMNS % BLOCK_COLUMNS == 0);                             /* 编译时保证控制器列数整除分块列数，最后一块可完整发送。 */
    BUILD_ASSERT(ACTIVE_COLUMNS % BLOCK_COLUMNS == 0);                          /* 保证第 540 列结束于块边界，避免 fs_read() 越过本页边界。 */

    /* 阶段 2｜分块取数并写出。依据 A：fs_read() 及 fill_column()。worker 独占 400 B 缓冲，transfer() 同步返回后才可覆盖。
     * 每帧读 54,000 B NOR 点阵并填 6,000 B 白色尾部，或全程从内置源生成；失败后的残帧不触发刷新。
     */
    for(unsigned int x = 0; !err && x < RAM_COLUMNS; x += BLOCK_COLUMNS)        /* x 从 0 每次前进四列，RAM 满帧或 err 非零时停止。 */
    {
        if(file && x < ACTIVE_COLUMNS)                                          /* 有文件且仍在有效 Source 范围内才读页，其余由内置逻辑填充。 */
        {
            ssize_t n = fs_read(file, image_block, sizeof(image_block));        /* n 是推进文件游标后实际取得的字节数，负值是 FS 错误。 */
            if(n != sizeof(image_block))                                        /* 必须读满 image_block；短读和负返回都不得作为一整块发送。 */
            {
                err = n < 0 ? (int)n : -EIO;                                    /* 保留 FS 负值；短读转为 -EIO，让上层按失败清理。 */
                break;                                                          /* 当前帧缺数据，直接退出，operate() 不发 AUTO。 */
            }
        }
        else                                                                    /* 没有 NOR 数据可读时，由本地图案或白色填充生成整块。 */
        {
            for(unsigned int i = 0; i < BLOCK_COLUMNS; i++)                     /* i 遍历本批四列，覆盖整块暂存的内容。 */
            {
                fill_column(pattern, x + i, &image_block[i * COLUMN_BYTES]);    /* 用 x+i 取全帧列号，输出到本块第 i 列的 100 B 空间。 */
            }
        }

        err = transfer(true, image_block, sizeof(image_block));                 /* DC=1 同步写出整块；GPIO 或片选错误留在 err 并停止后续块。 */
        k_yield();                                                              /* 让同优先级就绪线程运行；片选已由 transfer() 收尾处理。 */
    }

    /* 阶段 3｜记录帧发送耗时。分别保留 0x10 和 0x13 的毫秒数；即使传输提前失败，也可结合状态查到当时的耗时。 */
    k_mutex_lock(&status_lock, K_FOREVER);                                      /* 锁住状态，在一处写入本帧的耗时和对应旧/新槽。 */
    status.image_ms = k_uptime_get_32() - start;                                /* image_ms 概括最近一次发送尝试，从 RAM 命令前计到循环结束。 */

    if(ram_cmd == 0x10)                                                         /* DTM1 的命令码 0x10 对应旧图；此函数的另一调用命令 0x13 对应新图。 */
    {
        status.old_ms = status.image_ms;                                        /* old_ms 保存本次旧图耗时，双帧时仍可与目标帧分别读取。 */
    }
    else                                                                        /* 另一种调用为 DTM2，在新图计时槽记账。 */
    {
        status.new_ms = status.image_ms;                                        /* new_ms 保存本次目标帧耗时。 */
    }

    k_mutex_unlock(&status_lock);                                               /* 时间字段写完后解锁，允许 Shell 获取状态快照。 */
    return err;                                                                 /* 将写帧结果交给上层；成功也只表示写完 RAM。 */
}

/**
 * @brief   配置引脚、复位屏并执行原厂方向 2 的初始化序列。
 * @param   无
 * @retval  0 表示初始化及白色旧图 RAM 写入完成，负值为 GPIO、等待或发送失败。
 * @note    阶段 1 建立 GPIO 路径 → 2 执行硬件复位并等待空闲 → 3 写入原厂参数表 → 4 填白旧图 RAM。依据 B：原厂 demo 的 Scan direction 2 初始化序列；失败由 worker() 收尾。
 */
static int initialize(void)
{
    /* 阶段 1｜建立 GPIO 路径。configure() 绑定端口并准备 BUSY# 回调，失败时停止序列。 */
    phase("gpio");                                                                            /* 发布 gpio 阶段，用于定位初始化失败点。 */
    int err = configure();                                                                    /* err 记录端口、引脚或回调配置结果；0 时才可复位。 */
    if(err)                                                                                   /* GPIO 路径未就绪时停止，避免向未配置引脚发命令。 */
    {
        return err;                                                                           /* 将端口或引脚配置错误交给上层，worker 标记 FAULT。 */
    }

    /* 阶段 2｜执行硬件复位并等待空闲。依据 B：原厂例程的方向 2 复位序列；BUSY# 未释放就不能继续设置控制器。 */
    phase("reset");                                                                           /* 发布 reset 阶段，表示进入 RST# 物理电平序列。 */
    err = drive(EPD_RST_GPIO, 0);                                                             /* 拉低 RST# 进入复位，非零表示 GPIO 写失败。 */
    if(err)                                                                                   /* 无法拉低 RST# 时无法确认控制器开始复位。 */
    {
        return err;                                                                           /* 保留复位起始电平错误，阻止寄存器写入。 */
    }

    k_msleep(100);                                                                            /* 维持低电平 100 ms，取自原厂方向 2 初始化例程的延时。 */
    err = drive(EPD_RST_GPIO, 1);                                                             /* 拉高 RST# 解除复位，非零表示写失败。 */
    if(err)                                                                                   /* 无法释放 RST# 时停止，不尝试写面板设置。 */
    {
        return err;                                                                           /* 将 RST# 恢复失败上报给 worker。 */
    }

    k_msleep(100);                                                                            /* 释放后等待 100 ms，再读 BUSY#；时长跟随原厂例程。 */
    err = wait_high("reset-idle", k_uptime_get() + READY_MS);                                 /* 用 READY_MS 从当前 uptime 起设回高期限，0 为空闲。 */
    if(err)                                                                                   /* BUSY# 超时或 GPIO 读取失败时不访问面板寄存器。 */
    {
        return err;                                                                           /* 上送等待失败，由 worker 标记 FAULT。 */
    }

    /* 阶段 3｜写入原厂参数表。size 决定每条参数的有效长度，任何传输错误都会阻止后续旧图写入。 */
    phase("init-registers");                                                                  /* 发布 init-registers，供日志定位命令表的执行阶段。 */
    for(size_t i = 0; i < ARRAY_SIZE(init_sequence); i++)                                     /* i 从首条命令走到表末，保持原厂初始化顺序。 */
    {
        err = command(init_sequence[i].cmd, init_sequence[i].data, init_sequence[i].size);    /* 取本条 cmd、data 和有效 size 发包；err 非零时提前终止命令表。 */
        if(err)                                                                               /* 命令或参数传输失败时停止，不写旧图白底。 */
        {
            return err;                                                                       /* 保留原始传输错误供 worker 发布，后续请求可重新初始化。 */
        }
    }

    /* 阶段 4｜填白旧图 RAM。此处准备背景，等实际显示请求写目标图后才触发刷新。 */
    phase("clear-old-ram");                                                                   /* 发布正在写白色旧图 RAM 的阶段。 */
    return send_frame(0x10, EPD_WHITE, NULL);                                                 /* 0x10 写全白以初始化旧图 RAM，NULL 表示不读文件，写入结果原样返回。 */
}

/**
 * @brief   发送 AUTO 刷新命令，并分别确认 BUSY# 拉低和回高。
 * @param   无
 * @retval  0 表示观察到完整 BUSY 周期且中断关闭成功，-ETIMEDOUT 为任一阶段超时，其他负值为 GPIO/发送错误。
 * @note    阶段 1 确认面板空闲 → 2 布置事件观测并触发 → 3 确认 BUSY# 按时拉低 → 4 等 BUSY# 回高 → 5 关闭中断并记录耗时。
 */
static int refresh(void)
{
    const struct device *port = ports[EPD_BUSY_GPIO / 32];                               /* port 取 BUSY# 所属的已绑定 GPIOB 设备，供中断配置使用。 */
    gpio_pin_t pin = EPD_BUSY_GPIO % 32;                                                 /* pin 是 EPD_BUSY_GPIO 组内编号 3，与回调掩码对应。 */
    const uint8_t trigger = 0xa5;                                                        /* trigger 保存原厂 AUTO 命令唯一的确认字节 A5。 */

    /* 阶段 1｜确认面板空闲。AUTO 只能在 BUSY# 高时触发，检查失败则不开始本轮刷新。 */
    int err = wait_high("refresh-idle", k_uptime_get() + READY_MS);                      /* err 承接 BUSY# 空闲检查；从当前 uptime 起最多用 READY_MS 的预算。 */
    if(err)                                                                              /* 仍忙到期或读取失败时不启用中断，也不发 AUTO。 */
    {
        return err;                                                                      /* 保留空闲检查错误，worker 据此结束刷新。 */
    }

    /* 阶段 2｜布置事件观测并触发。依据 B：原厂 EPD_refresh()；在 0x17 A5 前开启下降沿，避免漏掉短延迟的开始事件。 */
    phase("refresh-trigger");                                                            /* 发布即将配置中断并发送 AUTO 的阶段。 */
    err = gpio_pin_interrupt_configure(port, pin, GPIO_INT_EDGE_FALLING);                /* 启用 BUSY# 下降沿通知；非零为配置失败。 */
    if(err)                                                                              /* 下降沿观测未建立时停止，避免触发后无法确认刷新是否开始。 */
    {
        return err;                                                                      /* 保留中断配置错误，交由 worker 标记故障。 */
    }

    k_sem_reset(&busy_falling);                                                          /* 清空下降沿信号量，移除上一轮可能留下的通知。 */

    int64_t start         = k_uptime_get();                                              /* start 保存发送 AUTO 前的绝对 uptime，单位 ms。 */
    uint32_t assert_delay = 0;                                                           /* assert_delay 初始为 0；只有收到下降沿事件才填入实际延迟。 */
    uint32_t busy_ms      = 0;                                                           /* busy_ms 初始为 0；进入回高等待后才记录低电平阶段耗时。 */

    err = command(0x17, &trigger, 1);                                                    /* 发送 0x17 A5 启动一次 AUTO；发送失败时进入中断关闭步骤。 */
    if(!err)                                                                             /* AUTO 写入成功才进入下降沿等待，失败直接转到阶段 5。 */
    {
        /* 阶段 3｜确认 BUSY# 按时拉低。依据 A：busy_irq() 的时间戳与 busy_falling。未收到或时间超期都跳过阶段 4。 */
        phase("busy-assert");                                                            /* 发布 busy-assert 以区分迟迟不拉低和迟迟不回高。 */
        int64_t left = MAX(0, start + ASSERT_MS - k_uptime_get());                       /* left 是发命令前起算的剩余毫秒预算，到期时用 0 立即检查通知。 */
        if(k_sem_take(&busy_falling, K_MSEC(left)))                                      /* 信号量等待结果非零表示预算内未取到通知。 */
        {
            err = -ETIMEDOUT;                                                            /* 记录下降沿超时，跳过回高检查并转到阶段 5。 */
        }
        else                                                                             /* 已收到 IRQ 通知，进一步用 ISR 记录的时刻校验。 */
        {
            assert_delay = (uint32_t)atomic_get(&busy_asserted_at) - (uint32_t)start;    /* 用无符号低 32 位差取得 ISR 相对触发的延迟，允许一次 uptime 回绕。 */
            if(assert_delay > ASSERT_MS)                                                 /* 即使收到通知，ISR 时间超出 ASSERT_MS 也要拒绝。 */
            {
                err = -ETIMEDOUT;                                                        /* 超期下降沿按启动超时记录，阶段 5 关闭中断。 */
            }
        }
    }

    if(!err)                                                                             /* 只有成功确认及时下降沿才开始等 BUSY# 回高。 */
    {
        /* 阶段 4｜等 BUSY# 回高。回高表示本轮刷新结束；GPIO 读取失败或到期仍低时按失败发布。 */
        int64_t asserted = start + assert_delay;                                         /* asserted 为发生下降沿的绝对毫秒，用于计算 BUSY 释放的期限。 */
        err     = wait_high("busy-release", asserted + READY_MS);                        /* 从下降沿算 READY_MS；0 表示已回高，负值由阶段 5 上报。 */

        busy_ms = k_uptime_get() - asserted;                                             /* 记录从实际拉低到退出等待的毫秒数，包含超时或读取失败的情况。 */
    }

    /* 阶段 5｜关闭中断并记录耗时。触发后几条路径都在此关闭观测；关闭失败也由调用方按错误收尾。 */
    int disable = gpio_pin_interrupt_configure(port, pin, GPIO_INT_DISABLE);             /* disable 保存关闭中断的返回码，避免覆盖触发或等待的首错。 */

    k_mutex_lock(&status_lock, K_FOREVER);                                               /* 锁住状态后一起更新 AUTO 计时和 BUSY# 计时。 */
    status.refresh_ms = k_uptime_get() - start;                                          /* refresh_ms 从 AUTO 发出前计到进入结果写入，含关中断耗时。 */
    status.busy_ms    = busy_ms;                                                         /* busy_ms 保存低电平测量；未进入回高等待时保留 0。 */

    k_mutex_unlock(&status_lock);                                                        /* 计时发布完成后放锁，允许 Shell 读取。 */
    return err ? err : disable;                                                          /* 优先返回触发或等待错误；前面成功时报告中断关闭结果。 */
}

/**
 * @brief                根据请求执行初始化、深睡、GC 或 DU 全帧刷新。
 * @param   request      [输入] 已受理的面板或阅读请求。
 * @param   reset_first  [输入] 深睡或故障态恢复时先复位初始化。
 * @param   file         [输入输出] 目标页句柄，已到页首；内置图案传 NULL。
 * @param   du           [输入] true 选原厂 DU 波形，false 选 GC。
 * @param   dual_target  [输入] 双帧对照的目标页码，从 1 开始；0 只写目标帧。
 * @retval               0 成功；初始化、文件、GPIO 或 BUSY 失败时返回对应负值。
 * @note                 阶段 1 初始化或恢复 → 2 确认空闲并按需深睡 → 3 装载刷新波形 → 4 写所需帧并刷新。
 */
static int operate(enum epd_request request, bool reset_first, struct fs_file_t *file,
                   bool du, uint32_t dual_target)
{
    /* 阶段 1｜初始化或恢复。复位重建 GPIO 与控制器的可用状态；显式 INIT 到此完成，失败时停止。 */
    if(request == EPD_INIT || reset_first)                                       /* 显式 INIT 或 reset_first 为真时进入复位；否则直接等空闲。 */
    {
        int err = initialize();                                                  /* err 保存初始化结果，失败时停止显示；成功后根据请求决定是否继续。 */
        if(err || request == EPD_INIT)                                           /* 初始化失败要上报；显式 INIT 成功也就此完成，恢复显示请求才继续。 */
        {
            return err;                                                          /* 返回初始化结果，失败由 worker 收尾。 */
        }
    }

    /* 阶段 2｜确认空闲并按需深睡。BUSY# 仍低时不可继续写命令；超时或读失败由 worker 发布故障。 */
    int err = wait_high("panel-idle", k_uptime_get() + READY_MS);                /* err 保存空闲检查结果，READY_MS 为从当前 uptime 起的等待预算。 */
    if(err)                                                                      /* BUSY# 未确认回高时跳过所有后续命令。 */
    {
        return err;                                                              /* 返回 GPIO 或等待错误，由 worker 标记 FAULT。 */
    }

    /* 发送控制器深睡指令。依据 B：原厂 EPD_sleep()；此路径维持板级供电，恢复显示时重新初始化。 */
    if(request == EPD_SLEEP)                                                     /* 只有 SLEEP 请求进深睡，其他请求继续加载波形和帧。 */
    {
        const uint8_t key = 0xa5;                                                /* key 是原厂 EPD_sleep() 使用的 A5 确认字节。 */

        phase("deep-sleep");                                                     /* 发布 deep-sleep 阶段，便于定位命令发送故障。 */
        return command(0x07, &key, 1);                                           /* 0x07 A5 要求控制器进入深睡；GPIO 结果交给 worker 决定 ASLEEP 或 FAULT。 */
    }

    /* 阶段 3｜装载刷新波形。依据 B：原厂 LUTGC()/LUTDU()；两者均装载五组 LUT，失败时跳过写帧。 */
    const uint8_t border = du ? 0xd7 : 0x97;                                     /* border 保存本次 0x50 边框参数，DU 取 D7，GC 取 97。 */
    const uint8_t (*lut)[42] = du ? du_lut : gc_lut;                             /* lut 指向选定的原厂波形表，每组恰好 42 B。 */

    phase(du ? "du-lut" : "gc-lut");                                             /* 根据实际波形发布 du-lut 或 gc-lut 阶段。 */
    err = command(0x50, &border, 1);                                             /* 将一字节边框参数写入 0x50；失败时跳过下面五组表。 */
    for(size_t i = 0; !err && i < ARRAY_SIZE(gc_lut); i++)                       /* i 按命令次序遍历五组 LUT，写入一旦失败立即停止。 */
    {
        err = command(0x20 + i, lut[i], sizeof(lut[i]));                         /* 0x20+i 依次写 VCOM、WW、BW、WB、BB 波形，保留本组的发送结果。 */
    }

    if(err)                                                                      /* 0x50 或任一波形表写入失败时不再写显存。 */
    {
        return err;                                                              /* 原样上报首个命令错误，worker 负责故障状态。 */
    }

    /* 阶段 4｜写所需帧并刷新。双帧先用 0x10 写 book.page，再定位目标页并用 0x13 写入，单帧直接写 0x13。
     * 依据 A：EPD3_V1_3_READER_ABA_RESULT 的传输对照。控制器如何使用 0x10 的内容参与 DU 尚未核实。
     */
    if(dual_target)                                                              /* 非零 dual_target 表示双帧读取并给出目标页；0 从当前位置直接写新图。 */
    {
        phase("write-previous");                                                 /* 发布旧图写入阶段，定位与发送错误都可在此查到。 */
        err = fs_seek(file, (book.page - 1) * PAGE_BYTES, FS_SEEK_SET);          /* 从文件起始定位到 book.page 的页首；非零表示定位失败。 */
        if(!err)                                                                 /* 只有上一页的定位成功才发送旧图 RAM。 */
        {
            err = send_frame(0x10, request, file);                               /* 0x10 写上一成功页；FS 或 GPIO 出错会跳过目标页定位和 AUTO。 */
        }

        if(!err)                                                                 /* 旧图写满才允许移动游标到目标页。 */
        {
            err = fs_seek(file, (dual_target - 1) * PAGE_BYTES, FS_SEEK_SET);    /* 用双帧目标页码计算文件内偏移；定位失败不得改写目标帧。 */
        }

        if(err)                                                                  /* 旧帧传输或任一定位失败时停止本次刷新。 */
        {
            return err;                                                          /* 保留文件或 GPIO 首错，由 worker 清理并作废历史。 */
        }
    }

    /* 提交显示。AUTO 只在所有要求的帧都成功写入后发送，缺帧时保留错误并由 worker 处理。 */
    phase("write-image");                                                        /* 发布 write-image，开始写目标页或内置图案。 */
    err = send_frame(0x13, request, file);                                       /* 将目标内容写到 0x13；err 非零时不触发 AUTO。 */
    return err ? err : refresh();                                                /* 所需帧均写完才调用 refresh() 发送一次 AUTO；保留失败阶段的错误。 */
}

/**
 * @brief            验证 NOR 文件并定位到目标页，完成前不访问面板。
 * @param   request  [输入] 打开、下一页或上一页。
 * @param   next     [输入输出] 非空；初始为已发布阅读快照，写入候选路径、页码和页数。
 * @param   opened   [输出] 非空，调用方先置 false；新开文件时置 true，worker 据此清理。
 * @retval           0 定位成功，-EBADF 未打开书，-EBUSY 须先关旧书。
 *                   -EINVAL 点阵格式错误，-ERANGE 已达首页或末页，其他负值由文件系统返回。
 * @note             阶段 1 选择书籍路径 → 2 校验文件与页界 → 3 取得只读句柄 → 4 定位目标页。
 */
static int prepare_page(enum epd_request request, struct epd_reader_status *next,
                        bool *opened)
{
    /* 阶段 1｜选择书籍路径。沿用 worker 的请求所有权；不同路径必须先关旧书，避免丢失仍需关闭的句柄。 */
    const bool opening = request == EPD_BOOK_OPEN;                                            /* opening 区分首开与相邻页翻页，首开随后从第 1 页显示。 */
    const char *path   = opening ? pending_path : book.path;                                  /* path 指向入队路径副本或已公开的 book.path，worker 本轮独占使用。 */

    phase("reader-file");                                                                     /* 发布 reader-file，以下文件校验不访问面板。 */
    if(!opening && !book.page)                                                                /* 非 OPEN 且没有已成功显示页时无法计算相邻页，拒绝操作。 */
    {
        return -EBADF;                                                                        /* 未打开可翻页的书；原有句柄与屏面保持现状。 */
    }

    if(opening && book.path[0] && strcmp(book.path, path))                                    /* OPEN、已有路径且新旧路径不同才拒绝替换；同路径复用句柄。 */
    {
        phase("close-current-book");                                                          /* 发布 close-current-book，告知调用方先执行 CLOSE。 */
        return -EBUSY;                                                                        /* 旧文件仍由 worker 持有，本轮不释放或替换它。 */
    }

    /* 阶段 2｜校验文件与页界。依据 A：fs_stat() 只查询目录项；确保可按固定长度定位页，非法文件在打开前被拒绝。 */
    struct fs_dirent entry;                                                                   /* entry 接收 fs_stat() 输出的目录项类型与字节长度。 */
    int err = fs_stat(path, &entry);                                                          /* err 保存路径查询结果；成功后才能读取 entry。 */
    if(err)                                                                                   /* 目录项不可访问时跳过长度、页界和句柄操作。 */
    {
        return err;                                                                           /* 原样返回 FS 查询错误，由 worker 发布结果。 */
    }

    /* 按顺序拒绝：① 类型不是常规文件；② 长度为 0；
     * ③ 长度超过本驱动限制 INT32_MAX；④ 长度对 54,000 B 有余数。
     */
    if(entry.type != FS_DIR_ENTRY_FILE || !entry.size || entry.size > INT32_MAX ||
       entry.size % PAGE_BYTES)
    {
        return -EINVAL;                                                                       /* 文件无法按定长页解释，本轮不刷新。 */
    }

    uint32_t pages = entry.size / PAGE_BYTES;                                                 /* pages 用文件字节数除以 PAGE_BYTES，得到总页数。 */
    if(!opening && pages != book.pages)                                                       /* 非 OPEN 时要求总页数仍与已打开记录相同，变化则拒绝继续翻。 */
    {
        return -EINVAL;                                                                       /* 页数变化视为文件格式不符，本轮保留原页与句柄。 */
    }

    if(request == EPD_BOOK_PREV && book.page == 1)                                            /* PREV 从第 1 页再向前会越界；其余请求继续校验。 */
    {
        phase("first-page");                                                                  /* 发布 first-page，说明拒绝发生在书籍首页。 */
        return -ERANGE;                                                                       /* 首页无法前翻，记录页界错误，不移动游标。 */
    }

    if(request == EPD_BOOK_NEXT && book.page == pages)                                        /* NEXT 且当前页已达到 pages 时没有下一页。 */
    {
        phase("last-page");                                                                   /* 发布 last-page，说明拒绝发生在书籍末页。 */
        return -ERANGE;                                                                       /* 末页无法后翻，记录页界错误，不移动游标。 */
    }

    /* 阶段 3｜取得只读句柄。依据 A：fs_file_t_init()/fs_open()；用 opened 把本轮新增句柄的清理责任交给 worker。 */
    if(!book.path[0])                                                                         /* book.path 为空才申请新句柄，否则复用已持有的文件。 */
    {
        fs_file_t_init(&book_file);                                                           /* 清理句柄结构的初始状态，满足 fs_open() 的调用约定。 */
        err = fs_open(&book_file, path, FS_O_READ);                                           /* 用 FS_O_READ 打开 NOR 文件；err 非零表示没有完成本次打开。 */
        if(err)                                                                               /* 打开失败不登记所有权，由 worker 发布文件错误。 */
        {
            return err;                                                                       /* 原样上报打开失败，已有书籍与面板状态不受影响。 */
        }

        *opened = true;                                                                       /* 登记本轮已新开句柄；后续定位或显示失败时由 worker 关闭。 */
    }

    /* 阶段 4｜定位目标页。页码从 1 开始，偏移为 (页码−1)×PAGE_BYTES；候选状态在显示完成前不公开。 */
    next->page = opening ? 1 : (request == EPD_BOOK_NEXT ? book.page + 1 : book.page - 1);    /* OPEN 从第 1 页开始，NEXT 加一页，PREV 减一页。 */
    next->pages = pages;                                                                      /* 候选总页数来自通过校验的文件长度。 */

    if(opening)                                                                               /* 只有 OPEN 需登记路径，NEXT/PREV 沿用已发布的路径。 */
    {
        strcpy(next->path, path);                                                             /* 复制已经验长的路径进候选状态，成功发布后供状态查询和句柄管理使用。 */
    }

    return fs_seek(&book_file, (next->page - 1) * PAGE_BYTES, FS_SEEK_SET);                   /* 以 FS_SEEK_SET 从文件起点定位目标页；非零时由 worker 回滚并清理新句柄。 */
}

/**
 * @brief       串行执行 Shell 请求，提交面板结果和最后一次成功的阅读进度。
 * @param   p1  [输入] 线程启动参数，本函数不使用。
 * @param   p2  [输入] 线程启动参数，本函数不使用。
 * @param   p3  [输入] 线程启动参数，本函数不使用。
 * @retval      无，线程常驻。
 * @note        由 K_THREAD_DEFINE 静态启动；enqueue() 写完请求后用 request_pending 通知。
 * @note        阶段 1 取得请求快照 → 2 取得唤醒锁 → 3 执行请求 → 4 回滚失败并释放资源 → 5 发布结果。
 */
static void worker(void *p1, void *p2, void *p3)
{
    /* 常驻串行处理。面板只有一组写线和一根 BUSY#，由一个线程等待并发起操作，可防止 Shell 请求交错发送。 */
    while(true)                                                                        /* 每轮处理一条请求，结束后回到信号量等待下一条。 */
    {
        /* 阶段 1｜取得请求快照。enqueue() 写完单槽才给信号量；status.running 在发布结束前拒绝再次入队，pending_path 因此可直接使用。 */
        k_sem_take(&request_pending, K_FOREVER);                                       /* 等待 enqueue() 通知；没有请求时阻塞，直到有待消费的槽位。 */

        k_mutex_lock(&status_lock, K_FOREVER);                                         /* 与提交方、查询方共用 status_lock，确保快照来自同一次发布。 */
        
        enum epd_request request      = pending;                                       /* request 记录本轮待处理的枚举，后续分派都用这一份。 */
        enum panel_state result       = panel_state;                                   /* result 取当前面板状态，作为是否需要复位及发布结果的起点。 */
        struct epd_reader_status next = book;                                          /* next 初始为已发布阅读状态，后续先修改候选副本。 */

        k_mutex_unlock(&status_lock);                                                  /* 完成快照后放锁，后续 NOR 操作和 BUSY 等待在锁外执行。 */

        /* 阶段 2｜取得唤醒锁。依据 A：sys_wake_lock() 的 FULL_WAKE_LOCK 约定；避免自动休眠打断文件读取或面板时序，失败则直接发布。 */
        phase("wake-lock");                                                            /* 发布 wake-lock 阶段，拿锁失败时日志仍可定位。 */

        bool reading = request >= EPD_BOOK_OPEN && request <= EPD_BOOK_PREV;           /* reading 在 OPEN 到 PREV 闭区间置真，对应三条要准备目标页的请求。 */
        bool opened  = false;                                                          /* opened 初始为 false，prepare_page() 成功新开文件后置 true。 */
        bool touched = false;                                                          /* touched 初始为 false，进入 operate() 前置 true，表示面板可能被访问。 */

        int err      = sys_wake_lock(FULL_WAKE_LOCK);                                  /* err 为完整唤醒锁申请结果；0 表示取得，非零直接去阶段 5。 */

        if(!err)                                                                       /* 只在取得唤醒锁时执行操作，申请失败没有需要归还的锁。 */
        {
            /* 阶段 3｜执行请求。关书和偏好命令只更新阅读会话；显示请求先准备好数据，再进入硬件路径，错误由阶段 4 回滚。 */
            if(request == EPD_BOOK_CLOSE)                                              /* CLOSE 单独处理文件释放，其余请求走后续分派。 */
            {
                /* 关闭文件并保留屏上画面。依据 A：fs_close()；关闭失败时句柄仍可重试，成功关闭后只保留用户偏好。 */
                phase("reader-close");                                                 /* 发布 reader-close，供查询定位文件关闭结果。 */
                err = fs_close(&book_file);                                            /* 成功关闭返回 0；失败时 fs_close() 保留句柄的挂载引用。 */
                if(!err)                                                               /* 确认关闭成功才清空书籍记录，否则由阶段 4 保留路径。 */
                {
                    /* 保留 prefer_du（波形偏好）和 dual_frames（DU 帧数偏好）。
                     * 其余字段由复合字面量清零，取消原书页码、路径、计数与历史。
                     */
                    next = (struct epd_reader_status){ .prefer_du = book.prefer_du,
                                                       .dual_frames = book.dual_frames };
                }
            }
            else if(request == EPD_BOOK_MODE_GC || request == EPD_BOOK_MODE_DU)        /* MODE_GC 和 MODE_DU 都只改波形偏好，其余请求继续分派。 */
            {
                /* 更新后续翻页的波形偏好。它只参与下一次波形选择，本轮不传帧。 */
                phase("reader-mode");                                                  /* 发布 reader-mode，区分偏好变更和实际翻页结果。 */
                next.prefer_du = request == EPD_BOOK_MODE_DU;                          /* MODE_DU 置允许 DU 的偏好，MODE_GC 清除它。 */
            }
            else if(request == EPD_BOOK_SINGLE || request == EPD_BOOK_DUAL)            /* SINGLE 和 DUAL 都只改帧数偏好，其余请求进入文件或面板操作。 */
            {
                /* 更新 DU 的传帧方式。它只在下次确实选中 DU 时生效，本轮不传帧。 */
                phase("reader-frames");                                                /* 发布 reader-frames，供 Shell 确认偏好变更。 */
                next.dual_frames = request == EPD_BOOK_DUAL;                           /* DUAL 请求置双帧偏好，SINGLE 清除；仅实际使用 DU 时读取。 */
            }
            else                                                                       /* 其他请求为初始化、测试图案、深睡或读页，走共享面板路径。 */
            {
                if(reading)                                                            /* reading 为真时先校验并定位文件；其余请求不创建文件操作。 */
                {
                    /* 准备目标页并登记是否取得新句柄。文件校验或定位失败发生在面板操作之前，不改变已显示画面。 */
                    err = prepare_page(request, &next, &opened);                       /* err 承接文件准备结果；0 表示游标已到目标页，非零时跳过面板。 */
                }

                if(!err)                                                               /* 读页准备成功或无需文件时才进入面板路径，文件错误直接走阶段 4。 */
                {
                    /* 选择 DU 须同时满足：① reading 为读页请求；② request 不是首开 OPEN；③ 面板 result 为 READY；
                     * ④ book.prefer_du 允许 DU；⑤ book.history_valid 为真；⑥ book.du_count 小于 DU_LIMIT。任一不符则用 GC 路径准备后续显示。
                     */
                    bool du   = reading && request != EPD_BOOK_OPEN && result == READY && book.prefer_du && book.history_valid && book.du_count < DU_LIMIT;
                    bool dual = du && book.dual_frames;                                /* 只有实际选 DU 且用户选择双帧才传旧页和目标页，否则只写目标帧。 */

                    touched = true;                                                    /* 从调用 operate() 起保守认定面板可能受影响，供失败路径决定历史是否可沿用。 */

                    /* 按请求访问面板：ASLEEP 或 FAULT 时先重建，读页才传 book_file，du 决定刷新波形。
                     * 第五参是双帧的目标页码 next.page，0 表示不发送额外旧帧；旧页码在 operate() 内取 book.page。
                     */
                    err = operate(request, result == ASLEEP || result == FAULT, reading ? &book_file : NULL, du, dual ? next.page : 0);

                    /* 收尾释放 CS#。设备已绑定时即尝试拉高；端口指针存在只表示端口已绑定，释放失败要纳入本轮结果。 */
                    if(ports[EPD_CS_GPIO / 32])                                        /* 仅在 CS# 所属 GPIO 设备指针存在时尝试释放片选；否则跳过此收尾。 */
                    {
                        int deselect = drive(EPD_CS_GPIO, 1);                          /* deselect 单独记录 CS# 拉高结果，避免直接覆盖操作错误。 */

                        if(!err)                                                       /* 仅在面板操作成功时采用片选释放的结果。 */
                        {
                            err = deselect;                                            /* 释放成功维持 0，失败将 GPIO 错误并入本轮结果。 */
                        }
                    }

                    /* 派生面板状态与历史标志。刷新后的状态用于下一次接纳和波形选择，失败时下次显示需重建。 */
                    result = err ? FAULT : (request == EPD_SLEEP ? ASLEEP : READY);    /* 操作或收尾失败进 FAULT；深睡成功进 ASLEEP，其余成功进 READY。 */
                    next.history_valid = reading && !err;                              /* 只有读页且全部成功才建立可用于 DU 的历史；其他面板操作令历史失效。 */

                    if(reading && !err)                                                /* 成功完成读页后才更新末次波形、帧数和连续 DU 次数。 */
                    {
                        next.last_du   = du;                                           /* last_du 记录本轮实际使用 DU 还是 GC，供查询显示 last。 */
                        next.last_dual = dual;                                         /* last_dual 记录本轮是否写了旧图和新图两帧。 */
                        next.du_count  = du ? book.du_count + 1 : 0;                   /* DU 成功在旧计数上加一，GC 成功清零，供下次翻页限次。 */
                    }
                }
            }

            /* 阶段 4｜回滚失败并释放资源。保留上一成功页，同时按面板访问情况作废历史、按句柄所有权收回文件；失败结果交给阶段 5。 */
            if(err)                                                                    /* err 非零就丢弃候选进度；成功则留待阶段 5 发布。 */
            {
                next = book;                                                           /* 恢复上次公开的路径和成功页码，供查询及重试。 */

                if(touched)                                                            /* 进入过面板流程才需作废历史；纯文件失败可保留上一帧历史。 */
                {
                    next.history_valid = false;                                        /* 强制后续翻页走 GC 重建基线。 */
                }

                /* 回收本轮取得的文件。依据 A：fs_close() 失败保留挂载引用；若失败则记下路径，供 CLOSE 重试。 */
                if(opened && fs_close(&book_file))                                     /* 仅尝试关闭本轮新开的句柄；关闭失败时进入路径保留分支。 */
                {
                    strcpy(next.path, pending_path);                                   /* 复制新开的路径以匹配仍持有的句柄，后续可用 CLOSE 重试。 */
                }
            }

            /* 归还阶段 2 的系统唤醒锁，使系统可按策略休眠；阶段 5 只发布结果。 */
            sys_wake_unlock(FULL_WAKE_LOCK);                                           /* 归还已取得的 FULL_WAKE_LOCK，成功与失败均执行一次。 */
        }

        /* 阶段 5｜发布结果。在状态锁内提交面板与书籍状态并打印日志，保证一笔结果完整；读 NOR 和 BUSY 等待都在锁外。 */
        k_mutex_lock(&status_lock, K_FOREVER);                                         /* 重新取得 status_lock，避免新的排队操作拆开这次发布。 */
        panel_state     = result;                                                      /* panel_state 供下一次请求校验权限并判断是否复位。 */
        book            = next;                                                        /* book 接收成功更新或阶段 4 回滚后的记录。 */
        status.error    = err;                                                         /* status.error 对外公布首个操作错误；0 为成功。 */
        status.total_ms = k_uptime_get_32() - queued_at;                               /* status.total_ms 用低 32 位 uptime 差记录入队至结果发布的毫秒数。 */
        status.running  = false;                                                       /* 清除在途标志；解锁后允许下一条请求进入单槽。 */

        /* 输出面板状态、末阶段、错误和毫秒计时；刷新尚未成功时也可据此定位失败步骤。 */
        printk("EPD %s phase=%s err=%d image_ms=%u refresh_ms=%u busy_ms=%u total_ms=%u\n", state_names[panel_state], status.phase, status.error, status.image_ms, status.refresh_ms, status.busy_ms, status.total_ms);

        if(request >= EPD_BOOK_OPEN)                                                   /* 从 OPEN 起的阅读类操作附加书籍日志，其他操作只有面板总览。 */
        {
            /* 输出成功页、波形偏好与末次实际使用、DU 历史及旧新帧计时，便于对应 Shell 的翻页结果。 */
            printk("EPD book %s page=%u/%u mode=%s last=%s du=%u history=%d frames=%s old=%ums new=%ums\n", next.path, next.page, next.pages, next.prefer_du ? "du" : "gc", next.last_du ? "du" : "gc", next.du_count, next.history_valid, next.last_dual ? "dual" : "single", status.old_ms, status.new_ms);
        }

        k_mutex_unlock(&status_lock);                                                  /* 松开发布锁后回到循环顶部，等待下一次通知。 */
    }
}

/* Zephyr 静态创建常驻 worker，3072 B 栈（含文件系统调用）、优先级 10、启动延时 0；以信号量等待任务而不占用 Shell。 */
K_THREAD_DEFINE(epd_worker, 3072, worker, NULL, NULL, NULL, 10, 0, 0);
