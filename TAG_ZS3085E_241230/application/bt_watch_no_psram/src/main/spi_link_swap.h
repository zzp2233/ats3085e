/* 角色互换测试协议 v3；两端保持字节一致。一帧 SWAP_SIZE 字节：  [0] 方向、[1] 版本、[2..3] 会话、
 * [4..5] 小端序号、[6..11] 六字节图案、  [12..13] 头部 CRC16（覆盖 [0..11]）、[14..SWAP_SIZE-3]
 * 载荷图案、  [SWAP_SIZE-2..SWAP_SIZE-1] 整帧 CRC16（覆盖前 SWAP_SIZE-2 字节）。V5 保持 v3 线上
 * 布局、256 字节帧和原 CRC 定义；提速不改变协议。旧 PIO 预装限制只适用于 PIO；503 DMA 不使用
 * SWAP_PRELOAD。单帧压测的从机在下一次事务回报上一有效请求的会话及序号；启动空闲帧为 sid=0、
 * seq=65535。spi2swap_run 用 swap_frame 编码测试帧，swap_check 核对对端帧；双帧与环形诊断复用相
 * 同的逻辑帧格式。 文件协议也复用本头的 swap_u16 和 swap_crc 读取小端字段、校验帧头与有效载荷；
 * 下面的 v3 测试图案有自己的布局。
 */
#ifndef SPI_LINK_SWAP_H_
#define SPI_LINK_SWAP_H_
#include <stdint.h>          /* 使用固定宽度整数，线协议不依赖两端 int 大小。 */
#define SWAP_SIZE 256u       /* 固定帧长；扩帧必须同步修改两端驱动、缓冲区及验证。 */
#define SWAP_HDR 14u         /* 帧头有效字节数，含头部 CRC。 */
#define SWAP_TAIL 2u         /* 帧尾整帧 CRC 字节数。 */
#define SWAP_PRELOAD 14u     /* 从机传输前可一次可靠装入 FIFO 的字节数。 */
#define SWAP_MASTER 0xA7u    /* 请求方向，区别于旧压力测试。 */
#define SWAP_SLAVE 0xB7u     /* 返回方向。 */
#define SWAP_GAP_MS 100u     /* 命令行未给间隔时使用的保守值。 */
#define SWAP_VER 3u          /* 协议版本，方向错和版本错共用 -2 返回码。 */

/**
 * @brief     从线协议读取一个小端 16 位字段。
 * @param  p  [输入]至少两字节可读区域，不可为空。
 * @retval    解码后的无符号整数。
 */
static inline uint16_t swap_u16(const uint8_t *p)
{
    /* 按字节访问，不要求地址对齐。 */
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));    /* 高字节提升后移位，避免未对齐宽访问。 */
}

/**
 * @brief     计算 CRC16-CCITT-FALSE，保护帧头及测试数据。
 * @param  p  [输入]至少 n 字节可读缓冲区，不可为空。
 * @param  n  [输入]参与校验的字节数量。
 * @retval    初值 0xffff、多项式 0x1021 的 CRC，无最终异或。
 * @note      256 项字节查表，每字节更新一次；与原半字节 CRC 完全兼容。
 */
static const uint16_t swap_crc_table[256] = {
    0x0000, 0x1021, 0x2042, 0x3063, 0x4084, 0x50a5, 0x60c6, 0x70e7,
    0x8108, 0x9129, 0xa14a, 0xb16b, 0xc18c, 0xd1ad, 0xe1ce, 0xf1ef,
    0x1231, 0x0210, 0x3273, 0x2252, 0x52b5, 0x4294, 0x72f7, 0x62d6,
    0x9339, 0x8318, 0xb37b, 0xa35a, 0xd3bd, 0xc39c, 0xf3ff, 0xe3de,
    0x2462, 0x3443, 0x0420, 0x1401, 0x64e6, 0x74c7, 0x44a4, 0x5485,
    0xa56a, 0xb54b, 0x8528, 0x9509, 0xe5ee, 0xf5cf, 0xc5ac, 0xd58d,
    0x3653, 0x2672, 0x1611, 0x0630, 0x76d7, 0x66f6, 0x5695, 0x46b4,
    0xb75b, 0xa77a, 0x9719, 0x8738, 0xf7df, 0xe7fe, 0xd79d, 0xc7bc,
    0x48c4, 0x58e5, 0x6886, 0x78a7, 0x0840, 0x1861, 0x2802, 0x3823,
    0xc9cc, 0xd9ed, 0xe98e, 0xf9af, 0x8948, 0x9969, 0xa90a, 0xb92b,
    0x5af5, 0x4ad4, 0x7ab7, 0x6a96, 0x1a71, 0x0a50, 0x3a33, 0x2a12,
    0xdbfd, 0xcbdc, 0xfbbf, 0xeb9e, 0x9b79, 0x8b58, 0xbb3b, 0xab1a,
    0x6ca6, 0x7c87, 0x4ce4, 0x5cc5, 0x2c22, 0x3c03, 0x0c60, 0x1c41,
    0xedae, 0xfd8f, 0xcdec, 0xddcd, 0xad2a, 0xbd0b, 0x8d68, 0x9d49,
    0x7e97, 0x6eb6, 0x5ed5, 0x4ef4, 0x3e13, 0x2e32, 0x1e51, 0x0e70,
    0xff9f, 0xefbe, 0xdfdd, 0xcffc, 0xbf1b, 0xaf3a, 0x9f59, 0x8f78,
    0x9188, 0x81a9, 0xb1ca, 0xa1eb, 0xd10c, 0xc12d, 0xf14e, 0xe16f,
    0x1080, 0x00a1, 0x30c2, 0x20e3, 0x5004, 0x4025, 0x7046, 0x6067,
    0x83b9, 0x9398, 0xa3fb, 0xb3da, 0xc33d, 0xd31c, 0xe37f, 0xf35e,
    0x02b1, 0x1290, 0x22f3, 0x32d2, 0x4235, 0x5214, 0x6277, 0x7256,
    0xb5ea, 0xa5cb, 0x95a8, 0x8589, 0xf56e, 0xe54f, 0xd52c, 0xc50d,
    0x34e2, 0x24c3, 0x14a0, 0x0481, 0x7466, 0x6447, 0x5424, 0x4405,
    0xa7db, 0xb7fa, 0x8799, 0x97b8, 0xe75f, 0xf77e, 0xc71d, 0xd73c,
    0x26d3, 0x36f2, 0x0691, 0x16b0, 0x6657, 0x7676, 0x4615, 0x5634,
    0xd94c, 0xc96d, 0xf90e, 0xe92f, 0x99c8, 0x89e9, 0xb98a, 0xa9ab,
    0x5844, 0x4865, 0x7806, 0x6827, 0x18c0, 0x08e1, 0x3882, 0x28a3,
    0xcb7d, 0xdb5c, 0xeb3f, 0xfb1e, 0x8bf9, 0x9bd8, 0xabbb, 0xbb9a,
    0x4a75, 0x5a54, 0x6a37, 0x7a16, 0x0af1, 0x1ad0, 0x2ab3, 0x3a92,
    0xfd2e, 0xed0f, 0xdd6c, 0xcd4d, 0xbdaa, 0xad8b, 0x9de8, 0x8dc9,
    0x7c26, 0x6c07, 0x5c64, 0x4c45, 0x3ca2, 0x2c83, 0x1ce0, 0x0cc1,
    0xef1f, 0xff3e, 0xcf5d, 0xdf7c, 0xaf9b, 0xbfba, 0x8fd9, 0x9ff8,
    0x6e17, 0x7e36, 0x4e55, 0x5e74, 0x2e93, 0x3eb2, 0x0ed1, 0x1ef0
};

static inline uint16_t swap_crc_step(uint16_t crc, uint8_t byte)
{
    return (uint16_t)((crc << 8) ^ swap_crc_table[(crc >> 8) ^ byte]);
}

static inline uint16_t swap_crc(const uint8_t *p, unsigned int n)
{
    uint16_t crc = 0xffff;             /* crc：每次新帧或头部计算从同一初值开始。 */
    unsigned int i;                    /* i 是 CRC 的字节遍历索引，依次把输入数据纳入同一累加值。 */

    /* 每字节只查表一次；逐字节读取，支持任意地址对齐及短帧。 */
    for(i = 0; i < n; ++i)
    {
        crc = swap_crc_step(crc, p[i]);
    }
    return crc;                        /* 返回本次覆盖范围的 16 位余数。 */
}

/**
 * @brief         按帧内索引生成确定的测试图案字节。
 * @param  magic  [输入]本模式的方向字节。
 * @param  sid    [输入]会话号。
 * @param  seq    [输入]逻辑帧序号。
 * @param  i      [输入]该字节在帧内的索引。
 * @retval        该索引上应出现的字节值。
 */
static inline uint8_t swap_pat(uint8_t magic, uint16_t sid, uint16_t seq, unsigned int i)
{
    /* 只依赖帧字段和索引，两端各自算得同一结果，接收端可逐字节复算。
     * 方向、会话、序号和位置共同决定预期图案。 */
    return (uint8_t)(magic ^ (uint8_t)sid ^ (uint8_t)(sid >> 8) ^ (uint8_t)seq ^ (uint8_t)(seq >> 8) ^ (i * 29u));
}

/**
 * @brief         构造一整帧请求或确认，含头部 CRC 与整帧 CRC。
 * @param  p      [输出]至少 SWAP_SIZE 字节可写缓冲区，不可为空。
 * @param  magic  [输入]相应测试模式的主机或从机方向字节。
 * @param  sid    [输入]会话号；0 保留给启动或坏帧后的空闲回复。
 * @param  seq    [输入]本会话序号；空闲回复使用 65535。
 * @retval        无。
 * @note          不分配内存；先铺满图案再写 CRC，保证同一输入得到同一帧内容。
 */
static inline void swap_frame(uint8_t *p, uint8_t magic, uint16_t sid, uint16_t seq)
{
    unsigned int i;                               /* i：遍历帧内除帧尾 CRC 外的所有字节。 */
    uint16_t crc;                                 /* crc：分别保存头部 CRC 与整帧 CRC。 */

    p[0] = magic;                                 /* 方向字节。 */
    p[1] = SWAP_VER;                              /* 版本字节，防止旧协议固件混用。 */
    p[2] = (uint8_t)sid;                          /* 会话号低字节。 */
    p[3] = (uint8_t)(sid >> 8);                   /* 会话号高字节。 */
    p[4] = (uint8_t)seq;                          /* 序号低字节。 */
    p[5] = (uint8_t)(seq >> 8);                   /* 序号高字节。 */
    for(i = 6; i < SWAP_SIZE - SWAP_TAIL; ++i)
    {
        p[i] = swap_pat(magic, sid, seq, i);      /* 头部图案区与载荷区共用同一条图案规则。 */
    }

    /* 头部 CRC 放在第 12、13 字节，只覆盖真正的头字段，便于快速判方向与版本。 */
    crc   = swap_crc(p, SWAP_HDR - SWAP_TAIL);    /* 先算头前十二字节，头 CRC 自身不参与这一步。 */
    p[12] = (uint8_t)crc;                         /* 头 CRC 的低字节在前。 */
    p[13] = (uint8_t)(crc >> 8);                  /* 头 CRC 的高字节在后。 */

    /* 整帧 CRC 放在最后两字节，覆盖前 254 字节，包含头部 CRC 和整个载荷。 这次将已经写好的头 CRC
     * 也纳入计算。
     */
    crc              = swap_crc(p, SWAP_SIZE - SWAP_TAIL);
    p[SWAP_SIZE - 2] = (uint8_t)crc;              /* 整帧 CRC 低字节。 */
    p[SWAP_SIZE - 1] = (uint8_t)(crc >> 8);       /* 整帧 CRC 高字节。 */
}

/**
 * @brief         验证整帧 CRC、头部 CRC、方向、版本及关键索引图案。
 * @param  p      [输入]恰好一帧的可读缓冲区，不可为空。
 * @param  magic  [输入]期望对端的方向标识。
 * @retval        0：有效；-1：CRC 错；-2：方向或版本错；-3：图案错。
 * @note          整帧 CRC 已覆盖全部字节，图案只抽查头部与载荷三点，避免每帧做一遍全量复算。
 * @note          阶段 1 检查帧边界与方向 → 2 复算头部图案 → 3 抽查载荷图案。
 */
static inline int swap_check(const uint8_t *p, uint8_t magic)
{
    /* sid 是帧内会话号，seq 是本会话序号，校验时按两者重新生成预期字节。 */
    uint16_t sid, seq;
    unsigned int i;            /* i：抽查索引。 */

    /* 阶段 1｜检查帧边界与方向。帧尾和头部 CRC、方向字节和版本均须通过，才能按协议布局读取会话和序号。 */
    if(swap_u16(p + SWAP_SIZE - 2) != swap_crc(p, SWAP_SIZE - SWAP_TAIL))
    {
        return -1;             /* 整帧 CRC 先过。 */
    }

    /* 头部 CRC 不匹配直接报校验错误，此时不采信头内会话号和序号。 */
    if(swap_u16(p + 12) != swap_crc(p, SWAP_HDR - SWAP_TAIL))
    {
        return -1;
    }

    /* 帧方向魔数或版本不符返回 -2，拒绝使用不兼容的帧。 */
    if(p[0] != magic || p[1] != SWAP_VER)
    {
        return -2;
    }

    sid = swap_u16(p + 2);     /* 取会话号。 */
    seq = swap_u16(p + 4);     /* 取序号。 */

    /* 阶段 2｜复算头部图案。用收到的会话和序号重算头部六字节，发现不一致即停止检查。 */
    for(i = 6; i < 12; ++i)    /* 头部图案逐字节复算。 */
    {
        /* 头部模式字节与本会话及序号生成的预期不符时报告载荷错误。 */
        if(p[i] != swap_pat(magic, sid, seq, i))
        {
            return -3;
        }
    }

    /* 阶段 3｜抽查载荷图案。载荷抽查：首字节、中点、末字节；整帧 CRC 已经把其余字节兜住。 */
    if(p[SWAP_HDR] != swap_pat(magic, sid, seq, SWAP_HDR))
    {
        return -3;             /* 验证载荷首点。 */
    }

    /* 帧中点的抽检字节模式不符时报告载荷错误。 */
    if(p[(SWAP_SIZE - SWAP_TAIL) / 2] != swap_pat(magic, sid, seq, (SWAP_SIZE - SWAP_TAIL) / 2))
    {
        return -3;
    }

    /* 帧尾 CRC 之前的最后一个抽检字节不符时同样报告载荷错误。 */
    if(p[SWAP_SIZE - 3] != swap_pat(magic, sid, seq, SWAP_SIZE - 3))
    {
        return -3;
    }

    return 0;                  /* 全部格式、CRC 和指定图案点均符合测试协议。 */
}
#endif    /* 协议头文件保护结束。 */
