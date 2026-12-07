/* 主从两端共用的 SPI 文件协议 V1，以 512 字节为物理块，所有多字节字段低字节在前。
 * 主机用 sfile_frame 组帧，sfile_valid 验帧；UMA503 的同名协议头决定双方对字段顺序与偏移的解释。 */
#ifndef SPI_LINK_FILE_PROTOCOL_H
#define SPI_LINK_FILE_PROTOCOL_H

#define SFILE_MASTER 0xacu    /* 文件协议主机发送方向。 */
#define SFILE_SLAVE 0xcau     /* 从机返回方向，与测试图案协议区分。 */
#define SFILE_VERSION 1u      /* 线布局版本，收发两端必须一致。 */

/* 文件协议帧头占前 16 字节。其后最多 480 字节正文，尾部 CRC16 始终位于偏移 510、511。 */
#define SFILE_HEADER 16u
#define SFILE_DATA_BYTES 480u    /* 单块可承载的文件或控制数据上限，单位字节。 */

/* 按最多 100 个 DATA 块确认一组，满组正文为 100 × 480 = 48,000 字节。组是对账范围，不另包成一个 SPI 帧。 */
#define SFILE_GROUP 100u
#define SFILE_DELIVERY_MAX_HOLD_MS 15000u    /* 交付诊断允许请求的最大静默毫秒数。 */

/* 覆盖 100 个组内位置需要 13 字节；1 表示已收到，末字节和尾组中超出实际块数的位不用于补传。 */
#define SFILE_BITMAP 13u

/* 普通 ACK 载荷共 15 字节，即原命令、处理状态和 13 字节接收位图。收到 ACK 后仍须读取状态。 */
#define SFILE_ACK_BYTES (2u + SFILE_BITMAP)
#define SFILE_HTTP_GROUP200_FLAG 0x8000u /* START_HTTP 规格长度高位，明确请求 200 块。 */
/* HTTPS 可协商每组最多 200 个 DATA 块。缺块位图以每块一位计算容量。 */
#define SFILE_HTTP_GROUP_MAX 200u
#define SFILE_HTTP_GROUP_BITMAP ((SFILE_HTTP_GROUP_MAX + 7u) / 8u)

/* 设备信息为版本、4 字节小端 UTC 秒数、15 个 ASCII 数字的 IMEI。 */
#define SFILE_DEVICE_INFO_BYTES 20u
#define SFILE_HTTPS_SEED_BYTES 48u    /* 从主机硬件 TRNG 取得 48 字节后交给从机 TLS。 */

/* HTTPS 开始参数先放正文长度，再放随机种子。 */
#define SFILE_HTTPS_START_FIXED (4u + SFILE_HTTPS_SEED_BYTES)

/* 旧 HTTPS 开始命令能在一个控制载荷中容纳的 URL 字节数。 */
#define SFILE_HTTPS_URL_MAX (SFILE_DATA_BYTES - SFILE_HTTPS_START_FIXED)

/* 旧结果头在普通 ACK 后另带 16 位 HTTP 状态码。 */
#define SFILE_HTTP_RESULT_HEAD (SFILE_ACK_BYTES + 2u)
#define SFILE_HTTP_RESPONSE_MAX 192u    /* 旧 FINISH 内联的响应数据上限，单位字节。 */
#define SFILE_HTTP_META_MAX 3072u       /* 通用 HTTP 规格经 META 分段传输的总长度上限。 */
#define SFILE_HTTP_BODY_MAX 16384u      /* 通用 HTTP 结果可供分页读取的最大字节数。 */
#define SFILE_HTTP_PAGE_BYTES 400u      /* 每次 HTTP_READ 返回的正文长度上限。 */
#define SFILE_NAME_MAX 31u              /* 从机文件名的最大字节数，不计终止符。 */
#define SFILE_MAX_SIZE 0x7fffffffu      /* 文件长度与有符号 32 位定位接口相容。 */

/* 储存 CRC16 的固定位置，校验范围随有效载荷长度变化。 */
#define SFILE_CRC_OFFSET (SWAP_BLOCK_SIZE - 2u)
#define SFILE_PROBE_COOKIE 0x51554954u    /* 仅用于离线 QUIET 诊断的标记。 */

/* 见证字位于块尾保留区，独立于头和有效载荷的 CRC16。 */
#define SFILE_PAIR_WITNESS_OFFSET (SWAP_BLOCK_SIZE - 8u)
#define SFILE_PAIR_WITNESS 0xa35ce719u       /* 接收端用已知常数检查配对槽的边界。 */
#define SFILE_RESYNC_COOKIE 0x5253594eu      /* 要求双方重置配对传输边界的 V1 标记。 */
#define SFILE_RECOVERY_COOKIE 0x52585032u    /* 从机通告 RX 边界已重建；主机还需重新握手。 */
#define SFILE_BOOT_COOKIE 0x42535431u        /* 启动期单块授权握手的版本标记。 */
#define SFILE_LINK_BOOT 19u                  /* 独立的新启动命令号，避免改变现有枚举的线值。 */

/* 控制帧以传输号、请求号和索引匹配 ACK。IDLE 仅占一个流水槽，无业务载荷。 */
enum sfile_command {
    /* 依次为空闲填充、开始落盘、文件数据块和分组确认。 */
    SFILE_IDLE, SFILE_START, SFILE_DATA, SFILE_GROUP_END,

    /* QUERY/FINISH/ABORT/ACK 用于查询、提交、取消和回执；后续 START 类型指定 RAM、配对、交付、流式或 HTTP 模式。META/READ 分段写入请求规格和回读响应，末三项用于设备信息和运行期重同步。 */
    SFILE_QUERY, SFILE_FINISH, SFILE_ABORT, SFILE_ACK, SFILE_START_RAM, SFILE_START_PAIR, SFILE_START_DELIVERY, SFILE_START_STREAM, SFILE_START_HTTPS, SFILE_START_HTTP, SFILE_HTTP_META, SFILE_HTTP_READ, SFILE_DEVICE_INFO, SFILE_LINK_RESYNC, SFILE_LINK_RECOVERY
};
enum sfile_status {
    /* 依次表示成功、缺块、仍在处理和输入或状态无效。 */
    SFILE_OK, SFILE_MISSING, SFILE_BUSY, SFILE_INVALID,

    /* 依次表示存储失败、文件校验错误、目标已存在、交付发送失败和 HTTP 失败。 */
    SFILE_STORAGE, SFILE_CHECKSUM, SFILE_EXISTS, SFILE_SEND_FAILED, SFILE_HTTP_FAILED
};

/**
 * @brief     从非对齐线协议字段读取小端 32 位值。
 * @param  p  [输入]至少四个连续可读字节。
 * @retval    还原的无符号值。
 * @note      按字节拼接，不依赖主机对齐要求。
 */
static inline uint32_t sfile_u32(const uint8_t *p)
{
    /* 先分别转为 32 位再移位，避免未对齐的总线宽读。
     * 四个字节分别左移到各自的字节位置再作按位或。 */
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/**
 * @brief         将 16 位值写成低字节在前的线格式。
 * @param  p      [输出]至少两字节可写区。
 * @param  value  [输入]要编码的无符号值。
 * @retval        无。
 */
static inline void sfile_put16(uint8_t *p, uint16_t value)
{
    /* 只覆盖目标的两个字节。 */
    p[0] = (uint8_t)value;           /* 先写低八位。 */
    p[1] = (uint8_t)(value >> 8);    /* 高八位放在较高地址。 */
}

/**
 * @brief         将 32 位值写成小端线格式。
 * @param  p      [输出]至少四字节可写区。
 * @param  value  [输入]要编码的无符号值。
 * @retval        无。
 */
static inline void sfile_put32(uint8_t *p, uint32_t value)
{
    /* 由两次小端 16 位写入组成。 */
    sfile_put16(p, (uint16_t)value);                /* 低半字占前两字节。 */
    sfile_put16(p + 2, (uint16_t)(value >> 16));    /* 高半字占后两字节。 */
}

/**
 * @brief             封装文件传输块的地址、请求标识、载荷长度与 CRC16。
 * @param  p          [输入输出]512 字节块，载荷已备好。
 * @param  direction  [输入]主机或从机方向标识。
 * @param  command    [输入]本块协议命令。
 * @param  tid        [输入]传输标识。
 * @param  index      [输入]DATA 使用本次正文内的块号，GROUP_END 使用组首块号，HTTP_META 和 HTTP_READ 分别使用规格和响应内的字节偏移。
 * @param  request    [输入]用于匹配控制 ACK 的请求号。
 * @param  len        [输入]已填的有效载荷长度，0～480 字节。
 * @retval            无。
 * @note              16 字节头依次存方向、版本、命令、保留字节、传输号、索引、请求号和载荷长度。块尾 CRC 仅覆盖头及有效载荷。
 */
static inline void sfile_frame_header(uint8_t *p, uint8_t direction, uint8_t command, uint32_t tid,
                                      uint32_t index, uint16_t request, uint16_t len)
{
    /* 调用前把有效载荷写在偏移 16 处。CRC 放在块尾，只覆盖头和有效载荷。 */
    p[0] = direction;                /* 方向标志区分主机请求与从机回传。 */
    p[1] = SFILE_VERSION;            /* 供接收端拒绝不兼容的线布局。 */
    p[2] = command;                  /* 命令决定 index 与 payload 的解释方式。 */
    p[3] = 0;                        /* 预留字节固定写零。 */
    sfile_put32(p + 4, tid);         /* 写本次传输的 32 位标识。 */
    sfile_put32(p + 8, index);       /* 数据块号或控制操作约定的索引。 */
    sfile_put16(p + 12, request);    /* 写本请求号以排除旧 ACK。 */
    sfile_put16(p + 14, len);        /* 有效载荷的实际字节数，尾块可不足 480 字节。 */
}

static inline void sfile_frame(uint8_t *p, uint8_t direction, uint8_t command, uint32_t tid, uint32_t index,
                               uint16_t request, uint16_t len)
{
    sfile_frame_header(p, direction, command, tid, index, request, len);
    /* 帧尾第 510、511 字节保存 CRC16；若最后一块只有 1 字节正文，本帧只对头和正文共 17 字节求 CRC。 */
    sfile_put16(p + SFILE_CRC_OFFSET, swap_crc(p, SFILE_HEADER + len));
}

/**
 * @brief             验证文件块的方向、版本、保留位、长度与 CRC。
 * @param  p          [输入]可读完整 512 字节块。
 * @param  direction  [输入]预期对端方向。
 * @retval            非零表示这些字段全部通过，0 表示无效。
 * @note              本层只验证帧格式；调用方还须匹配命令和请求身份。
 */
static inline int sfile_valid(const uint8_t *p, uint8_t direction)
{
    uint16_t len = swap_u16(p + 14);    /* len：提取对端报告的长度，验证上限后才用它读载荷。 */

    /* 先约束方向、版本、保留字节和声明长度，再按该长度复算校验。
     * 用收到的帧头和实际载荷复算 CRC。 */
    return p[0] == direction && p[1] == SFILE_VERSION && !p[3] && len <= SFILE_DATA_BYTES &&
           swap_u16(p + SFILE_CRC_OFFSET) ==
               swap_crc(p, SFILE_HEADER + len);
}

/**
 * @brief          计算从指定块号开始的本组实际块数。
 * @param  blocks  [输入]文件的总数据块数。
 * @param  first   [输入]本组首块的零基块号。
 * @retval         剩余块数与 SFILE_GROUP 的较小值。
 */
static inline unsigned int sfile_group_count(uint32_t blocks, uint32_t first)
{
    /* 调用方保证 first 不大于 blocks，最后一组可能不足 100 块。 */
    uint32_t remaining = blocks - first;    /* remaining：记录从本组起点到文件末尾的剩余块数。 */

    /* 满组以 100 块确认，最后一组只包括文件中确有的块。 */
    return remaining >= SFILE_GROUP ? SFILE_GROUP : (unsigned int)remaining;
}

/**
 * @brief          查询分组确认位图中的一个槽位。
 * @param  bitmap  [输入]包含目标位的有效位图。
 * @param  i       [输入]本组内的零基块号。
 * @retval         1 该位已设置，0 该位未设置。
 */
static inline int sfile_bit(const uint8_t *bitmap, unsigned int i)
{
    /* 组内槽位 i 由第 i/8 字节的低位起排列。 */
    return (bitmap[i / 8u] >> (i % 8u)) & 1u;    /* 先定位字节，再取由低至高对应的状态位。 */
}

/**
 * @brief        验证可传给从机用于创建文件的名称字节。
 * @param  name  [输入]至少 len 个名称字节。
 * @param  len   [输入]有效名称字节数，1～31。
 * @retval       1 合法，0 为长度、首尾或字符错误。
 */
static inline int sfile_name_valid(const uint8_t *name, unsigned int len)
{
    /* 允许字母数字、点、下划线和连字符；首尾点及路径分隔符均不通过。 */
    unsigned int i;             /* i：遍历名称原始字节，无需输入末尾带零。 */

    /* 名字为空、超过上限或以点开头或收尾都拒绝，避免产生特殊目标名。 */
    if(!len || len > SFILE_NAME_MAX || name[0] == '.' || name[len - 1] == '.')
    {
        return 0;
    }

    for(i = 0; i < len; ++i)    /* 逐个检查所有字符，排除路径分隔符和控制字符。 */
    {
        /* 按无符号八位比较，非 ASCII 不会误当字母或数字。 */
        uint8_t c = name[i];

        /* 限定英文字母、数字、点、下划线和连字符，其他字符均不能进入目标路径。 */
        if(!(c >= 'a' && c <= 'z') && !(c >= 'A' && c <= 'Z') && !(c >= '0' && c <= '9') && c != '.' &&
           c != '_' && c != '-')
        {
            return 0;
        }
    }
    return 1;                   /* 文件名全部通过白名单。 */
}

/**
 * @brief       用字节查表续算文件内容的反射 CRC32。
 * @param  crc  [输入]上次的原始累加状态。
 * @param  p    [输入]至少 len 个源字节。
 * @param  len  [输入]本次参与校验的字节数。
 * @retval      续算后的原始 CRC 状态。
 * @note        首块用 UINT32_MAX；调用方在最终 FINISH 前异或 UINT32_MAX，补块不重复累计。
 */
static const uint32_t sfile_crc32_table[256] = {
    0x00000000u, 0x77073096u, 0xee0e612cu, 0x990951bau, 0x076dc419u, 0x706af48fu, 0xe963a535u, 0x9e6495a3u,
    0x0edb8832u, 0x79dcb8a4u, 0xe0d5e91eu, 0x97d2d988u, 0x09b64c2bu, 0x7eb17cbdu, 0xe7b82d07u, 0x90bf1d91u,
    0x1db71064u, 0x6ab020f2u, 0xf3b97148u, 0x84be41deu, 0x1adad47du, 0x6ddde4ebu, 0xf4d4b551u, 0x83d385c7u,
    0x136c9856u, 0x646ba8c0u, 0xfd62f97au, 0x8a65c9ecu, 0x14015c4fu, 0x63066cd9u, 0xfa0f3d63u, 0x8d080df5u,
    0x3b6e20c8u, 0x4c69105eu, 0xd56041e4u, 0xa2677172u, 0x3c03e4d1u, 0x4b04d447u, 0xd20d85fdu, 0xa50ab56bu,
    0x35b5a8fau, 0x42b2986cu, 0xdbbbc9d6u, 0xacbcf940u, 0x32d86ce3u, 0x45df5c75u, 0xdcd60dcfu, 0xabd13d59u,
    0x26d930acu, 0x51de003au, 0xc8d75180u, 0xbfd06116u, 0x21b4f4b5u, 0x56b3c423u, 0xcfba9599u, 0xb8bda50fu,
    0x2802b89eu, 0x5f058808u, 0xc60cd9b2u, 0xb10be924u, 0x2f6f7c87u, 0x58684c11u, 0xc1611dabu, 0xb6662d3du,
    0x76dc4190u, 0x01db7106u, 0x98d220bcu, 0xefd5102au, 0x71b18589u, 0x06b6b51fu, 0x9fbfe4a5u, 0xe8b8d433u,
    0x7807c9a2u, 0x0f00f934u, 0x9609a88eu, 0xe10e9818u, 0x7f6a0dbbu, 0x086d3d2du, 0x91646c97u, 0xe6635c01u,
    0x6b6b51f4u, 0x1c6c6162u, 0x856530d8u, 0xf262004eu, 0x6c0695edu, 0x1b01a57bu, 0x8208f4c1u, 0xf50fc457u,
    0x65b0d9c6u, 0x12b7e950u, 0x8bbeb8eau, 0xfcb9887cu, 0x62dd1ddfu, 0x15da2d49u, 0x8cd37cf3u, 0xfbd44c65u,
    0x4db26158u, 0x3ab551ceu, 0xa3bc0074u, 0xd4bb30e2u, 0x4adfa541u, 0x3dd895d7u, 0xa4d1c46du, 0xd3d6f4fbu,
    0x4369e96au, 0x346ed9fcu, 0xad678846u, 0xda60b8d0u, 0x44042d73u, 0x33031de5u, 0xaa0a4c5fu, 0xdd0d7cc9u,
    0x5005713cu, 0x270241aau, 0xbe0b1010u, 0xc90c2086u, 0x5768b525u, 0x206f85b3u, 0xb966d409u, 0xce61e49fu,
    0x5edef90eu, 0x29d9c998u, 0xb0d09822u, 0xc7d7a8b4u, 0x59b33d17u, 0x2eb40d81u, 0xb7bd5c3bu, 0xc0ba6cadu,
    0xedb88320u, 0x9abfb3b6u, 0x03b6e20cu, 0x74b1d29au, 0xead54739u, 0x9dd277afu, 0x04db2615u, 0x73dc1683u,
    0xe3630b12u, 0x94643b84u, 0x0d6d6a3eu, 0x7a6a5aa8u, 0xe40ecf0bu, 0x9309ff9du, 0x0a00ae27u, 0x7d079eb1u,
    0xf00f9344u, 0x8708a3d2u, 0x1e01f268u, 0x6906c2feu, 0xf762575du, 0x806567cbu, 0x196c3671u, 0x6e6b06e7u,
    0xfed41b76u, 0x89d32be0u, 0x10da7a5au, 0x67dd4accu, 0xf9b9df6fu, 0x8ebeeff9u, 0x17b7be43u, 0x60b08ed5u,
    0xd6d6a3e8u, 0xa1d1937eu, 0x38d8c2c4u, 0x4fdff252u, 0xd1bb67f1u, 0xa6bc5767u, 0x3fb506ddu, 0x48b2364bu,
    0xd80d2bdau, 0xaf0a1b4cu, 0x36034af6u, 0x41047a60u, 0xdf60efc3u, 0xa867df55u, 0x316e8eefu, 0x4669be79u,
    0xcb61b38cu, 0xbc66831au, 0x256fd2a0u, 0x5268e236u, 0xcc0c7795u, 0xbb0b4703u, 0x220216b9u, 0x5505262fu,
    0xc5ba3bbeu, 0xb2bd0b28u, 0x2bb45a92u, 0x5cb36a04u, 0xc2d7ffa7u, 0xb5d0cf31u, 0x2cd99e8bu, 0x5bdeae1du,
    0x9b64c2b0u, 0xec63f226u, 0x756aa39cu, 0x026d930au, 0x9c0906a9u, 0xeb0e363fu, 0x72076785u, 0x05005713u,
    0x95bf4a82u, 0xe2b87a14u, 0x7bb12baeu, 0x0cb61b38u, 0x92d28e9bu, 0xe5d5be0du, 0x7cdcefb7u, 0x0bdbdf21u,
    0x86d3d2d4u, 0xf1d4e242u, 0x68ddb3f8u, 0x1fda836eu, 0x81be16cdu, 0xf6b9265bu, 0x6fb077e1u, 0x18b74777u,
    0x88085ae6u, 0xff0f6a70u, 0x66063bcau, 0x11010b5cu, 0x8f659effu, 0xf862ae69u, 0x616bffd3u, 0x166ccf45u,
    0xa00ae278u, 0xd70dd2eeu, 0x4e048354u, 0x3903b3c2u, 0xa7672661u, 0xd06016f7u, 0x4969474du, 0x3e6e77dbu,
    0xaed16a4au, 0xd9d65adcu, 0x40df0b66u, 0x37d83bf0u, 0xa9bcae53u, 0xdebb9ec5u, 0x47b2cf7fu, 0x30b5ffe9u,
    0xbdbdf21cu, 0xcabac28au, 0x53b39330u, 0x24b4a3a6u, 0xbad03605u, 0xcdd70693u, 0x54de5729u, 0x23d967bfu,
    0xb3667a2eu, 0xc4614ab8u, 0x5d681b02u, 0x2a6f2b94u, 0xb40bbe37u, 0xc30c8ea1u, 0x5a05df1bu, 0x2d02ef8du
};


static inline uint32_t sfile_crc32_step(uint32_t crc, uint8_t byte)
{
    return (crc >> 8) ^ sfile_crc32_table[(crc ^ byte) & 0xffu];
}

static inline uint32_t sfile_crc32(uint32_t crc, const uint8_t *p, unsigned int len)
{
    while(len--)                                /* 每次从输入消费一个字节，直到指定长度耗尽。 */
    {
        crc = sfile_crc32_step(crc, *p++);
    }
    return crc;                                 /* 交出未作最终异或的状态，下一段可直接接续。 */
}

#endif
