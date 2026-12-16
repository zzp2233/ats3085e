/* 墨水屏诊断与阅读的公开接口。Shell 提交单条异步请求，worker 独占面板和 NOR 文件；
 * 查询入口复制状态供调用方打印。GC、DU 和 BUSY# 时序见 epd_se0390nqz02.c 文件头。
 */
#ifndef EPD_SE0390NQZ02_H    /* 头文件保护，避免同一编译单元重复声明。 */
#define EPD_SE0390NQZ02_H    /* 记录本编译单元已包含公开接口。 */

#include <stdbool.h>    /* 提供状态字段使用的 bool。 */
#include <stdint.h>     /* 提供页码、字节和计时使用的定宽整数类型。 */

enum epd_request {
    EPD_INIT,                                                                                /* 复位、初始化并填白旧图 RAM。 */
    EPD_WHITE,                                                                               /* 用 GC 显示纯白。 */
    EPD_BLACK,                                                                               /* 用 GC 显示有效区全黑，补齐列仍填白。 */
    EPD_BORDER,                                                                              /* 用黑边和非对称角标检查方向。 */
    EPD_CHECKER,                                                                             /* 生成每格 32×32 像素的棋盘。 */
    EPD_SLEEP,                                                                               /* 让控制器深睡，下次显示前重新初始化。 */
    EPD_MOON,                                                                                /* 显示内置月下信使点阵。 */
    EPD_CAT,                                                                                 /* 显示内置鲷鱼烧小猫点阵。 */
    EPD_TRAIN,                                                                               /* 显示内置暮色电车点阵。 */
    EPD_BOOK_OPEN,                                                                           /* 从 NOR 打开并以 GC 显示第 1 页。 */
    EPD_BOOK_NEXT,                                                                           /* 选择当前成功页的下一页，末页拒绝。 */
    EPD_BOOK_PREV,                                                                           /* 选择当前成功页的上一页，首页拒绝。 */
    EPD_BOOK_CLOSE,                                                                          /* 确认保存并关闭阅读会话，保留面板图像。 */
    EPD_BOOK_MODE_GC,                                                                        /* 后续翻页选择 GC。 */
    EPD_BOOK_MODE_DU,                                                                        /* 后续翻页可选 DU，仍需有效历史且未达限次。 */
    EPD_BOOK_SINGLE,                                                                         /* 后续实际走 DU 时只写目标图。 */
    EPD_BOOK_DUAL,                                                                           /* 后续实际走 DU 时先写上一成功页，再写目标页。 */
    EPD_SHELF_LIST, EPD_SHELF_OPEN, EPD_SHELF_RESUME, EPD_SHELF_SAVE, EPD_SHUTDOWN_CLOSE,    /* LIST 列书架，OPEN 按序号选书，RESUME 恢复最近书，SAVE 保存进度，SHUTDOWN_CLOSE 关机前保存并关闭。 */
    EPD_TXT_PAGE,                                                                            /* 由固定文件或阅读界面产生 TXT 点阵，随后以 GC 写屏。 */
    EPD_FLOW_OPEN, EPD_FLOW_NEXT, EPD_FLOW_PREV, EPD_FLOW_CHAPTER, EPD_FLOW_SIZE,            /* OPEN 从头读，NEXT/PREV 相邻翻页，CHAPTER 跳到章首，SIZE 围绕锚点重排。 */
    EPD_FLOW_BACK, EPD_FLOW_RESUME, EPD_FLOW_TOC, EPD_FLOW_MARK,                             /* BACK 回书签，RESUME 续读，TOC 列目录，MARK 存书签。 */
    EPD_FLOW_HIT, EPD_FLOW_FIND, EPD_FLOW_STATS, EPD_FLOW_FAULT,                             /* HIT 跳到记录的搜索结果，FIND 扫原文，STATS 报资源，FAULT 运行故障夹具。 */
    EPD_UI_SHELF, EPD_UI_MOVE, EPD_UI_SELECT, EPD_UI_REDRAW, EPD_UI_STANDBY,                 /* SHELF 显示书架，MOVE 移动或翻页，SELECT 确认，REDRAW 重绘正文，STANDBY 保存后申请待机。 */
    EPD_REQUEST_COUNT,                                                                       /* 枚举上界，用于校验和数组长度，不可提交执行。 */
};

#define EPD_BOOK_PATH_SIZE 96    /* 路径缓冲容量，单位字节，包含字符串终止符。 */

/* 阅读线程发布的文件与翻页状态，用于区分本轮偏好和上次显示结果。 */
struct epd_reader_status {
    char path[EPD_BOOK_PATH_SIZE];             /* 已显示点阵页的 NOR 路径，空串表示没有该阅读会话。 */
    uint32_t page, pages, du_count;            /* page 是最后成功页码，0 表示未显示；pages 为总页数；du_count 为连续成功 DU 次数。 */
    bool prefer_du, last_du, history_valid;    /* prefer_du 允许优先选 DU；last_du 是末次成功的实际波形；history_valid 表示可沿用旧页历史。 */
    bool dual_frames, last_dual;               /* dual_frames 是后续 DU 的双帧偏好；last_dual 表示末次成功读页实际传了双帧。 */
    uint32_t id, saved_page;                   /* id 是稳定书号，诊断路径用 0；saved_page 是已确认写盘的页码。 */
    uint8_t digest[32];                        /* 书目中记录的正文 SHA-256，用于绑定阅读位置与版本。 */
    bool dirty;                                /* 最近成功页尚未落盘时为 true。 */
    int save_error;                            /* 最近一次进度保存错误，0 表示无保存错误。 */
};

/**
 * @brief   在关机或重启切断电源前，限时排空并保存阅读进度。
 * @param   无
 * @retval  0 成功或无需保存，负值为状态锁、等待或保存错误。
 * @note    超过等待预算后系统电源流程仍可继续。
 */
int epd_reader_shutdown(void);

/* 面板运行快照，计时和错误可与阶段名一起用于诊断。 */
struct epd_status {
    const char *state;                    /* state 指向由面板枚举选择的静态状态名。 */
    const char *phase;                    /* phase 指向最近进入的静态阶段名，供查询定位过程。 */
    bool running;                         /* running 从接纳到发布期间为 true，此时单槽不能被覆盖。 */
    int error;                            /* error 为最近一轮完成时的错误码；0 表示成功。 */
    uint32_t image_ms;                    /* image_ms 为最近一次写帧尝试的毫秒数，含命令、取数和发送。 */
    uint32_t refresh_ms;                  /* refresh_ms 为本轮 AUTO 触发至收尾的毫秒数，含等待和关中断。 */
    uint32_t busy_ms;                     /* busy_ms 为 BUSY# 下降至回高或等待失败的毫秒数；未确认开始则为 0。 */
    uint32_t old_ms, new_ms, total_ms;    /* old_ms 记录旧图，new_ms 记录目标图，total_ms 记录从入队至发布，单位均为 ms。 */
};

/**
 * @brief            将无需路径的操作交给 worker。
 * @param   request  [输入] 有效 epd_request，打开书籍使用 epd_reader_open()。
 * @retval           0 已排队，-EINVAL 请求无效，-EBUSY 有请求在途。
 *                   -EACCES 须先初始化，-EALREADY 已深睡。
 * @note             入队成功后查看 epd status 或 epd reader status 确认执行结果。
 */
int epd_submit(enum epd_request request);

/**
 * @brief       校验并入队 UI 请求。
 * @param   op  [输入] EPD_UI_SHELF 至 EPD_UI_STANDBY。
 * @retval      0 已排队，-EINVAL 无效，-EBUSY 请求在途或待机限制；其余沿用共享接纳规则。
 */
int epd_ui_submit(enum epd_request op);

/**
 * @brief         受理书架序号或 NOR 路径的阅读请求。
 * @param   path  [输入] NUL 结束的十进制书架序号或 /NOR:/ 路径，成功入队时复制。
 * @retval        0 已排队，-EINVAL 格式无效，-ERANGE 书架序号越界，-ENAMETOOLONG 路径过长；其余为接纳错误。
 */
int epd_reader_open(const char *path);

/**
 * @brief          在同一把锁内取得阅读和面板快照。
 * @param   book   [输出] 非空，接收书籍、页码、波形和历史状态。
 * @param   panel  [输出] 非空，接收本轮阶段、结果和计时。
 * @retval         无
 * @note           供 epd reader status 使用，两份快照对应同一个发布时点。
 */
void epd_reader_get_status(struct epd_reader_status *book, struct epd_status *panel);

/**
 * @brief           在状态锁内复制面板状态和最近一次操作的计时。
 * @param   status  [输出] 非空，接收完整 epd_status 快照。
 * @retval          无
 * @note            供 epd status 使用。返回的状态和阶段字符串均为静态文本。
 */
void epd_get_status(struct epd_status *status);

#endif    /* 结束 EPD_SE0390NQZ02_H 头文件保护。 */
