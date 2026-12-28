/*
 * Copyright (c) 2020 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file security engine trng for Actions SoC
 */

#include <kernel.h>
#include <device.h>
#include <soc.h>
#include <sys/printk.h>
#include <drivers/se/se.h>

/* 离线对照构建让直接使用 TRNG 的旧入口也参与 SE 互斥，避免与 SHA 同时改写共享外设。 */
#if P4_SHA_OFFLINE
#ifdef CONFIG_SE
#define TRNG_SESSION_LOCK se_lock
#else
extern struct k_mutex p4_sha_se_lock;
#define TRNG_SESSION_LOCK p4_sha_se_lock
#endif
#endif

static void se_init(void)
{
	/* SE CLK = HOSC/1 */
	sys_write32((0 << 8) | (0 << 0), CMU_SECCLK);

	acts_clock_peripheral_enable(CLOCK_ID_SE);

	acts_reset_peripheral(RESET_ID_SE);
}

static int se_deinit(void)
{
	uint32_t regval;

	/* rng/aes/crc/sha are all released, then SE module can be shut down */

	/* rng clk released or not */
	regval = sys_read32(TRNG_CTRL);
	if (regval & TRNG_CTRL_CLK_EN)
    	return -EAGAIN;

	/* aes clk released or not */
	regval = sys_read32(AES_CTRL);
	if (regval & AES_CTRL_CLK_EN)
    	return -EAGAIN;

	/* crc clk released or not */
	regval = sys_read32(CRC_CTRL);
	if (regval & CRC_CTRL_CLK_EN)
    	return -EAGAIN;

	/* sha clk released or not */
	regval = sys_read32(SHA_CTRL);
	if (regval & SHA_CTRL_CLK_EN)
    	return -EAGAIN;

	acts_clock_peripheral_disable(CLOCK_ID_SE);

	return 0;
}

/**
 * \brief  IC inner true random number generator module init
 */
int se_trng_init(void)
{
#if P4_SHA_OFFLINE
	/* 现有调用在同一线程执行 init、process 和 deinit，锁跨这三个入口持有。 */
#if defined(CONFIG_P4_TLS_BENCH) || defined(P4_ATS_TLS)
    extern int p208_se_frozen;
    if (k_mutex_lock(&TRNG_SESSION_LOCK, K_MSEC(50))) return -EBUSY;
    if (p208_se_frozen) { k_mutex_unlock(&TRNG_SESSION_LOCK); return -EIO; }
#else
    k_mutex_lock(&TRNG_SESSION_LOCK, K_FOREVER);
#endif
#endif
	se_init();
	sys_write32((1 << 3), TRNG_CTRL);
	return 0;
}

/**
 * \brief  IC inner true random number generator module deinit
 */
int se_trng_deinit(void)
{
	sys_write32(sys_read32(TRNG_CTRL) & ~(1 << 3), TRNG_CTRL);
#if P4_SHA_OFFLINE
	/* 先完成 SE 清理，再无条件归还本线程持有的锁。清理错误仍通知调用方。 */
	int ret = se_deinit();
	k_mutex_unlock(&TRNG_SESSION_LOCK);
	return ret;
#else
	return se_deinit();
#endif
}

/**
 * \brief               true random number generator use IC inner crc module
 *
 * \param trng_low      true random number low 32bit
 * \param trng_high     true random number high 32bit
 *
 * \return              0
 */
uint32_t se_trng_process(uint32_t *trng_low, uint32_t *trng_high)
{
	uint32_t trng_ctrl_value;

	trng_ctrl_value = sys_read32(TRNG_CTRL);
	trng_ctrl_value = (trng_ctrl_value & ~(0x03<<1)) | (0x0<<1); //TRNG Mode : OSC+LFSR
	trng_ctrl_value |= (1<<8)|(1<<9)|(1<<10); //OSC XOR mode, SAMPLE CLK MODE
	trng_ctrl_value = (trng_ctrl_value & ~(0x03<<6)) | (0x02<<6); //OSC Sample Low
	sys_write32(trng_ctrl_value, TRNG_CTRL);

	trng_ctrl_value |= (1<<0); //TRNG enable
	sys_write32(trng_ctrl_value, TRNG_CTRL);

#if defined(CONFIG_P4_TLS_BENCH) || defined(P4_ATS_TLS)
    uint32_t start = k_cycle_get_32();
    while (!(sys_read32(TRNG_CTRL) & BIT(31))) {
        if (k_cyc_to_us_floor32(k_cycle_get_32()-start) >= 20000) {
            sys_write32(trng_ctrl_value & ~1u, TRNG_CTRL);
            return 1;
        }
    }
#else
	while ((sys_read32(TRNG_CTRL) & (1<<31)) == 0) { }
#endif


	*trng_low  = sys_read32(TRNG_LR);
	*trng_high = sys_read32(TRNG_MR);

	trng_ctrl_value = sys_read32(TRNG_CTRL);
	trng_ctrl_value &= ~(1<<0); //clear trng ready and finish trng
	sys_write32(trng_ctrl_value, TRNG_CTRL);

	return 0;
}

/* sample code, trng 64bit, 150us general one ramdom

	uint32_t trng_low, trng_high;
	int i;

	se_trng_init();
	for (i = 0; i < 8; i++) {
		se_trng_process(&trng_low, &trng_high);
		printk("ramdom %d : [0x%08x, 0x%08x] @ %d us\n", i + 1, trng_low, trng_high, BROM_TIMESTAMP_GET_US());
	}
	se_trng_deinit();

*/

