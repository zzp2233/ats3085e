/* L28 client only. Use the same SE batch and TRNG checks as L24/L27. */
#include "bench.h"
#include <drivers/se/se.h>
#include <sys/byteorder.h>
#include <mbedtls/aes.h>
#include <mbedtls/platform_util.h>
#include <string.h>

extern int se_trng_init(void), se_trng_deinit(void);
extern uint32_t se_trng_process(uint32_t *, uint32_t *);
struct dma_stats hw;
static unsigned char counters[1024] __aligned(64), blocks[1024] __aligned(64);

int p208_backend(void) { return BATCH; }

/* Called inside this SDK's gcm_update. Each update starts at offset zero. */
int p208_ctr(void *opaque, const unsigned char *counter, unsigned char *stream,
             size_t remaining, size_t offset)
{
    mbedtls_aes_context *ctx = opaque;
    unsigned pos = offset % sizeof blocks;
    if (hw.unsafe || !ctx || !ctx->rk || ctx->nr != 10 || pos % 16)
        return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
    if (!pos) {
        size_t n = ROUND_UP(MIN(remaining, sizeof blocks), 16);
        for (size_t j = 0; j < n; j += 16) {
            memcpy(counters + j, counter, 12);
            sys_put_be32(sys_get_be32(counter + 12) + j / 16, counters + j + 12);
        }
        /* The pinned little-endian mbed TLS encryption schedule begins with the key. */
        hw.error = aes_cypher(blocks, counters, n, NULL, ctx->rk, 16, AES_MODE_ECB, CYPHER_ENCRYPT);
        if (hw.error)
            return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
    }
    memcpy(stream, blocks + pos, 16);
    return 0;
}

int p4_tls_hw_clear(void)
{
    if (hw.unsafe) return -EIO; /* A DMA owner may still exist. Fail closed until reset. */
    mbedtls_platform_zeroize(counters, sizeof counters);
    mbedtls_platform_zeroize(blocks, sizeof blocks);
    int rc = hw.error;
    memset(&hw, 0, sizeof hw);
    return rc;
}

int p4_tls_seed(void *unused, unsigned char *out, size_t n)
{
    uint32_t words[2], prev[2] = {0};
    int rc = se_trng_init();
    if (rc) return rc;
    while (n) {
        if (se_trng_process(words, words + 1) || !memcmp(prev, words, 8) ||
            !(words[0] | words[1]) || (words[0] & words[1]) == UINT32_MAX) {
            rc = -EIO;
            break;
        }
        memcpy(prev, words, 8);
        size_t count = MIN(n, sizeof words);
        memcpy(out, words, count);
        out += count;
        n -= count;
    }
    mbedtls_platform_zeroize(words, sizeof words);
    mbedtls_platform_zeroize(prev, sizeof prev);
    return se_trng_deinit() ? -EIO : rc;
}
