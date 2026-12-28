#include "bench.h"
#include <drivers/se/se.h>
#include <soc.h>
#include <fs/fs.h>
#include <sys/byteorder.h>
#include <sys/crc.h>
#include <mbedtls/aes.h>
#include <mbedtls/gcm.h>
#include <mbedtls/sha256.h>
#include <mbedtls/platform_util.h>
#include <string.h>
#include "vectors.h"

extern bool usb_mass_storage_enabled(void);
extern int se_trng_init(void), se_trng_deinit(void);
extern uint32_t se_trng_process(uint32_t *,uint32_t *);
struct dma_stats hw;
int backend, entropy_failed;
uint8_t source[16384] __aligned(8);
static uint8_t input[1024] __aligned(64), output[1024] __aligned(64);
static struct fs_file_t file;
static uint32_t chunk_crc[(TOTAL+CHUNK-1)/CHUNK];

int p208_backend(void)
{
    /* The independent TLS peer always uses the unmodified software path. */
    return p208_peer ? SW : backend;
}

void p208_wipe(void)
{
    if (!hw.unsafe) {
        mbedtls_platform_zeroize(input,sizeof input);
        mbedtls_platform_zeroize(output,sizeof output);
    }
    mbedtls_platform_zeroize(source,sizeof source);
}

int p208_ctr(void *opaque, const unsigned char *counter, unsigned char *stream,
             size_t remaining, size_t offset)
{
    mbedtls_aes_context *ctx=opaque;
    unsigned pos=backend==HW16 ? 0 : offset%1024;
    if (hw.error || hw.unsafe || !ctx || !ctx->rk || (ctx->nr!=10 && ctx->nr!=14))
        return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
    uint32_t t=TICK();
#if P4_PIPE_BENCH
    extern int p211_join(void), p211_launch(void);
    extern void p211_sample(void);
    if (!pos && p211_join()) return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
    if (pos && !(pos & 127u)) p211_sample();
#endif
    if (!pos) {
        unsigned size=backend==HW16 ? 16 : MIN(1024u,(remaining+15u)&~15u);
        /* Match the library's inc32. TLS supplies a new counter per record. */
        memcpy(input,counter,16);
        for (unsigned j=16;j<size;j+=16) {
            memcpy(input+j,counter,12);
            sys_put_be32(sys_get_be32(counter+12)+j/16,input+j+12);
        }
        hw.copy+=(uint32_t)(TICK()-t);
        t=TICK();
        ++hw.calls;
        hw.bytes+=size;
        if (size==16) ++hw.single;
        else if (size==1024) ++hw.bulk;
        else { ++hw.tail; hw.last=size; }
        /* The pinned little-endian 2.26 encryption schedule starts with the key. */
        hw.error=aes_cypher(output,input,size,NULL,ctx->rk,4*(ctx->nr-6),AES_MODE_ECB,CYPHER_ENCRYPT);
        hw.cycles+=(uint32_t)(TICK()-t);
        if (hw.error) return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
#if P4_PIPE_BENCH
        /* Only GCM's CPU work may overlap a finite TX. Never the next SE grant. */
        if (size>16 && p211_launch()) return MBEDTLS_ERR_AES_HW_ACCEL_FAILED;
#endif
        t=TICK();
    }
    memcpy(stream,output+pos,16);
    hw.copy+=(uint32_t)(TICK()-t);
    return 0;
}

int p208_seed(void *unused, unsigned char *dst, size_t n)
{
    uint32_t words[2], prev[2]={0};
    int rc=se_trng_init();
    if (!rc) {
        while (n) {
            if (se_trng_process(words,words+1) || !memcmp(prev,words,8) ||
                !(words[0]|words[1]) || (words[0]&words[1])==UINT32_MAX) {
                rc=-EIO;
                break;
            }
            memcpy(prev,words,8);
            size_t take=MIN(n,8u);
            memcpy(dst,words,take);
            n-=take;
            dst+=take;
        }
        if (se_trng_deinit()) rc=-EIO;
    }
    mbedtls_platform_zeroize(words,8);
    mbedtls_platform_zeroize(prev,8);
    if (rc) entropy_failed=1;
    return rc;
}

void p208_fill(unsigned char *buf, unsigned index)
{
    sys_put_le32(index,buf);
    for (unsigned j=4;j<CHUNK;j++) buf[j]=(uint8_t)(j*29+71);
}

int p208_nor(int action, unsigned char *buf, unsigned n)
{
    if (action==CLOSE) return fs_close(&file);
    if (usb_mass_storage_enabled()) return -EBUSY;
    if (action==OPEN) {
        fs_file_t_init(&file);
        return fs_open(&file,"/NOR:/p4large35.m4a",FS_O_READ);
    }
    if (fs_read(&file,buf,n)!=n) return -EIO;
    if (action==READ && (perf.blocks>=ARRAY_SIZE(chunk_crc) ||
        crc32_ieee(buf,n)!=chunk_crc[perf.blocks])) return -EBADMSG;
    return 0;
}

int p208_probe_file(void)
{
    CHECK(p208_nor(OPEN,NULL,0));
    uint32_t crc=0;
    unsigned char digest[32];
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    int rc=fs_seek(&file,0,FS_SEEK_END);
    if (!rc && fs_tell(&file)!=TOTAL) rc=-EBADMSG;
    if (!rc) rc=fs_seek(&file,0,FS_SEEK_SET);
    if (!rc) rc=mbedtls_sha256_starts_ret(&sha,0);
    for (unsigned off=0;!rc && off<TOTAL;off+=CHUNK) {
        unsigned n=MIN(TOTAL-off,CHUNK);
        rc=p208_check();
        if (!rc) rc=p208_nor(RAW_READ,source,n);
        if (!rc) {
            chunk_crc[off/CHUNK]=crc32_ieee(source,n);
            crc=crc32_ieee_update(crc,source,n);
            rc=mbedtls_sha256_update_ret(&sha,source,n);
            perf.bytes+=n;
        }
    }
    if (!rc) rc=mbedtls_sha256_finish_ret(&sha,digest);
    if (!rc && (crc!=0x6abe20cd || memcmp(digest,nor_hash,32))) rc=-EBADMSG;
    mbedtls_sha256_free(&sha);
    int closed=p208_nor(CLOSE,NULL,0);
    return closed ? -EIO : rc;
}

static int kat(mbedtls_gcm_context *g, unsigned n, const uint8_t *expected)
{
    uint8_t key[16]={0}, iv[12]={0}, digest[32];
    memset(source,0,n);
    CHECK(mbedtls_gcm_setkey(g,MBEDTLS_CIPHER_ID_AES,key,128));
    CHECK(mbedtls_gcm_crypt_and_tag(g,MBEDTLS_GCM_ENCRYPT,n,iv,12,NULL,0,source,source,16,source+n));
    CHECK(mbedtls_sha256_ret(source,n+16,digest,0));
    if (memcmp(expected,digest,32)) return -EBADMSG;
    CHECK(mbedtls_gcm_auth_decrypt(g,n,iv,12,NULL,0,source+n,16,source,source+2048));
    for (unsigned i=0;i<n;i++) if (source[2048+i]) return -EBADMSG;
    source[n]^=1;
    memset(source+2048,0xcc,n);
    if (mbedtls_gcm_auth_decrypt(g,n,iv,12,NULL,0,source+n,16,source,source+2048)
        !=MBEDTLS_ERR_GCM_AUTH_FAILED) return -EBADMSG;
    for (unsigned i=0;i<n;i++) if (source[2048+i]) return -EBADMSG;
    perf.rejected++;
    return 0;
}

int p208_read_only(void)
{
    CHECK(p208_nor(OPEN,NULL,0));
    int rc=0;
    for (unsigned off=0;off<TOTAL;off+=CHUNK) {
        unsigned n=MIN(TOTAL-off,CHUNK);
        if ((rc=p208_check())) break;
        uint32_t t=TICK();
        rc=p208_nor(RAW_READ,source,n);
        perf.read+=(uint32_t)(TICK()-t);
        if (!rc && crc32_ieee(source,n)!=chunk_crc[perf.blocks]) rc=-EBADMSG;
        if (rc) break;
        perf.bytes+=n;
        perf.blocks++;
        perf.tail=n;
    }
    int closed=p208_nor(CLOSE,NULL,0);
    return rc ? rc : closed;
}

int p208_kat(void)
{
    const unsigned lengths[]={0,16,1023,1024,1025};
    const uint8_t *const hashes[]={kat0,kat16,kat1023,kat1024,kat1025};
    for (unsigned i=0;i<ARRAY_SIZE(lengths);i++) {
        mbedtls_gcm_context g;
        mbedtls_gcm_init(&g);
        int rc=kat(&g,lengths[i],hashes[i]);
        mbedtls_gcm_free(&g);
        CHECK(rc);
    }
    perf.valid=1;
    return 0;
}

int p208_gcm(unsigned size, unsigned length)
{
    uint8_t iv[12]={0}, tag[16], key[16]={0}, digest[32];
    mbedtls_sha256_context plain, encrypted;
    mbedtls_sha256_init(&plain);
    mbedtls_sha256_init(&encrypted);
    mbedtls_gcm_context g;
    mbedtls_gcm_init(&g);
    int rc=mbedtls_gcm_setkey(&g,MBEDTLS_CIPHER_ID_AES,key,128);
    sys_put_be32(size,iv);
    if (!rc) rc=mbedtls_sha256_starts_ret(&plain,0);
    if (!rc) rc=mbedtls_sha256_starts_ret(&encrypted,0);
    for (unsigned off=0;!rc && off<length;off+=size) {
        unsigned n=MIN(length-off,size);
        rc=p208_check();
        if (rc) break;
        for (unsigned j=0;j<n;j+=CHUNK) p208_fill(source+j,(off+j)/CHUNK);
        sys_put_be32(off/size,iv+8);
        rc=mbedtls_sha256_update_ret(&plain,source,n);
        uint32_t t=TICK();
        if (!rc) rc=mbedtls_gcm_crypt_and_tag(&g,MBEDTLS_GCM_ENCRYPT,n,iv,12,NULL,0,source,source,16,tag);
        perf.write+=(uint32_t)(TICK()-t);
        if (!rc) rc=mbedtls_sha256_update_ret(&encrypted,source,n);
        if (!rc) rc=mbedtls_sha256_update_ret(&encrypted,tag,16);
        if (!rc) { perf.blocks++; perf.bytes+=n; perf.tail=n; }
    }
    if (!rc && length==TOTAL) {
        rc=mbedtls_sha256_finish_ret(&plain,digest);
        if (!rc && memcmp(digest,synth_hash,32)) rc=-EBADMSG;
        if (!rc) rc=mbedtls_sha256_finish_ret(&encrypted,digest);
        if (!rc && memcmp(digest,size==CHUNK ? gcm4096 : gcm16384,32)) rc=-EBADMSG;
        if (!rc) perf.valid=1;
    }
    mbedtls_sha256_free(&plain);
    mbedtls_sha256_free(&encrypted);
    mbedtls_gcm_free(&g);
    return rc;
}
