/* 墨水屏阅读界面的按键分派与绘制。候选视图只在 worker 确认刷新完成后发布；面板时序见 epd_se0390nqz02.c。 */
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include "epd_reader_ui.h"
#include "epd_reflow.h"
#include "epd_shelf.h"
#include "epd_txt_page.h"

/* 按 menu 下标定义对应动作；顺序变化时需与文案数组同步。 */
enum menu_item
{
    PREVIOUS,    /* 回到上一正文页。 */
    CONTENTS,    /* 切换至目录列表。 */
    SIZE,        /* 切换正文的像素字号。 */
    MARK,        /* 保存当前锚点为书签。 */
    BACK,        /* 返回保存的书签。 */
    SHELF,       /* 保存并切换到书架。 */
    RETURN       /* 返回正文并重绘当前页。 */
};

static const char *const menu[] = { "上一页", "目录", "字号", "存书签", "回书签", "返回书架", "返回正文" };    /* 文案按游标顺序显示，确认时使用相同下标分派。 */

/**
 * @brief      绘制候选书架、目录或菜单到 epd_txt_frame。
 * @param   v  [输入输出] 非空候选视图，更新条目数并将越界游标归零。
 * @retval     0 表示画面就绪，负值为目录、字库或绘制错误。
 * @note       阶段 1 取得字库与列表数据 → 2 初始化候选画布 → 3 绘制列表与操作提示 → 4 归还字库句柄。
 */
static int draw_view(struct reader_view_state *v)
{
    /* 阶段 1｜取得字库与列表数据。视图决定目录来源和条目数，失败时跳过候选界面绘制。 */
    struct fs_file_t font;                                                       /* font 是本次菜单绘制使用的临时字库文件。 */
    fs_file_t_init(&font);                                                       /* 初始化字库句柄，供打开和失败收尾检查。 */
    int err = flow_font_index(&font, "/NOR:/EPD8/F24.BIN");                      /* 载入 F24 字库索引；失败时跳过需要字库的绘制。 */
    char label[112], title[80];                                                  /* label 存整行文案，title 暂存章节名，均预留字符串终止符。 */
    unsigned books;                                                              /* books 接收有效书目数，用来计算书架行数。 */

    if(!err && v->view == VIEW_SHELF)                                            /* 字库已就绪且当前视图是书架时重新读取目录。 */
    {
        err      = shelf_ui_catalog(&books);                                     /* 加载 TXT 书目，失败时由本函数关字库并上报。 */
        v->count = books * 2;                                                    /* 每本书占两项，分别对应续读和从头。 */
    }
    else if(!err && v->view == VIEW_TOC)                                         /* 字库已就绪且当前为目录时读取章节数与游标定位的标题。 */
    {
        err = flow_chapter_title(v->cursor, &v->count, title, sizeof(title));    /* 读取游标处章节及总数，失败时不生成候选画面。 */
    }
    else if(v->view == VIEW_MENU)                                                /* 阅读菜单使用固定条目数，无需查询 NOR 书目或目录。 */
    {
        v->count = ARRAY_SIZE(menu);                                             /* 菜单项数由文案数组长度决定。 */
    }

    /* 阶段 2｜初始化候选画布。游标越过列表末尾时回到首项；画布供 worker 完整写入面板。 */
    if(!err)                                                                     /* 数据准备成功后才清画布并写标题。 */
    {
        /* 游标到达条目数或更大时归零，包括空列表的初始状态。 */
        if(v->cursor >= v->count)
        {
            v->cursor = 0;
        }

        memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));                      /* 将共享线序帧置白，黑色字形随后逐位清零。 */

        /* 根据视图选择书架、目录或阅读菜单标题，写入顶部第 0 行。 */
        err = epd_ui_line(&font, 0, v->view == VIEW_SHELF ? "书架" : v->view == VIEW_TOC ? "目录"
                                                                                         : "阅读菜单");
    }

    /* 读取成功且没有可选项时在正文首行绘制空书架提示。 */
    if(!err && !v->count)
    {
        err = epd_ui_line(&font, 2, "书架为空");
    }

    unsigned first = v->cursor / 8 * 8;                                          /* 游标按八项一页取整，first 是当前屏幕内首个条目的下标。 */

    /* 阶段 3｜绘制列表与操作提示。屏幕每页最多显示八个选项，字符读取失败时保留已发布视图。 */
    for(unsigned i = first; !err && i < MIN(first + 8, v->count); ++i)           /* 从 first 遍历当前八项窗口，到列表末尾或绘制失败时停止。 */
    {
        const char *arrow = i == v->cursor ? "> " : "  ";                        /* 只有与游标相同的项加箭头，其他项保留等宽前缀。 */
        if(v->view == VIEW_SHELF)                                                /* 书架项的偶数行继续阅读，奇数行从头打开同一本书。 */
        {
            /* 拼出两项成对的书架行，书名由当前缓存书目按 i/2 取得。 */
            snprintk(label, sizeof(label), "%s%s %s", arrow,
                     i % 2 ? "从头" : "续读", shelf_ui_title(i / 2));
        }
        else if(v->view == VIEW_MENU)                                            /* 固定菜单可直接按下标取文案。 */
        {
            snprintk(label, sizeof(label), "%s%s", arrow, menu[i]);              /* 用箭头和菜单名称组成完整一行。 */
        }
        else                                                                     /* 剩余视图为目录，按章节索引生成行文本。 */
        {
            err = flow_chapter_title(i, &v->count, title, sizeof(title));        /* 从源文件读取章节标题并同步目录项总数。 */

            /* 章节读取成功时显示从 1 开始的序号，并附上标题。 */
            if(!err)
            {
                snprintk(label, sizeof(label), "%s%u %s", arrow, i + 1, title);
            }
        }

        /* 上述文案准备成功才画入屏幕列表区；失败时停止后续行。 */
        if(!err)
        {
            err = epd_ui_line(&font, 2 + i - first, label);
        }
    }

    /* 所有条目完成后在固定底部行绘制按键提示。 */
    if(!err)
    {
        err = epd_ui_line(&font, 12, "短按选择  长按确认");
    }

    /* 阶段 4｜归还字库句柄。保留读取、绘制与关闭中的第一个错误，调用方据此决定是否显示。 */
    if(font.mp)                                                                  /* 字库已绑定到文件系统时必须在返回前关闭。 */
    {
        int closed = fs_close(&font);                                            /* closed 是释放字库句柄的返回值，与此前绘制错误分开保留。 */

        /* 前面成功时才采用关闭结果，避免覆盖首个绘制错误。 */
        if(!err)
        {
            err = closed;
        }
    }

    return err;                                                                  /* 将绘制或关闭结果交给 worker，失败的候选画面不提交。 */
}

/**
 * @brief          将 UI 请求转换成候选视图和下一步阅读操作。
 * @param   input  [输入] 书架、移动、确认或重绘事件。
 * @param   v      [输入输出] 非空，当前界面的候选副本。
 * @param   op     [输出] 非空，接收要执行的驱动请求。
 * @param   value  [输出] 非空，接收书号、章号或字号，随 op 解释。
 * @retval         0 可继续显示，-EBADF 无有效会话，-ENOENT 无条目，-EINVAL 输入无效；其余为读取、绘制或保存错误。
 * @note           阶段 1 初始化候选输出 → 2 分派按键和恢复事件 → 3 准备静态画面并保存进度。
 */
int reader_ui_prepare(enum epd_request input, struct reader_view_state *v,
                      enum epd_request *op, unsigned *value)
{
    /* 阶段 1｜初始化候选输出。默认走静态菜单帧；正文动作另行选择排版操作与参数。 */
    *op    = EPD_TXT_PAGE;                                                /* 默认输出菜单一类静态帧请求，正文动作会覆盖它。 */
    *value = 0;                                                           /* 默认不传附加参数，具体动作按需填写。 */

    /* 阶段 2｜分派按键和恢复事件。根据候选视图解释 move/select，非法事件或无条目时返回错误。 */
    if(input == EPD_UI_SHELF)                                             /* 书架请求直接切换到 TXT 书单页。 */
    {
        v->view   = VIEW_SHELF;                                           /* 在候选状态中选择书架视图。 */
        v->cursor = v->book_index ? (v->book_index - 1) * 2 : 0;          /* 已有书号时定位该书的续读项，否则从第一项开始。 */
    }
    else if(input == EPD_UI_REDRAW)                                       /* 唤醒重绘用当前正文字号重新定位已显示锚点。 */
    {
        /* 没有打开 TXT 时无法恢复正文，交由 worker 报告。 */
        if(!flow_active())
        {
            return -EBADF;
        }

        v->view = VIEW_PAGE;                                              /* 候选界面恢复为正文。 */
        *op     = EPD_FLOW_SIZE;                                          /* 用字号重排入口复用当前锚点定位。 */
        *value  = flow_size();                                            /* 沿用当前字号以重画同一正文位置。 */
    }
    else if(input == EPD_UI_MOVE)                                         /* move 对应短按，正文翻页，列表中循环移动游标。 */
    {
        /* 正文页短按映射为下一页请求。 */
        if(v->view == VIEW_PAGE)
        {
            *op = EPD_FLOW_NEXT;
        }
        else if(v->count)
        {
            v->cursor = (v->cursor + 1) % v->count;                       /* 列表非空时回绕移动游标。 */
        }
        else
        {
            return -ENOENT;                                               /* 列表为空时没有可选项，保留已发布界面。 */
        }
    }
    else if(input == EPD_UI_SELECT)                                       /* select 对应长按，根据当前界面确认选择。 */
    {
        switch(v->view)                                                   /* 用候选界面类型确定长按含义。 */
        {
        case VIEW_SHELF:

            /* 空书架无法确认书目，返回无条目。 */
            if(!v->count)
            {
                return -ENOENT;
            }

            *value  = v->book_index = v->cursor / 2 + 1;                  /* 书架游标每两项对应一本书，输出从 1 开始的书号并记入候选状态。 */
            *op     = v->cursor % 2 ? EPD_FLOW_OPEN : EPD_FLOW_RESUME;    /* 从头项选 OPEN，续读项选 RESUME。 */
            v->view = VIEW_PAGE;                                          /* 阅读成功后将由 worker 发布正文视图。 */
            break;                                                        /* 书架选择分派结束。 */
        case VIEW_PAGE:
            v->view   = VIEW_MENU;                                        /* 正文长按打开阅读菜单。 */
            v->cursor = 0;                                                /* 从菜单首项开始选择。 */
            break;                                                        /* 正文分派结束。 */
        case VIEW_MENU:
            v->view = VIEW_PAGE;                                          /* 菜单命令默认返回正文，目录或书架动作会改写视图。 */
            switch(v->cursor)                                             /* 按菜单光标分派翻页、目录、字号、书签或返回。 */
            {
            case PREVIOUS:
                *op = EPD_FLOW_PREV;
                break;                                                    /* 上一页沿用长 TXT 的页边界定位。 */
            case CONTENTS:
                v->view   = VIEW_TOC;
                v->cursor = 0;
                break;                                                    /* 打开目录并把游标复位到第一章。 */
            case SIZE:
                *op    = EPD_FLOW_SIZE;
                *value = flow_size() == 32 ? 24 : 32;
                break;                                                    /* 在 24 和 32 像素之间切换，用当前锚点重排。 */
            case MARK:
            {
                int err = flow_control(EPD_FLOW_MARK);                    /* 先持久化书签，失败时不切换界面。 */

                /* 保存失败沿用底层错误。 */
                if(err)
                {
                    return err;
                }

                *op    = EPD_FLOW_SIZE;                                   /* 保存成功后用当前字号重画正文。 */
                *value = flow_size();                                     /* 读取字号作为重画时的像素参数。 */
                break;                                                    /* 书签动作分派完成。 */
            }
            case BACK:
                *op = EPD_FLOW_BACK;
                break;                                                    /* 将之前保存的书签偏移作为正文恢复目标。 */
            case SHELF:
                v->view   = VIEW_SHELF;
                v->cursor = (MAX(v->book_index, 1u) - 1) * 2;
                break;                                                    /* 回书架时定位当前书的续读项，未知书号时用首项。 */
            case RETURN:
                *op    = EPD_FLOW_SIZE;
                *value = flow_size();
                break;                                                    /* 返回正文时按原字号重排当前锚点。 */
            }
            break;                                                        /* 菜单选择完成。 */
        case VIEW_TOC:
            *op     = EPD_FLOW_CHAPTER;
            *value  = v->cursor + 1;
            v->view = VIEW_PAGE;
            break;                                                        /* 目录确认时输出从 1 起的章节号，并将候选状态切回正文。 */
        default:
            return -EBADF;                                                /* 关闭或未知界面无法响应确认，返回无可操作会话。 */
        }
    }
    else
    {
        return -EINVAL;                                                   /* 非 UI 指令不生成画面或正文动作。 */
    }

    /* 阶段 3｜准备静态画面并保存进度。切回书架前保存 TXT 进度，存盘或绘制失败由 worker 放弃候选界面。 */
    /* 正文请求由 worker 继续排版，本函数无需绘制菜单。 */
    if(*op != EPD_TXT_PAGE)
    {
        return 0;
    }

    int err = draw_view(v);                                               /* 为书架、目录或菜单生成共享帧，失败时不发布界面。 */

    /* 书架帧准备成功后先保存离开的正文位置，保存失败时不刷新书架。 */
    if(!err && v->view == VIEW_SHELF)
    {
        err = flow_save();
    }

    return err;                                                           /* 返回准备结果，worker 仅在刷新成功后提交 next。 */
}
