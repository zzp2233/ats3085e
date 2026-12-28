/* Two independent TLS 1.2 endpoints; only the benchmark worker calls mbed TLS. */
#include "bench.h"
#include <mbedtls/ssl_internal.h>
#include <mbedtls/ssl_cache.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/platform_util.h>
#include <sys/byteorder.h>
#include <sys/crc.h>
#include <string.h>
#if P4_SPI_BENCH
#define TEST_UTC 1798761600u
#else
#include "test_identity.h"
#endif

time_t p208_time(time_t *out)
{
    if (out) *out=TEST_UTC;
    return TEST_UTC;
}

struct endpoint {
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config config;
    mbedtls_x509_crt cert;
    mbedtls_ctr_drbg_context rng;
};
static struct endpoint side[2];
static mbedtls_pk_context signing;
static mbedtls_ssl_cache_context cache;
static mbedtls_ssl_session saved;
#if P4_SPI_BENCH
#include "identity.inc"
static const int suites[]={MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,0};
static const mbedtls_ecp_group_id curves[]={MBEDTLS_ECP_DP_CURVE25519,MBEDTLS_ECP_DP_SECP256R1,MBEDTLS_ECP_DP_NONE};
#else
static const int suites[]={MBEDTLS_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,0};
static const mbedtls_ecp_group_id curves[]={MBEDTLS_ECP_DP_CURVE25519,MBEDTLS_ECP_DP_NONE};
#endif

/* During handshake and functional exchange each direction has a short FIFO.
 * In output-only runs the same storage becomes two owned ciphertext slots. */
struct slot { unsigned n, pos, seq, crc; unsigned char data[CHUNK+64]; };
static struct slot slots[2];
static int sink, corrupt_tag, hit;
static unsigned sent, taken;
static volatile int consumer_error;
static K_SEM_DEFINE(empty_slots,2,2);
static K_SEM_DEFINE(filled,0,3);
static K_SEM_DEFINE(drained,0,1);
static volatile bool finishing;
static atomic_t depth;
static unsigned consumed, clock_start;
static volatile bool quarantine;

#if !P4_TCP_BENCH && !P4_SPI_BENCH
static void consumer(void *p,void *q,void *r)
{
    for (;;) {
        k_sem_take(&filled,K_FOREVER);
        if (finishing && !atomic_get(&depth)) {
            k_sem_give(&drained);
            continue;
        }
        uint32_t since=TICK();
        struct slot *s=&slots[taken%2];
        if (!atomic_get(&depth) || s->seq!=taken || s->n>sizeof(s->data) ||
            s->crc!=crc32_ieee(s->data,s->n)) consumer_error=-EBADMSG;
        /* Service begins when a complete record is available. No credit for idle time. */
        if (sink==LIMIT && !consumer_error) {
            uint32_t t=TICK();
            unsigned target=(s->n*128u+2u)/3u;
            while ((uint32_t)(TICK()-t)<target) {
                if (k_uptime_get_32()-clock_start>90000) { consumer_error=-ETIMEDOUT; break; }
                if ((uint32_t)(TICK()-t)+64000u<target) k_sleep(K_MSEC(1));
                else k_yield();
            }
        }
        perf.service+=(uint32_t)(TICK()-since);
        consumed+=s->n;
        ++taken;
        atomic_dec(&depth);
        k_sem_give(&empty_slots);
    }
}
K_THREAD_DEFINE(p208_drain,2048,consumer,NULL,NULL,NULL,11,0,0);
#endif

static int produce(const unsigned char *buf, unsigned n)
{
    if (n>sizeof(slots[0].data) || n<29 || buf[0]!=23 || sys_get_be16(buf+3)+5u!=n)
        return -EBADMSG;
    if (sink==PIPE || sink==LIMIT) {
        uint32_t t=TICK();
        if (k_sem_take(&empty_slots,K_NO_WAIT)) {
            perf.waits++;
            if (k_sem_take(&empty_slots,K_SECONDS(2))) return -ETIMEDOUT;
        }
        perf.wait+=(uint32_t)(TICK()-t);
        struct slot *s=&slots[sent%2];
        s->n=n;
        s->seq=sent++;
        t=TICK();
        memcpy(s->data,buf,n);
        s->crc=crc32_ieee(buf,n);
        perf.copy+=(uint32_t)(TICK()-t);
        unsigned d=atomic_inc(&depth)+1;
        if (d>perf.depth) perf.depth=d;
        k_sem_give(&filled);
    } else {
        /* Body-only client output, never sent to UART or the test server. */
#if P4_PIPE_BENCH
        extern int p211_record(const uint8_t *,unsigned);
        CHECK(p211_record(buf,n));
#elif P4_SPI_BENCH
        extern int p210_record(const uint8_t *,unsigned);
        CHECK(p210_record(buf,n));
#elif P4_TCP_BENCH
        extern int p209_record(const uint8_t *,unsigned);
        int rc=p209_record(buf,n);
        if(rc) return rc;
#endif
        perf.consumed+=n;
    }
    perf.records++;
    perf.wire+=n;
    return n;
}

static int send_bio(void *ctx,const unsigned char *buf,size_t n)
{
    unsigned id=(uintptr_t)ctx;
    if (!id && sink) {
        ++perf.bio;
        return produce(buf,n);
    }
    struct slot *s=slots+id;
    if (s->pos==s->n) s->pos=s->n=0;
    if (s->n==sizeof s->data) { perf.wants++; return MBEDTLS_ERR_SSL_WANT_WRITE; }
    unsigned k=MIN(MIN(n,137u),sizeof(s->data)-s->n);
    if (k<n) perf.short_io++;
    if (!id && perf.valid) {
        perf.bio++;
        perf.wire+=k;
        if (!s->n && buf[0]==23) perf.records++;
    }
    memcpy(s->data+s->n,buf,k);
    if (corrupt_tag && id && k==n) {
        s->data[s->n+k-1]^=1;
        corrupt_tag=0;
    }
    s->n+=k;
    return k;
}

static int recv_bio(void *ctx,unsigned char *buf,size_t n)
{
    struct slot *s=&slots[1-(uintptr_t)ctx];
    if (s->n==s->pos) { perf.wants++; return MBEDTLS_ERR_SSL_WANT_READ; }
    unsigned k=MIN(MIN(n,103u),s->n-s->pos);
    memcpy(buf,s->data+s->pos,k);
    s->pos+=k;
    return k;
}

static int cache_get(void *arg,mbedtls_ssl_session *session)
{
    int rc=mbedtls_ssl_cache_get(arg,session);
    if (!rc) ++hit;
    return rc;
}

static int setup(int id,int action)
{
    p208_peer=id;
    struct endpoint *e=side+id;
    CHECK(mbedtls_ctr_drbg_seed(&e->rng,p208_seed,NULL,NULL,0));
    CHECK(mbedtls_ssl_config_defaults(&e->config,id?MBEDTLS_SSL_IS_SERVER:MBEDTLS_SSL_IS_CLIENT,
                                      MBEDTLS_SSL_TRANSPORT_STREAM,MBEDTLS_SSL_PRESET_DEFAULT));
    mbedtls_ssl_conf_rng(&e->config,mbedtls_ctr_drbg_random,&e->rng);
    mbedtls_ssl_conf_ciphersuites(&e->config,suites);
    mbedtls_ssl_conf_curves(&e->config,curves);
    if (id) {
#if !P4_SPI_BENCH
        CHECK(mbedtls_x509_crt_parse_der(&e->cert,leaf_der,sizeof leaf_der));
        CHECK(mbedtls_pk_parse_key(&signing,ident_der,sizeof ident_der,NULL,0));
#endif
        CHECK(mbedtls_ssl_conf_own_cert(&e->config,&e->cert,&signing));
        mbedtls_ssl_conf_session_cache(&e->config,&cache,cache_get,mbedtls_ssl_cache_set);
    } else {
#if !P4_SPI_BENCH
        CHECK(mbedtls_x509_crt_parse_der(&e->cert,ca_der,sizeof ca_der));
#endif
        mbedtls_ssl_conf_authmode(&e->config,MBEDTLS_SSL_VERIFY_REQUIRED);
        mbedtls_ssl_conf_ca_chain(&e->config,&e->cert,NULL);
    }
    CHECK(mbedtls_ssl_setup(&e->ssl,&e->config));
    if (!id) CHECK(mbedtls_ssl_set_hostname(&e->ssl,action==NAME_FAIL?"other.invalid":"l24.invalid"));
    if (mbedtls_ssl_get_max_out_record_payload(&e->ssl)!=(id?16384:4096)) return -EMSGSIZE;
    mbedtls_ssl_set_bio(&e->ssl,(void *)(uintptr_t)id,send_bio,recv_bio,NULL);
    return 0;
}

static bool again(int rc)
{
    return rc==MBEDTLS_ERR_SSL_WANT_READ || rc==MBEDTLS_ERR_SSL_WANT_WRITE;
}

static int handshake(int resume)
{
    uint32_t t=TICK(), started=k_uptime_get_32();
    int flags[2]={-1,-1};
    hit=0;
    for (int i=0;i<2048;i++) {
        CHECK(p208_check());
        if (k_uptime_get_32()-started>12000) return -ETIMEDOUT;
        for (int id=0;id<2;id++) {
            p208_peer=id;
            mbedtls_ssl_context *ssl=&side[id].ssl;
            if (ssl->state==MBEDTLS_SSL_HANDSHAKE_OVER) continue;
            if (ssl->state==MBEDTLS_SSL_HANDSHAKE_WRAPUP) flags[id]=ssl->handshake->resume;
            uint32_t step=TICK();
            int rc=mbedtls_ssl_handshake_step(ssl);
            if (id) perf.peer+=(uint32_t)(TICK()-step);
            if (rc && !again(rc)) return rc;
        }
        if (side[0].ssl.state==MBEDTLS_SSL_HANDSHAKE_OVER &&
            side[1].ssl.state==MBEDTLS_SSL_HANDSHAKE_OVER) {
            p208_peer=0;
            mbedtls_ssl_context *client=&side[0].ssl;
            perf.suite=client->session->ciphersuite;
            if (client->minor_ver!=3 || client->major_ver!=3 || perf.suite!=suites[0] ||
                mbedtls_ssl_get_verify_result(client) || flags[0]!=resume || flags[1]!=resume ||
                hit!=resume) return -EPROTO;
            if (resume) { perf.resumed++; perf.resumed_time+=(uint32_t)(TICK()-t); }
            else { perf.full++; perf.open+=(uint32_t)(TICK()-t); }
            return 0;
        }
    }
    return -ETIMEDOUT;
}

/* Retries keep the original pointer and length while WANT_WRITE is outstanding. */
static int exchange(int writer, unsigned n, bool tamper)
{
    unsigned offset=0;
    bool accepted=false;
    uint8_t received[257];
    corrupt_tag=tamper;
    for (unsigned i=0;i<1024;i++) {
        CHECK(p208_check());
        if (!accepted) {
            p208_peer=writer;
            uint32_t t=TICK();
            int rc=mbedtls_ssl_write(&side[writer].ssl,source,n);
            if (writer) perf.peer+=(uint32_t)(TICK()-t);
            else { perf.write+=(uint32_t)(TICK()-t); perf.io_calls++; }
            if (rc==(int)n) accepted=true;
            else if (!again(rc)) return rc<0 ? rc : -EIO;
        }
        p208_peer=1-writer;
        uint32_t t=TICK();
        int rc=mbedtls_ssl_read(&side[1-writer].ssl,received,sizeof received);
        if (!writer) perf.peer+=(uint32_t)(TICK()-t);
        if (again(rc)) continue;
        if (tamper) {
            if (rc!=MBEDTLS_ERR_SSL_INVALID_MAC || corrupt_tag || offset) return -EBADMSG;
            ++perf.rejected;
            return 0;
        }
        if (rc<=0) return rc ? rc : -EIO;
        if (offset+rc>n || memcmp(source+offset,received,rc)) return -EBADMSG;
        offset+=rc;
        perf.reads++;
        if (accepted && offset==n) {
            if (mbedtls_ssl_get_bytes_avail(&side[1-writer].ssl)) return -EIO;
            if (writer) perf.down+=n;
            return 0;
        }
    }
    return -ETIMEDOUT;
}

static int close_pair(void)
{
    uint32_t t=TICK();
    for (int i=0;i<2;i++) {
        p208_peer=i;
        CHECK(mbedtls_ssl_close_notify(&side[i].ssl));
        uint8_t x;
        p208_peer=1-i;
        int rc=mbedtls_ssl_read(&side[1-i].ssl,&x,1);
        if (rc!=MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) return -EPROTO;
    }
    perf.closed++;
    perf.close+=(uint32_t)(TICK()-t);
    return 0;
}

static int functional(int action)
{
    for (int i=0;i<4;i++) p208_fill(source+i*CHUNK,i);
    if (action==TAG_FAIL) return exchange(1,257,true);
    CHECK(exchange(0,4093,false));
    CHECK(exchange(1,16384,false));
    CHECK(exchange(1,259,false));
    CHECK(mbedtls_ssl_get_session(&side[0].ssl,&saved));
    CHECK(close_pair());
    for (int i=0;i<2;i++) {
        p208_peer=i;
        CHECK(mbedtls_ssl_session_reset(&side[i].ssl));
    }
    p208_peer=0;
    CHECK(mbedtls_ssl_set_session(&side[0].ssl,&saved));
    CHECK(handshake(1));
    CHECK(exchange(0,33,false));
    CHECK(exchange(1,513,false));
    CHECK(close_pair());
    perf.valid=1;
    return 0;
}

static int body(int action)
{
#if P4_SPI_BENCH
    if (action!=STREAM) return -EINVAL;
    const bool nor=false;
#else
    bool nor=action>=SERIAL;
#endif
    bool pipe=action==PIPE || action==LIMIT;
    if (nor) CHECK(p208_nor(OPEN,NULL,0));
    uint64_t peer_start=perf.peer;
    unsigned calls=hw.calls,bulk=hw.bulk,bytes=hw.bytes;
    uint32_t t=TICK();
    clock_start=k_uptime_get_32();
    perf.valid=1;
    sink=action==LOOP?0:action;
    if (pipe) {
        finishing=false;
        sent=taken=consumed=consumer_error=0;
        k_sem_reset(&drained);
    }
    int rc=0;
    for (unsigned off=0;off<TOTAL;off+=CHUNK) {
        unsigned n=MIN(CHUNK,TOTAL-off);
        if ((rc=p208_check())) break;
        unsigned char *buf=source+((off/CHUNK)&1)*CHUNK;
        if (nor) {
            uint32_t tick=TICK();
            rc=p208_nor(READ,buf,n);
            perf.read+=(uint32_t)(TICK()-tick);
            if (rc) break;
        } else p208_fill(action==LOOP?source:buf,off/CHUNK);
        if (action==LOOP) {
            rc=exchange(0,n,false);
            if (rc) break;
            perf.consumed=perf.wire;
        } else {
            uint32_t tick=TICK();
            rc=mbedtls_ssl_write(&side[0].ssl,buf,n);
            perf.write+=(uint32_t)(TICK()-tick);
            perf.io_calls++;
            if (rc!=(int)n) { if (rc>=0) rc=-EIO; break; }
            rc=0;
        }
        perf.bytes+=n;
        perf.blocks++;
        perf.tail=n;
        if (!off) perf.first=(uint32_t)(TICK()-t);
        if (pipe && consumer_error) { rc=consumer_error; break; }
    }
    if (pipe) {
        uint32_t tick=TICK();
        finishing=true;
        /* A final token acknowledges all releases, including an empty queue. */
        k_sem_give(&filled);
        if (k_sem_take(&drained,K_SECONDS(2))) {
            if (nor) p208_nor(CLOSE,NULL,0);
            quarantine=true;
            return -ETIMEDOUT;
        }
        perf.drain=(uint32_t)(TICK()-tick);
        perf.consumed=consumed;
        if (consumer_error || taken!=sent || atomic_get(&depth) || k_sem_count_get(&empty_slots)!=2)
            rc=-EIO;
    }
    perf.body=(uint32_t)(TICK()-t);
    perf.body_peer=perf.peer-peer_start;
    perf.body_calls=hw.calls-calls;
    perf.body_bulk=hw.bulk-bulk;
    perf.body_bytes=hw.bytes-bytes;
    perf.valid=0;
    sink=0;
    if (nor && p208_nor(CLOSE,NULL,0)) rc=-EIO;
    if (rc) return rc;
    if (perf.bytes!=TOTAL || perf.wire!=TOTAL+829*29u || perf.wire!=perf.consumed ||
        perf.records!=829 || perf.tail!=2498) return -EBADMSG;
    if (action==LOOP) CHECK(close_pair());
    perf.valid=1;
    return 0;
}

static int run(int action)
{
#if P4_SPI_BENCH
    CHECK(identity210());
#endif
    CHECK(setup(0,action));
    CHECK(setup(1,action));
    int rc=handshake(0);
    if (action==NAME_FAIL) {
        if (rc!=MBEDTLS_ERR_X509_CERT_VERIFY_FAILED ||
            !(mbedtls_ssl_get_verify_result(&side[0].ssl)&MBEDTLS_X509_BADCERT_CN_MISMATCH)) return -EBADMSG;
        perf.rejected++;
        return 0;
    }
    CHECK(rc);
#if P4_PIPE_BENCH
    extern void p211_begin_stream(void);
    if (action==STREAM) p211_begin_stream();
#elif P4_SPI_BENCH
    extern void p210_begin_stream(void);
    if (action==STREAM) p210_begin_stream();
#elif P4_TCP_BENCH
    if (action==STREAM) {
        extern int p209_begin_stream(void);
        CHECK(p209_begin_stream());
    }
#endif
    if (action==REOPEN) return close_pair();
    if (action<=TAG_FAIL) return functional(action);
    return body(action);
}

int p208_session(int action)
{
    if (quarantine) return -EFAULT;
    memset(slots,0,sizeof slots);
    sink=corrupt_tag=0;
    mbedtls_pk_init(&signing);
    mbedtls_ssl_cache_init(&cache);
    mbedtls_ssl_cache_set_max_entries(&cache,1);
    mbedtls_ssl_session_init(&saved);
    for (int i=0;i<2;i++) {
        struct endpoint *e=side+i;
        mbedtls_ssl_init(&e->ssl);
        mbedtls_ssl_config_init(&e->config);
        mbedtls_x509_crt_init(&e->cert);
        mbedtls_ctr_drbg_init(&e->rng);
    }
    int rc=run(action);
    uint32_t cleanup=TICK();
    p208_peer=0;
    mbedtls_ssl_session_free(&saved);
    for (int i=0;i<2;i++) {
        p208_peer=i;
        struct endpoint *e=side+i;
        mbedtls_ssl_free(&e->ssl);
        mbedtls_ssl_config_free(&e->config);
        mbedtls_x509_crt_free(&e->cert);
        mbedtls_ctr_drbg_free(&e->rng);
    }
    mbedtls_ssl_cache_free(&cache);
    mbedtls_pk_free(&signing);
    if (!quarantine) mbedtls_platform_zeroize(slots,sizeof slots);
    p208_peer=0;
    perf.close+=(uint32_t)(TICK()-cleanup);
    return rc;
}
