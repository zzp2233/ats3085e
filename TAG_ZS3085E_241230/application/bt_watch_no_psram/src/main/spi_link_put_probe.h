/* 无 SD 卡的 P3 探针。串口 Shell 串行收取请求规格，发起 SPI 和网络操作前先检查总长和 CRC。
 * Shell 用 spi2putcfg 填好规格后由 spi2putgen 消费，sfile_run 负责实际的 SPI 会话。 */
#ifndef ATS_SPI_LINK_PUT_PROBE_H
#define ATS_SPI_LINK_PUT_PROBE_H

/* 系统堆由应用内存池提供。诊断使用 K_NO_WAIT 分配，空间不足时立即报错。 */
extern struct k_heap sys_mem_pool;    /* 应用定义系统堆，此处仅声明供暂存规格使用。 */

static struct {
    uint8_t *data;               /* begin 分配的请求规格暂存区。 */
    uint32_t size, used, crc;    /* 协议总长度、已连续填入的字节数和预期 CRC32。 */
} sfile_put_spec;

/**
 * @brief     解码串口分段输入中的一位十六进制数。
 * @param  c  [输入]一个 ASCII 字符。
 * @retval    0～15 为数值，-1 为非法字符。
 */
static int sfile_probe_hex(char c)
{
    /* 允许大小写十六进制字母。 */
    if(c >= '0' && c <= '9')
    {
        return c - '0';         /* 数字字符对应十六进制 0～9。 */
    }

    if(c >= 'a' && c <= 'f')    /* 小写 a～f 是合法的十六进制后六位，按 10～15 转换。 */
    {
        return c - 'a' + 10;
    }

    if(c >= 'A' && c <= 'F')    /* 大写 A～F 同样有效，其他非数字字符交给失败返回。 */
    {
        return c - 'A' + 10;
    }

    return -1;                  /* 非十六进制字符不可纳入暂存块。 */
}

/**
 * @brief         解析有上限的十进制非负整数。
 * @param  s      [输入]以零结束的非空指针。
 * @param  max    [输入]含端点的上限。
 * @param  value  [输出]非空整数地址。
 * @retval        true 成功，false 为格式或范围错误。
 */
static bool sfile_probe_number(const char *s, uint32_t max, uint32_t *value)
{
    /* 拒绝空串、符号及尾随字符，成功才写出值。 */
    uint32_t n = 0;                 /* n：初始值零，使逐位十进制累加有确定起点。 */

    if(!*s)                         /* 空的十进制字符串不是零，拒绝作为配置长度或偏移。 */
    {
        return false;
    }

    while(*s)                       /* 读到字符串结尾才算整个数字合法。 */
    {
        unsigned int digit;         /* 当前待乘加的十进制数字，范围 0～9。 */

        if(*s < '0' || *s > '9')    /* 任一字符不是十进制数字就拒绝整个参数，不接受前缀解析。 */
        {
            return false;
        }

        /* 转成数值后推进输入位置。 */
        digit = (unsigned int)(*s++ - '0');

        /* 当前数位本身超限，或乘十加数位将超过 max，都拒绝并避免无符号溢出。 */
        if(digit > max || n > (max - digit) / 10u)
        {
            return false;
        }

        n = n * 10u + digit;        /* 剩余范围已校核，此处乘十不会回绕。 */
    }
    *value = n;                     /* 完整字符串验证通过才提交数值。 */
    return true;                    /* 所有输入已完整转换。 */
}

/**
 * @brief    擦除并释放上次 Shell 暂存的 HTTP 请求规格。
 * @param    无。
 * @retval   无。
 */
static void sfile_probe_clear(void)
{
    /* 先按原分配长度逐字节擦除，再清空指针、进度及 CRC。
     * 尚未 begin 或已 clear 时没有可释放的数据区。 */
    if(sfile_put_spec.data)
    {
        volatile uint8_t *p = sfile_put_spec.data;          /* 将擦除写作用于真实缓存字节。 */
        uint32_t n          = sfile_put_spec.size;          /* 使用原申请长度覆盖整个规格区。 */

        while(n--)
        {
            /* 不论实际已写入多少，释放前擦除整块分配空间。 */
            *p++ = 0;
        }
        k_heap_free(&sys_mem_pool, sfile_put_spec.data);    /* 擦除之后才把缓冲归还原系统堆。 */
    }

    /* 清空数据指针、容量、写入进度和预期校验值。 */
    memset(&sfile_put_spec, 0, sizeof(sfile_put_spec));
}

/**
 * @brief        在串口命令间暂存并拼接一份 PUT 请求规格。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]子命令及对应的长度、CRC32 或偏移和十六进制数据。
 * @retval       0 成功，-EINVAL 为格式、范围或进度错误，-ENOMEM 为堆空间不足。
 * @note         begin 设置总长度与 CRC32；data 只允许按序追加；clear 擦除暂存。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2putcfg, ...) 分派。
 * @note         阶段 1 处理清除命令 → 2 建立下载规格缓冲 → 3 校验并追加一段规格。
 */
static int shell_spi2putcfg(const struct shell *sh, size_t argc, char *argv[])
{

    /* size 是 begin 声明的规格字节数，offset 是 data 的分段起点，crc 累积解码预期 CRC32。 */
    uint32_t size, offset, crc = 0;

    /* i 遍历输入字符；chars 记录本次十六进制文本长度。 */
    unsigned int i, chars;

    /* 阶段 1｜处理清除命令。clear 用 sfile_probe_clear 擦除跨命令暂存；其他命令需符合参数个数，否则拒绝。
     * clear 不需要规格长度或数据。 */
    if(argc == 2 && !strcmp(argv[1], "clear"))
    {
        sfile_probe_clear();              /* 擦除已暂存的请求规格并清空游标。 */
        shell_print(sh, "SPI PUT CFG cleared");
        return 0;                         /* 已处理清除命令，此调用不会进入传输。 */
    }

    /* 非清理命令须有命令名、子命令和两项参数，项数错误不改缓存。 */
    if(argc != 4)
    {
        /* begin 和 data 都需要子命令及两项数据。 */
        return -EINVAL;
    }

    /* 阶段 2｜建立下载规格缓冲。begin 接收总字节数和预期 CRC，分配一次暂存空间供后续 data 命令连续写入。参数无效时不能启动实际 PUT。 */
    if(!strcmp(argv[1], "begin"))
    {
        /* begin 长度须是范围内非零十进制数，预期 CRC 须恰有八个十六进制字符。 */
        if(!sfile_probe_number(argv[2], SFILE_HTTP_META_MAX, &size) || !size || strlen(argv[3]) != 8u)
        {
            return -EINVAL;
        }

        for(i = 0; i < 8u; ++i)           /* 将预期校验值的八个字符逐位解码。 */
        {
            /* 输入一位对应 CRC32 的四位。 */
            int digit = sfile_probe_hex(argv[3][i]);

            /* CRC 文本中任一位无法解码时退出，不按不完整校验值创建规格。 */
            if(digit < 0)
            {
                return -EINVAL;
            }

            /* 按输入顺序拼出完整的 32 位预期值。 */
            crc = (crc << 4) | (unsigned int)digit;
        }
        sfile_probe_clear();              /* 新规格的参数验证通过后才清除上一份。 */

        /* 使用即时分配，使 Shell 在内存不足时可以立即返回。 */
        sfile_put_spec.data = k_heap_alloc(&sys_mem_pool, size, K_NO_WAIT);

        /* 堆不能分配 size 字节时报告 -ENOMEM，不能接收后续规格块。 */
        if(!sfile_put_spec.data)
        {
            return -ENOMEM;
        }

        sfile_put_spec.size = size;       /* 保存校验过的总长以约束后续追加。 */
        sfile_put_spec.crc  = crc;        /* 保留外部声明的整体 CRC，在真正发 PUT 前比对。 */
    }
    else if(!strcmp(argv[1], "data"))
    {
        /* 阶段 3｜校验并追加一段规格。只有 data 子命令进入此分支；其他名称由后续分支拒绝。
         * data 的偏移须等于 used，先检查每个十六进制字符，再解为实际字节。拒绝断续或非法输入，避
         * 免留下半个片段。
         */
        chars = strlen(argv[3]);

        /* 必须顺着当前游标追加，且此段不超出剩余容量。 */
        if(!sfile_put_spec.data || !chars || chars > 128u || (chars & 1u) ||
           !sfile_probe_number(argv[2], SFILE_HTTP_META_MAX, &offset) || offset != sfile_put_spec.used ||
           chars / 2u > sfile_put_spec.size - offset)
        {
            return -EINVAL;               /* 任一长度或偏移检查失败时本段完全不写入。 */
        }

        /* 整段十六进制通过校验以后才写暂存区，防止错误输入留下半段数据。 */
        for(i = 0; i < chars; ++i)
        {
            /* 任一字符不是十六进制数便拒绝本次追加，避免部分数据污染缓存。 */
            if(sfile_probe_hex(argv[3][i]) < 0)
            {
                return -EINVAL;
            }
        }                                 /* 先扫描整串，任何非法位都会取消这段数据。 */
        for(i = 0; i < chars; i += 2u)    /* 数据确认后，每两个字符写成一个原始字节。 */
        {
            /* 先高四位再低四位还原二进制字节。 */
            sfile_put_spec.data[offset++] =
                (uint8_t)((sfile_probe_hex(argv[3][i]) << 4) | sfile_probe_hex(argv[3][i + 1u]));
        }
        sfile_put_spec.used = offset;     /* 整段成功后提交新的已用长度。 */
    }
    else
    {
        return -EINVAL;                   /* 不支持的子命令不能改变暂存进度。 */
    }

    shell_print(sh, "SPI PUT CFG bytes=%u/%u", sfile_put_spec.used, sfile_put_spec.size);
    return 0;                             /* 正常追加后只报告累计长度，不发送网络请求。 */
}

/**
 * @brief        用暂存的请求规格和确定性生成数据执行一次 PUT。
 * @param  sh    [输入]本次命令的有效 Shell 实例。
 * @param  argc  [输入]含命令名在内的参数项数。
 * @param  argv  [输入]正文的十进制字节数，范围 1～10000*SFILE_DATA_BYTES。
 * @retval       0 成功，负值为参数、规格 CRC、SPI 或交付错误。
 * @note         通过入口校验后调用传输，返回即擦除规格，即使远端结果未知也不复用。
 * @note         由 system_app_shell.c 的 SHELL_CMD(spi2putgen, ...) 分派。
 * @note         阶段 1 校验长度和暂存规格 → 2 核对请求前缀 → 3 擦除一次性规格。
 */
static int shell_spi2putgen(const struct shell *sh, size_t argc, char *argv[])
{
    /* http：响应通过串口分行输出，不要求本地文件系统。 */
    struct sfile_http_files http = {.console_result = true};

    /* x 绑定生成正文的读取器和通用 HTTP 描述，供同一 SPI 发送流程提交测试。 */
    struct sfile_sender x = {
        .http             = &http,    /* 通过 http 对象提交暂存的请求规格，并把响应交回控制台。 */

        /* 按块生成 PUT 正文，单次测试无需占用整份文件大小的内存。 */
        .read_block       = sfile_read_generated,

        /* 不指定坏块，本命令只检查真实 PUT 链路与返回结果。 */
        .bad_block        = UINT32_MAX,

        /* 选择通用 HTTP 开始命令，从机根据规格里的 PUT 方法发起请求。 */
        .delivery_command = SFILE_START_HTTP,
    };

    /* prefix：规格应以 PUT 方法行和 HTTPS 地址前缀起始。 */
    static const char prefix[] = "PUT\nhttps://";
    unsigned int i;                   /* i：逐字节匹配固定前缀使用的偏移。 */
    int ret;                          /* ret：同步传输的返回值需保留到清理结束。 */

    /* 阶段 1｜校验长度和暂存规格。发起网络前核对生成长度、规格完整性和整体 CRC，再检查规格以 HTTPS PUT 开头。 */
    if(argc != 2 || !sfile_probe_number(argv[1], 10000u * SFILE_DATA_BYTES, &x.size) || !x.size)
    {
        return -EINVAL;               /* 生成正文必须有至少一个字节。 */
    }

    /* 必须已完整接收 begin 承诺的总长度。 */
    if(!sfile_put_spec.data ||
       sfile_put_spec.used != sfile_put_spec.size)
    {
        /* 尚未 begin 或暂存未齐，全程不发 SPI 请求。 */
        return -EINVAL;
    }

    /* 缓存内容重算的 CRC 与 begin 给定值不符时返回坏消息，禁止上传。 */
    if((sfile_crc32(UINT32_MAX, sfile_put_spec.data, sfile_put_spec.size) ^ UINT32_MAX) != sfile_put_spec.crc)
    {
        return -EBADMSG;
    }

    /* 规格长度须能容纳预期方法和地址前缀，短输入拒绝进一步匹配。 */
    if(sfile_put_spec.size < sizeof(prefix))
    {
        return -EINVAL;
    }

    /* 阶段 2｜核对请求前缀。比较固定前缀时不将 C 字符串结尾零作为协议信息。 */
    for(i = 0; i < sizeof(prefix) - 1u; ++i)
    {
        /* 规格的每个固定前缀字节都须匹配 PUT 形式，错一位便拒绝发送。 */
        if(sfile_put_spec.data[i] != (uint8_t)prefix[i])
        {
            return -EINVAL;
        }
    }                                 /* 逐字节检查方法行和 HTTPS 前缀，不假定缓冲以零结束。 */

    /* 在同步文件会话中借用暂存数据作为请求元信息。 */
    http.spec_data = sfile_put_spec.data;

    /* 告诉文件协议按规格实际字节总数分段。 */
    http.spec_size = (uint16_t)sfile_put_spec.size;

    /* 申请配对传输，使用蜂窝/TLS 测试的 SPI 时钟。 */
    ret            = sfile_run(sh, x, NULL, true, SFILE_HTTPS_HZ);

    /* 阶段 3｜擦除一次性规格。已尝试传输的请求只使用一次，SPI 失败或远端结果未知时同样擦除。 */
    sfile_probe_clear();              /* 返回之后不再保留已尝试过的规格。 */
    return ret;                       /* 清理暂存后返回原始传输状态。 */
}

#endif
