/* 书架、目录、正文和阅读菜单的状态定义及按键分派接口。 */
#ifndef EPD_READER_UI_H    /* 避免重复声明阅读器 UI 接口。 */
#define EPD_READER_UI_H    /* 标记阅读器 UI 接口已包含。 */

#include "epd_se0390nqz02.h"    /* 提供输入和待执行操作的请求枚举。 */

enum reader_view { VIEW_OFF, VIEW_SHELF, VIEW_PAGE, VIEW_MENU, VIEW_TOC, VIEW_LINKS };    /* OFF 未打开，SHELF 书架，PAGE 正文，MENU 阅读菜单，TOC 目录，LINKS 链接。 */

struct reader_view_state {
    enum reader_view view;                 /* 候选或已提交的界面类型。 */
    unsigned cursor, count, book_index;    /* cursor 为零基游标，count 为当前可选项数，book_index 为一基书号，0 表示未选。 */
    bool bitmap;    /* 固定分页书籍使用页码导航。 */
};

/**
 * @brief              将 UI 请求转换成下一步阅读操作，并准备候选视图。
 * @param   input      [输入] UI 事件。
 * @param   next       [输入输出] 非空的候选视图。
 * @param   operation  [输出] 非空，接收绘制或阅读动作。
 * @param   value      [输出] 非空，接收与动作对应的书号、章号或字号。
 * @retval             0 可继续，负值表示状态无效、无条目或读取、绘制、保存失败。
 * @note               仅由 worker 调用，BUSY# 回高且显示成功后才发布候选视图。
 */
int reader_ui_prepare(enum epd_request input, struct reader_view_state *next,
                      enum epd_request *operation, unsigned *value);
#endif    /* 结束阅读器 UI 头文件保护。 */
