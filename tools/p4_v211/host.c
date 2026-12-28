/* L27. The application worker alone owns SPI, SE and both isolated TLS endpoints. */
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
#include "build211.h"

#define SAY(tag,fmt,...) printk("P4V211 " tag " A r=%u i=%u " fmt " !\n",run,id,__VA_ARGS__)
#define ID211 " pair=" PAIR_TEXT " build=" AID " v=211 plan=1 !\n"
struct perf perf;
static const struct device *spi;
static const struct test211 *test;
static uint8_t frames[20][512] __aligned(64), tx[512] __aligned(64),rx[512] __aligned(64);
static volatile uint8_t product[9728];
static atomic_t active,stop,ready;
static K_SEM_DEFINE(job,0,1);
static k_tid_t console;
static Answer a;
static unsigned run,id,seq,gen,mode,base,started,progress,pulse,body_start;
static int fatal,last_error,paired,opened,configured,broken,ring;
static unsigned passed,auth_reject,parks,restores,rxmask,txmask,minhz,maxhz;
static Request arm;
enum { CONTROL, ARM, DATA, SEAL, FETCH, PHASES };
struct meters {
    unsigned used,produced,verified,delivered,crc,downcrc,proof,turn,hit,retry,fetch_retry;
    unsigned pairs,batches,seals,bus,switches,peak,waits,gap,last,body_wait,body_spi;
    unsigned pending,parallel,flight,next,queued,high,launched,rem,sample,seen;
    unsigned starts,joins,observed,samples,moved,negative,prep,eaten,shorts,zeros,age,sinkcrc,polls;
    uint64_t block,stall,span,overlap,credit;
    unsigned wait[PHASES],hist[17];
    uint64_t spi,pack,check,fill,control,lease,pre,post;
};
static struct meters b;
extern int p209_spi_mask(void);
extern int p209_tx_park(bool park);
static int switch211(bool park)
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
static unsigned elapsed(void){return US((uint32_t)(TICK()-body_start));}
static unsigned spare211(k_tid_t t){size_t n=0;k_thread_stack_space_get(t,&n);return n;}

int p208_check(void)
{
    unsigned n=nowms();
    if(atomic_get(&stop)) return -ECANCELED;
    unsigned hz=soc_freq_get_cpu_freq();
    if(!hz)return -EIO;
    minhz=MIN(minhz,hz);maxhz=MAX(maxhz,hz);
    if(n-base>=1200000 || n-started>=test->seconds*1000 || n-progress>=15000)return -ETIMEDOUT;
    if(n-pulse>=7000){
        SAY("TICK","ms=%u tx=%u rx=%u",n-started,b.verified,b.delivered);
        pulse=n;
    }
    return 0;
}
static int token(unsigned phase)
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
static unsigned quantile(unsigned pc){
    unsigned n=0;
    for(unsigned i=0;i<16;i++){
        n+=b.hist[i];
        if(n*100>=pc*b.waits)return MIN(b.peak,32u<<i);
    }
    return b.peak;
}
static int transfer(const uint8_t *p)
{
    unsigned t=TICK();
    int rc=spi_acts_spi2_circular_transfer(spi,p,rx);
    if(rc)broken=1;
    b.spi+=(uint32_t)(TICK()-t);b.bus+=512;
    return rc;
}
static int rate(unsigned hz)
{
    b.switches++;
    int rc=spi_acts_spi2_circular_set_rate(spi,hz);
    if(rc || (sys_read32(CMU_SPI2CLK)&(3u<<8)) || clk_get_rate(CLOCK_ID_SPI2)!=hz){
        broken=1;return -ERANGE;
    }
    return 0;
}
static int boot(void)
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
            if(!frame211(rx,SFILE_SLAVE,SFILE_LINK_BOOT,0,0,0,4) || sfile_u32(rx+16)!=SFILE_BOOT_COOKIE ||
               sfile_u32(rx+24)!=PAIR_ID || sfile_u32(rx+28)!=PROTO || swap_u16(rx+32)!=swap_crc(rx+24,8))return -EPROTO;
        }else if(!frame211(rx,SFILE_SLAVE,SFILE_ACK,run,challenge,1,SFILE_ACK_BYTES+4) ||
                 rx[16]!=SFILE_LINK_BOOT || rx[17] || sfile_u32(rx+16+SFILE_ACK_BYTES)!=SFILE_BOOT_COOKIE)return -EPROTO;
    }
    paired=1;
    return 0;
}
static int pair(Request *q)
{
    memset(tx,0,512);memcpy(tx+16,q,sizeof *q);
    make211(tx,SFILE_MASTER,q->op,q->gen,q->seq,q->id,sizeof *q);
    CHECK(token(q->op==X_FETCH?FETCH:CONTROL));CHECK(transfer(tx));CHECK(transfer(tx));
    b.pairs++;
    return 0;
}

static int fetch(Request q)
{
    unsigned op=q.op;
    q.op=X_FETCH;
    for(unsigned k=0;k<4;k++){
        if(k)b.fetch_retry++;
        CHECK(pair(&q));
        if(!frame211(rx,SFILE_SLAVE,X_REPLY,q.gen,q.seq,id,sizeof a)){
            if(op==X_END)break;
            continue;
        }
        if(op==X_ARM && test->fault==F_DROP && !b.hit){b.hit++;continue;}
        memcpy(&a,rx+16,sizeof a);
        if(a.seq!=q.seq || a.run!=run || a.id!=id || a.gen!=q.gen || a.op!=op ||
           a.pair!=PAIR_ID || a.version!=PROTO || a.rxn>PAGE211)return -EPROTO;
        return 0;
    }
    broken=1;
    return -EBADMSG;
}
static __attribute__((noinline)) int invoke(unsigned op,unsigned off,unsigned len,unsigned code)
{
    unsigned t=TICK();
    Request q={PAIR_ID,PROTO,run,gen,id,++seq,op,b.delivered,off,len,mode,code};
    CHECK(pair(&q));CHECK(fetch(q));
    b.control+=(uint32_t)(TICK()-t);
    return 0;
}
static int inspect(void)
{
    if(a.error)return a.error;
    if(a.verified!=b.verified || a.taken!=b.verified || a.crc!=b.crc ||
       a.credit!=mode*480 || a.rx!=b.delivered || a.rxn!=MIN(PAGE211,test->down-b.delivered))return -EPROTO;
    if(a.rxn){
        unsigned t=TICK();
        if(!match211(a.bytes,a.rxn,a.rx,downseed211(test)))return -EBADMSG;
        b.downcrc=crc32_ieee_update(b.downcrc,a.bytes,a.rxn);
        b.check+=(uint32_t)(TICK()-t);
        b.delivered+=a.rxn;progress=nowms();
    }
    return 0;
}
static void checkpoint(void)
{
    unsigned t=TICK();
    b.gap=MAX(b.gap,US((uint32_t)(t-b.last)));
    b.last=t;
}
void p211_begin_stream(void)
{
    progress=nowms();b.last=body_start=TICK();
    if(test->tls)b.prep=US((uint32_t)(body_start-b.prep))-US(perf.open);
    b.body_wait=waited();b.body_spi=US(b.spi);
}
/* The current 19-slot window is immutable through SEAL. source[0..8191]
 * is the alternating plaintext pair in session.c. The upper half is free
 * after certificate setup and holds only the next window's prefix. */
#define NEXT211 (source+8192)
extern unsigned p211_remaining(void);
extern int p211_dma(const struct device *,const uint8_t *,uint8_t *,unsigned);

static int grant(unsigned k)
{
    if(k==0 || k==10)CHECK(token(k || (mode!=REF && b.turn>1)?DATA:ARM));
    return 0;
}
static int complete(unsigned k,unsigned slots)
{
    if(k==9 || k+1==slots){
        if(!frame211(rx,SFILE_SLAVE,X_TOKEN,gen,seq,id,4) ||
           sfile_u32(rx+16)!=(PAIR_ID^seq^gen))return -EBADMSG;
        b.batches++;
    }
    return 0;
}

/* Count only intervals with positive TX progress bracketed by two
 * nonzero RC reads inside the same GCM batch. Record separate raw totals. */
void p211_sample(void)
{
    if(!b.flight)return;
    unsigned rem=p211_remaining(),tick=TICK();
    if(rem>b.rem || rem>512){broken=1;return;}
    if(rem && rem<b.rem){
        b.moved+=b.rem-rem;
        b.span+=(uint32_t)(tick-b.sample);
        b.overlap+=MIN((uint32_t)(tick-b.sample),32u*(b.rem-rem));
        b.samples++;
        if(!b.seen){b.observed++;b.seen=1;}
    }
    b.rem=rem;b.sample=tick;
}

int p211_join(void)
{
    if(!b.flight)return broken?-EIO:0;
    p211_sample();
    unsigned t=TICK();
    int rc=p211_dma(spi,frames[b.next],rx,2);
    b.block+=(uint32_t)(TICK()-t);
    b.spi+=(uint32_t)(TICK()-b.launched);
    b.flight=0;
    if(rc || broken){broken=1;return -EIO;}
    b.bus+=512;
    CHECK(switch211(true));
    CHECK(complete(b.next,19));
    b.next++;
    b.joins++;
    return 0;
}
int p211_launch(void)
{
    if(!b.pending)return 0;
    if(b.flight || b.next>=19 || mode!=19 || !ring || !b.parallel ||
       b.used!=9120 || hw.grants!=hw.releases || hw.unsafe || broken)return -EIO;
    CHECK(switch211(false));
    CHECK(grant(b.next));
    b.launched=TICK();
    if(p211_dma(spi,frames[b.next],rx,1)){broken=1;return -EIO;}
    b.flight=1;b.starts++;b.seen=0;
    b.rem=p211_remaining();b.sample=TICK();
    if(b.rem>512)broken=1;
    return 0;
}
static int prepare211(unsigned off,unsigned n,unsigned slots)
{
    unsigned t=TICK();
    ++b.turn;
    for(unsigned k=0;k<slots;k++){
        uint8_t *p=frames[k];
        unsigned pos=MIN(k*480u,n),len=MIN(480u,n-pos);
        unsigned wrong=test->fault==F_ORDER && !b.hit && !k;
        sfile_frame(p,SFILE_MASTER,X_DATA,gen,off+pos+wrong,id,len);
        sfile10_stamp(p,stamp211(b.turn,k/10),10,k%10);
    }
    bool corrupt=test->fault==F_CRC && !b.hit;
    if(corrupt)frames[0][510]^=1;
    b.pack+=(uint32_t)(TICK()-t);
    int ref=mode==REF;
    if(!ring){
        arm=(Request){PAIR_ID,PROTO,run,gen,id,++seq,X_ARM,b.delivered,off,ref?n:test->up,mode,0};
        CHECK(pair(&arm));
        ring=1;
        CHECK(rate(8000000));
    }
    return 0;
}
static int data211(unsigned off,unsigned n,unsigned slots,unsigned *bits,unsigned *taken,unsigned *crc)
{
    int ref=mode==REF;
    bool corrupt=test->fault==F_CRC && !b.hit;
    if(!b.pending)CHECK(prepare211(off,n,slots));
    for(unsigned k=b.next;k<slots;k++){
        CHECK(grant(k));
        CHECK(transfer(frames[k]));
        CHECK(complete(k,slots));
    }
    if(corrupt)frames[0][510]^=1;
    int rc=0;
    unsigned cancel=atomic_get(&stop)!=0;
    if(!ref){
        memset(tx,0,512);
        sfile_put32(tx+16,seq);sfile_put32(tx+20,cancel);
        sfile_frame(tx,SFILE_MASTER,X_SEAL,gen,b.turn,id,8);
        sfile10_stamp(tx,stamp211(b.turn,0)+0x40000000u,10,9);
        CHECK(token(SEAL));CHECK(transfer(tx));b.seals++;
        Receipt r;
        memcpy(&r,rx+ACK_AT,sizeof r);
        if(!frame211(rx,SFILE_SLAVE,X_TOKEN,gen,seq,id,4) || sfile_u32(rx+16)!=(PAIR_ID^seq^gen) ||
           swap_u16(rx+ACK_AT+sizeof r)!=swap_crc(rx+ACK_AT,sizeof r) ||
           r.pair!=PAIR_ID || r.run!=run || r.gen!=gen || r.seq!=seq || r.id!=id ||
           r.turn!=b.turn || r.off!=off || r.len!=n)return -EBADMSG;
        *bits=r.bits;*taken=r.taken;*crc=r.crc;rc=r.error;
        if(!cancel && (rc==-31 || off+n<test->up))return rc;
    }
    CHECK(rate(4000000));
    CHECK(fetch(arm));ring=0;
    if(ref){*bits=a.bits;*taken=a.taken;*crc=a.crc;rc=a.error;}
    else if(cancel)return -ECANCELED;
    else if(a.error || *bits!=a.bits || *taken!=a.taken || *crc!=a.crc)return -EPROTO;
    return rc;
}
static int credit211(unsigned n)
{
    unsigned begin=TICK(),off=b.verified-n;
    for(unsigned k=0;k<128;k++){
        unsigned prior=b.eaten;
        if(a.taken!=b.verified || a.verified!=a.taken || a.crc!=b.crc ||
           a.eaten<prior || a.eaten>b.verified || prior<off || a.rxn || a.rx ||
           a.age<b.age || a.credit!=(a.eaten==b.verified?9600:0))return -EPROTO;
        unsigned delta=a.eaten-prior;
        if(!delta){
            if(prior!=QUOTA211 || a.credit)return -EPROTO;
            b.zeros++;
        }else{
            if(delta!=MIN(QUOTA211,b.verified-prior))return -EPROTO;
            if(delta<b.verified-prior)b.shorts++;
            while(b.eaten<a.eaten){
                unsigned pos=b.eaten-off,take=MIN(480-pos%480,a.eaten-b.eaten);
                b.sinkcrc=crc32_ieee_update(b.sinkcrc,frames[pos/480]+16+pos%480,take);
                b.eaten+=take;
            }
        }
        b.age=a.age;
        if(a.zeros!=b.zeros || a.shortreads!=b.shorts || a.sinkcrc!=b.sinkcrc)return -EBADMSG;
        if(a.error==-110 && test->fault==F_EXPIRE && !delta && a.age>=EXPIRE211){
            b.credit+=(uint32_t)(TICK()-begin);
            CHECK(invoke(X_CANCEL,0,0,0));
            if(!a.done || a.error!=-21 || a.credit || a.eaten!=b.eaten ||
               a.taken!=b.verified || a.crc!=b.crc || a.sinkcrc!=b.sinkcrc ||
               a.zeros!=b.zeros || a.age!=b.age || a.shortreads!=b.shorts)return -EBADMSG;
            b.hit++;return -21;
        }
        if(a.error || !!a.done!=(b.eaten==test->up))return -EPROTO;
        if(a.credit){
            if(!b.zeros || a.age<PAUSE211 || b.sinkcrc!=b.crc || test->fault!=F_LIMIT)return -EBADMSG;
            b.hit=1;b.credit+=(uint32_t)(TICK()-begin);
            return inspect();
        }
        CHECK(p208_check());
        CHECK(invoke(X_POLL,0,0,0));b.polls++;
    }
    return -ETIMEDOUT;
}

static int send_set(void)
{
    unsigned n=b.used,off=b.produced-n,slots=slots211(mode,n);
    unsigned bits=0,taken=0,crc=0;
    for(unsigned k=0;k<4;k++){
        checkpoint();
        int rc=data211(off,n,slots,&bits,&taken,&crc);
        if(rc==-31 && taken==off && bits!=mask211(slots)){
            if(b.hit || (test->fault!=F_CRC && test->fault!=F_ORDER) || bits!=(mask211(slots)^1u))return -EBADMSG;
            b.hit++;b.retry++;continue;
        }
        CHECK(rc);
        if(taken!=off+n || bits!=mask211(slots) || crc!=b.crc)return -EBADMSG;
        b.verified=taken;progress=nowms();
        if(limited211(test))CHECK(credit211(n));
        else if(!ring)CHECK(inspect());
        if(!b.hit && (test->fault==F_DUP || test->fault==F_CONFLICT)){
            bool conflict=test->fault==F_CONFLICT;
            if(conflict)frames[0][16]^=1;
            rc=data211(off,n,slots,&bits,&taken,&crc);
            if(conflict)frames[0][16]^=1;
            if(rc!=(conflict?-32:0) || taken!=off+n || crc!=b.crc || bits!=mask211(slots))return -EBADMSG;
            b.hit++;b.retry++;
            if(!conflict)CHECK(inspect());
        }
        b.used=0;
        if(test->fault==F_CANCEL){
            CHECK(invoke(X_CANCEL,0,0,0));
            if(!a.done || a.error!=-21 || a.taken!=9600 || a.crc!=b.crc)return -EBADMSG;
            b.hit++;return -21;
        }
        return 0;
    }
    return -EBADMSG;
}
static int flush211(void)
{
    unsigned t=TICK();
    if(test->tls)CHECK(switch211(false));
    int rc=send_set();
    if(test->tls && !broken)CHECK(switch211(true));
    if(b.pending)b.stall+=(uint32_t)(TICK()-t);
    b.next=b.pending=0;
    return rc;
}

static void append211(const uint8_t *data,unsigned count)
{
    unsigned t=TICK();
    b.crc=crc32_ieee_update(b.crc,data,count);
    b.check+=(uint32_t)(TICK()-t);
    t=TICK();
    while(count){
        unsigned pos=b.used%480,n=MIN(count,480u-pos);
        memcpy(frames[b.used/480]+16+pos,data,n);
        b.used+=n;b.produced+=n;count-=n;data+=n;
    }
    b.pack+=(uint32_t)(TICK()-t);
}

int p211_record(const uint8_t *data,unsigned len)
{
    CHECK(p211_join());
    unsigned total=b.produced+b.queued;
    if(!len || total>test->up || len>test->up-total)return -EOVERFLOW;
    if(test->tls && (len!=(perf.records==828?2527:4125) ||
       perf.records>=829 || data[1]!=3 || data[2]!=3))return -EBADMSG;
    if(b.pending && (b.queued+len>8192 || total+len==test->up)){
        CHECK(flush211());
        append211(NEXT211,b.queued);
        b.queued=0;
    }
    while(len){
        if(b.pending){
            if(len>8192-b.queued)return -EOVERFLOW;
            unsigned t=TICK();
            memcpy(NEXT211+b.queued,data,len);
            b.pack+=(uint32_t)(TICK()-t);
            b.queued+=len;b.high=MAX(b.high,b.queued);
            break;
        }
        unsigned count=MIN(len,mode*480-b.used);
        append211(data,count);
        len-=count;data+=count;
        if(b.used==mode*480 || b.produced==test->up){
            if(b.parallel && b.produced+len<test->up){
                checkpoint();
                CHECK(switch211(false));
                CHECK(prepare211(b.produced-b.used,b.used,19));
                CHECK(switch211(true));
                b.pending=1;
            }else CHECK(flush211());
        }
    }
    return 0;
}
static int stream(void)
{
    if(test->tls){
        CHECK(switch211(true));
        unsigned t=TICK();
        CHECK(p208_session(NAME_FAIL));
        b.negative=US((uint32_t)(TICK()-t));
        if(perf.rejected!=1 || p208_arena_clean())return -EBADMSG;
        auth_reject=perf.rejected;progress=nowms();
        memset(&perf,0,sizeof perf);
        b.prep=TICK();
        CHECK(p208_session(STREAM));
        CHECK(switch211(false));
        if(perf.full!=1 || perf.bytes!=PLAIN || perf.records!=829 || perf.wire!=CIPHER ||
           perf.body_bulk!=3314 || perf.body_calls!=4144 || perf.suite!=0xc02b)return -EBADMSG;
    }else{
        p211_begin_stream();
        if(test->fault==F_STALE){
            gen^=1;int rc=invoke(X_POLL,0,0,0);gen^=1;CHECK(rc);
            if(a.error!=-33)return -EBADMSG;
            b.hit++;
        }
        while(b.produced<test->up){
            CHECK(p208_check());
            unsigned n=MIN(test->up-b.produced,4096u),t=TICK();
            fill211(source,n,b.produced,seed211(test));
            b.fill+=(uint32_t)(TICK()-t);
            CHECK(p211_record(source,n));
        }
    }
    do{
        CHECK(p208_check());
        CHECK(invoke(X_POLL,0,0,0));
        CHECK(inspect());
    }while(!a.done || a.rx!=test->down);
    b.proof=elapsed();b.body_wait=waited()-b.body_wait;b.body_spi=US(b.spi)-b.body_spi;
    if(b.pending || b.flight || b.queued || b.starts!=b.joins || (b.parallel && !b.observed) || b.used || ring || b.verified!=test->up || b.delivered!=test->down ||
       (test->up==PLAIN && b.crc!=0x4d12f801u))return -EBADMSG;
    return 0;
}

static int one(void)
{
    test=&plan[id-1];gen=gen211(run,id);seq=0;
    mode=test->mode;
    if(!mode)return -EINVAL;
    memset(&b,0,sizeof b);memset(&perf,0,sizeof perf);memset(&hw,0,sizeof hw);
    auth_reject=parks=restores=rxmask=txmask=0;
    started=progress=pulse=nowms();minhz=maxhz=soc_freq_get_cpu_freq();
    backend=BATCH;
    b.parallel=test->tls && strcmp(test->name,"serial");
    b.pre=s_ready_diag.pre_us;b.post=s_ready_diag.post_us;
    SAY("CASE","g=%u name=%s mode=%u hz=%u",gen,test->name,mode,minhz);
    CHECK(p208_arena_init());
    CHECK(invoke(X_OPEN,0,0,0));
    CHECK(inspect());
    CHECK(invoke(X_POLL,0,0,1));
    CHECK(inspect());
    int rc=stream();
    if(b.flight && p211_join())broken=1;
    if(parks>restores && !broken)CHECK(switch211(false));
    if(ring || broken || hw.unsafe){broken=1;return rc?rc:-EIO;}
    p208_wipe();
    unsigned worker=spare211(k_current_get()),shell=spare211(console);
    int expected=(test->fault==F_CANCEL || test->fault==F_EXPIRE)?-21:0;
    if(rc!=expected || b.hit!=!!test->fault || a.hits!=(test->fault && test->fault!=F_DROP) ||
       p208_arena_clean() || hw.error || hw.timeouts || hw.grants!=hw.releases ||
       entropy_failed || memory[0].failed || memory[1].failed || (hw.mask&rxmask) || parks!=restores ||
       !worker || !shell || (test->tls && (!hw.mask || !parks || hw.grants!=2*hw.calls)))return rc?rc:-EBADMSG;

    SAY("FLOW","g=%u take=%u crc=%u down=%u dc=%u hit=%u tail=%u",gen,b.verified,b.crc,
        b.delivered,b.downcrc,b.hit,b.verified?(b.verified-1)%480+1:0);
    SAY("TIME","g=%u proof=%u open=%u close=%u ms=%u lo=%u hi=%u",gen,b.proof,
        US(perf.open),US(perf.close),nowms()-started,minhz,maxhz);
    SAY("BUS","g=%u bus=%u batch=%u seal=%u pairs=%u rate=%u retry=%u again=%u",gen,b.bus,
        b.batches,b.seals,b.pairs,b.switches,b.retry,b.fetch_retry);
    SAY("SPI","g=%u dma=%u ready=%u bodySpi=%u bodyWait=%u ctrl=%u credit=%u",gen,US(b.spi),waited(),
        expected?0:b.body_spi,expected?0:b.body_wait,US(b.control),US(b.credit));
    SAY("WAIT","g=%u ctrl=%u arm=%u data=%u seal=%u fetch=%u",gen,b.wait[CONTROL],b.wait[ARM],b.wait[DATA],b.wait[SEAL],b.wait[FETCH]);
    SAY("DIST","g=%u n=%u p50=%u p95=%u max=%u pre=%u post=%u",gen,b.waits,quantile(50),quantile(95),
        b.peak,(unsigned)(s_ready_diag.pre_us-b.pre),(unsigned)(s_ready_diag.post_us-b.post));
    k_msleep(3);
    SAY("WORK","g=%u fill=%u pack=%u check=%u gap=%u lease=%u write=%u",gen,US(b.fill),US(b.pack),US(b.check),b.gap,US(b.lease),US(perf.write));
    SAY("PIPE","g=%u on=%u start=%u join=%u seen=%u samples=%u moved=%u high=%u",
        gen,b.parallel,b.starts,b.joins,b.observed,b.samples,b.moved,b.high);
    SAY("SPAN","g=%u span=%u overlap=%u block=%u stall=%u neg=%u prep=%u",
        gen,US(b.span),US(b.overlap),US(b.block),US(b.stall),b.negative,b.prep);
    SAY("SINK","g=%u eat=%u sc=%u shortN=%u zero=%u age=%u polls=%u",
        gen,b.eaten,b.sinkcrc,b.shorts,b.zeros,b.age,b.polls);
    SAY("LEASE","g=%u park=%u restore=%u rx=%u tx=%u mask=%u grant=%u free=%u err=%d",gen,
        parks,restores,rxmask,txmask,hw.mask,hw.grants,hw.releases,hw.error);
    SAY("TLS","g=%u plain=%u wire=%u records=%u tail=%u aes=%u bulk=%u reject=%u",gen,
        perf.bytes,perf.wire,perf.records,perf.tail,perf.body_calls,perf.body_bulk,auth_reject);
    SAY("MEM","g=%u cp=%u pp=%u cf=%u pf=%u worker=%u shell=%u",gen,memory[0].peak,memory[1].peak,
        memory[0].min_free,memory[1].min_free,worker,shell);
    CHECK(invoke(X_CLOSE,0,0,0));
    if(!a.done || a.error)return -EIO;
    SAY("RESULT","g=%u rc=%d total=%u",gen,rc,nowms()-started);
    k_msleep(6);
    passed++;
    return 0;
}
static int suite(void)
{
    CHECK(boot());
    CHECK(invoke(X_CAP,480,10,CAP211));
    if(a.error || a.bits!=CAP211 || a.credit!=9600 || !a.stamp || !p209_spi_mask())return -EPROTO;
    SAY("BEGIN","count=%u generation=%u",CASE_COUNT,a.stamp);
    for(id=1;id<=CASE_COUNT;id++){
        if(atomic_get(&stop))return -ECANCELED;
        CHECK(one());
    }
    id=gen=seq=mode=0;
    CHECK(invoke(X_END,passed,0,0));
    return a.error;
}
static void worker211(void *x,void *y,void *z)
{
    k_sem_take(&job,K_FOREVER);
    base=nowms();
    int rc=sys_wake_lock(FULL_WAKE_LOCK);
    bool awake=!rc,high=false;
    if(!rc){rc=dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L27");high=!rc;}
    if(!rc)rc=p208_seed(NULL,(uint8_t *)&run,4);
    run|=1;
    for(unsigned i=0;i<sizeof product;i++)product[i]=(uint8_t)i;
    if(!rc)rc=suite();
    if(rc){
        SAY("FAULT","g=%u rc=%d ring=%d broken=%d",gen,rc,ring,broken);
        if(opened && paired && !ring && !broken && id && a.id==id && a.run==run && a.op!=X_CLOSE){
            if(!invoke(X_CANCEL,0,0,0) && a.done)(void)invoke(X_CLOSE,0,0,1);
        }
    }
    int closed=opened?spi_acts_spi2_circular_close(spi):-ENODEV;
    if(closed && !rc)rc=-EIO;
    if(configured && swap_ready_end(broken?-EIO:0))rc=-EIO;
    if(high && dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L27"))rc=-EIO;
    if(awake && sys_wake_unlock(FULL_WAKE_LOCK))rc=-EIO;
    for(unsigned i=0;i<sizeof product;i++)if(product[i]!=(uint8_t)i)rc=-EFAULT;
    fatal=!!rc;last_error=rc;id=0;
    SAY("END","pass=%u rc=%d ms=%u",passed,rc,nowms()-base);
    SAY("IDLE","fatal=%d stop=%d",fatal,closed);
    atomic_clear(&active);
}
K_THREAD_DEFINE(p211_worker,8192,worker211,NULL,NULL,NULL,10,0,0);
static int p211_command(const struct shell *sh,size_t argc,char **argv)
{
    if(argc!=2)return -EINVAL;
    if(!strcmp(argv[1],"stop")){atomic_set(&stop,1);return 0;}
    if(!strcmp(argv[1],"status")){
        printk("L27 active=%d run=%u case=%u pass=%u rc=%d fatal=%d\n",atomic_get(&active),run,id,passed,last_error,fatal);
        return 0;
    }
    if(strcmp(argv[1],"all"))return -EINVAL;
    if(!atomic_cas(&ready,1,0))return -EBUSY;
    atomic_set(&active,1);console=k_current_get();atomic_clear(&stop);k_sem_give(&job);return 0;
}
SHELL_STATIC_SUBCMD_SET_CREATE(diag_cmds,
    SHELL_CMD_ARG(p4pipebench,NULL,"all | status | stop",p211_command,2,0),
    SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(app,&diag_cmds,"L27",NULL);
void p211_boot(void){printk("P4V211 BOOT A" ID211);}
void p208_ready(void){atomic_set(&ready,1);printk("P4V211 READY A" ID211);}
