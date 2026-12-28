/* Include only in the V7 P4_V211 branch after packed DMA primitives. */
#include "wire.h"
#define TRY211(expr) do {int rc_=(expr);if(rc_)return rc_;}while(0)
#define ID211 " pair=" PAIR_TEXT " build=" UID " v=211 plan=1 !\r\n"
#define ULOG(tag,fmt,...) um_uart_print("P4V211 " tag " U r=%u i=%u " fmt " !\r\n",ur,ui,__VA_ARGS__)
#define NOW211() ((uint32_t)OSAGetTicks())
static uint8_t *ss209;
static unsigned ur,ui,boot211,served211,paired211,ending211;
static Request prior211;
static Answer reply211;
static struct {
    const struct test211 *c;
    uint8_t *buf;
    unsigned gen,mode,start,taken,crc,ack,downcrc,lastoff,lastlen,lastlen_crc,hits,cancel;
    unsigned eaten,sinkcrc,shortreads,zeros,paused,age,high,expired;
    unsigned arms,batches,seals,pairs,retries,turn,wakes,fallback;
    uint64_t prepare,resume,wait,unpack,check,copy,consume,control,publish;
} job211;
#define J job211
/* Use ThreadX's actual stack range, which may exclude alignment bytes. */
static unsigned spare211(OSTaskRef task,unsigned capacity){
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
static int boundary211(unsigned next)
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
static int receive211(unsigned next,unsigned stamp){
    unsigned start=NOW211();
    P4_PACK_SLOT *tail=&p4_packed_rx[next?8:9];
    do {
        int rc=boundary211(next);
        if(rc && rc!=-231)return rc;
        if(!rc){
            ld_cache_invalidate(tail,sizeof *tail);
            if(p4_pack_wire_word(tail->data,SFILE10_SEQUENCE)==stamp){
                rc=boundary211(next);
                if(!rc)return 0;
                if(rc!=-231)return rc;
            }
        }
    }while(NOW211()-start<300);
    return -216;
}
static int grant211(unsigned next,unsigned stamp){
    if(NOW211()-J.start>=J.c->seconds*200u)return -216;
    unsigned t=lc_profile_now();
    TRY211(ld_ready_publish());
    TRY211(receive211(next,stamp));
    J.wait+=(uint32_t)(lc_profile_now()-t);
    return 0;
}
static int seal211(Request *q,const Receipt *r){
    /* DMA is idle, its prefetch confined to the first 128 physical bytes.
     * Write just two whole cache lines beyond the immutable token. */
    _Static_assert(ACK_AT*2>=P4_PACK_FIFO_BYTES && (ACK_AT*2)%64==0,"prefetch");
    uint8_t *wire=p4_file10_tail,*dst=p4_packed_tx.data+2*ACK_AT;
    unsigned t=lc_profile_now();
    TRY211(boundary211(9));
    ld_cache_invalidate(&p4_packed_tx,sizeof p4_packed_tx);
    if(!p4_pack_guards(&p4_packed_tx,0xa5))return -209;
    memcpy(wire,r,sizeof *r);
    sfile_put16(wire+sizeof *r,swap_crc(wire,sizeof *r));
    for(unsigned i=0;i<sizeof *r+2;i++)dst[2*i]=wire[i];
    ld_cache_clean(dst,128);
    __asm__ volatile("dsb" ::: "memory");
    TRY211(boundary211(9));
    J.publish+=(uint32_t)(lc_profile_now()-t);
    TRY211(grant211(0,stamp211(J.turn,0)+0x40000000u));
    P4_PACK_SLOT *s=&p4_packed_rx[9];
    ld_cache_invalidate(s,sizeof *s);
    if(!p4_pack_guards(s,0x5a))return -209;
    p4_unpack4(wire,s->data);
    if(!sfile10_envelope_valid(wire,stamp211(J.turn,0)+0x40000000u,9) ||
       !frame211(wire,SFILE_MASTER,X_SEAL,J.gen,J.turn,ui,8) ||
       sfile_u32(wire+16)!=q->seq || sfile_u32(wire+20)>1)return -75;
    J.cancel=sfile_u32(wire+20);
    J.seals++;
    return boundary211(0);
}
static SPI_LINK_DMA_CODE int collect211(unsigned slot,unsigned k,unsigned stamp,Receipt *r,unsigned *crc){
    unsigned t=lc_profile_now();
    P4_PACK_SLOT *s=&p4_packed_rx[slot];
    ld_cache_invalidate(s,sizeof *s);
    if(!p4_pack_guards(s,0x5a))return -209;
    uint8_t *frame=p4_file10_tail;
    p4_unpack4(frame,s->data);
    unsigned pos=small211(r->len,k*480),n=small211(480,r->len-pos);
    J.unpack+=(uint32_t)(lc_profile_now()-t);
    t=lc_profile_now();
    if(!sfile10_envelope_valid(frame,stamp,slot) || frame[504]!=10)return -217;
    if(!frame211(frame,SFILE_MASTER,X_DATA,J.gen,r->off+pos,ui,n)){
        r->error=-31;
    }else{
        r->bits|=1u<<k;
        if(J.mode!=REF){
            if(!J.c->tls && !match211(frame+16,n,r->off+pos,seed211(J.c)))return -55;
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
static int arm211(Request *q,Answer *a,uint8_t *tx){
    unsigned ref=J.mode==REF,duplicate=ref && J.lastlen && q->off==J.lastoff && q->len==J.lastlen;
    if(limited211(J.c) && (J.eaten!=J.taken || duplicate || !J.buf))return -76;
    if(!q->len || q->off>J.c->up || q->len>J.c->up-q->off || J.cancel ||
       (!duplicate && q->off!=J.taken) || (ref && q->len>9600) ||
       (!ref && (q->off || q->len!=J.c->up)))return -61;
    unsigned t=lc_profile_now();
    memset(tx,0,512);
    sfile_put32(tx+16,PAIR_ID^q->seq^q->gen);
    make211(tx,SFILE_SLAVE,X_TOKEN,J.gen,q->seq,ui,4);
    TRY211(p4_file10_prepare_ring(tx));
    J.arms++;J.prepare+=(uint32_t)(lc_profile_now()-t);
    unsigned retries=0;
    do {
        unsigned off=ref?q->off:J.taken,len=ref?q->len:small211(J.mode*480,J.c->up-off);
        unsigned slots=slots211(J.mode,len),crc=~J.crc;
        Receipt r={PAIR_ID,ur,J.gen,ui,q->seq,++J.turn,off,len,J.taken,0,J.crc,0};
        for(unsigned base=0;base<slots;base+=10){
            unsigned count=small211(10,slots-base),stamp=stamp211(J.turn,base/10);
            TRY211(grant211(count==9?9:0,stamp));
            for(unsigned i=0;i<count;i++)TRY211(collect211(i,i+base,stamp,&r,&crc));
            TRY211(boundary211(count==9?9:0));
            J.batches++;
        }
        if(!r.error && r.bits!=mask211(slots))return -218;
        t=lc_profile_now();
        if(!r.error && ref){
            if(duplicate){
                if(~sl_crc32_bytes(~0u,J.buf,len)!=J.lastlen_crc)r.error=-32;
                J.hits++;
            }else{
                if(!J.c->tls && !match211(J.buf,len,off,seed211(J.c)))return -55;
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
        if(!ref)TRY211(seal211(q,&r));
    }while(!ref && !J.cancel && J.taken<J.c->up);
    return 0;
}

/* One retained REF window. Only an explicit POLL can spend another
 * quota. Replayed FETCH reads the frozen answer and cannot drain twice. */
static int drain211(Request *q,Answer *a){
    if(J.eaten>J.taken || !J.buf)return -76;
    if(q->op==X_ARM){
        if(a->error || J.lastoff!=J.eaten || J.taken-J.eaten!=J.lastlen)return -76;
        J.high=J.high>J.lastlen?J.high:J.lastlen;
    }
    if(J.eaten<J.taken && (q->op==X_ARM || q->op==X_POLL)){
        unsigned first=J.eaten==0;
        if(!first && J.hits==0){
            J.age=NOW211()-J.paused;
            if(J.c->fault==F_EXPIRE || J.age<PAUSE211){
                J.zeros++;
                if(J.c->fault==F_EXPIRE && J.age>=EXPIRE211)J.expired=1;
                goto answer;
            }
            J.hits++;
        }
        unsigned pending=J.taken-J.eaten,n=small211(QUOTA211,pending);
        if(J.eaten<J.lastoff || pending>J.lastlen)return -76;
        unsigned t=lc_profile_now();
        const uint8_t *p=J.buf+(J.eaten-J.lastoff);
        if(!match211(p,n,J.eaten,seed211(J.c)))return -55;
        J.sinkcrc=~sl_crc32_bytes(~J.sinkcrc,p,n);
        J.eaten+=n;
        J.shortreads+=n<pending;
        J.consume+=(uint32_t)(lc_profile_now()-t);
        if(first)J.paused=NOW211();
        if(J.eaten==J.taken && J.sinkcrc!=J.crc)return -55;
    }
answer:
    a->credit=(J.eaten==J.taken && !J.cancel)?9600u:0;
    a->eaten=J.eaten;a->sinkcrc=J.sinkcrc;a->shortreads=J.shortreads;
    a->zeros=J.zeros;a->age=J.age;
    a->done=J.cancel || (J.eaten==J.c->up && J.ack==J.c->down);
    if(J.expired && !J.cancel)a->error=-110;
    return 0;
}

static int finish211(Request *q,Answer *a){
    unsigned expire=J.c->fault==F_EXPIRE,cancel=expire || J.c->fault==F_CANCEL;
    unsigned good=!q->code && (cancel?(J.cancel && J.taken==9600):
        (!J.cancel && J.taken==J.c->up && J.ack==J.c->down));
    if(limited211(J.c)){
        good=good && J.hits==1 && J.shortreads && J.zeros &&
             (expire?(J.expired && J.eaten==QUOTA211):(J.eaten==J.taken && J.sinkcrc==J.crc));
    }
    if(J.buf){free(J.buf);J.buf=NULL;}
    ULOG("FLOW","g=%u take=%u crc=%u down=%u dc=%u hits=%u",J.gen,J.taken,J.crc,J.ack,J.downcrc,J.hits);
    ULOG("BUS","g=%u arms=%u batch=%u seal=%u retry=%u pairs=%u",J.gen,J.arms,J.batches,J.seals,J.retries,J.pairs);
    ULOG("RING","g=%u hz=%u arm=%llu resume=%llu wait=%llu",J.gen,lc_profile_rate_hz?lc_profile_rate_hz:200u,J.prepare,J.resume,J.wait);
    ULOG("WORK","g=%u unpack=%llu check=%llu copy=%llu consume=%llu",J.gen,J.unpack,J.check,J.copy,J.consume);
    ULOG("CTRL","g=%u ctrl=%llu pub=%llu wake=%u fallback=%u",J.gen,J.control,J.publish,ld_wake_waits-J.wakes,ld_wake_fallbacks-J.fallback);
    ULOG("SINK","g=%u eat=%u sc=%u shortN=%u zero=%u age=%u high=%u expire=%u",
         J.gen,J.eaten,J.sinkcrc,J.shortreads,J.zeros,J.age,J.high,J.expired);
    ULOG("MEM","g=%u heap=%u low=%u ss=%u alloc=%u live=0",J.gen,um_get_memory_free_size(),um_get_min_memory_free_size(),
         spare211(spi_link_task,8192),J.mode==REF?9600:0);
    ULOG("RESULT","g=%u rc=%d ticks=%u",J.gen,good?(cancel?-21:0):-64,NOW211()-J.start);
    a->done=1;a->error=good?0:-64;served211=ui;ui=0;
    return 0;
}
static int handle211(Request *q,Answer *a,uint8_t *tx){
    if(!q->run || q->pair!=PAIR_ID || q->version!=PROTO)return -65;
    if(q->op==X_CAP){
        if(paired211 || q->id || q->gen || q->seq!=1 || q->code!=CAP211 || q->off!=480 || q->len!=10)return -66;
        paired211=1;ur=q->run;a->bits=CAP211;a->stamp=boot211;a->credit=9600;
        ULOG("BEGIN","count=%u generation=%u",CASE_COUNT,boot211);
        return 0;
    }
    if(!paired211 || q->run!=ur)return -67;
    if(q->op==X_END){
        if(ui || q->id || q->gen || q->seq!=1)return -68;
        ending211=1;
        if(q->code || served211!=CASE_COUNT || q->off!=served211)a->error=-69;
        return 0;
    }
    if(q->op==X_OPEN){
        if(ui || q->id!=served211+1 || q->id>CASE_COUNT || q->seq!=1 || q->gen!=gen211(ur,q->id))return -60;
        memset(&J,0,sizeof J);
        ui=q->id;J.c=&plan[ui-1];J.mode=q->mode;J.gen=q->gen;J.start=NOW211();
        if(J.c->mode?J.mode!=J.c->mode:(J.mode!=9 && J.mode!=19))return -60;
        J.wakes=ld_wake_waits;J.fallback=ld_wake_fallbacks;
        ULOG("CASE","g=%u name=%s mode=%u",J.gen,J.c->name,J.mode);
        if(J.mode==REF && !(J.buf=malloc(9600))){a->error=-12;return 0;}
    }
    if(!ui || ui!=q->id || J.mode!=q->mode)return -60;
    if(q->gen!=J.gen){J.hits++;a->error=-33;return 0;}
    if(q->ack!=J.ack){
        unsigned n=small211(PAGE211,J.c->down-J.ack);
        if(q->ack!=J.ack+n)return -70;
        fill211(a->bytes,n,J.ack,downseed211(J.c));
        J.downcrc=~sl_crc32_bytes(~J.downcrc,a->bytes,n);
        J.ack=q->ack;
    }
    if(q->op==X_CLOSE)return finish211(q,a);
    if(q->op==X_ARM)TRY211(arm211(q,a,tx));
    else if(q->op==X_CANCEL){J.cancel=1;J.hits++;}
    else if(q->op!=X_POLL && q->op!=X_OPEN)return -71;
    a->taken=a->verified=J.taken;a->crc=J.crc;a->hits=J.hits;
    a->credit=480*J.mode;a->rx=J.ack;a->rxn=small211(PAGE211,J.c->down-J.ack);
    fill211(a->bytes,a->rxn,a->rx,downseed211(J.c));
    a->done=J.cancel || (J.taken==J.c->up && J.ack==J.c->down);
    if(limited211(J.c))TRY211(drain211(q,a));
    if(J.cancel)a->error=-21;
    return 0;
}
static __attribute__((noinline)) int pair211(void){
    unsigned t=lc_profile_now();
    TRY211(lc_stable_boundary(lc_slot^1u));
    if(ld_alias_conflict())return -203;
    for(unsigned i=0;i<2;i++){
        lc_rx_refresh(lc_rx(i));
        if(!lc_guards(i))return -209;
    }
    uint8_t *p=lc_rx_bytes(lc_rx(lc_slot)),*tx=lc_tx_bytes(lc_tx(lc_slot^1u));
    Request q;
    memcpy(&q,p+16,sizeof q);
    if(memcmp(p,lc_rx_bytes(lc_rx(lc_slot^1u)),512) ||
       !frame211(p,SFILE_MASTER,q.op,q.gen,q.seq,q.id,sizeof q))return -72;
    if(q.op==X_FETCH){
        Request fetch=prior211;
        fetch.op=X_FETCH;
        if(!paired211 || memcmp(&fetch,&q,sizeof q))return -75;
        if(ending211){
            ld_wake_stop();
            TRY211(lc_stop());
            TRY211(ld_release());
            ULOG("END","pass=%u rc=%d",served211,reply211.error);
            ULOG("IDLE","fatal=%u stop=0",!!reply211.error);
            return 1;
        }
    }else{
        if(q.op!=X_CAP && q.op!=X_END && q.seq!=(q.op==X_OPEN?1:prior211.seq+1))return -74;
        memset(&reply211,0,sizeof reply211);
        reply211.pair=PAIR_ID;reply211.version=PROTO;reply211.run=q.run;reply211.gen=q.gen;
        reply211.id=q.id;reply211.op=q.op;reply211.seq=q.seq;
        TRY211(handle211(&q,&reply211,tx));
        prior211=q;
    }
    if(ui)J.pairs++;
    memset(tx,0,512);memcpy(tx+16,&reply211,sizeof reply211);
    make211(tx,SFILE_SLAVE,X_REPLY,q.gen,q.seq,q.id,sizeof reply211);
    lc_tx_publish(lc_tx(lc_slot^1u),false);
    if(q.op==X_ARM){
        t=lc_profile_now();
        TRY211(p4_file10_resume_pair());
        J.resume+=(uint32_t)(lc_profile_now()-t);
        return 0;
    }
    lc_pair_clear();
    TRY211(lc_stable_boundary(lc_slot^1u));
    if(ui)J.control+=(uint32_t)(lc_profile_now()-t);
    return ld_ready_publish();
}
static int bench211(void *stack){
    LC_TRACE trace;
    if(!stack)return -12;
    boot211=NOW211()|1;
    um_uart_print("P4V211 BOOT U" ID211);
    um_uart_print("P4V211 RESOURCE U heap=%u low=%u rx=%u tx=%u tasks=1 !\r\n",
        um_get_memory_free_size(),um_get_min_memory_free_size(),LD_RX_CH,LD_TX_CH);
    um_uart_print("SPI DMA READY L27 SSP2 RX30 TX29\r\n");
    um_uart_print("SPI BOOT SYNC V2 ready L27\r\n");
    um_uart_print("P4V211 READY U" ID211);
    for(;;){
        int rc=lc_pair_mode?lc_pair_poll(&trace):lc_poll(&trace);
        if(rc==1){
            if(!lc_boot_stage){TRY211(lc_boot_beacon());OSATaskSleep(1);}
            else {
                if(lc_boot_stage<3 && NOW211()-lc_boot_progress>400)return -240;
                if(ui && NOW211()-J.start>J.c->seconds*200u)return -216;
                TRY211(ld_wake_wait());
            }
        }else if(rc)return rc;
        else if(lc_pair_mode){
            rc=pair211();
            if(rc==1){for(;;)OSATaskSleep(2000);}
            if(rc)return rc;
        }else {TRY211(lc_finish());}
    }
}
#undef J
