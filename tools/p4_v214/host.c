/* L30. The application worker alone owns SPI, SE and both isolated TLS endpoints. */
#include "bench.h"
#include <soc.h>
#include <board_cfg.h>
#include <sys_wakelock.h>
#include <dvfs.h>
#include <shell/shell.h>
#include <drivers/gpio.h>
#include <drivers/spi.h>
#include <drivers/spi_acts_entry.h>
#include <sys/crc.h>
#include <stdlib.h>
#include <string.h>
#include "spi_link_block.h"
#include "spi_link_file_protocol.h"
#include "spi_link_file_batch_protocol.h"
#include "spi_link_ready.h"
#include "wire.h"
#include "build214.h"

#define SAY(tag,fmt,...) printk("P4V214 " tag " A r=%u i=%u " fmt " !\n",run,id,__VA_ARGS__)
#define ID214 " pair=" PAIR_TEXT " build=" AID " v=214 plan=1 !\n"
#include "client.h"
#include <mbedtls/ssl.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/memory_buffer_alloc.h>
#include <mbedtls/platform_util.h>
#include <mbedtls/x509_crt.h>
extern int p4_tls_seed(void *,unsigned char *,size_t);
extern int p214_clear(void),p214_issue(int (*)(void));
static const struct device *spi;
static uint8_t frame[512] __aligned(64),tx[512] __aligned(64),rx[512] __aligned(64);
static atomic_t active,stop,ready,armed;
static K_SEM_DEFINE(trigger214,0,1);
static k_tid_t console;
static Answer a;
static unsigned run,id,seq,gen,mode,base,started,pulse;
static int fatal,last_error,paired,opened,configured,broken;
static unsigned passed,parks,restores,rxmask,txmask;
enum { CONTROL, ARM, FETCH, PHASES };
static struct {
    unsigned delivered,crc,pairs,bus,batches,pages,peak,waits,wait[PHASES],hist[17],switches;
    unsigned grants,frees,mask,client_bytes,server_bytes,handshake,body,reply,first_put,end_put;
    uint64_t spi,lease;
} b;
int p4_tls_hw_clear(void){
    b.grants+=hw.grants;b.frees+=hw.releases;b.mask|=hw.mask;
    int fail=hw.unsafe || hw.error || hw.grants!=hw.releases || hw.timeouts || (hw.mask&rxmask);
    if(fail)broken=1;
    return p214_clear() || fail ? -EIO : 0;
}
extern int p209_spi_mask(void);
extern int p209_tx_park(bool park);
static int switch214(bool park)
{
    unsigned t=TICK();
    unsigned mask=park?p209_spi_mask():0;
    if(hw.unsafe || hw.grants!=hw.releases){broken=1;return -EIO;}
    int r=p209_tx_park(park);
    if(r<=0 || (rxmask && rxmask!=(unsigned)r)){broken=1;return -EIO;}
    rxmask=r;
    if(park)parks++;
    else{restores++;mask=p209_spi_mask();}
    b.lease+=(uint32_t)(TICK()-t);
    txmask|=mask & ~rxmask;
    return 0;
}
BUILD_ASSERT(CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC==32000000);
static unsigned nowms(void){return k_uptime_get_32();}
static __attribute__((noinline)) unsigned spare214(k_tid_t t){size_t n=0;k_thread_stack_space_get(t,&n);return n;}

static int limit214(void){
    unsigned t=nowms();
    if(broken || hw.unsafe || hw.error || atomic_get(&stop))return -EIO;
    if(t-base>=900000 || t-started>=190000)return -ETIMEDOUT;
    if(t-pulse>=7000){
        SAY("TICK","ms=%u bytes=%u",t-started,b.delivered);
        pulse=t;
    }
    return 0;
}
static __attribute__((noinline)) int token(unsigned phase)
{
    uint32_t us=0;
    int rc=swap_ready_wait_timeout(&us,1500);
    if(rc){broken=1;return rc;}
    b.wait[phase]+=us;b.waits++;b.peak=MAX(b.peak,us);
    unsigned i=0;
    while(i<16 && us>(32u<<i))i++;
    b.hist[i]++;
    swap_ready_consume();
    return 0;
}
static unsigned waited(void){
    unsigned n=0;
    for(unsigned i=0;i<PHASES;i++)n+=b.wait[i];
    return n;
}
static int transfer(const uint8_t *p)
{
    unsigned t=TICK();
    int rc=spi_acts_spi2_circular_transfer(spi,p,rx);
    if(rc)broken=1;
    b.spi+=(uint32_t)(TICK()-t);b.bus+=512;
    return rc;
}
static __attribute__((noinline)) int rate(unsigned hz)
{
    b.switches++;
    int rc=spi_acts_spi2_circular_set_rate(spi,hz);
    if(rc || (sys_read32(CMU_SPI2CLK)&(3u<<8)) || clk_get_rate(CLOCK_ID_SPI2)!=hz){
        broken=1;return -ERANGE;
    }
    return 0;
}
static __attribute__((noinline)) int boot(void)
{
    struct spi_config cfg={.frequency=4000000,.operation=SPI_OP_MODE_MASTER|SPI_MODE_CPOL|SPI_MODE_CPHA|SPI_WORD_SET(8)};
    (void)swap_ready_wait; (void)swap_ready_begin;
    spi=device_get_binding(CONFIG_SPI_2_NAME);
    if(!spi)return -ENODEV;
    CHECK(swap_ready_begin_internal(true));
    configured=1;
    int beacon=swap_ready_boot_probe();
    if(beacon<0 || (!paired && beacon!=1))return -ENOLINK;
    CHECK(spi_acts_spi2_circular_open(spi,&cfg));
    opened=1;
    if(!beacon)return 0;
    s_ready_expected=1;
    unsigned challenge=TICK()|1;
    for(unsigned k=0;k<3;k++){
        memset(tx,0,sizeof tx);sfile_put32(tx+16,SFILE_BOOT_COOKIE);
        sfile_frame(tx,SFILE_MASTER,k?SFILE_QUERY:SFILE_LINK_BOOT,run,challenge,1,k?0:4);
        CHECK(token(CONTROL));CHECK(transfer(tx));
        if(k<2){
            if(!frame214(rx,SFILE_SLAVE,SFILE_LINK_BOOT,0,0,0,4) || sfile_u32(rx+16)!=SFILE_BOOT_COOKIE ||
               sfile_u32(rx+24)!=PAIR_ID || sfile_u32(rx+28)!=PROTO || swap_u16(rx+32)!=swap_crc(rx+24,8))return -EPROTO;
        }else if(!frame214(rx,SFILE_SLAVE,SFILE_ACK,run,challenge,1,SFILE_ACK_BYTES+4) ||
                 rx[16]!=SFILE_LINK_BOOT || rx[17] || sfile_u32(rx+16+SFILE_ACK_BYTES)!=SFILE_BOOT_COOKIE)return -EPROTO;
    }
    paired=1;
    return 0;
}
static int pair(Request *q)
{
    memset(tx,0,512);memcpy(tx+16,q,sizeof *q);
    make214(tx,SFILE_MASTER,q->op,q->gen,q->seq,q->id,sizeof *q);
    CHECK(token(q->op==X_FETCH?FETCH:CONTROL));CHECK(transfer(tx));CHECK(transfer(tx));
    b.pairs++;
    return 0;
}


static int fetch(Request q){
    unsigned op=q.op;
    q.op=X_FETCH;
    CHECK(pair(&q));
    if(!frame214(rx,SFILE_SLAVE,X_REPLY,q.gen,q.seq,id,sizeof a))return -EBADMSG;
    memcpy(&a,rx+16,sizeof a);
    if(a.seq!=q.seq || a.run!=run || a.id!=id || a.gen!=q.gen || a.op!=op ||
       a.pair!=PAIR_ID || a.version!=PROTO || a.rxn>PAGE214 || a.error)return -EPROTO;
    return 0;
}
static __attribute__((noinline)) int invoke(unsigned op,unsigned off,unsigned len,unsigned code){
    Request q={PAIR_ID,PROTO,run,gen,id,++seq,op,b.delivered,off,len,mode,code};
    CHECK(pair(&q));
    return fetch(q);
}

/* Full duplex at the TLS boundary, one store-and-forward direction at a time.
 * Return bytes exclusively from validated Answer pages. Never replay an ARM. */
static int transit(const uint8_t *src,unsigned n,uint8_t *dst){
    CHECK(limit214());
    if(!n || n>LIMIT214 || b.delivered>MAX214-n || parks!=restores+1)return -EINVAL;
    CHECK(switch214(false));
    unsigned off=b.delivered,end=off+n;
    Request q={PAIR_ID,PROTO,run,gen,id,++seq,X_ARM,off,off,n,10,0};
    CHECK(pair(&q));
    CHECK(rate(8000000));
    CHECK(token(ARM));
    b.batches++;
    for(unsigned k=0;k<10;k++){
        unsigned at=MIN(k*480u,n),len=MIN(480u,n-at);
        memset(frame,0,512);
        memcpy(frame+16,src+at,len);
        sfile_frame(frame,SFILE_MASTER,X_DATA,gen,off+at,id,len);
        sfile10_stamp(frame,stamp214(b.batches,0),10,k);
        CHECK(transfer(frame));
    }
    if(!frame214(rx,SFILE_SLAVE,X_TOKEN,gen,seq,id,4) ||
       sfile_u32(rx+16)!=(PAIR_ID^seq^gen))return -EBADMSG;
    CHECK(rate(4000000));
    CHECK(fetch(q));
    b.crc=crc32_ieee_update(b.crc,src,n);
    while(1){
        unsigned pos=b.delivered-off;
        if(a.rx!=b.delivered || a.taken!=end || a.crc!=b.crc ||
           a.rxn!=MIN(PAGE214,n-pos) || a.verified<a.rx+a.rxn || a.verified>end ||
           a.credit || a.done || a.bits!=(pos?0:1023) || memcmp(a.bytes,src+pos,a.rxn))
            return -EBADMSG;
        memcpy(dst+pos,a.bytes,a.rxn);
        b.pages++;b.delivered+=a.rxn;
        if(b.delivered==end)break;
        CHECK(invoke(X_POLL,0,0,0));
    }
    return switch214(true);
}
static int roundtrip(const uint8_t *src,unsigned n,uint8_t *dst){
    int rc=transit(src,n,dst);
    if(rc){broken=1;last_error=rc;}
    return rc;
}
#include "server.inc"

static unsigned length214(unsigned i){
    static const unsigned sizes[]={1,359,360,361,479,480,481,4095,4096,4097,8193,9119,9120,9121,9601,16385};
    return i==31?PLAIN:(i==17?8193:sizes[(i-1)%16]);
}

static __attribute__((noinline)) int one214(void){
    unsigned idle=0;
    if(id==24){
        unsigned t=nowms();
        k_msleep(10300);
        idle=nowms()-t;
        if(idle<10000)return -ETIMEDOUT;
    }
    mode=10;gen=gen214(run,id);seq=0;
    memset(&b,0,sizeof b);memset(&req,0,sizeof req);
    parks=restores=rxmask=txmask=0;
    started=pulse=nowms();req.length=length214(id);
    SAY("CASE","g=%u n=%u idle=%u",gen,req.length,idle);
    CHECK(limit214());
    CHECK(invoke(X_OPEN,0,0,0));
    if(a.credit!=LIMIT214 || a.taken || a.rxn || a.done)return -EPROTO;
    CHECK(switch214(true));
    struct p4_record record={.read=read214,.size=req.length};
    char spec[80],reply[17],expected[8];
    snprintk(spec,sizeof spec,"PUT\nhttps://echo.invalid/block/%u\n",id);
    snprintk(expected,sizeof expected,"X%02u",id);
    unsigned received,status,t=nowms();
    int rc=p4_tls_request(&client,spec,NULL,&record,req.length,reply,16,&received,&status);
    unsigned total=nowms()-t,spare=client.stack_spare;
    int want=id==9?P4_ERR_LINK:id==17?P4_ERR_SOURCE:0;
    unsigned path=id==1 || id==10 || id==18 || id==24 || id==31 || id==32?1:3;
    int release=id==30 || id==31 || id==32;
    int good=rc==want && !broken && !req.error && !client.verify_flags && session.path==path &&
             req.opens==(path==1) && req.header && req.dropped==(id==9) && req.failread==(id==17) &&
             req.verified==(id==17?4096:req.length) && client.submitted==req.verified &&
             req.complete==(id!=17) && req.reply==!want && client.accepted==!want &&
             (want?(!received && !status && !session.live && !session.cached):
                    (received==3 && status==201 && !strcmp(reply,expected))) &&
             (release || want || session.live);
    if(!good || release || want){
        int end=p4_tls_release(&client);
        spare=MIN(spare,client.stack_spare);
        if(end || session.live || session.cached || opens!=closes)good=0;
    }
    if(!good || broken || req.error || (req.aborts!=!!want) || req.closes!=(want || release || id==24)){
        SAY("CHECK","rc=%d path=%u err=%d verified=%u sub=%u status=%u",rc,session.path,req.error,req.verified,client.submitted,status);
        return -EBADMSG;
    }
    CHECK(switch214(false));
    unsigned used=0,blocks=0;
    if(session.live)mbedtls_memory_buffer_alloc_cur_get(&used,&blocks);
    unsigned worker=spare214(k_current_get()),shell=spare214(console);
    if(spare<1024 || worker<1024 || shell<512 || b.grants!=b.frees || !b.grants || !txmask ||
       b.mask&rxmask || parks!=restores || b.client_bytes+b.server_bytes!=b.delivered ||
       !!used!=session.live || used>client.heap_peak || client.heap_peak+32*(client.heap_headers+1)>81920)
        return -EFAULT;
    CHECK(invoke(X_CLOSE,0,0,0));
    if(!a.done || a.verified!=b.delivered || a.taken!=b.delivered || a.crc!=b.crc ||
       a.rx!=b.delivered || a.rxn)return -EBADMSG;
    SAY("FLOW","g=%u take=%u crc=%u c=%u s=%u",gen,b.delivered,b.crc,b.client_bytes,b.server_bytes);
    SAY("BUS","g=%u arms=%u pages=%u pairs=%u bus=%u",gen,b.batches,b.pages,b.pairs,b.bus);
    SAY("TIME","g=%u call=%u head=%u body=%u reply=%u dma=%u ready=%u",gen,total,
        b.first_put-t,req.complete?b.end_put-b.first_put:0,b.reply,US(b.spi),waited());
    SAY("LEASE","g=%u park=%u restore=%u rx=%u tx=%u mask=%u grant=%u free=%u",gen,parks,restores,rxmask,txmask,b.mask,b.grants,b.frees);
    SAY("MEM","g=%u peak=%u headers=%u held=%u stack=%u worker=%u shell=%u",gen,client.heap_peak,client.heap_headers,used,spare,worker,shell);
    SAY("PUT","g=%u path=%u sub=%u verify=%u http=%u drop=%u fail=%u",gen,session.path,client.submitted,req.verified,status,req.dropped,req.failread);
    SAY("RESULT","g=%u rc=%d open=%u close=%u abort=%u live=%u ms=%u",gen,rc,opens,closes,req.aborts,session.live,nowms()-started);
    passed++;
    k_msleep(6);
    return 0;
}
static __attribute__((noinline)) int suite(void){
    unsigned t=nowms();
    CHECK(p214_issue(issue_chain));
    unsigned prep=nowms()-t;
    session=(struct p4_tls_session){.mode=P4_TLS_KEEP,.identity=1,.credentials=1,.policy=1};
    client=(struct p4_tls_client){.io=&tunnel,.utc=utc214,.ca_der=keys.der[0],.ca_len=keys.len[0],
                                  .timeout_ms=180000,.session=&session};
    CHECK(boot());
    CHECK(invoke(X_CAP,480,10,CAP214));
    if(a.bits!=CAP214 || a.credit!=LIMIT214 || !a.stamp || !p209_spi_mask())return -EPROTO;
    SAY("BEGIN","count=%u generation=%u prep=%u",CASE_COUNT,a.stamp,prep);
    for(id=1;id<=CASE_COUNT;id++)CHECK(one214());
    id=gen=seq=mode=b.delivered=0;
    return invoke(X_END,passed,0,0);
}
static void worker214(void *x,void *y,void *z)
{
    k_sem_take(&trigger214,K_FOREVER);
    base=nowms();
    int rc=sys_wake_lock(FULL_WAKE_LOCK);
    bool awake=!rc,high=false;
    if(!rc){rc=dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L30");high=!rc;}
    if(!rc)rc=p4_tls_seed(NULL,(uint8_t *)&run,4);
    run|=1;
    if(!rc)rc=suite();
    wipe214();
    if(rc)SAY("FAULT","g=%u rc=%d cause=%d broken=%d",gen,rc,last_error,broken);
    int closed=opened?spi_acts_spi2_circular_close(spi):-ENODEV;
    if(closed && !rc)rc=-EIO;
    if(configured && swap_ready_end(broken?-EIO:0))rc=-EIO;
    if(high && dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L30"))rc=-EIO;
    if(awake && sys_wake_unlock(FULL_WAKE_LOCK))rc=-EIO;
    fatal=!!rc;last_error=rc;id=0;
    SAY("END","pass=%u rc=%d ms=%u",passed,rc,nowms()-base);
    SAY("IDLE","fatal=%d stop=%d",fatal,closed);
    atomic_clear(&active);
}
K_THREAD_DEFINE(p214_worker,8192,worker214,NULL,NULL,NULL,10,0,0);
static int p214_command(const struct shell *sh,size_t argc,char **argv)
{
    if(argc!=2)return -EINVAL;
    if(!strcmp(argv[1],"stop")){atomic_clear(&ready);atomic_clear(&armed);atomic_set(&stop,1);return 0;}
    if(!strcmp(argv[1],"status")){
        if(atomic_get(&ready) && !atomic_get(&stop) && !run)atomic_set(&armed,1);
        printk("L30 active=%d run=%u case=%u pass=%u rc=%d fatal=%d\n",atomic_get(&active),run,id,passed,last_error,fatal);
        return 0;
    }
    if(strcmp(argv[1],"all"))return -EINVAL;
    if(!atomic_cas(&armed,1,0) || !atomic_cas(&ready,1,0) || atomic_get(&stop))return -EBUSY;
    atomic_set(&active,1);console=k_current_get();k_sem_give(&trigger214);return 0;
}
SHELL_STATIC_SUBCMD_SET_CREATE(diag_cmds,
    SHELL_CMD_ARG(p4echobench,NULL,"all | status | stop",p214_command,2,0),
    SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(app,&diag_cmds,"L30",NULL);
void p210_boot(void){printk("P4V214 BOOT A" ID214);}
void p208_ready(void){atomic_set(&ready,1);printk("P4V214 READY A" ID214);}
