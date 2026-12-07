/* SPI 驱动通过 acts_clock_peripheral_enable 打开门控，再通过 clk_set_rate 设置控制器内部时钟。寄存器按 CLOCK_ID 映射；门控编号与各时钟源选择字段不是同一概念。 */
/*
 * Copyright (c) 2019 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file Leopard 外设时钟门控、父时钟选择与分频实现。
 */

#include <errno.h>
#include <kernel.h>
#include <device.h>
#include <soc.h>

/**
 * @brief      声明底层时钟使能入口。
 * @param  id  [输入] 外设时钟编号。
 * @retval     无。
 * @note       本文件没有调用此 extern；此处不展开其他实现。
 */
extern void cmu_dev_clk_enable(uint32_t id);

/**
 * @brief      声明底层时钟关闭入口。
 * @param  id  [输入] 外设时钟编号。
 * @retval     无。
 * @note       本文件没有调用此 extern。
 */
extern void cmu_dev_clk_disable(uint32_t id);

/**
 * @brief            在临界区内修改一位外设时钟门控。
 * @param  clock_id  [输入] 门控编号0～63；实现只拒绝大于上限的值，负值由调用者排除。
 * @param  enable    [输入] 非0开门控，0关门控。
 * @retval           无。
 * @note             关中断保护同一寄存器的读改写，避免本 CPU 中断并发覆盖。
 */
static void acts_clock_peripheral_control(int clock_id, int enable)
{
    /* key：按 clock_id 选择 CMU_DEVCLKEN0 或 CMU_DEVCLKEN1，在临界区仅置位或清除目标门控；超出上限时直接返回。 */
    unsigned int key;

    if(clock_id > CLOCK_ID_MAX_ID)                     /* 超出门控寄存器覆盖范围时不执行移位。 */
    {
        /* 结束当前无返回值接口；参数检查路径不继续写硬件。 */
        return;
    }

    key = irq_lock();                                  /* 禁止本CPU中断以保护门控寄存器读改写。 */

    if(enable)                                         /* 非0请求设置时钟使能位。 */
    {
        if(clock_id < 32)                              /* 编号0～31映射第一组门控。 */
        {
            sys_set_bit(CMU_DEVCLKEN0, clock_id);      /* 置第一组门控对应位。 */
        }
        else
        {
            /* 第二组编号减32得到组内位号。 */
            sys_set_bit(CMU_DEVCLKEN1, clock_id - 32);
        }
    }
    else
    {
        if(clock_id < 32)                              /* 编号0～31映射第一组门控。 */
        {
            sys_clear_bit(CMU_DEVCLKEN0, clock_id);    /* 清第一组门控对应位。 */
        }
        else
        {
            /* 清第二组门控对应位。 */
            sys_clear_bit(CMU_DEVCLKEN1, clock_id - 32);
        }
    }

    irq_unlock(key);                                   /* 恢复进入临界区前的中断状态。 */
}

/**
 * @brief            打开指定外设的时钟门控。
 * @param  clock_id  [输入] CLOCK_ID_* 编号，调用者须保证为 0～63。
 * @retval           无。
 * @note             门控读改写在本地关中断临界区内；不配置频率。
 */
void acts_clock_peripheral_enable(int clock_id)
{
    /* 使能值 1 交由 acts_clock_peripheral_control 更新对应的 DEVCLKEN 位，使外设获得模块时钟。 */
    acts_clock_peripheral_control(clock_id, 1);
}

/**
 * @brief            关闭指定外设的时钟门控。
 * @param  clock_id  [输入] CLOCK_ID_* 编号，调用者须保证为 0～63。
 * @retval           无。
 * @note             调用者须先停止外设传输；关时钟不会自动完成 SPI 数据收发。
 */
void acts_clock_peripheral_disable(int clock_id)
{
    /* 使能值 0 交由门控助手清除对应的 DEVCLKEN 位；调用者应已结束需要该时钟的访问。 */
    acts_clock_peripheral_control(clock_id, 0);
}

/**
 * @brief    根据 COREPLL 倍频字段计算频率。
 * @param    无。
 * @retval   COREPLL 当前频率，单位 Hz。
 * @note     取低6位乘 8 MHz，不检测 PLL 锁定状态。
 */
uint32_t clk_rate_get_corepll(void)
{
    /* COREPLL_CTL 的低六位给出 8 MHz 的倍数，先换算 MHz 再由 MHZ 宏返回 Hz，供后续分频计算。 */
    return MHZ(((sys_read32(COREPLL_CTL) & 0x3F) * 8));
}

/**
 * @brief           把时钟源和分频编码换算为频率。
 * @param  divisor  [输入] 分频字段编码；0～13 表示除1～14，14/15 表示除1.5/2.5。
 * @param  clk_src  [输入] 时钟源编码：0 RC4M、1 HOSC、2 COREPLL、3 RC64M、4 RC96M、5 RC128M、6 RC32K。
 * @retval          计算频率，单位 Hz；未识别时钟源时为0。
 * @note            此换算按代码使用 HOSC=32 MHz 等标称值，不测量实际振荡误差。
 * @note            阶段 1 选择输入时钟 → 2 解码分频系数。
 */
uint32_t soc_freq_calculate(uint8_t divisor, uint8_t clk_src)
{
    uint32_t freq = 0;                    /* freq：未知源编码默认得到0 Hz。 */

    /* 阶段 1｜选择输入时钟。clk_src 编码决定父时钟频率；未知编码保留零，随后分频也得到零。 */
    if(clk_src == 0)                      /* 内部4 MHz RC时钟。 */
    {
        freq = 4000000UL;                 /* 选4 MHz标称频率。 */
    }
    else if(clk_src == 1)                 /* 高速晶振按32 MHz换算。 */
    {
        freq = 32000000UL;                /* 选32 MHz标称频率。 */
    }
    else if(clk_src == 3)                 /* 内部64 MHz RC时钟。 */
    {
        freq = 64000000UL;                /* 选64 MHz标称频率。 */
    }
    else if(clk_src == 4)                 /* 内部96 MHz RC时钟。 */
    {
        freq = 96000000UL;                /* 选96 MHz标称频率。 */
    }
    else if(clk_src == 5)                 /* 内部128 MHz RC时钟。 */
    {
        freq = 128000000UL;               /* 选128 MHz标称频率。 */
    }
    else if(clk_src == 6)                 /* 内部32 kHz RC时钟。 */
    {
        freq = 32000UL;                   /* 选32 kHz标称频率。 */
    }
    else if(clk_src == 2)                 /* 使用 COREPLL 当前倍频计算值。 */
    {
        freq = clk_rate_get_corepll();    /* 从寄存器计算COREPLL频率。 */
    }

    /* 阶段 2｜解码分频系数。编码 14 和 15 分别表示除以 1.5 和 2.5，其余编码按普通整数分频计算输出频率。 */
    if(divisor == 14)                     /* 区分1.5的特殊分频编码。 */
    {
        /* 编码14：除1.5。 */
        freq = freq * 10 / 15;            /* 使用整数运算完成除1.5。 */
    }
    else if(divisor == 15)                /* 区分2.5的特殊分频编码。 */
    {
        /* 编码15：除2.5。 */
        freq = freq * 10 / 25;            /* 使用整数运算完成除2.5。 */
    }
    else
    {
        freq = freq / (divisor + 1);      /* 普通编码加1得到真实整数除数。 */
    }

    return freq;                          /* 返回分频后的Hz值。 */
}

/**
 * @brief            选择接近目标且按向上取整规则限频的分频编码。
 * @param  freq_mhz  [输入] 目标频率，单位 MHz，必须大于0。
 * @param  max_mhz   [输入] 父时钟频率，单位 MHz；调用者须保证范围合理。
 * @retval           0～15 的分频编码，14/15 为1.5/2.5分频。
 * @note             整数分频最大除14，目标过低时会钳位，不能保证始终不超过请求频率。
 */
uint8_t soc_freq_divisor_calculate(uint32_t freq_mhz, uint32_t max_mhz)
{
    uint8_t divisor;         /* divisor 保存4位时钟分频编码。 */

    /* 父频高于目标且不超过其 1.5 倍时选 1.5 分频，返回硬件编码 14。 */
    if(max_mhz > freq_mhz && max_mhz <= (freq_mhz * 3 / 2))
    {
        /* 父时钟在目标的1～1.5倍区间，选1.5分频。 */
        divisor = 14;        /* 编码14代表1.5分频。 */
    }

    /* 父频大于目标的两倍且不超过其 2.5 倍时选 2.5 分频，对应编码 15。 */
    else if((max_mhz > 2 * freq_mhz) && max_mhz <= (freq_mhz * 5 / 2))
    {
        /* 父时钟在目标的2～2.5倍区间，选2.5分频。 */
        divisor = 15;        /* 编码15代表2.5分频。 */
    }
    else
    {
        /* 其他区间使用整数分频并钳位编码。
         * 除数向上取整后减1，尽可能不超目标。 */
        divisor = (max_mhz + freq_mhz - 1) / freq_mhz - 1;
        if(divisor > 13)     /* 普通整数分频编码最大13。 */
        {
            divisor = 13;    /* 钳位到除14，可能仍高于过低请求。 */
        }
    }

    return divisor;          /* 返回可写入时钟分频字段的编码。 */
}

/**
 * @brief    读取 DSP 时钟源及分频字段并换算频率。
 * @param    无。
 * @retval   DSP 频率，单位 Hz。
 */
uint32_t soc_freq_get_dsp_freq(void)
{
    /* dspclk_div 从 CMU_DSPCLK 提取 bit7:4 的分频和 bit2:0 的时钟源，再由 soc_freq_calculate 换算实际频率。 */
    uint8_t dspclk_div = (sys_read32(CMU_DSPCLK) & (0xF << 4)) >> 4;
    uint8_t dspclk_src = sys_read32(CMU_DSPCLK) & 0x7;    /* dspclk_src：提取DSP时钟源编码位2:0。 */

    return soc_freq_calculate(dspclk_div, dspclk_src);    /* 按DSP源和分频计算Hz。 */
}

/**
 * @brief    读取 CPU 时钟源及分频字段并换算频率。
 * @param    无。
 * @retval   CPU 频率，单位 Hz。
 */
uint32_t soc_freq_get_cpu_freq(void)
{
    /* cpuclk_div：读取 CMU_SYSCLK 的时钟源和分频字段，交给 soc_freq_calculate 解析特殊分频编码并返回 Hz。 */
    uint8_t cpuclk_div = (sys_read32(CMU_SYSCLK) & (0xF << 4)) >> 4;
    uint8_t cpuclk_src = sys_read32(CMU_SYSCLK) & 0x7;    /* cpuclk_src：提取CPU时钟源编码位2:0。 */

    return soc_freq_calculate(cpuclk_div, cpuclk_src);    /* 按CPU源和分频计算Hz。 */
}

/**
 * @brief            在关中断临界区内设置 GPU、显示引擎及 JPEG 时钟。
 * @param  gpu_mhz   [输入] GPU 目标频率，单位 MHz；0 表示不改。
 * @param  de_mhz    [输入] 显示引擎目标频率，单位 MHz；0 表示不改。
 * @param  jpeg_mhz  [输入] JPEG 目标频率，单位 MHz；0 表示不改。
 * @retval           无；任一请求高于 COREPLL 时不写配置。
 * @note             实际频率受分频量化限制，调用者需协调相关外设。
 * @note             阶段 1 取得分频基准 → 2 更新图形时钟。
 */
void soc_freq_set_gpu_clk(uint32_t gpu_mhz, uint32_t de_mhz, uint32_t jpeg_mhz)
{
    /* val 保存待写寄存器值，flags 用于恢复中断，divisor 是目标分频编码。 */
    uint32_t val, flags, divisor;
    uint32_t corepll_mhz;                     /* corepll_mhz：父时钟频率，使用MHz与请求比较。 */

    flags = irq_lock();                       /* 保护多个关联时钟寄存器的配置过程。 */

    /* 阶段 1｜取得分频基准。换算 COREPLL 的 MHz 供 GPU、DE、JPEG 计算各自的分频值。
     * 把COREPLL的Hz转换为MHz。 */
    corepll_mhz = clk_rate_get_corepll() / 1000000UL;

    /* GPU、显示引擎或 JPEG 任一目标超出 COREPLL 频率就无法用分频得到，恢复中断后直接返回。 */
    if((gpu_mhz > corepll_mhz) || (de_mhz > corepll_mhz) || (jpeg_mhz > corepll_mhz))
    {
        irq_unlock(flags);                    /* 恢复调用前中断状态。 */
        return;                               /* 超出父时钟范围，不应用本次GPU/DE/JPEG请求。 */
    }

    /* 阶段 2｜更新图形时钟。非零请求才替换 CMU_GPUCLK、CMU_DECLK 或 CMU_JPEGCLK 的源和分频字段，零值保留对应模块设置。 */
    if(gpu_mhz)                               /* GPU请求为0时保留当前配置。 */
    {
        /* 由目标MHz与父频MHz得到分频编码。 */
        divisor = soc_freq_divisor_calculate(gpu_mhz, corepll_mhz);

        val = sys_read32(CMU_GPUCLK);         /* 读取当前配置，后续只替换源和分频字段。 */
        val &= ~((0xf << 0) | (0x3 << 8));    /* 清分频字段及源选择字段，保留其他位。 */
        val |= (0x1 << 8);                    /* 时钟源选择COREPLL。 */
        val |= (divisor << 0);                /* 合入本次分频编码。 */
        sys_write32(val, CMU_GPUCLK);         /* 提交该外设的新源和分频配置。 */
    }

    /* 显示引擎非零请求：切COREPLL并更新分频。 */
    if(de_mhz)                                /* DE请求为0时保留当前配置。 */
    {
        /* 由目标MHz与父频MHz得到分频编码。 */
        divisor = soc_freq_divisor_calculate(de_mhz, corepll_mhz);

        val = sys_read32(CMU_DECLK);          /* 读取当前配置，后续只替换源和分频字段。 */
        val &= ~((0xf << 0) | (0x3 << 8));    /* 清分频字段及源选择字段，保留其他位。 */
        val |= (0x1 << 8);                    /* 时钟源选择COREPLL。 */
        val |= (divisor << 0);                /* 合入本次分频编码。 */
        sys_write32(val, CMU_DECLK);          /* 提交该外设的新源和分频配置。 */
    }

    /* JPEG非零请求：切COREPLL并更新分频。 */
    if(jpeg_mhz)                              /* JPEG请求为0时保留当前配置。 */
    {
        /* 由目标MHz与父频MHz得到分频编码。 */
        divisor = soc_freq_divisor_calculate(jpeg_mhz, corepll_mhz);

        val = sys_read32(CMU_JPEGCLK);        /* 读取当前配置，后续只替换源和分频字段。 */
        val &= ~((0xf << 0) | (0x3 << 8));    /* 清分频字段及源选择字段，保留其他位。 */
        val |= (0x1 << 8);                    /* 时钟源选择COREPLL。 */
        val |= (divisor << 0);                /* 合入本次分频编码。 */
        sys_write32(val, CMU_JPEGCLK);        /* 提交该外设的新源和分频配置。 */
    }

    irq_unlock(flags);                        /* 恢复调用前中断状态。 */
}

/**
 * @brief           将 CPU、DSP 时钟切到 COREPLL 并设置总线分频。
 * @param  dsp_mhz  [输入] DSP 目标频率，单位 MHz，须大于0且不高于 COREPLL。
 * @param  cpu_mhz  [输入] CPU 目标频率，单位 MHz，须大于0且不高于 COREPLL。
 * @retval          无。
 * @note            现有实现先关中断再检查参数；参数非法时直接返回，未恢复中断状态。这里只记录该行为。
 * @note            阶段 1 检查目标频率 → 2 切换 CPU 与 AHB 时钟 → 3 切换 DSP 与 APB 时钟。
 */
void soc_freq_set_cpu_clk(uint32_t dsp_mhz, uint32_t cpu_mhz)
{
    /* val 保存待写寄存器值，flags 用于恢复中断，divisor 是目标分频编码。 */
    uint32_t val, flags, divisor;
    uint32_t corepll_mhz;                  /* corepll_mhz：父时钟频率，使用MHz与请求比较。 */

    flags = irq_lock();                    /* 保护多个关联时钟寄存器的配置过程。 */

    /* 把COREPLL的Hz转换为MHz。 */
    corepll_mhz = clk_rate_get_corepll() / 1000000UL;

    /* 阶段 1｜检查目标频率。CPU目标非法时结束；当前路径未恢复先前锁住的中断。 */
    if((cpu_mhz > corepll_mhz) || (!cpu_mhz))
    {
        return;                            /* 结束当前无返回值接口；参数检查路径不继续写硬件。 */
    }

    /* DSP目标非法时结束；当前路径同样缺少中断恢复。 */
    if((dsp_mhz > corepll_mhz) || (!dsp_mhz))
    {
        return;                            /* 结束当前无返回值接口；参数检查路径不继续写硬件。 */
    }

    /* 计算该处理器的分频编码。 */
    divisor = soc_freq_divisor_calculate(cpu_mhz, corepll_mhz);

    /* 阶段 2｜切换 CPU 与 AHB 时钟。CMU_SYSCLK 写入 COREPLL 源编码 2 和算出的 CPU 分频，AHB 字段按 soc_dvfs_opt 的结果选码。 */
    val = sys_read32(CMU_SYSCLK);          /* 读取当前处理器时钟配置。 */

    /* 清CPU分频、时钟源及AHB字段。 */
    val &= ~((0xf << 4) | (0x7 << 0) | (3 << 8));
    val |= (0x2 << 0);                     /* CPU时钟源选择COREPLL。 */
    val |= divisor << 4;                   /* 把分频编码移入位7:4。 */

    if(soc_dvfs_opt())                     /* 根据SoC DVFS配置选择AHB字段。 */
    {
        val |= (0x1 << 8);                 /* DVFS优化路径的AHB字段配置。 */
    }
    else
    {
        val |= (0x2 << 8);                 /* 非优化路径的AHB字段配置；保留当前编码。 */
    }

    sys_write32(val, CMU_SYSCLK);          /* 提交处理器及关联总线时钟字段。 */

    /* 计算该处理器的分频编码。 */
    divisor = soc_freq_divisor_calculate(dsp_mhz, corepll_mhz);

    /* 阶段 3｜切换 DSP 与 APB 时钟。用 DSP 请求重新算分频，写入 CMU_DSPCLK 的时钟源、DSP 分频及 APB 字段，最后恢复中断。 */
    val = sys_read32(CMU_DSPCLK);          /* 读取当前处理器时钟配置。 */
    val &= ~((0x3f << 4) | (0x7 << 0));    /* 清DSP与APB分频相关位以及源字段。 */
    val |= (0x2 << 0);                     /* DSP时钟源选择COREPLL。 */
    val |= divisor << 4;                   /* 把分频编码移入位7:4。 */
    val |= (0x2 << 8);                     /* APB配置为二分频。 */
    sys_write32(val, CMU_DSPCLK);          /* 提交处理器及关联总线时钟字段。 */

    irq_unlock(flags);                     /* 恢复调用前中断状态。 */
}

#ifdef CONFIG_MMC_ACTS

/**
 * @brief           设置 SD 控制器时钟源与分频。
 * @param  sd       [输入] SD控制器索引0或1。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_MMC_ACTS 分支执行写寄存器，否则为空实现。
 */
static void acts_clk_set_rate_sd(int sd, unsigned int rate_hz)
{
    /* core_pll 和 hosc_hz 是两个父时钟频率，div 为除数，val 为待写配置，real_rate 为实际输出 Hz。 */
    unsigned int core_pll, hosc_hz, val, real_rate, div;

    core_pll = clk_rate_get_corepll();                     /* 读取当前COREPLL父时钟Hz。 */
    hosc_hz  = CONFIG_HOSC_CLK_MHZ * 1000000;              /* 按板级MHz配置换算晶振Hz。 */

    /* 按请求频率选择父时钟及分频；此函数实际只写时钟寄存器，不写SD读写延迟寄存器。
     * 低频请求采用额外128预分频以扩大可用范围。 */
    if(rate_hz < hosc_hz / 16)
    {
        /* 低速SD请求：HOSC先除128再整数分频，实际值随晶振配置变化。
         * 按预分频后的目标向上取整除数。 */
        div       = (hosc_hz + (128 * rate_hz) - 1) / (128 * rate_hz);
        val       = 0x40 + div - 1;                        /* 选择低速预分频并编码整数除数。 */
        real_rate = hosc_hz / (128 * div);                 /* 计算实际SD时钟Hz用于日志。 */
    }
    else if(rate_hz <= hosc_hz)                            /* 目标不超过HOSC时无需改用PLL。 */
    {
        /* 中速SD请求：直接由HOSC整数分频，不采用旧注释中的固定频率范围。 */
        div       = (hosc_hz + rate_hz - 1) / rate_hz;     /* 由HOSC计算向上取整除数。 */
        val       = div - 1;                               /* 寄存器使用除数减1编码。 */
        real_rate = hosc_hz / div;                         /* 计算HOSC分频后的实际Hz。 */
    }
    else
    {
        /* 高速SD请求：改用COREPLL，实际频率由其当前值及分频数决定。 */
        div       = (core_pll + rate_hz - 1) / rate_hz;    /* 由COREPLL计算向上取整除数。 */
        real_rate = core_pll / div;                        /* 计算PLL分频后的实际Hz。 */
        val       = (div - 1) | (1 << 8);                  /* 编码除数并选择COREPLL。 */
    }

    sys_write32(val, CMU_SD0CLK + sd * 4);                 /* 按SD实例偏移写入时钟寄存器。 */

    printk("mmc%d: set rate %d Hz, real rate %d Hz, core pll=%d HZ\n", sd, rate_hz, real_rate, core_pll);
}
#else

/**
 * @brief           设置 SD 控制器时钟源与分频。
 * @param  sd       [输入] SD控制器索引0或1。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_MMC_ACTS 分支执行写寄存器，否则为空实现。
 */
static void acts_clk_set_rate_sd(int sd, unsigned int rate_hz)
{
    /* 当前条件编译分支提供空实现。即使调用者传入目标频率，也不会写入外设时钟寄存器。 */
}
#endif

#ifdef CONFIG_SOC_SPI0_USE_CK64M

/**
 * @brief            计算 CK64M 方案的 SPI 分频编码。
 * @param  max_freq  [输入] 父时钟Hz。
 * @param  spi_freq  [输入] 请求Hz，必须大于0。
 * @retval           0～15的编码，14/15表示1.5/2.5分频。
 * @note             仅 CONFIG_SOC_SPI0_USE_CK64M 分支编译。
 */
static unsigned int calc_spi_clk_div(unsigned int max_freq, unsigned int spi_freq)
{
    unsigned int div;    /* div 保存CK64M的4位分频编码。 */

    /* 父频高于目标且不超过其 1.5 倍时选 1.5 分频，返回硬件编码 14。 */
    if(max_freq > spi_freq && max_freq <= (spi_freq * 3 / 2))
    {
        /* 父时钟在目标的1～1.5倍区间，选1.5分频。 */
        div = 14;        /* 选择1.5特殊分频编码。 */
    }

    /* 父频大于目标的两倍且不超过其 2.5 倍时选 2.5 分频，对应编码 15。 */
    else if((max_freq > 2 * spi_freq) && max_freq <= (spi_freq * 5 / 2))
    {
        /* 父时钟在目标的2～2.5倍区间，选2.5分频。 */
        div = 15;        /* 选择2.5特殊分频编码。 */
    }
    else
    {
        /* 其他区间使用整数分频并钳位编码。
         * 普通除数向上取整后转换为编码。 */
        div = (max_freq + spi_freq - 1) / spi_freq - 1;
        if(div > 13)     /* 普通分频超过硬件整数编码范围时钳位。 */
        {
            div = 13;    /* 最大普通除数为14。 */
        }
    }

    return div;          /* 交回供 SPI 时钟寄存器使用的四位分频编码。 */
}

/**
 * @brief            使能并校准 CK64M 后设置 SPI 时钟。
 * @param  clock_id  [输入] SPI时钟编号，此分支由 SPI0 调用。
 * @param  rate_hz   [输入] 请求Hz，必须大于0。
 * @retval           无。
 * @note             校准完成位采用无超时轮询；10的忙等参数单位为微秒。
 * @note             阶段 1 使能并校准 CK64M → 2 写入 SPI 分频。
 */
static void __acts_clk_set_rate_spi_ck64m(int clock_id, unsigned int rate_hz)
{
    /* div 保存 CK64M 分频编码，reg_val 是寄存器工作值，real_rate 为输出 Hz。 */
    unsigned int div, reg_val, real_rate;

    div = calc_spi_clk_div(MHZ(64), rate_hz) & 0xf;    /* 为64 MHz父时钟计算4位分频编码。 */

    /* 阶段 1｜使能并校准 CK64M。CMU_S1CLKCTL 的 bit2 为 0 才打开 S1 和 S1BT 两处门控。启动校准后一直等 CK64M_CTL 的 bit8 置位，硬件无应答时不会继续配置 SPI。 */
    if(!(sys_read32(CMU_S1CLKCTL) & (1 << 2)))
    {
        /* 打开S1域CK64M。
         * 打开S1的CK64M时钟控制位，保留其他位。 */
        sys_write32(sys_read32(CMU_S1CLKCTL) | (1 << 2), CMU_S1CLKCTL);

        /* 打开S1BT域CK64M。
         * 打开蓝牙域CK64M时钟控制位。 */
        sys_write32(sys_read32(CMU_S1BTCLKCTL) | (1 << 2), CMU_S1BTCLKCTL);
        k_busy_wait(10);                               /* 忙等10微秒让时钟使能稳定。 */

        /* 写入CK64M校准启动值。 */
        sys_write32(0xe, CK64M_CTL);                   /* 写校准控制值启动CK64M校准。 */

        /* 等待位8报告校准完成，无超时退出。 */
        while(!(sys_read32(CK64M_CTL) & (1 << 8)))     /* 等待CK64M状态位就绪，原实现没有超时。 */
        {
            ;
        }
    }

    /* 阶段 2｜写入 SPI 分频。目标 CMU_SPI0CLK 寄存器按实例偏移寻址，bit9:8 选 CK64M 源，bit3:0 写入分频编码。
     * 读取指定SPI实例时钟寄存器。 */
    reg_val = sys_read32(CMU_SPI0CLK + ((clock_id - CLOCK_ID_SPI0) * 4));
    reg_val &= ~0x30f;                                 /* 只清时钟源和分频字段，保留其他位。 */
    reg_val |= (0x3 << 8) | (div << 0);                /* 选择CK64M源并写入分频编码。 */

    if(div == 14)                                      /* 特殊编码14对应除1.5。 */
    {
        real_rate = MHZ(64) * 2 / 3;                   /* 按1.5分频计算实际Hz。 */
    }
    else if(div == 15)                                 /* 特殊编码15对应除2.5。 */
    {
        real_rate = MHZ(64) * 2 / 5;                   /* 按2.5分频计算实际Hz。 */
    }
    else
    {
        real_rate = MHZ(64) / (div + 1);               /* 普通编码加1得到整数除数。 */
    }

    /* 把源和分频一次写回该SPI实例。 */
    sys_write32(reg_val, CMU_SPI0CLK + ((clock_id - CLOCK_ID_SPI0) * 4));

    printk("SPI%d: set rate %d Hz real rate %d Hz\n", clock_id - CLOCK_ID_SPI0, rate_hz, real_rate);
}

#endif

/* ATS3085E 手册 §10.4.3.9：SPI2 时钟源在 [9:8]，分频在 [3:0]。
 * 本路径使用 HOSC（源编码 0），保留位 [7:4] 不参与分频。 */
#define SPI2_CLK_SRC_MASK    (3u << 8)    /* 仅源选择字段参与回读比对，HOSC 编码为零。 */
#define SPI2_CLK_DIV_MASK    0x0fu        /* 低四位是分频编码，14 和 15 为非整数分频。 */

/* 把板级晶振频率从 MHz 换为 Hz，与 SPI 配置单位相同。 */
#define SPI2_HOSC_HZ        (CONFIG_HOSC_CLK_MHZ * 1000000u)

/**
 * @brief        把 SPI2 的四位编码换算为分频倍数的两倍。
 * @param  code  [输入]分频编码 0～15。
 * @retval       2～28；编码 14、15 分别返回 3、5，避免浮点运算。
 * @note         调用方须先从寄存器屏蔽出 [3:0]，或按 0～15 枚举。
 */
static uint32_t spi2_div_twice(uint32_t code)
{
    /* 以两倍除数表达半整数：编码 14 和 15 对应 3 和 5，使 SPI2 选频不必用浮点近似。 */
    if(code < 14u)
    {
        return 2u * (code + 1u);     /* 编码 0～13 对应整数 ÷1～÷14。 */
    }

    return code == 14u ? 3u : 5u;    /* 特殊编码对应 ÷1.5、÷2.5。 */
}

/**
 * @brief           使用 HOSC 配置不超过请求频率的最快 SPI2 分频档。
 * @param  rate_hz  [输入]请求的 SPI2 频率，单位 Hz。
 * @retval          0：字段回读一致；-ERANGE：低于最慢档；-EIO：源或分频字段回读不符。
 * @note            由 SPI 驱动在获取总线锁后、拉低片选前调用；仅改 SPI2 时钟源和分频字段。
 * @param  report   [输入] 成功时是否输出本次 SPI2 时钟读回。
 * @note            阶段 1 选择可用分频 → 2 检查频率下限 → 3 写入并核对时钟字段。
 */
static int acts_clk_set_rate_spi2(uint32_t rate_hz, bool report)
{
    /* fields：用掩码隔离需更新的字段，写回时保留其余寄存器位。 */
    const uint32_t fields = SPI2_CLK_SRC_MASK | SPI2_CLK_DIV_MASK;
    uint32_t best_code    = 0u;             /* best_code：选中的硬件编码，初值在找到候选前无效。 */
    uint32_t best_div2    = 0u;             /* best_div2：零表示没有分频档满足请求。 */
    uint32_t reg, readback;                 /* reg 用于保留原时钟字段，readback 保存写后回读值。 */

    /* 阶段 1｜选择可用分频。直接比较分数，避免整数舍入令实际输出略高于请求上限。
     * 枚举全部 16 个编码，特殊分频不按编号排序。 */
    for(uint32_t code = 0u; code <= SPI2_CLK_DIV_MASK; ++code)
    {
        /* 以二倍分频数统一比较整数和半整数档位。 */
        uint32_t div2 = spi2_div_twice(code);

        /* 通过交叉乘积保证不超频，在可行档中保留分频最小的一档。 */
        if((uint64_t)rate_hz * div2 >= 2u * SPI2_HOSC_HZ && (!best_div2 || div2 < best_div2))
        {
            best_code = code;               /* 保存可直接写入低四位的编码。 */
            best_div2 = div2;               /* 保存对应比较量，供后续候选取更快档位。 */
        }
    }

    /* 阶段 2｜检查频率下限。无法满足请求时只报告下限，保留原时钟。
     * 没有候选表示请求低于 HOSC 除以 14 所能提供的最低档。 */
    if(!best_div2)
    {
        /* 给出以 Hz 表示、向上取整的最小可接受请求。 */
        printk("SPI2: request %u Hz unsupported; HOSC minimum request %u Hz (div14)\n", rate_hz,
               ((SPI2_HOSC_HZ + 13u) / 14u));
        return -ERANGE;                     /* 不改寄存器，向调用者报告不可达。 */
    }

    /* 阶段 3｜写入并核对时钟字段。只写手册定义字段；读取源和分频编码核对硬件是否接受配置。 */
    reg = sys_read32(CMU_SPI2CLK);          /* 保存原值，避免改写其他字段。 */

    /* 清除源和分频旧值，写入 HOSC 与选定编码。 */
    sys_write32((reg & ~fields) | best_code, CMU_SPI2CLK);
    readback = sys_read32(CMU_SPI2CLK);     /* 从硬件重新取样而非回显软件变量。 */
    if((readback & fields) != best_code)    /* 只比对定义的源和分频位。 */
    {
        /* 输出期望字段及实际寄存器值以定位配置异常。 */
        printk("SPI2: clock readback mismatch, expected fields 0x%x, CMU_SPI2CLK=0x%x\n", best_code, readback);
        return -EIO;                        /* 读写不一致时阻止驱动启动该频率的传输。 */
    }

    /* 初始化路径记录请求和读回。帧间切频关闭这条成功日志，以免串口占用 DATA 间隙。 */
    if(report)
    {
        printk("SPI2: requested %u Hz, HOSC readback %u Hz, CMU_SPI2CLK=0x%x\n", rate_hz,
               (2u * SPI2_HOSC_HZ) / spi2_div_twice(readback & SPI2_CLK_DIV_MASK), readback);
    }

    /* 回读通过后向 SPI 驱动报告成功。 */
    return 0;
}

/**
 * @brief            按空闲切换 SPI2 的 HOSC 分频并保留寄存器回读。
 * @param   rate_hz  [输入] 目标 SCK 频率，单位 Hz。
 * @retval           0 表示配置字段写入并读回通过，负值表示不可配置或字段未写入。
 * @note             调用方需已持有 SPI2 总线锁，并确认未在发送。安静路径省去成功打印。
 */
int clk_set_spi2_rate_quiet(uint32_t rate_hz)
{
    return acts_clk_set_rate_spi2(rate_hz, false);
}

/**
 * @brief            沿用 SPI0、SPI1 和 SPI3 的 HOSC 或 COREPLL 分频路径。
 * @param  clock_id  [输入] CLOCK_ID_SPI0～CLOCK_ID_SPI3。
 * @param  rate_hz   [输入] 目标Hz，必须大于0。
 * @retval           无。
 * @note             SPI0 可由编译配置改用 CK64M；其他实例按相邻4字节寄存器寻址。
 * @note             阶段 1 选择时钟源并计算分频码 → 2 写入对应。
 */
static void acts_clk_set_rate_spi(int clock_id, unsigned int rate_hz)
{
    /* core_pll 是父频，div 为分频，val 为待写配置，real_rate 为实际输出 Hz。 */
    unsigned int core_pll, val, real_rate, div;

    /* 阶段 1｜选择时钟源并计算分频码。 */
#ifdef CONFIG_SOC_SPI0_USE_CK64M
    if(CLOCK_ID_SPI0 == clock_id)                           /* 仅SPI0使用可选CK64M路径。 */
    {
        /* 执行CK64M方案后结束，不再进入HOSC/PLL选择。 */
        return __acts_clk_set_rate_spi_ck64m(CLOCK_ID_SPI0, rate_hz);
    }
#endif

    if(rate_hz < CONFIG_HOSC_CLK_MHZ * 1000000 / 2)         /* 低于晶振一半的请求改用HOSC分频。 */
    {
        /* 除数向上取整以限制实际频率。 */
        div       = (CONFIG_HOSC_CLK_MHZ * 1000000 + rate_hz - 1) / rate_hz;
        real_rate = CONFIG_HOSC_CLK_MHZ * 1000000 / div;    /* 计算HOSC路径实际Hz。 */
        val       = (div - 1);                              /* 源字段为0，分频字段为除数减1。 */
    }
    else
    {
        core_pll = clk_rate_get_corepll();                  /* 读取当前COREPLL父时钟Hz。 */

        /* 请求达到 186 MHz 且仍低于 COREPLL 时，选择 PLL 的 1.5 分频档；否则沿用其他选频分支。 */
        if((rate_hz >= 186000000) && (rate_hz < core_pll))
        {                                                   // 此区间使用1.5分频。
            real_rate = core_pll * 2 / 3;                   /* 特殊高速请求使用PLL的1.5分频。 */
            val       = (0xe) | (1 << 8);                   /* 分频编码14并选择COREPLL源。 */
        }
        else
        {
            /* 由COREPLL计算向上取整除数。 */
            div       = (core_pll + rate_hz - 1) / rate_hz;
            real_rate = core_pll / div;                     /* 计算PLL分频后的实际Hz。 */
            val       = (div - 1) | (1 << 8);               /* 编码除数并选择COREPLL。 */
        }
    }

    /* 阶段 2｜写入对应。SPI 时钟寄存器 -普通SPI实例的时钟寄存器相隔4字节。 */
    sys_write32(val, CMU_SPI0CLK + (clock_id - CLOCK_ID_SPI0) * 4);

    printk("SPI%d: set rate %d Hz, real rate %d Hz,CMU_SPICLK=0x%x\n", clock_id - CLOCK_ID_SPI0, rate_hz,
           real_rate, val);
}

#ifdef CONFIG_SPIMT_ACTS

/**
 * @brief            设置独立 SPIMT 控制器的4 MHz父时钟分频。
 * @param  clock_id  [输入] CLOCK_ID_SPIMT0或1。
 * @param  rate_hz   [输入] 目标Hz，须大于0；高于4 MHz被限制为4 MHz。
 * @retval           无。
 * @note             仅 CONFIG_SPIMT_ACTS 分支有实际实现，整数除法不保证实际频率不超请求。
 */
static void acts_clk_set_rate_spimt(int clock_id, unsigned int rate_hz)
{
    /* 以 4 MHz 为父时钟，把请求限制到父频后写入目标 SPIMT 的分频字段；整数除法意味着实际频率可能高于请求。
     * val 为 SPIMT 时钟寄存器值，div 是除数，real_rate 为分频后的 Hz。 */
    unsigned int val, div, real_rate;

    if(rate_hz > 4000000)                /* SPIMT本路径父时钟只有4 MHz。 */
    {
        rate_hz = 4000000;               /* 把过高请求限制到父频。 */
    }

    div       = 4000000 / rate_hz;       /* 使用整数除法求除数；实际频率可能高于请求。 */
    real_rate = 4000000 / div;           /* 按最终除数计算实际Hz。 */
    val       = (0 << 8) | (div - 1);    /* 选择4 MHz源并编码分频数。 */

    /* 写SPIMT实例时钟字段。 */
    sys_write32(val, CMU_SPIMT0CLK + (clock_id - CLOCK_ID_SPIMT0) * 4);

    printk("SPIMT%d: set rate %d Hz, real rate %d Hz\n", clock_id - CLOCK_ID_SPIMT0, rate_hz, real_rate);
}
#else

/**
 * @brief            设置独立 SPIMT 控制器的4 MHz父时钟分频。
 * @param  clock_id  [输入] CLOCK_ID_SPIMT0或1。
 * @param  rate_hz   [输入] 目标Hz，须大于0；高于4 MHz被限制为4 MHz。
 * @retval           无。
 * @note             仅 CONFIG_SPIMT_ACTS 分支有实际实现，整数除法不保证实际频率不超请求。
 */
static void acts_clk_set_rate_spimt(int clock_id, unsigned int rate_hz)
{
    /* 当前条件编译分支提供空实现。即使调用者传入目标频率，也不会写入外设时钟寄存器。 */
}
#endif

#ifdef CONFIG_DISPLAY_LCDC

/**
 * @brief           选择 LCD 父时钟及两级分频。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_DISPLAY_LCDC 分支编译，分频有范围钳位。
 * @note            阶段 1 选择父时钟并估算分频 → 2 限定分频并配置液晶时钟。
 */
static void acts_clk_set_rate_lcd(unsigned int rate_hz)
{
    /* real_rate 是 LCD 实际时钟，pre_div 是预分频，div 是后级除数。 */
    uint32_t real_rate, div, pre_div;

    /* src_sel 保存时钟源编码，parent_clk 为所选源的 Hz。 */
    uint32_t src_sel, parent_clk;

    /* 阶段 1｜选择父时钟并估算分频。 */
    parent_clk = clk_rate_get_corepll();                /* 优先使用COREPLL作为LCD父频。 */
    if(rate_hz < parent_clk / 72)                       /* 请求低于PLL可分频范围时改用晶振。 */
    {
        parent_clk = CONFIG_HOSC_CLK_MHZ * 1000000u;    /* HOSC的MHz配置转换为Hz。 */
        src_sel    = 0;                                 /* 源编码0选择HOSC。 */
    }
    else
    {
        src_sel = 1 << 8;                               /* 源编码1选择COREPLL。 */
    }

    pre_div = (rate_hz < parent_clk / 12) ? 6 : 1;      /* 低频时额外除6，其他情况不预分频。 */

    /* 计算包含预分频的向上取整整数除数。 */
    div = (parent_clk + rate_hz * pre_div - 1) / (rate_hz * pre_div);

    /* 阶段 2｜限定分频并配置液晶时钟。计算的除数小于一时钳位为一，避免产生无效的零除数。 */
    if(div < 1)
    {
        div = 1;                                        /* 除数下限为1。 */
    }

    /* LCD 除数超过十二时使用最大支持档十二，此时实际频率可能达不到请求的低频。 */
    else if(div > 12)
    {
        div = 12;                                       /* LCD整数除数上限为12。 */
    }

    real_rate = parent_clk / (div * pre_div);           /* 计算LCD实际频率Hz。 */

    /* 合并源、整数除数和除6开关后写入。 */
    sys_write32(src_sel | (div - 1) | ((pre_div > 1) ? (1 << 4) : 0), CMU_LCDCLK);

    /* 报告请求值与量化后的LCD频率。 */
    printk("LCD: set rate %d Hz, real rate %d Hz\n", rate_hz, real_rate);
}
#endif    /* CONFIG_DISPLAY_LCDC */

#ifdef CONFIG_DISPLAY_ENGINE

/**
 * @brief           配置显示引擎时钟并保留半整数分频编码。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_DISPLAY_ENGINE 分支编译。
 * @note            阶段 1 选择显示引擎分频档 → 2 计算实频并配置显示时钟。
 */
static void acts_clk_set_rate_de(unsigned int rate_hz)
{
    /* 用 COREPLL 和目标 Hz 先求两倍除数，保留半整数档，再编码到显示引擎的时钟配置；调用方需提供非零频率。
     * core_pll 是源频率，div2 用两倍除数表示半整数档，div 为待写编码，real_rate 为输出 Hz。 */
    uint32_t core_pll, real_rate, div2, div;

    /* 阶段 1｜选择显示引擎分频档。编码 15 与 16 对应 div2 等于 3 和 5 的两种特殊档。 */
    core_pll = clk_rate_get_corepll();                    /* 读取当前COREPLL父时钟Hz。 */
    div2     = (core_pll * 2 + rate_hz - 1) / rate_hz;    /* 按两倍父频计算除数以表达半整数分频。 */

    switch(div2)                                          /* 单独映射1.5与2.5两种特殊分频。 */
    {
        case 3:                                           /* 两倍除数3表示除1.5。 */
            div = 15;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        case 5:                                           /* 两倍除数5表示除2.5。 */
            div = 16;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        default:
            div = div2 / 2;                               /* 其余情况转回整数除数。 */

            /* 计算的除数小于一时钳位为一，避免产生无效的零除数。 */
            if(div < 1)
            {
                div = 1;                                  /* 除数下限为1。 */
            }

            /* 普通整数除数超过十四时钳到十四，保留其余编码给半整数分频。 */
            else if(div > 14)
            {
                div = 14;                                 /* 普通整数除数最大14。 */
            }

            div2 = div * 2;                               /* 按钳位后的除数重算实际分频。 */
            break;                                        /* 结束本分支，不落入后续case。 */
    }

    /* 阶段 2｜计算实频并配置显示时钟。通过 CMU_DECLK 选择父时钟并提交分频码。 */
    real_rate = core_pll * 2 / div2;                      /* 计算最终分频下的实际Hz。 */

    sys_write32((1 << 8) | (div - 1), CMU_DECLK);         /* 选择PLL并写DE分频编码。 */

    printk("DE: set rate %d Hz, real rate %d Hz\n", rate_hz, real_rate);
}
#endif    /* CONFIG_DISPLAY_ENGINE */

#ifdef CONFIG_VG_LITE

/**
 * @brief           配置 GPU 的 COREPLL 分频及源选择。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_VG_LITE 分支编译。
 * @note            阶段 1 换算目标频率和分频编码 → 2 计算实际频率并写入。
 */
static void acts_clk_set_rate_gpu(unsigned int rate_hz)
{
    /* 从 COREPLL 的实际频率计算 GPU 分频，单独处理半整数档后写入 GPU 时钟字段；零频率不能作为除数。
     * core_pll 是源频率，div2 用两倍除数表示半整数档，div 为待写编码，real_rate 为输出 Hz。 */
    uint32_t core_pll, real_rate, div2, div;

    /* 阶段 1｜换算目标频率和分频编码。 */
    core_pll = clk_rate_get_corepll();                    /* 读取当前COREPLL父时钟Hz。 */
    div2     = (core_pll * 2 + rate_hz - 1) / rate_hz;    /* 按两倍父频计算除数以表达半整数分频。 */

    switch(div2)                                          /* 单独映射1.5与2.5两种特殊分频。 */
    {
        case 3:                                           /* 两倍除数3表示除1.5。 */
            div = 15;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        case 5:                                           /* 两倍除数5表示除2.5。 */
            div = 16;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        default:
            div = div2 / 2;                               /* 其余情况转回整数除数。 */

            /* 计算的除数小于一时钳位为一，避免产生无效的零除数。 */
            if(div < 1)
            {
                div = 1;                                  /* 除数下限为1。 */
            }

            /* 普通整数除数超过十四时钳到十四，保留其余编码给半整数分频。 */
            else if(div > 14)
            {
                div = 14;                                 /* 普通整数除数最大14。 */
            }

            div2 = div * 2;                               /* 按钳位后的除数重算实际分频。 */
            break;                                        /* 结束本分支，不落入后续case。 */
    }

    /* 阶段 2｜计算实际频率并写入。GPU 时钟寄存器 - */
    real_rate = core_pll * 2 / div2;                      /* 计算最终分频下的实际Hz。 */

    /* 写GPU额外控制位、PLL选择及分频编码。 */
    sys_write32((1 << 12) | (1 << 8) | (div - 1), CMU_GPUCLK);

    printk("GPU: set rate %d Hz, real rate %d Hz\n", rate_hz, real_rate);
}
#endif    /* CONFIG_VG_LITE */

#ifdef CONFIG_JPEG_HW

/**
 * @brief           配置 JPEG 的 COREPLL 分频。
 * @param  rate_hz  [输入] 目标Hz，必须大于0。
 * @retval          无。
 * @note            仅 CONFIG_JPEG_HW 分支编译。
 * @note            阶段 1 选择 → 2 计算实频并配置编解码时钟。
 */
static void acts_clk_set_rate_jpeg(unsigned int rate_hz)
{
    /* 按请求与 COREPLL 的比值选择 JPEG 分频档，特殊半整数档单独编码；源频变化时同一分频会产生不同输出。
     * core_pll 是源频率，div2 用两倍除数表示半整数档，div 为待写编码，real_rate 为输出 Hz。 */
    uint32_t core_pll, real_rate, div2, div;

    /* 阶段 1｜选择。JPEG 分频档 编码 15 与 16 对应 div2 等于 3 和 5 的两种特殊档。 */
    core_pll = clk_rate_get_corepll();                    /* 读取当前COREPLL父时钟Hz。 */
    div2     = (core_pll * 2 + rate_hz - 1) / rate_hz;    /* 按两倍父频计算除数以表达半整数分频。 */

    switch(div2)                                          /* 单独映射1.5与2.5两种特殊分频。 */
    {
        case 3:                                           /* 两倍除数3表示除1.5。 */
            div = 15;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        case 5:                                           /* 两倍除数5表示除2.5。 */
            div = 16;                                     /* 特殊分频的寄存器值在写入时减1。 */
            break;                                        /* 结束本分支，不落入后续case。 */
        default:
            div = div2 / 2;                               /* 其余情况转回整数除数。 */

            /* 计算的除数小于一时钳位为一，避免产生无效的零除数。 */
            if(div < 1)
            {
                div = 1;                                  /* 除数下限为1。 */
            }

            /* 普通整数除数超过十四时钳到十四，保留其余编码给半整数分频。 */
            else if(div > 14)
            {
                div = 14;                                 /* 普通整数除数最大14。 */
            }

            div2 = div * 2;                               /* 按钳位后的除数重算实际分频。 */
            break;                                        /* 结束本分支，不落入后续case。 */
    }

    /* 阶段 2｜计算实频并配置编解码时钟。由 CMU_JPEGCLK 的源选择位和分频字段完成配置。 */
    real_rate = core_pll * 2 / div2;                      /* 计算最终分频下的实际Hz。 */

    sys_write32((1 << 8) | (div - 1), CMU_JPEGCLK);       /* 选择PLL并写JPEG分频编码。 */

    //printk("jpeg : set rate %d Hz, real rate %d Hz\n", rate_hz, real_rate);
}
#endif    /* CONFIG_JPEG_HW */

/**
 * @brief            按外设时钟编号分派频率配置。
 * @param  clock_id  [输入] CLOCK_ID_* 编号；SPI0～3 对应普通 SPI 时钟。
 * @param  rate_hz   [输入] 目标频率，单位 Hz，分频计算要求大于0。
 * @retval           SPI2 返回配置状态；其他编号保留原有返回 0 的约定。
 * @note             实际频率由父时钟及分频编码决定；从机线上的 SCK 仍由外部主机提供。
 * @note             阶段 1 按设备分派 → 2 报告已列出但不支持的时钟。
 */
int clk_set_rate(int clock_id, uint32_t rate_hz)
{
    int ret = 0;                                /* ret：保留原局部状态；末尾未返回此变量。 */

    /* 阶段 1｜按设备分派。clock_id 决定使用哪套时钟寄存器，SPI2 直接返回 acts_clk_set_rate_spi2 的设置结果。 */
    switch(clock_id)                            /* 按时钟编号选择对应硬件配置路径。 */
    {
        case CLOCK_ID_SD0:
        case CLOCK_ID_SD1:
            /* 把SD时钟编号转换为控制器索引。 */
            acts_clk_set_rate_sd(clock_id - CLOCK_ID_SD0, rate_hz);
            break;                              /* 结束本分支，不落入后续case。 */
        case CLOCK_ID_DMA:
            break;                              /* 结束本分支，不落入后续case。 */
        case CLOCK_ID_SPI2:
            /* 低频不可达或回读异常时向 SPI 请求返回错误。 */
            return acts_clk_set_rate_spi2(rate_hz, true);
        case CLOCK_ID_SPI0:
        case CLOCK_ID_SPI1:
        case CLOCK_ID_SPI3:
            /* 设置普通SPI源和分频。 */
            acts_clk_set_rate_spi(clock_id, rate_hz);
            break;                              /* 结束本分支，不落入后续case。 */
        case CLOCK_ID_SPIMT0:
        case CLOCK_ID_SPIMT1:
            /* 设置独立SPIMT时钟，未使能时为空实现。 */
            acts_clk_set_rate_spimt(clock_id, rate_hz);
            break;                              /* 结束本分支，不落入后续case。 */

#ifdef CONFIG_DISPLAY_LCDC
        case CLOCK_ID_LCD:
            acts_clk_set_rate_lcd(rate_hz);     /* 配置LCD时钟。 */
            break;                              /* 结束本分支，不落入后续case。 */
#endif

#ifdef CONFIG_DISPLAY_ENGINE
        case CLOCK_ID_DE:
            acts_clk_set_rate_de(rate_hz);      /* 配置显示引擎时钟。 */
            break;                              /* 结束本分支，不落入后续case。 */
#endif

#ifdef CONFIG_VG_LITE
        case CLOCK_ID_GPU:
            acts_clk_set_rate_gpu(rate_hz);     /* 配置GPU时钟。 */
            break;                              /* 结束本分支，不落入后续case。 */
#endif

#ifdef CONFIG_JPEG_HW
        case CLOCK_ID_JPEG:
            acts_clk_set_rate_jpeg(rate_hz);    /* 配置JPEG时钟。 */
            break;                              /* 结束本分支，不落入后续case。 */
#endif

        case CLOCK_ID_I2CMT0:
        case CLOCK_ID_I2CMT1:
        case CLOCK_ID_SPI0CACHE:
        case CLOCK_ID_SPI1CACHE:
        case CLOCK_ID_USB:
        case CLOCK_ID_USB2:
        case CLOCK_ID_SE:
        case CLOCK_ID_LRADC:
        case CLOCK_ID_UART0:
        case CLOCK_ID_UART1:
        case CLOCK_ID_UART2:
        case CLOCK_ID_I2C0:
        case CLOCK_ID_I2C1:
        case CLOCK_ID_DSP:
        case CLOCK_ID_ASRC:
        case CLOCK_ID_DAC:
        case CLOCK_ID_ADC:
        case CLOCK_ID_I2STX:
        case CLOCK_ID_I2SRX:

            /* 阶段 2｜报告已列出但不支持的时钟。这组 case 打印编号；虽然把 ret 置为 -1，公共出口仍返回 0。未列出的编号会直接到该出口。
             * 不支持的设置请求只打印诊断。 */
            printk("clkid=%d not support clk set\n", clock_id);
            ret = -1;                           /* 记录局部失败，但原实现末尾固定返回0。 */
            break;                              /* 结束本分支，不落入后续case。 */
    }

    /* SPI2 在分支内返回实际状态，其他外设沿用此返回值。 */
    return 0;
}

/**
 * @brief            查询 HOSC 驱动的 SPI2 时钟。
 * @param  clock_id  [输入] 外设时钟编号。
 * @retval           SPI2、SD0、SD1、DMA 均按同一 SPI2 寄存器计算 Hz。非 HOSC 源、其他编号返回 0。
 * @note             SD0、SD1、DMA 三个标签直接接到 SPI2 回读分支，此处读值不能用于推算它们各自外设的工作时钟。
 * @note             阶段 1 选择时钟读回路径 → 2 报告无法查询的时钟。
 */
uint32_t clk_get_rate(int clock_id)
{
    /* 阶段 1｜选择时钟读回路径。先按 clock_id 确定外设，SPI2 从 CMU_SPI2CLK 获取当前硬件配置。 */
    uint32_t rate = 0;                         /* rate：保留无专门计算路径时的缺省 0 Hz。 */

    switch(clock_id)                           /* 按时钟编号选择对应硬件配置路径。 */
    {
        case CLOCK_ID_SD0:                     /* SD0 的查询也进入下面的 SPI2 寄存器分支。 */
        case CLOCK_ID_SD1:                     /* SD1 的查询同样读取 SPI2 配置。 */
        case CLOCK_ID_DMA:                     /* DMA 编号亦共享该分支，不读取 DMA 控制器。 */
        case CLOCK_ID_SPI2: {                  /* SPI2 在此解码自身时钟源和分频。 */

                /* 读取实际字段，避免用请求频率冒充硬件配置。 */
                uint32_t reg = sys_read32(CMU_SPI2CLK);
                if(reg & SPI2_CLK_SRC_MASK)    /* 除源编码零外，本实现未提供父时钟频率换算。 */
                {
                    return 0u;                 /* 其他时钟源的频率没有通过本接口建模。 */
                }

                /* 返回 HOSC 除实际分频后的整数 Hz。 */
                return (2u * SPI2_HOSC_HZ) / spi2_div_twice(reg & SPI2_CLK_DIV_MASK);
            }
        case CLOCK_ID_SPI0:
        case CLOCK_ID_SPI1:
        case CLOCK_ID_SPI3:
        case CLOCK_ID_SPI0CACHE:
        case CLOCK_ID_SPI1CACHE:
        case CLOCK_ID_USB:
        case CLOCK_ID_USB2:
        case CLOCK_ID_DE:
        case CLOCK_ID_LCD:
        case CLOCK_ID_SE:
        case CLOCK_ID_LRADC:
        case CLOCK_ID_UART0:
        case CLOCK_ID_UART1:
        case CLOCK_ID_UART2:
        case CLOCK_ID_I2C0:
        case CLOCK_ID_I2C1:
        case CLOCK_ID_DSP:
        case CLOCK_ID_ASRC:
        case CLOCK_ID_DAC:
        case CLOCK_ID_ADC:
        case CLOCK_ID_I2STX:
        case CLOCK_ID_I2SRX:

            /* 阶段 2｜报告无法查询的时钟。列于本组 case 的编号会打印诊断，然后返回初值 0；其他未列出的编号也返回 0，但不打印。
             * 已列出的编号输出尚不支持查询的诊断。 */
            printk("clkid=%d not support clk get\n", clock_id);
            break;                             /* 结束本分支，不落入后续case。 */
    }

    /* 其余编号返回 0 Hz，包括未匹配 switch 的编号。 */
    return rate;
}

/* 以下旧版CPU调频试验固定禁用，原实现不完整。 */
#if 0

/**
 * @brief       保留已禁用的旧版 CPU 调频试验。
 * @param  mhz  [输入] 旧接口目标MHz。
 * @retval      此禁用实现没有有效返回语句。
 * @note        位于 #if 0 中。阶段 1 计算试验分频 → 2 检查试验写回。
 */
uint32_t clk_cpu_set(uint32_t mhz)
{
    /* core_pll 保存放大十倍的 PLL 频率，tmp 用于判断频率比，div 保存待写编码，real_rate 记录选档结果。 */
    unsigned int core_pll, div, tmp, real_rate;

    /* 阶段 1｜计算试验分频。COREPLL_CTL 低六位乘 80 得十倍 MHz，除以 mhz 得到十倍的分频比。
     * mhz 为零时会触发除零。首个分支已包含 tmp 大于 13 的全部情况，后面两个 else if 在此实现中不可达。 */
    core_pll = (sys_read32(COREPLL_CTL) & 0x3F) * 80;
    tmp      = core_pll / mhz;

    /* 在这段停用的试验里，比值 tmp 超过 13 就选择编码 14；后续两个更大比值分支因此无法命中。 */
    if(tmp > 13)
    {
        real_rate = core_pll / 15;
        div       = 14;
    }

    /* 此处写的是 22 < tmp < 28，但这些值都已在前一个 tmp > 13 分支处理。 */
    else if((tmp < 28) && (tmp > 22))
    {
        real_rate = core_pll / 25;
        div       = 15;
    }

    /* 此处要求 tmp 超过 140，同样已被前面的 tmp > 13 捕获，执行不到这个选档。 */
    else if(tmp > 140)
    {
        real_rate = core_pll / 14;
        div       = 13;
    }
    else
    {
        div       = (tmp / 10) - 1;
        real_rate = core_pll / 10;
    }

    /* 阶段 2｜检查试验写回。读取 CMU_SYSCLK 后，写表达式却引用此函数中未声明的 old、val；也没有返回值。
     * 此段由 #if 0 屏蔽，当前固件不会执行这次写入。 */
    tmp = sys_read32(CMU_SYSCLK);
    sys_write32((old & (~(0x3 << 8))) | val, CMU_SYSCLK);
    printk("cpu: set rate %d MHz, real rate %d MHz, core pll=%d MHZ\n", mhz, real_rate, core_pll);
}
#endif

/**
 * @brief       修改 AHB 分频字段并返回修改前的字段编码。
 * @param  div  [输入] 请求值；1 写编码1，4 写编码3，其他值写编码0。
 * @retval      原 CMU_SYSCLK 位9:8的原始编码0～3，并非实际分频数。
 * @note        本函数没有关中断保护；调用者须协调同一寄存器的并发写入。
 * @note        AHB接口返回旧字段编码；不是实际频率。
 */
uint32_t clk_ahb_set(uint32_t div)
{
    /* 只替换 CMU_SYSCLK 的 bit9:8，保留其他时钟字段；交回旧编码以便调用者记录切换前状态。
     * old 保留原 CMU_SYSCLK 值，val 是将写入的 AHB 分频字段。 */
    uint32_t val, old;

    old = sys_read32(CMU_SYSCLK);    /* 读取旧配置以保留非AHB字段。 */

    if(div == 1)                     /* 请求1时使用现有代码规定的编码1。 */
    {
        val = 1 << 8;                /* AHB字段写入编码1。 */
    }
    else if(div == 4)                /* 请求4时使用现有代码规定的编码3。 */
    {
        val = 3 << 8;                /* AHB字段写入编码3。 */
    }
    else
    {
        val = 0;                     /* 其他请求对应编码0。 */
    }

    div = (old >> 8) & 0x03;         /* 提取旧AHB原始字段作为返回值。 */

    /* 仅替换AHB字段，其余时钟字段保持原值。 */
    sys_write32((old & (~(0x3 << 8))) | val, CMU_SYSCLK);
    return div;                      /* 将修改前的 AHB 字段编码返回给调用方。 */
}
