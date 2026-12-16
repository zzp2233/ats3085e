/* SPDX-License-Identifier: MIT */
#ifndef READER_UTF8_H    /* 避免重复声明 UTF-8 解码器。 */
#define READER_UTF8_H    /* 标记本翻译单元已包含解码器。 */

#include <stddef.h>    /* 提供字节计数类型 size_t。 */
#include <stdint.h>    /* 提供字节和标量的定宽类型。 */

#ifdef __cplusplus    /* C++ 编译时启用 C 链接约定。 */
extern "C" {          /* 让 C 语言调用方可按符号名链接该函数。 */
#endif                /* 本条件只包围 C 链接声明的开头。 */

/**
 * @brief           解析有明确字节上限的下一个 UTF-8 标量。
 * @param   data    [输入] 至少 size 字节可读，size=0 时不读取。
 * @param   size    [输入] 剩余字节数。
 * @param   scalar  [输出] 非空，接收标量或 U+FFFD；空输入保留原值。
 * @retval          实际消费字节数。空输入返回 0；嵌入 NUL 消费 1 字节。
 */
size_t reader_utf8_next(const uint8_t *data, size_t size, uint32_t *scalar);

#ifdef __cplusplus    /* C++ 编译时关闭对应的 C 链接作用域。 */
}
#endif    /* 结束 C++ 专用作用域。 */
#endif    /* 结束解码器头文件保护。 */
