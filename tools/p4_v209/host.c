/* L25. The application worker alone owns SPI, SE and both isolated TLS endpoints. */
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

#define SAY(tag,fmt,...) printk("P4V209 " tag " A r=%u i=%u " fmt " !\n",run,id,__VA_ARGS__)
#define ID209 " pair=" PAIR_TEXT " build=" AID " v=209 plan=1 !\n"
struct perf perf;
static const struct device *spi;
static const struct test209 *test;
static uint8_t frames[20][512] __aligned(64), tx[512] __aligned(64),rx[512] __aligned(64);
static volatile uint8_t product[9728];
static atomic_t active,stop,ready;
static K_SEM_DEFINE(job,0,1);
static k_tid_t console;
static Answer a;
static unsigned run,id,seq,gen,ip,port,pick,total,base,started,progress,pulse;
static int fatal,last_error,paired,opened,configured,broken,case_error;
static unsigned passed,missed,skipped,first,window,body_start,hold_at;
struct meters {
    unsigned used,produced,accepted,delivered,crc,proof,injected,zero,peakgap,
             ctrl,batches,bus,waitpeak,waits,attempts,started,readyat,credit_at;
    uint64_t spi,wait,pack,credit,control;
    unsigned hist[32],downcrc;
};
static struct meters b;
static unsigned minhz,maxhz,zero_start,zero_us,zero_peak,zero_hits;
static unsigned direct_start,auth_reject,parks,restores,rxmask,txmask;
extern int p209_spi_mask(void);
extern int p209_tx_park(bool park);
static int switch209(bool park)
{
    unsigned mask=park?p209_spi_mask():0;
    if(hw.unsafe || hw.grants!=hw.releases){broken=1;return -EIO;}
    int r=p209_tx_park(park);
    if(r<=0 || (rxmask && rxmask!=(unsigned)r)){broken=1;return -EIO;}
    rxmask=r;
    if(park)parks++;
    else{restores++;mask=p209_spi_mask();}
    txmask|=mask & ~rxmask;
    return 0;
}
BUILD_ASSERT(CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC==32000000);
static unsigned nowms(void){return k_uptime_get_32();}
static unsigned elapsed(void){return US((uint32_t)(TICK()-body_start));}
static unsigned spare209(k_tid_t t){size_t n=0;k_thread_stack_space_get(t,&n);return n;}

int p208_check(void)
{
    unsigned n=nowms();
    if(atomic_get(&stop)) return -ECANCELED;
    unsigned hz=soc_freq_get_cpu_freq();
    if(!hz)return -EIO;
    minhz=MIN(minhz,hz);maxhz=MAX(maxhz,hz);
    if(n-base>=1200000 || n-started>=test->seconds*1000 || n-progress>=15000)return -ETIMEDOUT;
    if(n-pulse>=7000){
        SAY("TICK","ms=%u tx=%u rx=%u",n-started,a.taken,b.delivered);
        pulse=n;
    }
    return 0;
}
static int token(void)
{
    uint32_t us=0;
    int rc=swap_ready_wait_timeout(&us,1500);
    if(rc){broken=1;return rc;}
    b.wait+=us;b.waits++;
    b.waitpeak=MAX(b.waitpeak,us);
    b.hist[MIN(31u,us/100u)]++;
    swap_ready_consume();
    return 0;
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
        CHECK(token());CHECK(transfer(tx));
        if(k<2){
            if(!frame209(rx,SFILE_SLAVE,SFILE_LINK_BOOT,0,0,0,4) || sfile_u32(rx+16)!=SFILE_BOOT_COOKIE ||
               sfile_u32(rx+24)!=PAIR_ID || sfile_u32(rx+28)!=PROTO || swap_u16(rx+32)!=swap_crc(rx+24,8))return -EPROTO;
        }else if(!frame209(rx,SFILE_SLAVE,SFILE_ACK,run,challenge,1,SFILE_ACK_BYTES+4) ||
                 rx[16]!=SFILE_LINK_BOOT || rx[17] || sfile_u32(rx+16+SFILE_ACK_BYTES)!=SFILE_BOOT_COOKIE)return -EPROTO;
    }
    paired=1;
    return 0;
}
static int pair(Request *q)
{
    memset(tx,0,512);memcpy(tx+16,q,sizeof *q);
    make209(tx,SFILE_MASTER,q->op,q->gen,q->seq,q->id,sizeof *q);
    CHECK(token());CHECK(transfer(tx));CHECK(transfer(tx));
    b.ctrl++;
    return 0;
}
/* Fetch is read-only. Only the second PAIR slot can contain a fresh answer. */
static int invoke(unsigned op,unsigned off,unsigned n,unsigned code)
{
    Request q={PAIR_ID,PROTO,run,gen,id,++seq,op,b.delivered,off,n,window,!!port,ip,port,code};
    unsigned start=TICK();
    if(b.started && b.readyat)b.peakgap=MAX(b.peakgap,US((uint32_t)(start-b.readyat)));
    b.readyat=start;
    CHECK(pair(&q));
    if(op==X_ARM){
        CHECK(rate(8000000));
        for(unsigned j=0;j<n;j+=UP209){
            CHECK(token());
            for(unsigned k=0;k<10;k++)CHECK(transfer(frames[(j/UP209)*10+k]));
            if(!frame209(rx,SFILE_SLAVE,X_TOKEN,gen,seq,id,4) || sfile_u32(rx+16)!=(PAIR_ID^seq^gen)){
                broken=1;return -EBADMSG;
            }
            b.batches++;
        }
        CHECK(rate(4000000));
    }
    q.op=X_FETCH;
    for(unsigned trial=0;trial<4;trial++){
        CHECK(pair(&q));
        if(!frame209(rx,SFILE_SLAVE,X_REPLY,gen,seq,id,sizeof a))continue;
        if(!trial && op==X_ARM && test->fault==F_DROP && !b.injected){b.injected++;continue;}
        memcpy(&a,rx+16,sizeof a);
        if(a.seq!=seq || a.run!=run || a.id!=id || a.gen!=gen || a.op!=op ||
           a.pair!=PAIR_ID || a.version!=PROTO || a.rxn>PAGE209 || a.remote!=!!port)return -EPROTO;
        b.control+=(uint32_t)(TICK()-start);
        return 0;
    }
    broken=1;
    return -EBADMSG;
}
static void begin_body(void)
{
    b.started=1;b.readyat=body_start=TICK();progress=hold_at=nowms();
}
static int inspect(void)
{
    if(a.error)return a.error;
    if(!direct209(test) && a.taken<test->up && !a.credit){
        if(!zero_start){zero_hits++;zero_start=TICK();}
    }else if(zero_start){
        unsigned span=US((uint32_t)(TICK()-zero_start));
        zero_peak=MAX(span,zero_peak);zero_us+=span;zero_start=0;
    }
    if(a.taken>test->up || a.sent>a.taken || a.verified>a.sent || a.rx>b.delivered ||
       a.rx+a.rxn>test->down || a.credit>window*UP209 || (!direct209(test) && a.credit+a.taken-a.sent!=window*UP209))return -EPROTO;
    if(a.taken==test->up && !b.accepted)b.accepted=elapsed();
    if(a.sent==test->up && !b.proof)b.proof=elapsed();
    if(a.stamp>b.attempts){progress=nowms();b.attempts=a.stamp;}
    if(a.rxn){
        if(!match209(a.bytes,a.rxn,a.rx,downseed209(test)))return -EBADMSG;
        if(is_reverse(test->fault) && nowms()-hold_at<(a.reverse?1800u:3200u))return 0;
        if(test->fault==F_LOSTACK && !b.injected){b.injected++;return 0;}
        if(a.rx==b.delivered){b.downcrc=crc32_ieee_update(b.downcrc,a.bytes,a.rxn);b.delivered+=a.rxn;progress=nowms();}
        else if(a.rx+a.rxn!=b.delivered)return -EPROTO;
    }
    return 0;
}
static int poll209(void)
{
    CHECK(p208_check());
    CHECK(invoke(X_POLL,0,0,0));
    return inspect();
}
static int send_set(void)
{
    unsigned n=b.used,off=b.produced-n,begin=TICK();
    for(unsigned k=0;k<10*((n+4799)/4800);k++){
        uint8_t *p=frames[k];unsigned pos=MIN(k*480u,n),len=MIN(480u,n-pos);
        sfile_frame(p,SFILE_MASTER,X_DATA,gen,off+pos,id,len);
        sfile10_stamp(p,off+1+(k/10)*4800,10,k%10);
    }
    b.pack+=(uint32_t)(TICK()-begin);
    for(unsigned retry=0;retry<4;retry++){
        bool corrupt=!retry && !b.injected && test->fault==F_CRC;
        if(corrupt)frames[0][510]^=1;
        CHECK(invoke(X_ARM,off,n,0));
        if(corrupt){frames[0][510]^=1;if(a.error!=-31 || a.taken!=off)return -EBADMSG;b.injected++;continue;}
        if(a.error==-31 && a.taken==off)continue;
        CHECK(inspect());
        if(a.taken!=off+n || a.bits!=(n>4800?0xfffffu:1023u))return -EBADMSG;
        if(!b.injected && (test->fault==F_DUP || test->fault==F_CONFLICT)){
            if(test->fault==F_CONFLICT){
                frames[0][16]^=1;sfile_frame(frames[0],SFILE_MASTER,X_DATA,gen,off,id,480);
            }
            CHECK(invoke(X_ARM,off,n,0));
            if(a.taken!=off+n || a.error!=(test->fault==F_DUP?0:-32))return -EBADMSG;
            b.injected++;
            CHECK(poll209());
        }
        b.used=0;progress=nowms();return 0;
    }
    return -EBADMSG;
}
static int capacity(void)
{
    unsigned target=MIN(test->up-a.taken,window*UP209);
    if(a.credit>=target)return 0;
    unsigned start=TICK();b.zero++;
    do {
        CHECK(poll209());
        if(test->fault==F_CANCEL && a.stalls && a.reverse && a.downmax==RX209 && !a.credit){
            b.injected++;return -21;
        }
        if(a.credit<target && !a.rxn)k_msleep(1);
    }while(a.credit<target);
    b.credit+=(uint32_t)(TICK()-start);
    return 0;
}
int p209_record(const uint8_t *data,unsigned len)
{
    if(b.produced>test->up || len>test->up-b.produced)return -EOVERFLOW;
    unsigned start=TICK();
    b.crc=crc32_ieee_update(b.crc,data,len);
    while(len){
        unsigned pos=b.used%480,n=MIN(len,480u-pos);
        memcpy(frames[b.used/480]+16+pos,data,n);
        b.used+=n;b.produced+=n;len-=n;data+=n;
        if(b.used==window*UP209 || b.produced==test->up){
            b.pack+=(uint32_t)(TICK()-start);
            if(tls209(test))CHECK(switch209(false));
            int rc=send_set();
            if(!rc && b.produced<test->up)rc=capacity();
            if(tls209(test) && !broken)CHECK(switch209(true));
            CHECK(rc);
            start=TICK();
        }
    }
    b.pack+=(uint32_t)(TICK()-start);
    return 0;
}
int p209_begin_stream(void){begin_body();return 0;}
static int stream(void)
{
    if(tls209(test)){
        CHECK(switch209(true));
        if(!auth_reject){
            CHECK(p208_session(NAME_FAIL));
            if(!perf.rejected || p208_arena_clean())return -EBADMSG;
            auth_reject=perf.rejected;
            memset(&perf,0,sizeof perf);
        }
        CHECK(p208_session(STREAM));
        /* The final record parked TX. Reacquire before polling for proof. */
        CHECK(switch209(false));
        if(perf.bytes!=PLAIN || perf.records!=829 || perf.wire!=CIPHER || perf.body_bulk!=3314 ||
           perf.body_calls!=4144 || perf.suite!=0xc02f)return -EBADMSG;
    }else{
        if(!direct209(test))begin_body();
        if(test->fault==F_STALE){
            gen^=1;int rc=invoke(X_POLL,0,0,0);gen^=1;CHECK(rc);
            if(a.error!=-33)return -EBADMSG;
            b.injected++;CHECK(poll209());
        }
        if(!direct209(test) && test->fault!=F_TIMEOUT && test->fault!=F_FIN && test->fault!=F_RST){
            CHECK(p209_record(source,0));
            while(b.produced<test->up){
                CHECK(p208_check());
                unsigned n=MIN(test->up-b.produced,4096u);
                fill209(source,n,b.produced,seed209(test));
                CHECK(p209_record(source,n));
            }
        }
    }
    do {
        CHECK(poll209());
        if(!a.rxn && !a.done)k_msleep(2);
    }while(!a.done || b.delivered!=test->down || a.rx!=test->down);
    if(a.verified!=test->up || a.sent!=test->up || a.taken!=test->up ||
       a.crc!=(direct209(test)?0x4d12f801u:b.crc))return -EBADMSG;
    return 0;
}

static unsigned quantile(unsigned pc)
{
    unsigned n=0;
    for(unsigned i=0;i<32;i++){
        n+=b.hist[i];
        if(n*100>=pc*b.waits)return i*100;
    }
    return 3100;
}
static int loop_ok,select_time;
static int one(void)
{
    int rc=0,skip=(test->kind==K_FALL?loop_ok:tcp209(test)&&id!=1&&!loop_ok&&id<=LOCAL_COUNT);
    unsigned hz=soc_freq_get_cpu_freq(),state=OK209,wall=0;
    gen=gen209(run,id);window=test->win?test->win:pick;
    seq=0;started=progress=pulse=nowms();
    minhz=maxhz=hz;zero_start=zero_hits=zero_us=zero_peak=direct_start=0;
    memset(&b,0,sizeof b);memset(&perf,0,sizeof perf);memset(&hw,0,sizeof hw);
    parks=restores=rxmask=txmask=0;
    backend=BATCH;
    SAY("CASE","g=%u name=%s win=%u hz=%u",gen,test->name,window,hz);
    CHECK(p208_arena_init());
    CHECK(invoke(X_OPEN,0,0,skip));
    if(!skip){
        while(!a.ready && !a.error){
            CHECK(p208_check());k_msleep(5);
            CHECK(invoke(X_POLL,0,0,0));
        }
        if(a.error)rc=a.error;
        if(!rc){
            if(direct209(test)){begin_body();direct_start=1;}
            rc=invoke(X_POLL,0,0,1);
            if(!rc && a.error)rc=a.error;
            if(!rc)rc=stream();
            if(parks>restores && !broken)CHECK(switch209(false));
            if(b.started)wall=elapsed();
        }
        if(id==1 && rc<=-100 && rc>=-119){skip=1;loop_ok=0;}
        else if(id==1 && !rc)loop_ok=1;
    }
    if(!skip && rc!=test->expected){
        bool unsupported=(rc==-42 && test->fault==F_RST)||(rc==-43 && test->fault==F_FIN);
        state=((test->fault==F_CANCEL && !rc)||unsupported)?MISS209:BAD209;
    }
    if(skip)state=SKIP209;
    unsigned hit=a.hits+b.injected;
    if(is_pause(test->fault))hit+=a.stalls;
    if(is_reverse(test->fault))hit+=a.reverse;
    if(!skip && state==OK209){
        if(test->fault && !hit)state=MISS209;
        if(test->fault==F_CANCEL && (!a.reverse || !a.stalls))state=MISS209;
        if(is_pause(test->fault) && (!a.stalls || !zero_hits || a.upmax!=window*UP209))state=MISS209;
        if(is_reverse(test->fault) && (!a.reverse || a.downmax!=RX209))state=MISS209;
        if(!rc && test->up==96000 && wall && (!select_time || wall<select_time)){
            select_time=wall;pick=window;
        }
    }
    if(zero_start){
        unsigned span=US((uint32_t)(TICK()-zero_start));
        zero_peak=MAX(zero_peak,span);zero_us+=span;
    }
    unsigned cleanup=nowms();
    if(broken){
        SAY("FAULT","g=%u rc=%d grant=%u free=%u park=%u restore=%u",gen,rc,hw.grants,hw.releases,parks,restores);
        return rc?rc:-EIO;
    }
    if(rc || !a.done || skip)CHECK(invoke(X_CANCEL,0,0,0));
    while(!a.done){
        if(nowms()-cleanup>2000)return -ETIMEDOUT;
        k_msleep(5);CHECK(invoke(X_POLL,0,0,0));
    }
    p208_wipe();
    if(p208_arena_clean() || hw.unsafe || hw.error || hw.grants!=hw.releases ||
       entropy_failed || memory[0].failed || memory[1].failed || (hw.mask&rxmask) || parks!=restores)state=BAD209;
    if(!b.started && !skip && !rc)state=BAD209;
    if(!skip && !rc && tls209(test) && (!hw.mask || !hw.grants || !parks || hw.grants!=2*hw.calls))state=BAD209;
    SAY("ACCOUNT","g=%u downcrc=%u ca=%u pa=%u timeout=%u txwait=%u",gen,b.downcrc,
        memory[0].largest,memory[1].largest,hw.timeouts,b.waits);
    SAY("STAT","g=%u low=%u high=%u zero=%u zeroUs=%u peak=%u direct=%u reject=%u",
        gen,minhz,maxhz,zero_hits,zero_us,zero_peak,direct_start,tls209(test)?auth_reject:0);
    SAY("FLOW","g=%u take=%u sent=%u recv=%u down=%u crc=%u hit=%u stalls=%u reverse=%u",
        gen,a.taken,a.sent,a.verified,b.delivered,a.crc,hit,a.stalls,a.reverse);
    SAY("TIME","g=%u own=%u sock=%u proof=%u open=%u close=%u totalms=%u hz=%u",
        gen,b.accepted,b.proof,wall,US(perf.open),US(perf.close),nowms()-started,soc_freq_get_cpu_freq());
    SAY("SPI","g=%u bus=%u batch=%u pairs=%u dma=%u ready=%u pack=%u ctrl=%u mask=%u",
        gen,b.bus,b.batches,b.ctrl,US(b.spi),(unsigned)b.wait,US(b.pack),US(b.control),p209_spi_mask());
    SAY("WAIT","g=%u zero=%u credit=%u gap=%u p50=%u p95=%u max=%u cleanup=%u",
        gen,b.zero,US(b.credit),b.peakgap,quantile(50),quantile(95),b.waitpeak,nowms()-cleanup);
    k_msleep(3);
    SAY("LEASE","g=%u park=%u restore=%u rx=%u tx=%u err=%d",gen,parks,restores,rxmask,txmask,hw.error);
    SAY("PRODUCE","g=%u writes=%u writeUs=%u firstUs=%u",gen,perf.io_calls,US(perf.write),US(perf.first));
    SAY("TLS","g=%u plain=%u cipher=%u records=%u aes=%u bulk=%u lock=%u mask=%u grant=%u free=%u",
        gen,perf.bytes,perf.wire,perf.records,perf.body_calls,perf.body_bulk,US(hw.lock),hw.mask,hw.grants,hw.releases);
    SAY("MEM","g=%u cp=%u pp=%u cf=%u pf=%u worker=%u shell=%u",gen,memory[0].peak,memory[1].peak,
        memory[0].min_free,memory[1].min_free,spare209(k_current_get()),spare209(console));
    CHECK(invoke(X_CLOSE,0,0,state));
    if(!a.done || (a.error && state!=BAD209))return -EIO;
    SAY("RESULT","g=%u state=%u rc=%d",gen,state,rc);
    k_msleep(6);
    if(state==BAD209)return rc?rc:-EBADMSG;
    if(state==SKIP209)skipped++;
    else if(state==MISS209)missed++;
    else passed++;
    return 0;
}
static int suite(void)
{
    CHECK(boot());
    id=seq=gen=0;
    CHECK(invoke(X_CAP,480,10,CAP209));
    if(a.error || a.bits!=CAP209 || a.credit!=9600 || a.rxn || !p209_spi_mask())return -EPROTO;
    SAY("BEGIN","count=%u remote=%u generation=%u",total,!!port,a.stamp);
    for(id=1;id<=total;id++){
        test=plan+id-1;
        if(atomic_get(&stop))return -ECANCELED;
        int rc=one();
        if(rc){case_error=rc;first=id;return rc;}
    }
    return 0;
}
static void worker209(void *x,void *y,void *z)
{
    for(;;){
        k_sem_take(&job,K_FOREVER);
        base=nowms();passed=missed=skipped=first=id=gen=seq=broken=case_error=select_time=loop_ok=0;
        auth_reject=0;pick=2;total=port?CASE_COUNT:LOCAL_COUNT;
        int rc=sys_wake_lock(FULL_WAKE_LOCK);
        bool awake=!rc,high=false;
        if(!rc){rc=dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L25");high=!rc;}
        if(!rc)rc=p208_seed(NULL,(uint8_t *)&run,4);
        run|=1;
        for(unsigned i=0;i<sizeof product;i++)product[i]=(uint8_t)i;
        if(!rc)rc=suite();
        if(rc && id && id<=total && opened && paired && !broken && a.id==id && a.run==run && a.op!=X_CLOSE){
            unsigned t=nowms();
            if(!invoke(X_CANCEL,0,0,0)){
                while(!a.done && nowms()-t<1900){k_msleep(10);if(invoke(X_POLL,0,0,0))break;}
                if(a.done && !broken)(void)invoke(X_CLOSE,0,0,BAD209);
            }
        }
        if(opened && paired && !broken && a.run==run){
            id=gen=seq=0;
            if((invoke(X_END,passed,missed,rc==-ECANCELED?4:rc?BAD209:missed||skipped>(unsigned)loop_ok?SKIP209:OK209) || a.error) && !rc)rc=-EIO;
        }
        if(opened && spi_acts_spi2_circular_close(spi))rc=-EIO;
        if(configured && swap_ready_end(broken?-EIO:0))rc=-EIO;
        if(high && dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L25"))rc=-EIO;
        if(awake && sys_wake_unlock(FULL_WAKE_LOCK))rc=-EIO;
        for(unsigned i=0;i<sizeof product;i++)if(product[i]!=(uint8_t)i)rc=-EFAULT;
        if(rc && rc!=-ECANCELED)fatal=1;
        last_error=rc;ip=port=opened=configured=id=0;
        SAY("END","state=%u pass=%u skip=%u miss=%u first=%u rc=%d ms=%u",rc?BAD209:missed||skipped>(unsigned)loop_ok?SKIP209:OK209,passed,skipped,missed,first,rc,nowms()-base);
        SAY("IDLE","fatal=%d",fatal);
        atomic_clear(&active);
    }
}
K_THREAD_DEFINE(p209_worker,8192,worker209,NULL,NULL,NULL,10,0,0);
static int p209_command(const struct shell *sh,size_t argc,char **argv)
{
    if(argc==2 && !strcmp(argv[1],"stop")){atomic_set(&stop,1);return 0;}
    if(argc==2 && !strcmp(argv[1],"status")){
        printk("L25 active=%d run=%u case=%u pass=%u rc=%d fatal=%d\n",atomic_get(&active),run,id,passed,last_error,fatal);
        return 0;
    }
    unsigned addr=0,p=0;
    if(argc==4 && !strcmp(argv[1],"approved")){
        char *end;
        addr=strtoul(argv[2],&end,16);
        if(strlen(argv[2])!=8 || *end || !(addr>>24) || (addr>>24)>=224 || (addr>>24)==127)return -EINVAL;
        p=strtoul(argv[3],&end,10);
        if(*end || p<1024 || p>65535)return -EINVAL;
    }else if(argc!=2 || strcmp(argv[1],"all"))return -EINVAL;
    if(!atomic_get(&ready)||fatal||!atomic_cas(&active,0,1))return -EBUSY;
    console=k_current_get();ip=addr;port=p;atomic_clear(&stop);k_sem_give(&job);return 0;
}
SHELL_STATIC_SUBCMD_SET_CREATE(diag_cmds,
    SHELL_CMD_ARG(p4tcpbench,NULL,"all | status | stop",p209_command,2,2),
    SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(app,&diag_cmds,"L25",NULL);
void p209_boot(void){printk("P4V209 BOOT A" ID209);}
void p208_ready(void){atomic_set(&ready,1);printk("P4V209 READY A" ID209);}
