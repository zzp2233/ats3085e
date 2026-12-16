/* epd Shell 命令入口。根据登记表校验参数个数，将操作提交给墨水屏 worker，
 * 并把请求接纳与执行完成分别通过 Shell 输出和驱动状态展示。面板时序见 epd_se0390nqz02.c 文件头。
 */
#include <errno.h>              /* 提供参数错误和单槽忙错误的标准错误码。 */
#include <string.h>             /* 提供模式、命令和图案名的完整字符串比较。 */
#include <shell/shell.h>        /* 提供命令登记、参数数量校验和 Shell 输出接口。 */
#include "epd_reflow.h"         /* 提供长 TXT 命令的专用提交入口。 */
#include "epd_se0390nqz02.h"    /* 提供异步操作及状态快照接口。 */

/**
 * @brief          输出异步请求的接纳结果并原样返回状态码。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   err    [输入] epd_submit() 或 epd_reader_open() 返回的接纳状态。
 * @retval         原样返回 err，0 表示已排队。
 * @note           实际操作完成后由 worker 打印终态。
 */
static int report_submission(const struct shell *shell, int err)
{
    /* 报告入队结果。Shell 回调此时只知道请求是否被接纳；被拒绝时无需回收 worker 资源。 */
    if(err == -EBUSY)                                                                    /* -EBUSY 表示前一轮仍占单槽，提示等待后再试。 */
    {
        shell_error(shell, "Panel operation in progress");                               /* 当前请求没有入队，现有操作继续执行。 */
    }
    else if(err)                                                                         /* 其余非零为参数或面板状态拒绝，走通用错误提示。 */
    {
        shell_error(shell, "Panel unavailable (%d), use epd status / epd init", err);    /* 输出原始错误码和状态查询、初始化入口。 */
    }
    else                                                                                 /* err 为 0 时确认已排队，执行结果由 worker 发布。 */
    {
        shell_print(shell, "EPD queued");                                                /* 告知调用方可通过状态查询跟踪请求。 */
    }

    return err;                                                                          /* 返回原接纳错误或 0 给 Shell 框架。 */
}

/**
 * @brief            提交无需路径的操作，将接纳结果输出到 Shell。
 * @param   shell    [输入] 当前 Shell 实例。
 * @param   request  [输入] 不含打开书籍操作的有效枚举。
 * @retval           沿用 epd_submit()，0 表示已排队。
 * @note             路径请求由 cmd_reader_open() 分派。
 */
static int submit(const struct shell *shell, enum epd_request request)
{
    /* 提交无需路径的请求。面板忙或状态不允许时由驱动拒绝，无需等待刷屏。 */
    return report_submission(shell, epd_submit(request));    /* epd_submit() 校验并排队，report_submission() 负责打印且保留其返回码。 */
}

/**
 * @brief          实现 epd status，读取并打印一份锁保护的状态快照。
 * @param   shell  [输入] 当前 UART Shell 实例。
 * @param   argc   [输入] 参数个数（含子命令），由 Shell 登记表检查。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。
 * @retval         0 表示状态打印完成。
 * @note           此命令不使用额外参数，即使正在刷新也可读。
 */
static int cmd_status(const struct shell *shell, size_t argc, char **argv)
{
    /* 读取面板快照。操作可能还在进行，读取后按同一时点的字段打印。 */
    struct epd_status status;    /* status 接收当前操作的阶段、结果和计时快照。 */

    epd_get_status(&status);     /* 状态锁在 epd_get_status() 内释放后才打印。 */

    /* 输出面板状态、在途标志、阶段、错误码和毫秒计时，便于定位传输或 BUSY# 等待异常。 */
    shell_print(shell, "state=%s running=%u phase=%s err=%d image_ms=%u refresh_ms=%u busy_ms=%u", status.state, status.running, status.phase, status.error, status.image_ms, status.refresh_ms, status.busy_ms);

    return 0;
}

/**
 * @brief          实现 epd init，请求以原厂序列重建面板状态。
 * @param   shell  [输入] 当前 UART Shell 实例。
 * @param   argc   [输入] 参数个数（含子命令），由 Shell 登记表检查。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。
 * @retval         沿用 epd_submit() 的请求接纳结果。
 * @note           冷启和 FAULT 后都可提交此命令。
 */
static int cmd_init(const struct shell *shell, size_t argc, char **argv)
{
    /* 接纳显式初始化请求。冷启动或 FAULT 时可使用，已有请求在途时返回忙。 */
    return submit(shell, EPD_INIT);    /* 上报 EPD_INIT 的接纳结果，实际复位及旧图初始化由 worker 执行。 */
}

/**
 * @brief          实现 epd sleep，请求在面板空闲后进入深睡。
 * @param   shell  [输入] 当前 UART Shell 实例。
 * @param   argc   [输入] 参数个数（含子命令），由 Shell 登记表检查。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。
 * @retval         沿用 epd_submit() 的请求接纳结果。
 * @note           深睡成功后的下一次显示会自动复位初始化。
 */
static int cmd_sleep(const struct shell *shell, size_t argc, char **argv)
{
    /* 请求控制器进入深睡。状态已为 ASLEEP 或有请求在途时由驱动拒绝。 */
    return submit(shell, EPD_SLEEP);    /* 上报 EPD_SLEEP 的接纳结果；worker 确认 BUSY# 空闲后发送深睡命令。 */
}

/**
 * @brief          实现 epd show <图案>，按名称查找显示请求并提交。
 * @param   shell  [输入] 当前 UART Shell 实例。
 * @param   argc   [输入] 参数个数（含子命令），由 Shell 登记表检查。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。 argv[1] 为图案名称。
 * @retval         0 表示已排队，-EINVAL 表示图案名无效，其他错误沿用 epd_submit()。
 * @note           SHELL_CMD_ARG(show) 要求两个参数，故可直接访问 argv[1]。
 */
static int cmd_show(const struct shell *shell, size_t argc, char **argv)
{
    /* 绑定图案名和数据源。名称对应的枚举须能由驱动生成或找到点阵，否则不能提供预期图案。 */
    static const struct {
        const char *name;                                                           /* name 保存 Shell 接受的完整图案名。 */
        enum epd_request request;                                                   /* request 保存与名称绑定的驱动枚举。 */
    } patterns[] = {
        { "white", EPD_WHITE }, { "black", EPD_BLACK },                             /* white、black 分别用白色、黑色数据填充有效区。 */
        { "border", EPD_BORDER }, { "checker", EPD_CHECKER },                       /* border 用于检查画面方向，checker 用于检查像素排列。 */
        { "moon", EPD_MOON }, { "cat", EPD_CAT }, { "train", EPD_TRAIN },           /* moon、cat、train 分别映射三个内置只读点阵。 */
    };

    /* 查找完整名称。SHELL_CMD_ARG 校验了 argv[1] 存在；未知图案不进入面板路径。 */
    for(size_t i = 0; i < ARRAY_SIZE(patterns); i++)                                /* i 遍历全部已注册名称，命中即提前结束。 */
    {
        if(strcmp(argv[1], patterns[i].name) == 0)                                  /* argv[1] 与表项名完整相同才提交，部分匹配继续搜索。 */
        {
            return submit(shell, patterns[i].request);                              /* 将该表项的显示请求入队并返回接纳结果。 */
        }
    }

    /* 报告图案参数错误，保持已显示内容。 */
    shell_error(shell, "Use white, black, border, checker, moon, cat or train");    /* 图案未命中时显示支持的名称，帮助用户纠正参数。 */
    return -EINVAL;                                                                 /* 报告无效图案，本次未向 worker 提交。 */
}

/**
 * @brief          实现 epd reader open，将 NOR 文件路径提交给 worker。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 包含子命令的参数个数，由注册表验证。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。 argv[1] 为文件路径。
 * @retval         沿用 epd_reader_open() 的接纳结果。
 * @note           驱动入队时复制路径。文件校验与第一页 GC 的最终结果由 worker 发布。
 */
static int cmd_reader_open(const struct shell *shell, size_t argc, char **argv)
{
    /* 提交 NOR 打开请求。SHELL_CMD_ARG 保证路径参数存在；文件与第一页刷新失败由 worker 发布。 */
    return report_submission(shell, epd_reader_open(argv[1]));    /* 把 argv[1] 交给 epd_reader_open() 校验并复制，返回本次接纳结果。 */
}

/**
 * @brief          实现 epd reader mode，设定后续翻页优先波形。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 包含子命令的参数个数，由注册表验证。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。 argv[1] 为 gc 或 du。
 * @retval         无效模式返回 -EINVAL；否则沿用提交结果。
 * @note           这条命令不刷新当前画面，DU 仍受历史与次数门槛约束。
 */
static int cmd_reader_mode(const struct shell *shell, size_t argc, char **argv)
{
    /* 解析后续翻页的波形偏好。表项保证 argv[1] 存在，未知模式不占用请求槽。 */
    if(!strcmp(argv[1], "du"))                     /* argv[1] 完整等于 du 时选允许 DU 的偏好，否则继续匹配 gc。 */
    {
        return submit(shell, EPD_BOOK_MODE_DU);    /* 提交 DU 偏好；worker 下一次读页还需验证历史和计数。 */
    }

    if(!strcmp(argv[1], "gc"))                     /* argv[1] 完整等于 gc 时选 GC，否则说明模式不受支持。 */
    {
        return submit(shell, EPD_BOOK_MODE_GC);    /* 提交 GC 偏好；本命令不刷新面板。 */
    }

    /* 拒绝未知模式，提示可执行值以便重新提交。 */
    shell_error(shell, "Use gc or du");            /* 向调用方报告两个可用模式。 */
    return -EINVAL;                                /* 无效模式直接返回，偏好和面板都未更新。 */
}

/**
 * @brief          分派 epd reader 的 next、prev 或 close 操作。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 包含子命令的参数个数，由注册表验证。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。
 * @retval         沿用 epd_submit() 的接纳结果。
 * @note           这些表项不需要额外参数，页界与句柄状态由 worker 检查。
 */
static int cmd_reader_step(const struct shell *shell, size_t argc, char **argv)
{
    /* 按登记的子命令分派文件操作。close 释放文件，next/prev 保留句柄并由 worker 检查相邻页是否存在。 */

    /* 分派点阵书架和单页 TXT 请求。各表项均无额外参数，worker 负责读盘及实际刷新。 */
    /* txt 生成固定源文的一页诊断点阵。 */
    if(!strcmp(argv[0], "txt"))
    {
        return submit(shell, EPD_TXT_PAGE);
    }

    /* list 打印已验证的书架目录和保存页。 */
    if(!strcmp(argv[0], "list"))
    {
        return submit(shell, EPD_SHELF_LIST);
    }

    /* resume 恢复最近保存的 BIN 书。 */
    if(!strcmp(argv[0], "resume"))
    {
        return submit(shell, EPD_SHELF_RESUME);
    }

    if(!strcmp(argv[0], "close"))                                                      /* argv[0] 为 close 时单独提交关闭；其余已登记的是 next 或 prev。 */
    {
        return submit(shell, EPD_BOOK_CLOSE);                                          /* 提交 CLOSE，由 worker 关闭句柄并保留屏上画面。 */
    }

    return submit(shell, !strcmp(argv[0], "next") ? EPD_BOOK_NEXT : EPD_BOOK_PREV);    /* next 选择下一页；共享入口的另一合法表项 prev 选择上一页。 */
}

/**
 * @brief          实现 epd reader frames，选择后续 DU 对照所送的帧数。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 包含子命令的参数个数，由注册表验证。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。 argv[1] 为 single 或 dual。
 * @retval         无效模式返回 -EINVAL；否则沿用提交结果。
 * @note           设定只影响后续实际使用 DU 的翻页。
 */
static int cmd_reader_frames(const struct shell *shell, size_t argc, char **argv)
{
    /* 解析 DU 帧数偏好。该设置只参与后续 DU，不能单独触发显示。 */
    if(!strcmp(argv[1], "single"))                /* argv[1] 完整等于 single 时选单帧，否则匹配 dual。 */
    {
        return submit(shell, EPD_BOOK_SINGLE);    /* 提交单帧偏好，后续 DU 只传目标图。 */
    }

    if(!strcmp(argv[1], "dual"))                  /* argv[1] 完整等于 dual 时选双帧，其余值不受支持。 */
    {
        return submit(shell, EPD_BOOK_DUAL);      /* 提交双帧偏好，后续 DU 先传旧图再传新图。 */
    }

    /* 拒绝未知帧数模式，提示合法输入。 */
    shell_error(shell, "Use single or dual");     /* 显示两个接受的模式，供调用方纠正。 */
    return -EINVAL;                               /* 无效帧数参数不入队，保留先前偏好。 */
}

/**
 * @brief          打印文件、最后成功页、波形和面板计时的同一快照。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 包含子命令的参数个数，由注册表验证。
 * @param   argv   [输入] 参数数组，argv[0] 为子命令名。
 * @retval         0 表示快照已打印。
 * @note           区分所选模式与实际结果；设备正在刷新时也可读取。
 */
static int cmd_reader_status(const struct shell *shell, size_t argc, char **argv)
{
    /* 读取同一时点的书籍与面板快照，避免将新页码和上一轮计时混在一起。 */
    struct epd_reader_status book;           /* book 接收路径、最后成功页、偏好与历史标志。 */
    struct epd_status panel;                 /* panel 接收同一次发布的刷新阶段、错误和计时。 */

    epd_reader_get_status(&book, &panel);    /* 在驱动内一次取两份快照，释放状态锁后才能开始打印。 */

    /* 输出书籍状态：空路径显示 -；尚无成功页时 last 为 none，否则按 last_du 输出实际波形。 */

    /* 同时打印已经显示和已经写盘的页码，并带上 dirty 和上次保存错误。 */
    shell_print(shell, "id=%u displayed=%u saved=%u dirty=%u save_err=%d", book.id, book.page, book.saved_page, book.dirty, book.save_error);
    shell_print(shell, "path=%s page=%u/%u mode=%s last=%s du_count=%u history=%u", book.path[0] ? book.path : "-", book.page, book.pages, book.prefer_du ? "du" : "gc", book.page ? (book.last_du ? "du" : "gc") : "none", book.du_count, book.history_valid);

    /* 输出在途标志、当前阶段和面板计时，诊断失败时同时读取 err 与 phase。 */
    shell_print(shell, "state=%s running=%u phase=%s err=%d image_ms=%u refresh_ms=%u busy_ms=%u", panel.state, panel.running, panel.phase, panel.error, panel.image_ms, panel.refresh_ms, panel.busy_ms);

    /* 输出 DU 帧数偏好和上次帧数；无成功页时 last_frames 为 0，有成功页时按 last_dual 选择 1 或 2。 */
    shell_print(shell, "du_frames=%s last_frames=%u old_ms=%u new_ms=%u total_ms=%u", book.dual_frames ? "dual" : "single", book.page ? (book.last_dual ? 2 : 1) : 0, panel.old_ms, panel.new_ms, panel.total_ms);

    return 0;
}

/* reader 子表限定参数数量：open/mode/frames 各接一个值，其余只接子命令。 */
SHELL_STATIC_SUBCMD_SET_CREATE(reader_commands,
    SHELL_CMD_ARG(txt, NULL, "Render /NOR:/books/PAGE.TXT using /NOR:/books/FONT32.BIN", cmd_reader_step, 1, 0),    /* txt 无额外参数，使用固定文本与字库文件。 */
    SHELL_CMD_ARG(list, NULL, "List books and saved pages", cmd_reader_step, 1, 0),                                 /* list 不接参数，输出 BIN 书目和保存位置。 */
    SHELL_CMD_ARG(resume, NULL, "Open most recently saved book", cmd_reader_step, 1, 0),                            /* resume 由 worker 根据最近保存的书号定位。 */
    SHELL_CMD_ARG(open, NULL, "Open shelf index or /NOR:/path (page 1)", cmd_reader_open, 2, 0),                    /* open 接收一项 NOR 路径或点阵书架序号。 */
    SHELL_CMD_ARG(next, NULL, "Show the next page", cmd_reader_step, 1, 0),                                         /* next 无位置参数，由 worker 计算当前页加一。 */
    SHELL_CMD_ARG(prev, NULL, "Show the previous page", cmd_reader_step, 1, 0),                                     /* prev 无位置参数，由 worker 计算当前页减一。 */
    SHELL_CMD_ARG(close, NULL, "Close book and retain displayed image", cmd_reader_step, 1, 0),                     /* close 无位置参数，交由共用入口关闭文件。 */
    SHELL_CMD_ARG(mode, NULL, "Select gc or du for subsequent turns", cmd_reader_mode, 2, 0),                       /* mode 需要一个波形名称。 */

    /* frames 要求一个帧数模式名，由 cmd_reader_frames() 校验并提交。 */
    SHELL_CMD_ARG(frames, NULL, "DU comparison: single (vendor) or dual (previous + target)",
                  cmd_reader_frames, 2, 0),
    SHELL_CMD_ARG(status, NULL, "Report book, page, waveform and timings", cmd_reader_status, 1, 0),                /* status 无额外参数，只读两份快照。 */
    SHELL_SUBCMD_SET_END                                                                                            /* reader 子命令表结束标记。 */
);

/**
 * @brief          分派 Shell 的长 TXT 请求。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 参数数含子命令。
 * @param   argv   [输入] argv[0] 为名称，argv[1] 按命令可选。
 * @retval         0 已入队，负值为命令或接纳错误。
 */
static int cmd_flow(const struct shell *shell, size_t argc, char **argv)
{
    /* 按 Shell 子命令名映射 TXT 请求枚举。参数是否存在由 argc 判定，实际范围由提交入口检查。 */
    static const struct
    {
        const char *name;
        enum epd_request op;
    } commands[] = {
        { "open", EPD_FLOW_OPEN },                                                                          /* open 按 1 基书目号从文件头打开。 */
        { "next", EPD_FLOW_NEXT },                                                                          /* next 使用当前页结束位置翻页。 */
        { "prev", EPD_FLOW_PREV },                                                                          /* prev 定位上一个合法页首。 */
        { "chapter", EPD_FLOW_CHAPTER },                                                                    /* chapter 的参数为 1 基章号。 */
        { "size", EPD_FLOW_SIZE },                                                                          /* size 的参数为 24 或 32 像素。 */
        { "back", EPD_FLOW_BACK },                                                                          /* back 返回已保存书签的锚点。 */
        { "resume", EPD_FLOW_RESUME },                                                                      /* resume 按指定书号恢复持久锚点。 */
        { "toc", EPD_FLOW_TOC },                                                                            /* toc 输出章号和绝对字节偏移。 */
        { "mark", EPD_FLOW_MARK },                                                                          /* mark 保存当前阅读锚点为书签。 */
        { "find", EPD_FLOW_FIND },
        { "hit", EPD_FLOW_HIT },                                                                            /* find 搜索源文，hit 使用已经保存的命中偏移。 */
        { "stats", EPD_FLOW_STATS },
        { "fault", EPD_FLOW_FAULT },                                                                        /* stats 输出资源占用，fault 运行选择的诊断。 */
    };

    for(unsigned i = 0; i < ARRAY_SIZE(commands); ++i)                                                      /* 依次查找子命令的完整名称。 */
    {
        if(!strcmp(argv[0], commands[i].name))                                                              /* 完整匹配后将该表项和可选参数交给 TXT 入口。 */
        {
            return report_submission(shell, epd_flow_submit(commands[i].op, argc > 1 ? argv[1] : NULL));    /* 参数存在时交给提交接口校验，否则传 NULL；Shell 输出接纳结果。 */
        }
    }

    return -EINVAL;                                                                                         /* 未登记名称返回参数错误。 */
}

/* 声明长 TXT 子表。SHELL_CMD_ARG 的必选数量含子命令名，最后一列为可选参数数。 */
SHELL_STATIC_SUBCMD_SET_CREATE(flow_commands,
    SHELL_CMD_ARG(open, NULL, "Open catalog index at byte zero", cmd_flow, 2, 0),               /* open 需要一个书号。 */
    SHELL_CMD_ARG(next, NULL, "Next TXT page", cmd_flow, 1, 0),                                 /* next 无额外参数。 */
    SHELL_CMD_ARG(prev, NULL, "Previous TXT page", cmd_flow, 1, 0),                             /* prev 无额外参数。 */
    SHELL_CMD_ARG(chapter, NULL, "Jump to chapter number", cmd_flow, 2, 0),                     /* chapter 需要一个章号。 */
    SHELL_CMD_ARG(size, NULL, "Reflow at 24 or 32 pixels", cmd_flow, 2, 0),                     /* size 需要一个像素字号。 */
    SHELL_CMD_ARG(back, NULL, "Return to bookmark", cmd_flow, 1, 0),                            /* back 直接使用保存的书签。 */
    SHELL_CMD_ARG(resume, NULL, "Resume catalog index", cmd_flow, 2, 0),                        /* resume 需要指定 1 基书目号。 */
    SHELL_CMD_ARG(toc, NULL, "List chapter checkpoints", cmd_flow, 1, 0),                       /* toc 无参数，打印当前目录。 */
    SHELL_CMD_ARG(mark, NULL, "Save bookmark", cmd_flow, 1, 0),                                 /* mark 无参数，将当前位置持久化。 */
    SHELL_CMD_ARG(find, NULL, "Find literal or hex:UTF8 (up to 40 bytes)", cmd_flow, 1, 1),     /* find 可选一个字面词或 hex: 字节参数。 */
    SHELL_CMD_ARG(hit, NULL, "Show stored hit (1-based)", cmd_flow, 2, 0),                      /* hit 需要一个 1 基命中编号。 */
    SHELL_CMD_ARG(stats, NULL, "Reader caches, file pool and free NOR", cmd_flow, 1, 0),        /* stats 无额外参数，打印资源诊断。 */
    SHELL_CMD_ARG(fault, NULL, "Test bad|glyph|space|handles|read in EPD8", cmd_flow, 2, 0),    /* fault 需要一个夹具名称。 */
    SHELL_SUBCMD_SET_END                                                                        /* 标记长 TXT 子命令表结束。 */
);

/**
 * @brief          分派 Shell 的界面动作。
 * @param   shell  [输入] 当前 Shell 实例。
 * @param   argc   [输入] 由注册表检查，仅含子命令。
 * @param   argv   [输入] argv[0] 为界面子命令。
 * @retval         0 已排队，-EINVAL 无效，其他负值为驱动拒绝。
 */
static int cmd_ui(const struct shell *shell, size_t argc, char **argv)
{
    /* 通过连续枚举映射 UI 子命令。未知名称不占用请求槽。 */
    static const char *const names[] = { "shelf", "move", "select", "redraw", "standby" };    /* 名称顺序与 EPD_UI_SHELF 起的连续枚举配套。 */

    for(unsigned i = 0; i < ARRAY_SIZE(names); ++i)                                           /* 遍历该组固定名称并按下标查表。 */
    {
        if(!strcmp(argv[0], names[i]))                                                        /* 完整匹配才接受 UI 子命令。 */
        {
            return report_submission(shell, epd_ui_submit(EPD_UI_SHELF + i));                 /* 将偏移映射到 UI 枚举并输出入队结果。 */
        }
    }

    return -EINVAL;                                                                           /* 未知子命令返回 -EINVAL。 */
}

/* 声明界面操作子表，所有项只接受子命令本身。 */
SHELL_STATIC_SUBCMD_SET_CREATE(ui_commands,
    SHELL_CMD_ARG(shelf, NULL, "Save TXT position and display shelf", cmd_ui, 1, 0),            /* shelf 提交切换书架并保存进度。 */
    SHELL_CMD_ARG(move, NULL, "Move selection or advance page", cmd_ui, 1, 0),                  /* move 模拟短按移动或翻页。 */
    SHELL_CMD_ARG(select, NULL, "Confirm selection or display menu", cmd_ui, 1, 0),             /* select 模拟长按确认或打开菜单。 */
    SHELL_CMD_ARG(redraw, NULL, "Refresh current TXT anchor", cmd_ui, 1, 0),                    /* redraw 对当前正文锚点重新排版。 */
    SHELL_CMD_ARG(standby, NULL, "Save TXT position and request ATS standby", cmd_ui, 1, 0),    /* standby 先保存正文，再申请快速待机。 */
    SHELL_SUBCMD_SET_END                                                                        /* 标记 UI 子命令表结束。 */
);

/* 注册 EPD 公开的子表和原面板命令。 */
SHELL_STATIC_SUBCMD_SET_CREATE(epd_commands,
    SHELL_CMD(ui, &ui_commands, "EPD9 reader UI", NULL),                                                        /* 将 epd ui 分派到界面请求子表。 */
    SHELL_CMD(flow, &flow_commands, "Long UTF-8 TXT reader", NULL),                                             /* 将 epd flow 分派到长 TXT 命令子表。 */
    SHELL_CMD(reader, &reader_commands, "Read paged monochrome books", NULL),                                   /* reader 由子表分派，无独立处理函数。 */
    SHELL_CMD_ARG(status, NULL, "Report operation and last result", cmd_status, 1, 0),                          /* epd status 只读面板状态，无额外参数。 */
    SHELL_CMD_ARG(init, NULL, "Reset and initialize the panel", cmd_init, 1, 0),                                /* epd init 请求复位初始化，无额外参数。 */
    SHELL_CMD_ARG(show, NULL, "GC full refresh: white|black|border|checker|moon|cat|train", cmd_show, 2, 0),    /* epd show 要求一个图案名称。 */
    SHELL_CMD_ARG(sleep, NULL, "Enter panel deep sleep", cmd_sleep, 1, 0),                                      /* epd sleep 无额外参数。 */
    SHELL_SUBCMD_SET_END                                                                                        /* epd 命令表结束标记。 */
);

/* 注册根命令 epd，实际处理由上述子命令表分派。 */
SHELL_CMD_REGISTER(epd, &epd_commands, "SE0390NQZ02 panel diagnostics", NULL);
