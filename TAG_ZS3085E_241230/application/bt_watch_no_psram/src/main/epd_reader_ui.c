/* 书架、正文、目录和菜单的按键分派。固定分页和可重排书籍使用不同菜单。 */
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include "epd_reader_ui.h"
#include "epd_epub.h"
#include "epd_reflow.h"
#include "epd_shelf.h"
#include "epd_txt_page.h"

enum menu_item { PREVIOUS, CONTENTS, SIZE, MARK, BACK, SHELF, RETURN, LINKS, LINK_RETURN, COVER };
static const char *const menu[] = {"上一页", "目录", "字号", "存书签", "回书签", "返回书架", "返回正文", "链接", "返回链接", "封面"};

static const enum menu_item bitmap_menu[] = { PREVIOUS, SHELF, RETURN };

static int draw_view(struct reader_view_state *v)
{
    struct fs_file_t font;    /* font 是本次菜单绘制使用的临时字库文件。 */
    fs_file_t_init(&font);    /* 初始化字库句柄，供打开和失败收尾检查。 */
    int err = flow_font_index(&font, "/NOR:/EPD8/F24.BIN");    /* 载入 F24 字库索引；失败时跳过需要字库的绘制。 */
    char label[112], title[80];    /* label 存整行文案，title 暂存章节名，均预留字符串终止符。 */
    unsigned books = 0;
    if (!err && v->view == VIEW_SHELF) {
        err = shelf_ui_catalog(&books);
        v->count = books * 2;
    } else if (!err && v->view == VIEW_TOC) {
        err = flow_chapter_title(v->cursor, &v->count, title, sizeof(title));
    } else if (!err && v->view == VIEW_LINKS) {
        err = epub_title(true, 0, &v->count, title, sizeof(title));
        if (!err) ++v->count; /* Last row returns to the current page. */
    } else if (v->view == VIEW_MENU) {
        v->count = v->bitmap ? ARRAY_SIZE(bitmap_menu) : epub_active() ? ARRAY_SIZE(menu) : RETURN + 1;
    }
    if (!err) {
        if (v->cursor >= v->count) v->cursor = 0;
        memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));
        err = epd_ui_line(&font, 0, v->view == VIEW_SHELF ? "书架" :
                                     v->view == VIEW_TOC ? "目录" : v->view == VIEW_LINKS ? "链接" : "阅读菜单");
    }
    if (!err && !v->count) err = epd_ui_line(&font, 2, "书架为空");
    unsigned rows = v->view == VIEW_SHELF ? 10 : 8;
    unsigned first = v->cursor / rows * rows;
    for (unsigned i = first; !err && i < MIN(first + rows, v->count); ++i) {
        const char *arrow = i == v->cursor ? "> " : "  ";
        if (v->view == VIEW_SHELF) {
            snprintk(label, sizeof(label), "%s%s %s", arrow,
                     i % 2 ? "从头" : "续读", shelf_ui_title(i / 2));
        } else if (v->view == VIEW_MENU) {
            snprintk(label, sizeof(label), "%s%s", arrow, menu[v->bitmap ? bitmap_menu[i] : i]);
        } else if (v->view == VIEW_LINKS) {
            unsigned count;
            if (i + 1 == v->count) strcpy(title, menu[RETURN]);
            else err = epub_title(true, i, &count, title, sizeof(title));
            if (!err) snprintk(label, sizeof(label), "%s%s", arrow, title);
        } else {
            err = flow_chapter_title(i, &v->count, title, sizeof(title));
            if (!err) snprintk(label, sizeof(label), "%s%u %s", arrow, i + 1, title);
        }
        if (!err) err = epd_ui_line(&font, 2 + i - first, label);
    }
    if (!err) err = epd_ui_line(&font, 12, "短按选择  长按确认");
    if (font.mp) {
        int closed = fs_close(&font);
        if (!err) err = closed;
    }
    return err;    /* 将绘制或关闭结果交给 worker，失败的候选画面不提交。 */
}

int reader_ui_prepare(enum epd_request input, struct reader_view_state *v,
                      enum epd_request *op, unsigned *value)
{
    *op = EPD_TXT_PAGE;
    *value = 0;
    if (input == EPD_UI_SHELF) {
        v->view = VIEW_SHELF;
        v->cursor = v->book_index ? (v->book_index - 1) * 2 : 0;
    } else if (input == EPD_UI_REDRAW) {
        if (v->bitmap) {
            v->view = VIEW_PAGE;
            *op = EPD_UI_REDRAW;
            return 0;
        }
        if (!flow_active()) return -EBADF;
        v->view = VIEW_PAGE;
        *op = EPD_FLOW_SIZE;
        *value = flow_size();
    } else if (input == EPD_UI_MOVE) {
        if (v->view == VIEW_PAGE) *op = v->bitmap ? EPD_BOOK_NEXT : EPD_FLOW_NEXT;
        else if (v->count) v->cursor = (v->cursor + 1) % v->count;
        else return -ENOENT;
    } else if (input == EPD_UI_SELECT) {
        switch (v->view) {
        case VIEW_SHELF:
            if (!v->count) return -ENOENT;
            *value = v->book_index = v->cursor / 2 + 1;
            *op = v->cursor % 2 ? EPD_FLOW_OPEN : EPD_FLOW_RESUME;
            v->view = VIEW_PAGE;    /* 阅读成功后将由 worker 发布正文视图。 */
            break;    /* 书架选择分派结束。 */
        case VIEW_PAGE:
            v->view = VIEW_MENU;
            v->cursor = 0;    /* 从菜单首项开始选择。 */
            break;    /* 正文分派结束。 */
        case VIEW_MENU:
            v->view = VIEW_PAGE;    /* 菜单命令默认返回正文，目录或书架动作会改写视图。 */
            switch (v->bitmap ? bitmap_menu[v->cursor] : v->cursor) {
            case PREVIOUS: *op = v->bitmap ? EPD_BOOK_PREV : EPD_FLOW_PREV; break;
            case CONTENTS: v->view = VIEW_TOC; v->cursor = 0; break;
            case SIZE: *op = EPD_FLOW_SIZE; *value = flow_size() == 32 ? 24 : 32; break;
            case MARK: {
                int err = flow_control(EPD_FLOW_MARK);
                if (err) return err;
                *op = EPD_FLOW_SIZE;
                *value = flow_size();    /* 读取字号作为重画时的像素参数。 */
                break;    /* 书签动作分派完成。 */
            }
            case BACK: *op = EPD_FLOW_BACK; break;
            case SHELF: v->view = VIEW_SHELF; v->cursor = (MAX(v->book_index, 1u) - 1) * 2; break;
            case RETURN:
                *op = v->bitmap ? EPD_UI_REDRAW : EPD_FLOW_SIZE;
                if (!v->bitmap) *value = flow_size();
                break;
            case LINKS: v->view = VIEW_LINKS; v->cursor = 0; break;
            case LINK_RETURN: *op = EPD_FLOW_RETURN; break;
            case COVER: *op = EPD_FLOW_COVER; break;
            }
            break;
        case VIEW_TOC: *op = EPD_FLOW_CHAPTER; *value = v->cursor + 1; v->view = VIEW_PAGE; break;
        case VIEW_LINKS:
            v->view = VIEW_PAGE;
            *op = v->cursor + 1 == v->count ? EPD_FLOW_SIZE : EPD_FLOW_LINK;
            *value = *op == EPD_FLOW_SIZE ? flow_size() : v->cursor + 1;
            break;
        default: return -EBADF;
        }
    } else return -EINVAL;
    if (*op != EPD_TXT_PAGE) return 0;
    if (v->view == VIEW_SHELF) v->bitmap = false;
    int err = draw_view(v);
    if (!err && v->view == VIEW_SHELF) err = flow_save();
    return err;
}
