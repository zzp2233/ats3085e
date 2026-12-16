/* BIN/TXT 书目读取与双槽进度接口。文件访问和目录暂存由 EPD worker 串行管理。 */
#ifndef EPD_SHELF_H    /* 避免重复声明书架接口。 */
#define EPD_SHELF_H    /* 标记本翻译单元已经包含书架接口。 */

#include "epd_se0390nqz02.h"    /* 提供候选阅读状态及其字段定义。 */
#include <fs/fs.h>              /* 提供 NOR 文件句柄类型。 */

#define SHELF_LIMIT 8              /* 书架目录和进度表最多八条。 */
#define SHELF_PAGE_BYTES 54000u    /* 一页 540×800 单色点阵恰好 54,000 B。 */

/**
 * @brief          查询定帧点阵文件的有效页数。
 * @param   path   [输入] 非空且以 NUL 结尾的路径。
 * @param   pages  [输出] 非空，接收总页数。
 * @retval         0 成功，-EINVAL 文件格式无效，其他负值为 stat 错误。
 */
int shelf_pages(const char *path, uint32_t *pages);

/**
 * @brief           选择点阵书目并填充待显示状态。
 * @param   index   [输入] 1 基目录序号，resume 时忽略。
 * @param   resume  [输入] true 选择最近保存的书。
 * @param   next    [输入输出] 非空候选状态。
 * @retval          0 成功，-ENOENT 无最近书，-ERANGE 序号越界，-ENOSPC 无空进度项，其余为加载错误。
 */
int shelf_select(unsigned index, bool resume, struct epd_reader_status *next);

/**
 * @brief            输出 BIN 书架和已保存进度供串口检查。
 * @param   current  [输入] 非空，当前阅读状态。
 * @retval           0 已输出，负值为目录或进度 I/O 错误。
 */
int shelf_list(const struct epd_reader_status *current);

/**
 * @brief         按点阵总页数验证完整 BIN 文件。
 * @param   file  [输入输出] 位于文件首的只读句柄。
 * @param   next  [输入] 非空，提供页数和预期散列。
 * @retval        与 shelf_verify_bytes() 相同。
 */
int shelf_verify(struct fs_file_t *file, const struct epd_reader_status *next);

/**
 * @brief          更新界面所需的 TXT 书单。
 * @param   items  [输出] 非空，接收可用书目数。
 * @retval         0 成功，负值为读取错误。
 */
int shelf_ui_catalog(unsigned *items);

/**
 * @brief          借用当前书单的标题。
 * @param   index  [输入] 0 基条目下标。
 * @retval         有效标题或空字符串。
 */
const char *shelf_ui_title(unsigned index);

/**
 * @brief          按序号选取 TXT 文件和其身份信息。
 * @param   index  [输入] 1 基书目序号。
 * @param   out    [输出] 非空，接收路径、字节数、书号和散列。
 * @retval         0 成功，-ERANGE 越界，其他负值为目录读取失败。
 */
int shelf_txt_source(unsigned index, struct epd_reader_status *out);

/**
 * @brief              校验已打开读源的总长度与 SHA-256。
 * @param   file       [输入输出] 已打开且位于文件首，读完后由调用方关闭或重新定位。
 * @param   next       [输入] 非空，提供预期散列和书号。
 * @param   remaining  [输入] 预期总字节数。
 * @retval             0 一致，-EBADMSG 散列或文件尾不符，-EIO 短读或计算失败，其他负值为 FS 错误。
 */
int shelf_verify_bytes(struct fs_file_t *file, const struct epd_reader_status *next,
                       uint32_t remaining);

/**
 * @brief            将成功显示的点阵进度保存到另一个槽并回读。
 * @param   current  [输入输出] 非空，成功后更新 saved_page 和 dirty。
 * @retval           0 已确认保存或无需保存，-ENOSPC 记录已满，其他负值为 I/O 或回读错误。
 */
int shelf_save(struct epd_reader_status *current);
#endif    /* 结束书架头文件保护。 */
