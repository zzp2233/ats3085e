/* Diagnostic-only bounded implementation of the SDK aes_cypher contract.
 * No callbacks, no reload, both buffers in persistent aligned SRAM. */
#include "bench.h"

int p208_se_frozen;

static uint32_t channel_reg(int channel, int offset)
{
    return sys_read32(DMA_REG_BASE + (channel + 1u) * 0x100u + offset);
}

static int wait_idle(int a, int b)
{
    uint32_t start = TICK();
    while ((channel_reg(a,4) | channel_reg(b,4)) & 1u)
        if (US(TICK()-start) >= 50000) return -ETIMEDOUT;
    return 0;
}

int aes_cypher(void *out, const void *in, size_t size, const void *iv,
               const void *key, size_t keysize, int mode, int encrypt)
{
    if (hw.unsafe || !size || size > 1024 || size%16 || iv ||
        mode != AES_MODE_ECB || encrypt != CYPHER_ENCRYPT ||
        (((uintptr_t)in | (uintptr_t)out | (uintptr_t)key) & 3u))
        return -EINVAL;
    const struct device *dma = device_get_binding(CONFIG_DMA_0_NAME);
    if (!dma) return -ENODEV;
    uint32_t start = TICK();
    int rc = k_mutex_lock(&se_lock, K_MSEC(50));
    hw.lock += (uint32_t)(TICK()-start);
    if (rc) return rc;
    int a = dma_request(dma, 0xff), b = -1;
    rc = -ENOSPC;
    if (a < 0) goto release;
    hw.grants++;
    b = dma_request(dma, 0xff);
    if (b < 0) goto release;
    hw.grants++;
    hw.mask |= BIT(a) | BIT(b);
    aes_init();
    rc = aes_setup_mr(keysize, mode, encrypt);
    if (rc) goto finish;
    se_memcpy((void *)AES_KEY0, key, keysize, CPY_MEM_TO_MEM);
    sys_write32(0, SE_FIFOCTRL);
    sys_write32(AES_FIFOCTL_INFIFODE | AES_FIFOCTL_OUTFIFODE, AES_INOUTFIFOCTL);
    sys_write32(size, AES_LEN);
    struct dma_block_config block = {
        .source_address=(uint32_t)in, .dest_address=AES_INFIFO, .block_size=size
    };
    struct dma_config cfg = {
        .dma_slot=SE_DMA_ID, .channel_direction=MEMORY_TO_PERIPHERAL,
        .source_data_size=4, .dest_data_size=4, .block_count=1, .head_block=&block
    };
    rc = dma_config(dma,a,&cfg);
    cfg.channel_direction=PERIPHERAL_TO_MEMORY;
    block.source_address=AES_OUTFIFO;
    block.dest_address=(uint32_t)out;
    if (!rc) rc = dma_config(dma,b,&cfg);
    __asm__ volatile("dmb sy" ::: "memory");
    if (!rc) rc = dma_start(dma,a);
    if (!rc) rc = dma_start(dma,b);
    if (!rc) {
        sys_write32(AES_CTRL_CLK_EN | AES_CTRL_EN, AES_CTRL);
        rc = wait_idle(a,b);
        if (!rc && (channel_reg(a,0x1c) || channel_reg(b,0x1c))) rc = -EIO;
    }
    int stop_a = dma_stop(dma,a), stop_b = dma_stop(dma,b);
    if (stop_a || stop_b || wait_idle(a,b)) {
        hw.unsafe = 1;
        rc = -EIO;
        goto release;
    }
    __asm__ volatile("dmb sy" ::: "memory");
    sys_write32(AES_CTRL_CLK_EN | AES_CTRL_END, AES_CTRL);
    sys_write32(AES_CTRL_CLK_EN | AES_CTRL_RESET, AES_CTRL);
    start = TICK();
    while (sys_read32(AES_CTRL) & AES_CTRL_RESET) {
        if (US(TICK()-start) >= 20000) {
            hw.unsafe = 1;
            rc = -ETIMEDOUT;
            goto release;
        }
    }
finish:
    for (int i=0; i<8; ++i) sys_write32(0, AES_KEY0+i*4);
    aes_deinit();
release:
    if (!hw.unsafe) {
        if (b >= 0) { dma_free(dma,b); hw.releases++; }
        if (a >= 0) { dma_free(dma,a); hw.releases++; }
    }
    if (hw.unsafe) p208_se_frozen=1;
    if (rc == -ETIMEDOUT) hw.timeouts++;
    k_mutex_unlock(&se_lock);
    return rc;
}
