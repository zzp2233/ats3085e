/* 长 TXT 排版、进度与搜索接口。除请求提交外，阅读状态和文件由 worker 串行管理。 */
#ifndef EPD_REFLOW_H    /* 避免重复声明 TXT 重排接口。 */
#define EPD_REFLOW_H    /* 标记本翻译单元已包含 TXT 重排接口。 */

#include "epd_se0390nqz02.h"    /* 提供阅读请求枚举。 */
#include <fs/fs.h>              /* 提供源文与字库的文件句柄类型。 */

int flow_read_record(const char *path, void *data, size_t size);
int flow_write_record(const char *path, const void *data, size_t size);

/**
 * @brief   返回当前进度记录的字号。
 * @param   无
 * @retval  字号像素数。
 */
unsigned flow_size(void);

/**
 * @brief   保存活动 TXT 会话的待落盘进度。
 * @param   无
 * @retval  0 成功或无待保存内容，负值沿用 persist()。
 */
int flow_save(void);

/**
 * @brief             从当前 TXT 取得章节标题和总数。
 * @param   index     [输入] 0 基章节下标。
 * @param   count     [输出] 非空，接收可用章数。
 * @param   title     [输出] 至少 capacity 字节可写。
 * @param   capacity  [输入] 缓冲容量，至少 2 字节。
 * @retval            0 成功，-EINVAL 未打开或容量不足，-ERANGE 章节越界，其余为文件错误。
 */
int flow_chapter_title(unsigned index, unsigned *count, char *title, size_t capacity);

/**
 * @brief          在候选菜单帧绘制一行指定标签。
 * @param   font   [输入输出] 已打开并装载索引的字库。
 * @param   row    [输入] 0～12 的行号。
 * @param   label  [输入] 非空、以 NUL 结束的 UTF-8 文本。
 * @retval         0 成功，-ERANGE 行号越界，其余为绘制错误。
 */
int epd_ui_line(struct fs_file_t *font, unsigned row, const char *label);

/**
 * @brief   取得 TXT 会话是否已经提交。
 * @param   无
 * @retval  true 有活动会话，false 尚未打开或已关闭。
 */
bool flow_active(void);

/**
 * @brief          根据阅读请求准备候选 TXT 页。
 * @param   op     [输入] 打开、续读、翻页、跳章、搜索命中、书签或字号命令。
 * @param   value  [输入] 一基书/章/命中序号或字号像素数，依 op 解释。
 * @retval         0 可刷新，负值为会话、范围、编码、缓存排版或文件错误。
 */
int flow_prepare(enum epd_request op, unsigned value);

/**
 * @brief   在面板刷新成功后发布 TXT 页和锚点。
 * @param   无
 * @retval  无
 */
void flow_commit(void);

/**
 * @brief   保存并关闭活动 TXT 会话。
 * @param   无
 * @retval  0 已关闭，负值时保留会话供重试。
 */
int flow_close(void);

/**
 * @brief             分派 TXT 搜索和资源诊断请求。
 * @param   op        [输入] FIND、STATS 或 FAULT。
 * @param   argument  [输入] 词或夹具名称，STATS 时忽略。
 * @retval            0 成功，-EBADF 无活动正文，-EINVAL 参数无效，其余沿用各诊断结果。
 */
int flow_resource(enum epd_request op, const char *argument);

/**
 * @brief   输出字库资源统计供 Shell 诊断。
 * @param   无
 * @retval  无
 */
void flow_glyph_stats(void);

/**
 * @brief   作废当前字库的字模缓存。
 * @param   无
 * @retval  无
 */
void flow_glyph_clear(void);

/**
 * @brief       保存书签或列出目录。
 * @param   op  [输入] EPD_FLOW_MARK 或 EPD_FLOW_TOC。
 * @retval      0 成功，-EBADF 无活动书籍，其余为 I/O 错误。
 */
int flow_control(enum epd_request op);

/**
 * @brief         打开给定字体并建立其字形索引。
 * @param   f     [输入输出] 已初始化的文件对象，打开成功时由调用方关闭。
 * @param   path  [输入] 非空、以 NUL 结束的字库路径。
 * @retval        0 成功，负值为路径或 FP32 校验失败。
 */
int flow_font_index(struct fs_file_t *f, const char *path);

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
 */
int flow_layout(struct fs_file_t *txt, struct fs_file_t *font, unsigned size,
                uint32_t length, uint32_t start, bool draw, uint32_t *end);

/**
 * @brief             校验并入队长 TXT 操作。
 * @param   op        [输入] 长 TXT 命令。
 * @param   argument  [输入] 可空的 NUL 结束参数，入队时复制。
 * @retval            0 已排队，-EINVAL 参数无效，-E2BIG 文本参数过长，其余为接纳错误。
 */
int epd_flow_submit(enum epd_request op, const char *argument);
#endif    /* 结束 TXT 重排头文件保护。 */
