/* Identical little-endian wire contract, ARM ILP32, no pointers in frames. */
#pragma once
#include "pair209.h"
#include <stdint.h>
#include <string.h>
#define PLAIN 3393986u
#define CIPHER 3418027u
#define PAGE209 360u
#define UP209 4800u
#define RX209 4096u
#define CAP209 0x2090007u
enum { K_A,K_B,K_DIRECT,K_TLS,K_FALL,K_C,K_CDIRECT };
enum { F_NONE,F_FRAG,F_SHORT,F_AGAIN,F_DROP,F_LOSTACK,F_CRC,F_DUP,F_CONFLICT,
       F_STALE,F_TIMEOUT,F_FIN,F_RST,F_PAUSE,F_REVERSE,F_BOTH,F_CANCEL };
enum { X_CAP=96,X_OPEN,X_POLL,X_ARM,X_CANCEL,X_CLOSE,X_END,X_IDLE,X_FETCH,X_DATA,X_REPLY,X_TOKEN };
enum { OK209,SKIP209,MISS209,BAD209 };
struct test209 {
    unsigned id;
    const char *name;
    unsigned kind,up,down,rate,win,fault,seconds;
    int expected;
};
static const struct test209 plan[] = CASE_ROWS;
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,ack,off,len,win,remote,ip,port,code;
} Request;
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,taken,sent,verified,credit,rx,rxn,ready,done,
             bits,crc,upmax,downmax,hits,stalls,reverse,stamp,remote,available;
    int32_t error;
    uint8_t bytes[PAGE209];
} Answer;
_Static_assert(sizeof(Answer)<=480 && sizeof(Request)==60,"wire ABI");
_Static_assert(sizeof(plan)/sizeof(*plan)==CASE_COUNT,"case table");
static inline unsigned small209(unsigned a,unsigned b){return a<b?a:b;}
static inline unsigned direct209(const struct test209 *c){return c->kind==K_DIRECT || c->kind==K_CDIRECT;}
static inline unsigned tls209(const struct test209 *c){return c->kind==K_TLS || c->kind==K_FALL;}
static inline unsigned tcp209(const struct test209 *c){return c->kind!=K_A && c->kind!=K_FALL;}
static inline unsigned legacy209(const struct test209 *c){return c->up==PLAIN && !c->down && !c->rate && tcp209(c);}
static inline unsigned seed209(const struct test209 *c){return c->up==PLAIN?0u:17*c->id;}
static inline uint8_t octet209(unsigned pos,unsigned seed){return (uint8_t)(pos%48000u+seed);}
/* Keep the byte loops contiguous in RAM on V7. XIP interleaving with
 * the SPI poll task made a 9,600-byte comparison take tens of ticks. */
#if P4_V209
#define DATA209 SPI_LINK_DMA_CODE
#else
#define DATA209 inline
#endif
static DATA209 void fill209(uint8_t *p,unsigned n,unsigned pos,unsigned seed){
    unsigned index=pos%48000u;
    while(n--){*p++=(uint8_t)(index+seed); if(++index==48000u) index=0;}
}
static DATA209 int match209(const uint8_t *p,unsigned n,unsigned pos,unsigned seed){
    unsigned index=pos%48000u;
    while(n--){if(*p++!=(uint8_t)(index+seed))return 0;if(++index==48000u) index=0;}
    return 1;
}
static inline unsigned downseed209(const struct test209 *c){return 93+29*c->id;}
static inline unsigned gen209(unsigned run,unsigned id){return (run^(0x9e3779b9u*id))|0x80000000u;}
static inline void make209(uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,
                           unsigned id,unsigned n){
    sfile_frame(p,dir,op,gen,seq,id,n);
    sfile_put32(p+504,SFILE_PAIR_WITNESS);
}
static inline int frame209(const uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,
                           unsigned id,unsigned n){
    return sfile_valid(p,dir) && p[2]==op && sfile_u32(p+4)==gen && sfile_u32(p+8)==seq &&
           swap_u16(p+12)==id && swap_u16(p+14)==n;
}
static inline unsigned header209(uint32_t *h,const struct test209 *c,unsigned gen){
    h[0]=legacy209(c)?0x543450u:0x393250u;
    h[1]=gen;h[2]=c->up;
    if(legacy209(c))return 12;
    h[3]=c->down;h[4]=c->id;h[5]=PAIR_ID;h[6]=c->rate;h[7]=c->fault;
    return 32;
}
static inline int is_pause(unsigned f){return f==F_PAUSE||f==F_BOTH||f==F_CANCEL;}
static inline int is_reverse(unsigned f){return f==F_REVERSE||f==F_BOTH||f==F_CANCEL;}
