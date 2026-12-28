/* L27, little endian. PAIR uses two matching 512-byte requests. */
#pragma once
#include "pair211.h"
#include <stdint.h>
#include <string.h>
#define PLAIN 3393986u
#define CIPHER 3418027u
#define CAP211 0x2110013u
#define PAGE211 360u
#define ACK_AT 128u
enum { F_NONE,F_DROP,F_CRC,F_DUP,F_CONFLICT,F_STALE,F_ORDER,F_CANCEL,F_LIMIT,F_EXPIRE };
enum { X_CAP=96,X_OPEN,X_POLL,X_ARM,X_CANCEL,X_CLOSE,X_END,X_IDLE,X_FETCH,X_DATA,X_REPLY,X_TOKEN,X_SEAL };
enum { REF=20, SHORT_RING=9, LONG_RING=19 };
struct test211 {
    unsigned id;
    const char *name;
    unsigned tls,up,down,mode,fault,seconds;
};
static const struct test211 plan[]=CASE_ROWS;
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,ack,off,len,mode,code;
} Request;
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,taken,verified,credit,rx,rxn,done,bits,crc,hits,stamp;
    int32_t error;
    uint32_t eaten, sinkcrc, shortreads, zeros, age;
    uint8_t bytes[PAGE211];
} Answer;
/* Bytes 0..127 and the X_TOKEN CRC at 510 stay fixed through an ARM.
 * The suffix has its own CRC16. A stale prefetch cannot acknowledge new bytes. */
typedef struct {
    uint32_t pair,run,gen,id,seq,turn,off,len,taken,bits,crc;
    int32_t error;
} Receipt;
_Static_assert(sizeof(Answer)==452 && sizeof(Request)==48 && sizeof(Receipt)==48,"wire ABI");
_Static_assert(sizeof(plan)/sizeof(*plan)==CASE_COUNT,"case table");
static inline unsigned small211(unsigned a,unsigned b){return a<b?a:b;}
static inline unsigned gen211(unsigned run,unsigned id){return (run^(0x9e3779b9u*id))|0x80000000u;}
static inline unsigned seed211(const struct test211 *c){return c->up==PLAIN?0u:17*c->id;}
static inline unsigned downseed211(const struct test211 *c){return 93+29*c->id;}
#if P4_V211
#define DATA211 SPI_LINK_DMA_CODE
#else
#define DATA211 inline
#endif
static DATA211 void fill211(uint8_t *p,unsigned n,unsigned pos,unsigned seed){
    unsigned index=pos%48000u;
    while(n--){*p++=(uint8_t)(index+seed);if(++index==48000u)index=0;}
}
static DATA211 int match211(const uint8_t *p,unsigned n,unsigned pos,unsigned seed){
    unsigned index=pos%48000u;
    while(n--){if(*p++!=(uint8_t)(index+seed))return 0;if(++index==48000u)index=0;}
    return 1;
}
static inline void make211(uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,unsigned id,unsigned n){
    sfile_frame(p,dir,op,gen,seq,id,n);
    sfile_put32(p+504,SFILE_PAIR_WITNESS);
}
static inline int frame211(const uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,unsigned id,unsigned n){
    return sfile_valid(p,dir) && p[2]==op && sfile_u32(p+4)==gen && sfile_u32(p+8)==seq &&
           swap_u16(p+12)==id && swap_u16(p+14)==n;
}
static inline unsigned stamp211(unsigned turn,unsigned batch){return 2*turn+batch;}
static inline unsigned mask211(unsigned slots){return (1u<<slots)-1;}
static inline unsigned slots211(unsigned mode,unsigned n){return mode==REF?(n>4800?20u:10u):mode;}

#define QUOTA211 257u
#define PAUSE211 8u
#define EXPIRE211 16u
static inline int limited211(const struct test211 *c){
    return c->fault==F_LIMIT || c->fault==F_EXPIRE;
}
