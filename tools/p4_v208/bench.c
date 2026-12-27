/* L24. One worker owns both TLS endpoints, one consumer owns queued records. */
#include "bench.h"
#include <soc.h>
#include <dvfs.h>
#include <sys_wakelock.h>
#include <shell/shell.h>
#include <string.h>
#undef CHECK
#include "heap.h"

BUILD_ASSERT(CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC==32000000);
extern size_t p208_newlib_break(void);
extern struct k_heap sys_mem_pool, _system_heap;
extern const k_tid_t p208_drain;
extern bool usb_mass_storage_enabled(void);

struct perf perf;
/* Restore the measured 9728-byte delta from excluding the product Shell. */
static volatile uint8_t reserve[9728];
static atomic_t active,stopping,ready;
static K_SEM_DEFINE(start_job,0,1);
static k_tid_t shell_tid;
static unsigned sid, seq, job_start, case_start, last, pause_at, pulse;
static unsigned initial, low, high, current, changes, skipped, first_error;
static unsigned fastest, best, limit_ms;
static int last_rc, fatal, nor, locked, request, slow[3], dynamic_slow[3];
static const char *const modes[]={"SW","HW16","BATCH"};
static const char *const tasks[]={"FUNC","NAME","TAG","STREAM","LOOP","SERIAL","PIPE","LIMIT",
                                 "REOPEN","PRE","KAT","WARM","G4","G16","READ"};
enum { PRE=REOPEN+1, KAT, WARM, G4, G16, NOR_READ };

int p208_check(void)
{
    uint32_t now=k_uptime_get_32();
    if (atomic_get(&stopping)) return -ECANCELED;
    if (now-case_start>limit_ms || now-job_start>1200000 || now-last>15000) return -ETIMEDOUT;
    last=now;
    unsigned hz=soc_freq_get_cpu_freq();
    if (hz!=current) { current=hz; changes++; }
    low=MIN(low,hz);
    high=MAX(high,hz);
    if (now-pause_at>=250) { k_sleep(K_MSEC(1)); pause_at=now; }
    if (now-pulse>=10000) {
        printk("P4V208 TICK s=%u i=%u ms=%u n=%u !\n",sid,seq,now-case_start,perf.bytes);
        pulse=now;
    }
    return hz?0:-EIO;
}

static void heap_usage(struct k_heap *h,unsigned *used,unsigned *peak)
{
    k_spinlock_key_t key=k_spin_lock(&h->lock);
    struct z_heap_stats *s=heap_get_stats(h->heap.heap);
    *used=s->used_chunks*CHUNK_UNIT;
    *peak=s->peak_chunks*CHUNK_UNIT;
    k_spin_unlock(&h->lock,key);
}

static unsigned spare(k_tid_t tid)
{
    size_t n;
    return k_thread_stack_space_get(tid,&n)?0:n;
}

#define LINE(tag,fmt,...) printk("P4V208 " tag " s=%u i=%u " fmt " !\n",sid,seq,__VA_ARGS__)

static int report(int rc,int skip,unsigned ms)
{
    unsigned su,sp,ku,kp;
    heap_usage(&sys_mem_pool,&su,&sp);
    heap_usage(&_system_heap,&ku,&kp);
    unsigned w=spare(k_current_get()),sh=spare(shell_tid),d=spare(p208_drain);
    if (!w || !sh || !d) { fatal=1; if (!rc) rc=-ENOMEM; }
    LINE("FREQ","hz=%u end=%u lo=%u hi=%u changes=%u ms=%u dvfs=%d",
         initial,current,low,high,changes,ms,request);
    LINE("MEM","cp=%u ca=%u cf=%u ce=%u cl=%u pp=%u pa=%u pf=%u pe=%u pl=%u",
         memory[0].peak,memory[0].largest,memory[0].min_free,memory[0].failed,memory[0].live,
         memory[1].peak,memory[1].largest,memory[1].min_free,memory[1].failed,memory[1].live);
    LINE("STACK","worker=%u shell=%u drainfree=%u sys=%u syspeak=%u kernel=%u kpeak=%u brk=%u",
         w,sh,d,su,sp,ku,kp,(unsigned)p208_newlib_break());
    LINE("DMA","calls=%u aes=%u single=%u bulk=%u tailcnt=%u last=%u grant=%u free=%u mask=%u",
         hw.calls,hw.bytes,hw.single,hw.bulk,hw.tail,hw.last,hw.grants,hw.releases,hw.mask);
    k_sleep(K_MSEC(5));
    LINE("SE","dmaus=%u lock=%u copy=%u timeout=%u err=%d unsafe=%d bodycalls=%u bulk1k=%u bodyaes=%u",
         US(hw.cycles),US(hw.lock),US(hw.copy),hw.timeouts,hw.error,hw.unsafe,
         perf.body_calls,perf.body_bulk,perf.body_bytes);
    LINE("TLS","full=%u resume=%u down=%u reject=%u closed=%u suite=%u short=%u want=%u reads=%u",
         perf.full,perf.resumed,perf.down,perf.rejected,perf.closed,perf.suite,
         perf.short_io,perf.wants,perf.reads);
    LINE("IO","blocks=%u tail=%u records=%u wire=%u bio=%u consumed=%u depth=%u waits=%u writes=%u",
         perf.blocks,perf.tail,perf.records,perf.wire,perf.bio,perf.consumed,perf.depth,perf.waits,perf.io_calls);
    LINE("TIME","open=%u resumeus=%u body=%u read=%u write=%u peer=%u close=%u",
         US(perf.open),US(perf.resumed_time),US(perf.body),US(perf.read),US(perf.write),US(perf.peer),US(perf.close));
    LINE("QUEUE","first=%u wait=%u drain=%u qcopy=%u peerbody=%u service=%u",
         US(perf.first),US(perf.wait),US(perf.drain),US(perf.copy),US(perf.body_peer),US(perf.service));
    if (rc && !first_error) first_error=seq;
    if (skip && !rc) skipped++;
    LINE("RESULT","n=%u us=%u valid=%u rc=%d reason=%d state=%s",
         perf.bytes,US(perf.elapsed),perf.valid,rc,skip,
         rc?(rc==-ECANCELED || rc==-ETIMEDOUT?"INCOMPLETE":"FAIL"):(skip?"SKIP":"PASS"));
    k_sleep(K_MSEC(8));
    return rc;
}

static int one(int task,int mode)
{
    if (fatal || hw.unsafe) return -EFAULT;
    int file=task==NOR_READ || (task>=SERIAL && task<=LIMIT);
    int skip=file?nor:0;
    if (!skip && slow[mode] && (task==G4 || task==G16 || task==STREAM)) skip=-ETIME;
    backend=mode;
    memset(&perf,0,sizeof perf);
    memset(&hw,0,sizeof hw);
    seq++;
    limit_ms=(task==KAT || task==WARM)?15000:90000;
    LINE("CASE","task=%s mode=%s policy=%s src=%s maxms=%u",
         tasks[task],modes[mode],locked?"HIGH":"AUTO",file?"NOR":task==PRE?"PROBE":"SYN",limit_ms);
    k_sleep(K_MSEC(3));
    initial=current=low=high=soc_freq_get_cpu_freq();
    changes=0;
    case_start=last=pulse=pause_at=k_uptime_get_32();
    uint32_t t=TICK();
    int rc=p208_arena_init();
    if (!rc) rc=p208_check();
    if (!rc && !skip) {
        switch (task) {
        case PRE:
            rc=p208_seed(NULL,source,32);
            if (!rc) {
                nor=p208_probe_file();
                if (nor==-ECANCELED || nor==-ETIMEDOUT) rc=nor;
                LINE("INPUT","usb=%d nor=%d tick=32000000 trng=1",usb_mass_storage_enabled(),nor);
            }
            break;
        case KAT: rc=p208_kat(); break;
        case WARM: rc=p208_gcm(CHUNK,16384); break;
        case G4: case G16: rc=p208_gcm(task==G4?CHUNK:16384,TOTAL); break;
        case NOR_READ: rc=p208_read_only(); break;
        default: rc=p208_session(task);
        }
    }
    if (!rc) rc=p208_check();
    perf.elapsed=(uint32_t)(TICK()-t);
    unsigned ms=k_uptime_get_32()-case_start;
    p208_wipe();
    if (p208_arena_clean() || hw.unsafe || hw.grants!=hw.releases ||
        entropy_failed || hw.error || memory[0].failed || memory[1].failed) {
        fatal=1;
        if (!rc) rc=-EFAULT;
    }
    if (!rc && !skip && task!=NOR_READ && task!=PRE) {
        if ((mode==SW && hw.calls) || (mode && (!hw.calls || hw.grants!=2*hw.calls)) ||
            (mode==HW16 && hw.single!=hw.calls) ||
            (mode==BATCH && (task==KAT || task==WARM || task==G4 || task==G16 ||
             task==FUNCTION) && !hw.bulk)) rc=-EPROTO;
        if (task>=STREAM && task<=LIMIT &&
            ((mode && perf.body_bytes!=3407264u) || (mode==HW16 && perf.body_calls!=212954u) ||
             (mode==BATCH && (perf.body_bulk!=3314 || perf.body_calls!=4144)))) rc=-EPROTO;
    }
    if (task==WARM && !rc) {
        unsigned estimate=(unsigned)(perf.elapsed*TOTAL/(16384ull*32000));
        LINE("EST","projected_ms=%u",estimate);
        slow[mode]=estimate>85000;
        if (!locked) dynamic_slow[mode]=slow[mode];
    }
    if (!rc && !skip && task==STREAM && locked && US(perf.body)<best) {
        fastest=mode;
        best=US(perf.body);
    }
    return report(rc,skip,ms);
}

static int group(int task)
{
    for (int i=0;i<3;i++) {
        int rc=one(task,i);
        if (rc) return rc;
    }
    return 0;
}

static int run_all(void)
{
    int rc;
#define RUN(x) do { rc=(x); if (rc) return rc; } while (0)
    RUN(one(PRE,SW));
    RUN(group(KAT));
    RUN(group(WARM));
    request=dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L24");
    locked=1;
    RUN(group(WARM));
    RUN(group(G4));
    RUN(group(G16));
    for (int i=0;i<3;i++) {
        RUN(one(FUNCTION,i));
        RUN(one(NAME_FAIL,i));
        RUN(one(TAG_FAIL,i));
    }
    RUN(group(STREAM));
    if (best==UINT_MAX) return -ETIME;
    int pick=fastest;
    RUN(one(LOOP,pick));
    RUN(one(NOR_READ,SW));
    RUN(one(SERIAL,pick));
    RUN(one(PIPE,pick));
    RUN(one(LIMIT,pick));
    for (int i=0;i<3;i++) RUN(one(REOPEN,pick));
    RUN(one(STREAM,pick));
    RUN(one(PIPE,pick));
    rc=request?0:dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L24");
    locked=request=0;
    if (rc) return rc;
    memcpy(slow,dynamic_slow,sizeof slow);
    RUN(group(STREAM));
    RUN(one(PIPE,pick));
    return 0;
}

static const char *state(void)
{
    if (last_rc==-ECANCELED || last_rc==-ETIMEDOUT) return "INCOMPLETE";
    return last_rc?"FAIL":skipped?"PARTIAL":"PASS";
}

static void worker(void *a,void *b,void *c)
{
    for (;;) {
        k_sem_take(&start_job,K_FOREVER);
        job_start=k_uptime_get_32();
        sid++;
        seq=skipped=first_error=fastest=locked=request=nor=0;
        best=UINT_MAX;
        memset(slow,0,sizeof slow);
        int rc=sys_wake_lock(FULL_WAKE_LOCK);
        printk("P4V208 BEGIN s=%u v=2.0.8 round=L24 n=%u !\n",sid,TOTAL);
        if (!rc) {
            for (unsigned i=0;i<sizeof reserve;i++) reserve[i]=(uint8_t)(i^0xab);
            rc=run_all();
            if (locked && !request && dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE,"L24")) fatal=1;
            for (unsigned i=0;i<sizeof reserve;i++)
                if (reserve[i]!=(uint8_t)(i^0xab)) fatal=1;
            if (sys_wake_unlock(FULL_WAKE_LOCK)) fatal=1;
        }
        if (rc && rc!=-ECANCELED) fatal=1;
        last_rc=rc?rc:fatal?-EFAULT:0;
        if (last_rc && !first_error) first_error=seq;
        printk("P4V208 END s=%u count=%u state=%s rc=%d first=%u skip=%u fatal=%d best=%s ms=%u !\n",
               sid,seq,state(),last_rc,first_error,skipped,fatal,modes[fastest],k_uptime_get_32()-job_start);
        atomic_clear(&active);
    }
}
K_THREAD_DEFINE(p208_worker,8192,worker,NULL,NULL,NULL,10,0,0);

static int p208_command(const struct shell *s,size_t argc,char **argv)
{
    if (argc!=2) return -EINVAL;
    if (!strcmp(argv[1],"status")) {
        printk("L24 s=%u active=%d i=%u state=%s rc=%d first=%u skip=%u best=%s\n",
               sid,atomic_get(&active),seq,atomic_get(&active)?"RUNNING":sid?state():"IDLE",
               last_rc,first_error,skipped,modes[fastest]);
        return 0;
    }
    if (!strcmp(argv[1],"stop")) { atomic_set(&stopping,1); return 0; }
    if (strcmp(argv[1],"all")) return -EINVAL;
    if (!atomic_get(&ready) || fatal || !atomic_cas(&active,0,1)) {
        printk("L24 refused active=%d fatal=%d\n",atomic_get(&active),fatal);
        return -EBUSY;
    }
    shell_tid=k_current_get();
    atomic_clear(&stopping);
    k_sem_give(&start_job);
    return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(diag_cmds,
    SHELL_CMD_ARG(p4tlsbench,NULL,"all | status | stop",p208_command,2,0),
    SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(app,&diag_cmds,"L24",NULL);
void p208_ready(void)
{
    atomic_set(&ready,1);
    printk("P4V208 READY L24\n");
}
