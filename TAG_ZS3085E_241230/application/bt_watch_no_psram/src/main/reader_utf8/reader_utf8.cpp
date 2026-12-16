/* SPDX-License-Identifier: MIT
 * Adapted from CrossMux lib/Utf8/Utf8.cpp. See LICENSE.crossmux.
 */
#include "reader_utf8.h"    /* 引入 C/C++ 共用声明。 */

/**
 * @brief           解析有明确字节上限的下一个 UTF-8 标量。
 * @param   data    [输入] 至少 size 字节可读，size=0 时不读取。
 * @param   size    [输入] 剩余字节数。
 * @param   scalar  [输出] 非空，接收标量或 U+FFFD；空输入保留原值。
 * @retval          实际消费字节数。空输入返回 0；嵌入 NUL 消费 1 字节。
 */
size_t reader_utf8_next(const uint8_t *data, size_t size, uint32_t *scalar)
{
    /* 先处理空输入和 ASCII。访问首字节前必须确认范围非空。 */
    if(size == 0)                                                      /* 输入范围为空时不得访问 data。 */
    {
        return 0;                                                      /* 返回未消费，保留 *scalar。 */
    }

    const uint8_t lead = data[0];                                      /* lead 取当前序列首字节。 */
    if(lead < 0x80)                                                    /* 首字节最高位为 0 时按 ASCII 单字节处理。 */
    {
        *scalar = lead;                                                /* 发布 ASCII 标量值，含 NUL。 */
        return 1;                                                      /* 单字节只消费一个输入字节。 */
    }

    /* 识别预期序列长度并先设置替代输出，非法首字节只消费一字节。 */
    *scalar = 0xfffd;                                                  /* 多字节解析期间先设替代值，任何异常出口都沿用该值。 */
    unsigned int bytes;                                                /* bytes 保存按首字节识别的预期总长度。 */
    if((lead >> 5) == 0x6)                                             /* 首部为 110 时按双字节组装。 */
    {
        bytes = 2;                                                     /* 预期再读取一个续字节。 */
    }
    else if((lead >> 4) == 0xe)                                        /* 首部为 1110 时按三字节组装。 */
    {
        bytes = 3;                                                     /* 预期再读取两个续字节。 */
    }
    else if((lead >> 3) == 0x1e)                                       /* 首部为 11110 时按四字节组装。 */
    {
        bytes = 4;                                                     /* 预期再读取三个续字节。 */
    }
    else                                                               /* 其余首字节不构成有效起点。 */
    {
        return 1;                                                      /* 丢弃非法首字节，让调用者从下一字节继续。 */
    }

    /* 按 UTF-8 的 6 位续字节拼接。截断或坏前缀时返回已消费的字节数。 */
    uint32_t cp = lead & ((1u << (7 - bytes)) - 1);                    /* 提取首字节的有效数据位，准备逐段拼接。 */
    for(unsigned int i = 1; i < bytes; ++i)                            /* 从第一个续字节开始，直到满足预期长度。 */
    {
        if(i >= size || (data[i] & 0xc0) != 0x80)                      /* 越过可读边界或续字节前缀非 10 时停止。 */
        {
            return i;                                                  /* 消费已读过的合法前缀，留下不属于本字符的下一个字节。 */
        }

        cp = (cp << 6) | (data[i] & 0x3f);                             /* 将累积值左移 6 位，并合入该续字节的有效位。 */
    }

    /* 通过 0x80、0x800 和 0x10000 边界判断 2、3、4 字节编码是否用了过长表示。 */
    const bool overlong = (bytes == 2 && cp < 0x80) ||
                          (bytes == 3 && cp < 0x800) ||
                          (bytes == 4 && cp < 0x10000);
    if(overlong || (cp >= 0xd800 && cp <= 0xdfff) || cp > 0x10ffff)    /* 拒绝过长编码、UTF-16 代理区或大于 Unicode 上限的标量。 */
    {
        return 1;                                                      /* 无效组装结果只消费首字节，输出保持 U+FFFD。 */
    }

    *scalar = cp;                                                      /* 所有检查通过后发布得到的标量。 */
    return bytes;                                                      /* 返回该有效序列的实际字节数。 */
}
