/* No board entry to the network. The offline harness supplies a synthetic
 * peer, wall clock and entropy. This file is absent from ordinary builds. */
#include <kernel.h>
#include <init.h>
#include <mbedtls/ssl_internal.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/memory_buffer_alloc.h>
#include <mbedtls/platform_util.h>
#include <string.h>
#ifdef P206_ROOTS
#include "spi_link_https_ca.h"
#include "spi_link_https_digicert_ca.h"
#include "spi_link_https_uca_ca.h"
#include "p4_upload.h"
#endif
extern int se_trng_init(void), se_trng_deinit(void);
extern uint32_t se_trng_process(uint32_t *,uint32_t *);
unsigned char p206_heap[49152] __aligned(8);
unsigned char p206_stack[8192] __aligned(8);
volatile unsigned p206_marks[12][5];
static volatile unsigned offline_only;
static time_t clock_input;
time_t p206_time(time_t *p) { if(p)*p=clock_input; return clock_input; }
static __attribute__((noinline)) void mark(unsigned stage)
{
    size_t u,b,x,y;
    mbedtls_memory_buffer_alloc_cur_get(&u,&b);
    mbedtls_memory_buffer_alloc_max_get(&x,&y);
    p206_marks[stage][0]=u; p206_marks[stage][1]=b;
    p206_marks[stage][2]=x; p206_marks[stage][3]=y;
    p206_marks[stage][4]=stage+1;
    mbedtls_memory_buffer_alloc_max_reset();
}
__attribute__((noinline)) int p206_seed(void *p,unsigned char *out,size_t len)
{
    uint32_t v[2];
    int rc=se_trng_init();
    if(rc) return -1;
    while(len){
        if(se_trng_process(&v[0],&v[1])) {rc=-1;break;}
        size_t n=len<8?len:8;
        memcpy(out,v,n); len-=n;out+=n;
    }
    mbedtls_platform_zeroize(v,sizeof v);
    return se_trng_deinit() || rc ? -1:0;
}
int p206_send(void *p,const unsigned char *buf,size_t n){return MBEDTLS_ERR_SSL_WANT_WRITE;}
int p206_recv(void *p,unsigned char *buf,size_t n){return MBEDTLS_ERR_SSL_WANT_READ;}
static const int suites[]={MBEDTLS_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,
    MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,0};
#define CHECK(expr) do {rc=(expr); if(rc!=0)goto done;}while(0)
struct context {
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config conf;
    mbedtls_x509_crt ca;
    mbedtls_ctr_drbg_context rng;
    mbedtls_ssl_session session;
};
__attribute__((noinline)) int p206_run(const unsigned char *der, unsigned len, unsigned now, unsigned cap)
{
    struct context c;
    int rc=-1;
    unsigned char body[257]={0};
    if(!der || !len || !now || cap>sizeof p206_heap || cap<1024)return -1;
    clock_input=now;
    mbedtls_memory_buffer_alloc_init(p206_heap,cap);
    mbedtls_ssl_init(&c.ssl); mbedtls_ssl_config_init(&c.conf);
    mbedtls_x509_crt_init(&c.ca); mbedtls_ctr_drbg_init(&c.rng);
    mbedtls_ssl_session_init(&c.session);
    mark(0);
    CHECK(mbedtls_ctr_drbg_seed(&c.rng,p206_seed,NULL,NULL,0));
#ifdef P206_ROOTS
    CHECK(mbedtls_x509_crt_parse_der(&c.ca,spi_https_root,sizeof spi_https_root));
    CHECK(mbedtls_x509_crt_parse_der(&c.ca,spi_https_digicert_root,sizeof spi_https_digicert_root));
    CHECK(mbedtls_x509_crt_parse_der(&c.ca,spi_https_uca_root,sizeof spi_https_uca_root));
#endif
    CHECK(mbedtls_x509_crt_parse_der(&c.ca,der,len));
    CHECK(mbedtls_ssl_config_defaults(&c.conf,MBEDTLS_SSL_IS_CLIENT,MBEDTLS_SSL_TRANSPORT_STREAM,MBEDTLS_SSL_PRESET_DEFAULT));
    mbedtls_ssl_conf_authmode(&c.conf,MBEDTLS_SSL_VERIFY_REQUIRED);
    mbedtls_ssl_conf_rng(&c.conf,mbedtls_ctr_drbg_random,&c.rng);
    mbedtls_ssl_conf_ca_chain(&c.conf,&c.ca,NULL);
    mbedtls_ssl_conf_ciphersuites(&c.conf,suites);
    mark(1);
    CHECK(mbedtls_ssl_setup(&c.ssl,&c.conf));
    CHECK(mbedtls_ssl_set_hostname(&c.ssl,"offline.invalid"));
    mark(2);
    for(int pass=0;pass<2;pass++){
        if(pass){
            CHECK(mbedtls_ssl_session_reset(&c.ssl));
            CHECK(mbedtls_ssl_set_session(&c.ssl,&c.session));
        }
        mbedtls_ssl_set_bio(&c.ssl,NULL,p206_send,p206_recv,NULL);
        CHECK(mbedtls_ssl_handshake(&c.ssl));
        if(mbedtls_ssl_get_verify_result(&c.ssl)!=0){rc=-2;goto done;}
        mark(3+pass*4);
        if(!pass)CHECK(mbedtls_ssl_get_session(&c.ssl,&c.session));
        mark(4+pass*4);
        rc=mbedtls_ssl_write(&c.ssl,body,sizeof body);
        if(rc!=sizeof body)goto done;
        mark(5+pass*4);
        rc=mbedtls_ssl_read(&c.ssl,body,sizeof body);
        if(rc!=sizeof body){ if(!rc)rc=-3;goto done; }
        CHECK(mbedtls_ssl_close_notify(&c.ssl));
        mark(6+pass*4);
    }
done:
    mbedtls_ssl_session_free(&c.session);
    mbedtls_ssl_free(&c.ssl); mbedtls_ssl_config_free(&c.conf);
    mbedtls_x509_crt_free(&c.ca); mbedtls_ctr_drbg_free(&c.rng);
    mark(11);
    mbedtls_memory_buffer_alloc_free();
    mbedtls_platform_zeroize(p206_heap,sizeof p206_heap);
    mbedtls_platform_zeroize(body,sizeof body);
    return rc;
}
const unsigned p206_sizes[]={sizeof(struct context),sizeof(mbedtls_ssl_context),sizeof(mbedtls_ssl_config),
 sizeof(mbedtls_x509_crt),sizeof(mbedtls_ctr_drbg_context),sizeof(mbedtls_ssl_session),
 MBEDTLS_SSL_IN_BUFFER_LEN,MBEDTLS_SSL_OUT_BUFFER_LEN,sizeof(mbedtls_ssl_handshake_params),sizeof(mbedtls_ssl_transform)
#ifdef P206_ROOTS
 ,sizeof(struct p4_work),sizeof(struct p4_io)
#endif
};
static int p206_anchor(const struct device *dev)
{
    /* Zero-initialized guard, no shell or runtime setter. */
    if(offline_only) return p206_run(p206_stack,p206_sizes[offline_only%10],offline_only,sizeof p206_heap);
    return 0;
}
SYS_INIT(p206_anchor,APPLICATION,95);
