/* Link and ABI probe only. SDK 2.26.0 software encryption schedule on LE ARM. */
#include <drivers/se/se.h>
#include <mbedtls/aes.h>
#include <mbedtls/platform_util.h>
#include <string.h>
int mbedtls_internal_aes_encrypt(mbedtls_aes_context *ctx, const unsigned char in[16], unsigned char out[16])
{
    uint32_t src[4], dst[4];
    if (!ctx || !ctx->rk || (ctx->nr!=10 && ctx->nr!=12 && ctx->nr!=14))
        return MBEDTLS_ERR_AES_BAD_INPUT_DATA;
    memcpy(src,in,16);
    int rc=aes_cypher(dst,src,16,NULL,ctx->rk,4*(ctx->nr-6),AES_MODE_ECB,CYPHER_ENCRYPT);
    if (!rc) memcpy(out,dst,16);
    mbedtls_platform_zeroize(src,sizeof src);
    mbedtls_platform_zeroize(dst,sizeof dst);
    return rc ? MBEDTLS_ERR_AES_HW_ACCEL_FAILED : 0;
}