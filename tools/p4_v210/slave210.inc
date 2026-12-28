/* Include only in the V7 P4_V210 branch after packed DMA primitives. */
#include "wire.h"
#define TRY210(expr) do {int rc_=(expr);if(rc_)return rc_;}while(0)
#define ID210 " pair=" PAIR_TEXT " build=" UID " v=210 plan=1 !\r\n"
#define ULOG(tag,fmt,...) um_uart_print("P4V210 " tag " U r=%u i=%u " fmt " !\r\n",ur,ui,__VA_ARGS__)
#define NOW210() ((uint32_t)OSAGetTicks())
static uint8_t *ss209;
static unsigned ur,ui,boot210,served210,paired210,ending210;
static Request prior210;
static Answer reply210;
static struct {
    const struct test210 *c;
    uint8_t *buf;
    unsigned gen,mode,start,taken,crc,ack,downcrc,lastoff,lastlen,lastlen_crc,hits,cancel;
    unsigned arms,batches,seals,pairs,retries,turn,wakes,fallback;
    uint64_t prepare,resume,wait,unpack,check,copy,consume,control,publish;
} job210;
#define J job210
/* Use ThreadX's actual stack range, which may exclude alignment bytes. */
static unsigned spare210(OSTaskRef task,unsigned capacity){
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
static int boundary210(unsigned next)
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
static int receive210(unsigned next,unsigned stamp){
    unsigned start=NOW210();
    P4_PACK_SLOT *tail=&p4_packed_rx[next?8:9];
    do {
        int rc=boundary210(next);
        if(rc && rc!=-231)return rc;
        if(!rc){
            ld_cache_invalidate(tail,sizeof *tail);
            if(p4_pack_wire_word(tail->data,SFILE10_SEQUENCE)==stamp){
                rc=boundary210(next);
                if(!rc)return 0;
                if(rc!=-231)return rc;
            }
        }
    }while(NOW210()-start<300);
    return -216;
}
static int grant210(unsigned next,unsigned stamp){
    if(NOW210()-J.start>=J.c->seconds*200u)return -216;
    unsigned t=lc_profile_now();
    TRY210(ld_ready_publish());
    TRY210(receive210(next,stamp));
    J.wait+=(uint32_t)(lc_profile_now()-t);
    return 0;
}
static int seal210(Request *q,const Receipt *r){
    /* DMA is idle, its prefetch confined to the first 128 physical bytes.
     * Write just two whole cache lines beyond the immutable token. */
    _Static_assert(ACK_AT*2>=P4_PACK_FIFO_BYTES && (ACK_AT*2)%64==0,"prefetch");
    uint8_t *wire=p4_file10_tail,*dst=p4_packed_tx.data+2*ACK_AT;
    unsigned t=lc_profile_now();
    TRY210(boundary210(9));
    ld_cache_invalidate(&p4_packed_tx,sizeof p4_packed_tx);
    if(!p4_pack_guards(&p4_packed_tx,0xa5))return -209;
    memcpy(wire,r,sizeof *r);
    sfile_put16(wire+sizeof *r,swap_crc(wire,sizeof *r));
    for(unsigned i=0;i<sizeof *r+2;i++)dst[2*i]=wire[i];
    ld_cache_clean(dst,128);
    __asm__ volatile("dsb" ::: "memory");
    TRY210(boundary210(9));
    J.publish+=(uint32_t)(lc_profile_now()-t);
    TRY210(grant210(0,stamp210(J.turn,0)+0x40000000u));
    P4_PACK_SLOT *s=&p4_packed_rx[9];
    ld_cache_invalidate(s,sizeof *s);
    if(!p4_pack_guards(s,0x5a))return -209;
    p4_unpack4(wire,s->data);
    if(!sfile10_envelope_valid(wire,stamp210(J.turn,0)+0x40000000u,9) ||
       !frame210(wire,SFILE_MASTER,X_SEAL,J.gen,J.turn,ui,8) ||
       sfile_u32(wire+16)!=q->seq || sfile_u32(wire+20)>1)return -75;
    J.cancel=sfile_u32(wire+20);
    J.seals++;
    return boundary210(0);
}
static SPI_LINK_DMA_CODE int collect210(unsigned slot,unsigned k,unsigned stamp,Receipt *r,unsigned *crc){
    unsigned t=lc_profile_now();
    P4_PACK_SLOT *s=&p4_packed_rx[slot];
    ld_cache_invalidate(s,sizeof *s);
    if(!p4_pack_guards(s,0x5a))return -209;
    uint8_t *frame=p4_file10_tail;
    p4_unpack4(frame,s->data);
    unsigned pos=small210(r->len,k*480),n=small210(480,r->len-pos);
    J.unpack+=(uint32_t)(lc_profile_now()-t);
    t=lc_profile_now();
    if(!sfile10_envelope_valid(frame,stamp,slot) || frame[504]!=10)return -217;
    if(!frame210(frame,SFILE_MASTER,X_DATA,J.gen,r->off+pos,ui,n)){
        r->error=-31;
    }else{
        r->bits|=1u<<k;
        if(J.mode!=REF){
            if(!J.c->tls && !match210(frame+16,n,r->off+pos,seed210(J.c)))return -55;
            *crc=sl_crc32_bytes(*crc,frame+16,n);
        }
    }
    J.check+=(uint32_t)(lc_profile_now()-t);
    if(J.mode==REF && !r->error){
        t=lc_profile_now();
        memcpy(J.buf+pos,frame+16,n);
        J.copy+=(uint32_t)(lc_profile_now()-t);
    }
    return 0;
}
static int arm210(Request *q,Answer *a,uint8_t *tx){
    unsigned ref=J.mode==REF,duplicate=ref && J.lastlen && q->off==J.lastoff && q->len==J.lastlen;
    if(!q->len || q->off>J.c->up || q->len>J.c->up-q->off || J.cancel ||
       (!duplicate && q->off!=J.taken) || (ref && q->len>9600) ||
       (!ref && (q->off || q->len!=J.c->up)))return -61;
    unsigned t=lc_profile_now();
    memset(tx,0,512);
    sfile_put32(tx+16,PAIR_ID^q->seq^q->gen);
    make210(tx,SFILE_SLAVE,X_TOKEN,J.gen,q->seq,ui,4);
    TRY210(p4_file10_prepare_ring(tx));
    J.arms++;J.prepare+=(uint32_t)(lc_profile_now()-t);
    unsigned retries=0;
    do {
        unsigned off=ref?q->off:J.taken,len=ref?q->len:small210(J.mode*480,J.c->up-off);
        unsigned slots=slots210(J.mode,len),crc=~J.crc;
        Receipt r={PAIR_ID,ur,J.gen,ui,q->seq,++J.turn,off,len,J.taken,0,J.crc,0};
        for(unsigned base=0;base<slots;base+=10){
            unsigned count=small210(10,slots-base),stamp=stamp210(J.turn,base/10);
            TRY210(grant210(count==9?9:0,stamp));
            for(unsigned i=0;i<count;i++)TRY210(collect210(i,i+base,stamp,&r,&crc));
            TRY210(boundary210(count==9?9:0));
            J.batches++;
        }
        if(!r.error && r.bits!=mask210(slots))return -218;
        t=lc_profile_now();
        if(!r.error && ref){
            if(duplicate){
                if(~sl_crc32_bytes(~0u,J.buf,len)!=J.lastlen_crc)r.error=-32;
                J.hits++;
            }else{
                if(!J.c->tls && !match210(J.buf,len,off,seed210(J.c)))return -55;
                J.lastlen_crc=~sl_crc32_bytes(~0u,J.buf,len);
                crc=sl_crc32_bytes(crc,J.buf,len);
            }
        }
        if(!r.error && !duplicate){
            J.lastoff=off;J.lastlen=len;
            r.taken=J.taken=off+len;r.crc=J.crc=~crc;
        }
        J.consume+=(uint32_t)(lc_profile_now()-t);
        if(r.error==-31){J.hits++;J.retries++;if(++retries>=4)return -218;}
        else retries=0;
        a->bits=r.bits;a->error=r.error;
        if(!ref)TRY210(seal210(q,&r));
    }while(!ref && !J.cancel && J.taken<J.c->up);
    return 0;
}

static int finish210(Request *q,Answer *a){
    unsigned cancel=J.c->fault==F_CANCEL;
    unsigned good=!q->code && (cancel?(J.cancel && J.taken==9600):
        (!J.cancel && J.taken==J.c->up && J.ack==J.c->down));
    if(J.buf){free(J.buf);J.buf=NULL;}
    ULOG("FLOW","g=%u take=%u crc=%u down=%u dc=%u hits=%u",J.gen,J.taken,J.crc,J.ack,J.downcrc,J.hits);
    ULOG("BUS","g=%u arms=%u batch=%u seal=%u retry=%u pairs=%u",J.gen,J.arms,J.batches,J.seals,J.retries,J.pairs);
    ULOG("RING","g=%u hz=%u arm=%llu resume=%llu wait=%llu",J.gen,lc_profile_rate_hz?lc_profile_rate_hz:200u,J.prepare,J.resume,J.wait);
    ULOG("WORK","g=%u unpack=%llu check=%llu copy=%llu consume=%llu",J.gen,J.unpack,J.check,J.copy,J.consume);
    ULOG("CTRL","g=%u ctrl=%llu pub=%llu wake=%u fallback=%u",J.gen,J.control,J.publish,ld_wake_waits-J.wakes,ld_wake_fallbacks-J.fallback);
    ULOG("MEM","g=%u heap=%u low=%u ss=%u alloc=%u live=0",J.gen,um_get_memory_free_size(),um_get_min_memory_free_size(),
         spare210(spi_link_task,8192),J.mode==REF?9600:0);
    ULOG("RESULT","g=%u rc=%d ticks=%u",J.gen,good?(cancel?-21:0):-64,NOW210()-J.start);
    a->done=1;a->error=good?0:-64;served210=ui;ui=0;
    return 0;
}
static int handle210(Request *q,Answer *a,uint8_t *tx){
    if(!q->run || q->pair!=PAIR_ID || q->version!=PROTO)return -65;
    if(q->op==X_CAP){
        if(paired210 || q->id || q->gen || q->seq!=1 || q->code!=CAP210 || q->off!=480 || q->len!=10)return -66;
        paired210=1;ur=q->run;a->bits=CAP210;a->stamp=boot210;a->credit=9600;
        ULOG("BEGIN","count=%u generation=%u",CASE_COUNT,boot210);
        return 0;
    }
    if(!paired210 || q->run!=ur)return -67;
    if(q->op==X_END){
        if(ui || q->id || q->gen || q->seq!=1)return -68;
        ending210=1;
        if(q->code || served210!=CASE_COUNT || q->off!=served210)a->error=-69;
        return 0;
    }
    if(q->op==X_OPEN){
        if(ui || q->id!=served210+1 || q->id>CASE_COUNT || q->seq!=1 || q->gen!=gen210(ur,q->id))return -60;
        memset(&J,0,sizeof J);
        ui=q->id;J.c=&plan[ui-1];J.mode=q->mode;J.gen=q->gen;J.start=NOW210();
        if(J.c->mode?J.mode!=J.c->mode:(J.mode!=9 && J.mode!=19))return -60;
        J.wakes=ld_wake_waits;J.fallback=ld_wake_fallbacks;
        ULOG("CASE","g=%u name=%s mode=%u",J.gen,J.c->name,J.mode);
        if(J.mode==REF && !(J.buf=malloc(9600))){a->error=-12;return 0;}
    }
    if(!ui || ui!=q->id || J.mode!=q->mode)return -60;
    if(q->gen!=J.gen){J.hits++;a->error=-33;return 0;}
    if(q->ack!=J.ack){
        unsigned n=small210(PAGE210,J.c->down-J.ack);
        if(q->ack!=J.ack+n)return -70;
        fill210(a->bytes,n,J.ack,downseed210(J.c));
        J.downcrc=~sl_crc32_bytes(~J.downcrc,a->bytes,n);
        J.ack=q->ack;
    }
    if(q->op==X_CLOSE)return finish210(q,a);
    if(q->op==X_ARM)TRY210(arm210(q,a,tx));
    else if(q->op==X_CANCEL){J.cancel=1;J.hits++;}
    else if(q->op!=X_POLL && q->op!=X_OPEN)return -71;
    a->taken=a->verified=J.taken;a->crc=J.crc;a->hits=J.hits;
    a->credit=480*J.mode;a->rx=J.ack;a->rxn=small210(PAGE210,J.c->down-J.ack);
    fill210(a->bytes,a->rxn,a->rx,downseed210(J.c));
    a->done=J.cancel || (J.taken==J.c->up && J.ack==J.c->down);
    if(J.cancel)a->error=-21;
    return 0;
}
static __attribute__((noinline)) int pair210(void){
    unsigned t=lc_profile_now();
    TRY210(lc_stable_boundary(lc_slot^1u));
    if(ld_alias_conflict())return -203;
    for(unsigned i=0;i<2;i++){
        lc_rx_refresh(lc_rx(i));
        if(!lc_guards(i))return -209;
    }
    uint8_t *p=lc_rx_bytes(lc_rx(lc_slot)),*tx=lc_tx_bytes(lc_tx(lc_slot^1u));
    Request q;
    memcpy(&q,p+16,sizeof q);
    if(memcmp(p,lc_rx_bytes(lc_rx(lc_slot^1u)),512) ||
       !frame210(p,SFILE_MASTER,q.op,q.gen,q.seq,q.id,sizeof q))return -72;
    if(q.op==X_FETCH){
        Request fetch=prior210;
        fetch.op=X_FETCH;
        if(!paired210 || memcmp(&fetch,&q,sizeof q))return -75;
        if(ending210){
            ld_wake_stop();
            TRY210(lc_stop());
            TRY210(ld_release());
            ULOG("END","pass=%u rc=%d",served210,reply210.error);
            ULOG("IDLE","fatal=%u stop=0",!!reply210.error);
            return 1;
        }
    }else{
        if(q.op!=X_CAP && q.op!=X_END && q.seq!=(q.op==X_OPEN?1:prior210.seq+1))return -74;
        memset(&reply210,0,sizeof reply210);
        reply210.pair=PAIR_ID;reply210.version=PROTO;reply210.run=q.run;reply210.gen=q.gen;
        reply210.id=q.id;reply210.op=q.op;reply210.seq=q.seq;
        TRY210(handle210(&q,&reply210,tx));
        prior210=q;
    }
    if(ui)J.pairs++;
    memset(tx,0,512);memcpy(tx+16,&reply210,sizeof reply210);
    make210(tx,SFILE_SLAVE,X_REPLY,q.gen,q.seq,q.id,sizeof reply210);
    lc_tx_publish(lc_tx(lc_slot^1u),false);
    if(q.op==X_ARM){
        t=lc_profile_now();
        TRY210(p4_file10_resume_pair());
        J.resume+=(uint32_t)(lc_profile_now()-t);
        return 0;
    }
    lc_pair_clear();
    TRY210(lc_stable_boundary(lc_slot^1u));
    if(ui)J.control+=(uint32_t)(lc_profile_now()-t);
    return ld_ready_publish();
}
static int bench210(void *stack){
    LC_TRACE trace;
    if(!stack)return -12;
    boot210=NOW210()|1;
    um_uart_print("P4V210 BOOT U" ID210);
    um_uart_print("P4V210 RESOURCE U heap=%u low=%u rx=%u tx=%u tasks=1 !\r\n",
        um_get_memory_free_size(),um_get_min_memory_free_size(),LD_RX_CH,LD_TX_CH);
    um_uart_print("SPI DMA READY L26 SSP2 RX30 TX29\r\n");
    um_uart_print("SPI BOOT SYNC V2 ready L26\r\n");
    um_uart_print("P4V210 READY U" ID210);
    for(;;){
        int rc=lc_pair_mode?lc_pair_poll(&trace):lc_poll(&trace);
        if(rc==1){
            if(!lc_boot_stage){TRY210(lc_boot_beacon());OSATaskSleep(1);}
            else {
                if(lc_boot_stage<3 && NOW210()-lc_boot_progress>400)return -240;
                if(ui && NOW210()-J.start>J.c->seconds*200u)return -216;
                TRY210(ld_wake_wait());
            }
        }else if(rc)return rc;
        else if(lc_pair_mode){
            rc=pair210();
            if(rc==1){for(;;)OSATaskSleep(2000);}
            if(rc)return rc;
        }else {TRY210(lc_finish());}
    }
}
#undef J
