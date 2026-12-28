/* Include only in the V7 P4_V214 branch after packed DMA primitives. */
#include "wire.h"
#define TRY214(expr) do {int rc_=(expr);if(rc_)return rc_;}while(0)
#define ID214 " pair=" PAIR_TEXT " build=" UID " v=214 plan=1 !\r\n"
#define ULOG(tag,fmt,...) um_uart_print("P4V214 " tag " U r=%u i=%u " fmt " !\r\n",ur,ui,__VA_ARGS__)
#define NOW214() ((uint32_t)OSAGetTicks())
static uint8_t *ss209;
static unsigned ur,ui,boot214,served214,paired214,ending214;
static Request prior214;
static Answer reply214;
#include "../p4_v212/stream212.h"

struct echo214 {
    struct s212 stream;
    unsigned pending, closed;
    uint8_t fifo[360], block[LIMIT214];
};
static struct echo214 *echo;
static struct {
    unsigned gen,start,arms,turn,crc,downcrc,ack,wakes,fallback,pairs,pages;
    uint64_t control,resume,wait;
} job214;
static void drop214(void){
    if(echo){
        memset(echo,0,sizeof *echo);
        free(echo);
        echo=NULL;
    }
}
static int out214(void *ctx,const uint8_t *src,uint32_t n){
    if(echo->pending)return S212_AGAIN;
    n=small214(n,sizeof echo->fifo);
    memcpy(echo->fifo,src,n);
    echo->pending=n;
    return (int)n;
}
static int in214(void *ctx,uint8_t *dst,uint32_t n){
    if(!echo->pending)return S212_AGAIN;
    n=small214(n,echo->pending);
    memcpy(dst,echo->fifo,n);
    echo->pending-=n;
    memmove(echo->fifo,echo->fifo+n,echo->pending);
    return (int)n;
}
static int close214(void *ctx){echo->closed++;return 0;}
static uint32_t ms214(void *ctx){return NOW214()*5u;}
static const struct s212_io callbacks214={NULL,out214,in214,close214,ms214};
#define J job214
/* Use ThreadX's actual stack range, which may exclude alignment bytes. */
static unsigned spare214(OSTaskRef task,unsigned capacity){
    OSA_TASK info={0};
    if(OSAGetTaskInfo(task,&info)!=OS_SUCCESS)return 0;
    unsigned low=info.task_stack_start,size=info.task_stack_size,sp=info.task_stack_ptr;
    if(task==spi_link_task)__asm__ volatile("mov %0, sp":"=r"(sp));
    if(!low || !size || size>capacity || ((low|sp|size)&3) ||
       low>UINT32_MAX-size || info.task_stack_end!=low+size-1 ||
       sp<low || sp>low+size || info.task_stack_def_val!=0xefefefef)return 0;
    unsigned n=0;
    while(n<sp-low && *(const volatile unsigned *)(uintptr_t)(low+n)==info.task_stack_def_val)n+=4;
    return n;
}
static int boundary214(unsigned next)
{
    LC_TRACE a, b;
    lc_snapshot(&a);
    int ret = lc_fault_mode(&a, P4_PACK_TOP, P4_PACK_FIFO);
    if(ret)
        return ret;
    __asm__ volatile("dsb" ::: "memory");
    lc_snapshot(&b);
    ret = lc_fault_mode(&b, P4_PACK_TOP, P4_PACK_FIFO);
    if(ret)
        return ret;

    /* 用两次快照判断描述符、地址、余量和 SSP 状态都稳定。packed 模式还检查 4 字节对齐和半样本残留。 */
    const unsigned int tx_remaining = a.dma.tx_cmd & LD_LEN;
    if(a.rx_next != (uintptr_t)&lc_rx_desc[(next+1)%10] || a.rx_next != b.rx_next ||
       a.dma.rx_cmd != lc_rx_desc[next].command || a.dma.rx_cmd != b.dma.rx_cmd ||
       a.dma.rx_src != LD_SSP_DATA || a.dma.rx_src != b.dma.rx_src ||
       a.dma.rx_dst != (uintptr_t)p4_packed_rx[next].data || a.dma.rx_dst != b.dma.rx_dst ||
       a.tx_next != (uintptr_t)&p4_packed_tx_desc || a.tx_next != b.tx_next ||
       a.dma.tx_cmd != b.dma.tx_cmd || (a.dma.tx_cmd & ~LD_LEN) != (p4_packed_tx_desc.command & ~LD_LEN) ||
       a.dma.tx_src != p4_packed_tx_desc.source + P4_PACK_BYTES - tx_remaining || a.dma.tx_src != b.dma.tx_src ||
       a.dma.tx_dst != LD_SSP_DATA || a.dma.tx_dst != b.dma.tx_dst ||
       tx_remaining >= P4_PACK_BYTES || tx_remaining < P4_PACK_BYTES - P4_PACK_FIFO_BYTES || (tx_remaining & 3u) ||
       a.dma.status != b.dma.status || (a.dma.status & (LINK_BUSY | LINK_RX_READY | LINK_RX_ODD)) ||
       !((a.dma.status & LINK_TX_LEVEL) || !(a.dma.status & LD_TNF)))
        return -231;
    if(ld_alias_conflict())
        return -203;
    return 0;
}


/* A full turn ends at RX0. With one pending SEAL only RX9 may be next.
 * The same two snapshots, TX prefetch, guard, map and fault checks apply. */
static int receive214(unsigned next,unsigned stamp){
    unsigned start=NOW214();
    P4_PACK_SLOT *tail=&p4_packed_rx[next?8:9];
    do {
        int rc=boundary214(next);
        if(rc && rc!=-231)return rc;
        if(!rc){
            ld_cache_invalidate(tail,sizeof *tail);
            if(p4_pack_wire_word(tail->data,SFILE10_SEQUENCE)==stamp){
                rc=boundary214(next);
                if(!rc)return 0;
                if(rc!=-231)return rc;
            }
        }
    }while(NOW214()-start<300);
    return -216;
}
static __attribute__((noinline)) int grant214(unsigned next,unsigned stamp){
    if(NOW214()-J.start>=42000u)return -216;
    unsigned t=lc_profile_now();
    TRY214(ld_ready_publish());
    TRY214(receive214(next,stamp));
    J.wait+=(uint32_t)(lc_profile_now()-t);
    return 0;
}

/* One complete, validated FILE10 window is admitted before any echo. */
static int arm214(Request *q,Answer *a,uint8_t *tx){
    struct s212 *s=&echo->stream;
    if(!q->len || q->len>LIMIT214 || q->off!=J.ack || q->off>MAX214-q->len ||
       q->off!=s->status.taken || echo->pending)return -61;
    memset(tx,0,512);
    sfile_put32(tx+16,PAIR_ID^q->seq^q->gen);
    make214(tx,SFILE_SLAVE,X_TOKEN,J.gen,q->seq,ui,4);
    TRY214(p4_file10_prepare_ring(tx));
    unsigned stamp=stamp214(++J.turn,0);
    TRY214(grant214(0,stamp));
    for(unsigned k=0;k<10;k++){
        P4_PACK_SLOT *slot=&p4_packed_rx[k];
        ld_cache_invalidate(slot,sizeof *slot);
        if(!p4_pack_guards(slot,0x5a))return -209;
        uint8_t *p=p4_file10_tail;
        p4_unpack4(p,slot->data);
        unsigned at=small214(q->len,k*480),n=small214(480,q->len-at);
        if(!sfile10_envelope_valid(p,stamp,k) || p[504]!=10 ||
           !frame214(p,SFILE_MASTER,X_DATA,J.gen,q->off+at,ui,n))return -217;
        memcpy(echo->block+at,p+16,n);
        a->bits|=1u<<k;
    }
    TRY214(boundary214(0));
    TRY214(s212_push(s,s->status.gen,q->off,echo->block,q->len));
    J.crc=~sl_crc32_bytes(~J.crc,echo->block,q->len);
    J.arms++;
    return 0;
}
static int handle214(Request *q,Answer *a,uint8_t *tx){
    if(!q->run || q->pair!=PAIR_ID || q->version!=PROTO)return -65;
    if(q->op==X_CAP){
        if(paired214 || q->id || q->gen || q->seq!=1 || q->code!=CAP214 ||
           q->off!=480 || q->len!=10 || q->mode || q->ack)return -66;
        paired214=1;ur=q->run;a->bits=CAP214;a->stamp=boot214;a->credit=LIMIT214;
        ULOG("BEGIN","count=%u generation=%u",CASE_COUNT,boot214);
        return 0;
    }
    if(!paired214 || q->run!=ur || q->code)return -67;
    if(q->op==X_END){
        if(ui || echo || q->id || q->gen || q->seq!=1 || q->mode || q->len || q->ack ||
           served214!=CASE_COUNT || q->off!=served214)return -68;
        ending214=1;
        return 0;
    }
    if(q->mode!=10 || (q->op!=X_ARM && (q->len || q->off)))return -60;
    if(q->op==X_OPEN){
        if(ui || echo || q->id!=served214+1 || q->id>CASE_COUNT || q->ack ||
           q->seq!=1 || q->gen!=gen214(ur,q->id))return -60;
        memset(&J,0,sizeof J);
        ui=q->id;J.gen=q->gen;J.start=NOW214();
        J.wakes=ld_wake_waits;J.fallback=ld_wake_fallbacks;
        ULOG("CASE","g=%u mode=10",J.gen);
        echo=malloc(sizeof *echo);
        if(!echo)return -12;
        memset(echo,0,sizeof *echo);
        echo->stream.status.gen=ui-1;
        TRY214(s212_open(&echo->stream,&callbacks214));
    }
    if(!ui || ui!=q->id || q->gen!=J.gen || !echo)return -60;
    struct s212 *s=&echo->stream;
    struct s212_status *v=&s->status;
    if(q->ack!=s->shown || v->gen!=ui)return -70;
    TRY214(s212_ack(s,ui,q->ack));
    J.ack=q->ack;
    if(q->op==X_ARM)TRY214(arm214(q,a,tx));
    else if(q->op!=X_OPEN && q->op!=X_CLOSE && q->op!=X_POLL)return -71;
    a->taken=v->taken;a->crc=J.crc;a->rx=J.ack;
    if(q->op==X_CLOSE){
        if(!J.arms || echo->pending || J.ack!=v->taken || J.crc!=J.downcrc)return -72;
        TRY214(s212_close(s,ui,0));
        if(echo->closed!=1 || v->active || v->error)return -73;
        a->done=1;a->verified=J.ack;
        drop214();
        unsigned spare=spare214(spi_link_task,8192),low=um_get_min_memory_free_size();
        ULOG("FLOW","g=%u take=%u crc=%u down=%u dc=%u",J.gen,a->taken,J.crc,J.ack,J.downcrc);
        ULOG("BUS","g=%u arms=%u pages=%u pairs=%u wake=%u fallback=%u",J.gen,J.arms,J.pages,J.pairs,
             ld_wake_waits-J.wakes,ld_wake_fallbacks-J.fallback);
        ULOG("MEM","g=%u heap=%u low=%u ss=%u alloc=%u live=%u",J.gen,um_get_memory_free_size(),low,
             spare,(unsigned)sizeof *echo,(unsigned)(echo!=NULL));
        if(spare<1024 || low<8192)return -77;
        ULOG("RESULT","g=%u rc=0 ticks=%u",J.gen,NOW214()-J.start);
        served214=ui;ui=0;
        return 0;
    }
    unsigned n=small214(PAGE214,v->taken-J.ack);
    if(q->op==X_POLL && !n)return -74;
    for(unsigned j=0;v->got-J.ack<n && j<4;j++)TRY214(s212_pump(s,ui));
    if(s212_peek(s,ui,a->bytes,PAGE214)!=(int)n)return -75;
    a->rxn=n;a->verified=v->sent;a->credit=v->taken==J.ack?LIMIT214:0;
    if(n){
        J.pages++;
        J.downcrc=~sl_crc32_bytes(~J.downcrc,a->bytes,n);
    }
    return 0;
}
static uint32_t prior_tick214;
static __attribute__((noinline)) int pair214(void){
    prior_tick214=NOW214();
    unsigned t=lc_profile_now();
    TRY214(lc_stable_boundary(lc_slot^1u));
    if(ld_alias_conflict())return -203;
    for(unsigned i=0;i<2;i++){
        lc_rx_refresh(lc_rx(i));
        if(!lc_guards(i))return -209;
    }
    uint8_t *p=lc_rx_bytes(lc_rx(lc_slot)),*tx=lc_tx_bytes(lc_tx(lc_slot^1u));
    Request q;
    memcpy(&q,p+16,sizeof q);
    if(memcmp(p,lc_rx_bytes(lc_rx(lc_slot^1u)),512) ||
       !frame214(p,SFILE_MASTER,q.op,q.gen,q.seq,q.id,sizeof q))return -72;
    if(q.op==X_FETCH){
        Request fetch=prior214;
        fetch.op=X_FETCH;
        if(!paired214 || memcmp(&fetch,&q,sizeof q))return -75;
        if(ending214){
            ld_wake_stop();
            TRY214(lc_stop());
            TRY214(ld_release());
            ULOG("END","pass=%u rc=%d",served214,reply214.error);
            ULOG("IDLE","fatal=%u stop=0",!!reply214.error);
            return 1;
        }
    }else{
        if(q.op!=X_CAP && q.op!=X_END && q.seq!=(q.op==X_OPEN?1:prior214.seq+1))return -74;
        memset(&reply214,0,sizeof reply214);
        reply214.pair=PAIR_ID;reply214.version=PROTO;reply214.run=q.run;reply214.gen=q.gen;
        reply214.id=q.id;reply214.op=q.op;reply214.seq=q.seq;
        TRY214(handle214(&q,&reply214,tx));
        prior214=q;
    }
    if(ui)J.pairs++;
    memset(tx,0,512);memcpy(tx+16,&reply214,sizeof reply214);
    make214(tx,SFILE_SLAVE,X_REPLY,q.gen,q.seq,q.id,sizeof reply214);
    lc_tx_publish(lc_tx(lc_slot^1u),false);
    if(q.op==X_ARM){
        t=lc_profile_now();
        TRY214(p4_file10_resume_pair());
        J.resume+=(uint32_t)(lc_profile_now()-t);
        return 0;
    }
    lc_pair_clear();
    TRY214(lc_stable_boundary(lc_slot^1u));
    if(ui)J.control+=(uint32_t)(lc_profile_now()-t);
    return ld_ready_publish();
}
static int bench214(void *stack){
    LC_TRACE trace;
    if(!stack)return -12;
    boot214=NOW214()|1;
    um_uart_print("P4V214 BOOT U" ID214);
    um_uart_print("P4V214 RESOURCE U heap=%u low=%u rx=%u tx=%u tasks=1 !\r\n",
        um_get_memory_free_size(),um_get_min_memory_free_size(),LD_RX_CH,LD_TX_CH);
    um_uart_print("SPI DMA READY L30 SSP2 RX30 TX29\r\n");
    um_uart_print("SPI BOOT SYNC V2 ready L30\r\n");
    um_uart_print("P4V214 READY U" ID214);
    for(;;){
        int rc=lc_pair_mode?lc_pair_poll(&trace):lc_poll(&trace);
        if(rc==1){
            if(!lc_boot_stage){TRY214(lc_boot_beacon());OSATaskSleep(1);}
            else {
                if(lc_boot_stage<3 && NOW214()-lc_boot_progress>400)return -240;
                if((ui && NOW214()-J.start>42000u) ||
                   (paired214 && NOW214()-prior_tick214>4000u))return -216;
                TRY214(ld_wake_wait());
            }
        }else if(rc)return rc;
        else if(lc_pair_mode){
            rc=pair214();
            if(rc==1){for(;;)OSATaskSleep(2000);}
            if(rc)return rc;
        }else {TRY214(lc_finish());}
    }
}
#undef J
