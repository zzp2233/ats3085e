/* L30, little endian. PAIR uses two matching 512-byte requests. */
#pragma once
#include "pair214.h"
#include <stdint.h>
#include <string.h>
#define PLAIN 3393986u
#define CAP214 0x2140013u
#define PAGE214 360u
enum { X_CAP=96,X_OPEN,X_POLL,X_ARM,X_CANCEL,X_CLOSE,X_END,X_IDLE,X_FETCH,X_DATA,X_REPLY,X_TOKEN,X_SEAL };
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,ack,off,len,mode,code;
} Request;
typedef struct {
    uint32_t pair,version,run,gen,id,seq,op,taken,verified,credit,rx,rxn,done,bits,crc,hits,stamp;
    int32_t error;
    uint32_t eaten, sinkcrc, shortreads, zeros, age;
    uint8_t bytes[PAGE214];
} Answer;
_Static_assert(sizeof(Answer)==452 && sizeof(Request)==48,"wire ABI");
#define LIMIT214 4200u
#define MAX214 3600000u
static inline unsigned small214(unsigned a,unsigned b){return a<b?a:b;}
static inline unsigned gen214(unsigned run,unsigned id){return (run^(0x9e3779b9u*id))|0x80000000u;}
static inline void make214(uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,unsigned id,unsigned n){
    sfile_frame(p,dir,op,gen,seq,id,n);
    sfile_put32(p+504,SFILE_PAIR_WITNESS);
}
static inline int frame214(const uint8_t *p,unsigned dir,unsigned op,unsigned gen,unsigned seq,unsigned id,unsigned n){
    return sfile_valid(p,dir) && p[2]==op && sfile_u32(p+4)==gen && sfile_u32(p+8)==seq &&
           swap_u16(p+12)==id && swap_u16(p+14)==n;
}
static inline unsigned stamp214(unsigned turn,unsigned batch){return 2*turn+batch;}
