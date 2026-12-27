/* One allocator for the lifetime of the worker. Endpoint selection happens
 * between synchronous library calls. Free uses address, never the selector. */
#include "bench.h"
#include <mbedtls/platform.h>
#include <string.h>

static unsigned char client_pool[49152] __aligned(8);
static unsigned char peer_pool[49152] __aligned(8);
static unsigned char *const pool[] = {client_pool, peer_pool};
static const unsigned capacity[] = {sizeof client_pool, sizeof peer_pool};
struct arena_stats memory[2];
int p208_peer;
static int corrupt;
struct block { unsigned span, used; };

static unsigned scan(int i, unsigned need, void **result)
{
    unsigned largest=0;
    for (unsigned offset=0; offset<capacity[i];) {
        struct block *b=(void *)(pool[i]+offset);
        if (b->span < 8 || b->span%8 || b->span > capacity[i]-offset || b->used>1) {
            corrupt=1;
            return 0;
        }
        if (!b->used) {
            while (offset+b->span < capacity[i]) {
                struct block *next=(void *)(pool[i]+offset+b->span);
                if (next->used) break;
                if (!next->span || next->span%8 || next->span>capacity[i]-offset-b->span) {
                    corrupt=1;
                    return 0;
                }
                b->span+=next->span;
            }
            if (need && !*result && b->span>=need) {
                if (b->span>need) {
                    struct block *n=(void *)(pool[i]+offset+need);
                    *n=(struct block){b->span-need,0};
                    b->span=need;
                }
                b->used=1;
                *result=b+1;
                memset(*result,0,b->span-8);
                memory[i].live+=b->span;
                if (memory[i].peak<memory[i].live) memory[i].peak=memory[i].live;
            } else if (largest<b->span-8) largest=b->span-8;
        }
        offset+=b->span;
    }
    return largest;
}

static void *allocate(size_t count, size_t bytes)
{
    int i=p208_peer;
    struct arena_stats *s=memory+i;
    void *result=NULL;
    if (count && bytes && bytes<=capacity[i]/count) {
        unsigned n=count*bytes;
        if (s->largest<n) s->largest=n;
        scan(i,(n+15)&~7u,&result);
        unsigned avail=scan(i,0,NULL);
        if (s->min_free>avail) s->min_free=avail;
    }
    if (!result) s->failed++;
    return result;
}

static void release(void *ptr)
{
    if (!ptr) return;
    uintptr_t addr=(uintptr_t)ptr;
    for (int i=0;i<2;i++) {
        if (addr<(uintptr_t)pool[i]+8 || addr>=(uintptr_t)pool[i]+capacity[i] || addr%8) continue;
        struct block *b=(struct block *)ptr-1;
        if (b->used!=1 || b->span<8 || b->span>memory[i].live ||
            b->span>(uintptr_t)(pool[i]+capacity[i])-(uintptr_t)b) break;
        b->used=0;
        memory[i].live-=b->span;
        memset(ptr,0,b->span-8);
        return;
    }
    corrupt=1;
}

int p208_arena_init(void)
{
    if (corrupt || memory[0].live || memory[1].live) return -EFAULT;
    p208_peer=0;
    for (int i=0;i<2;i++) {
        *(struct block *)pool[i]=(struct block){capacity[i],0};
        memory[i]=(struct arena_stats){.min_free=capacity[i]-8};
    }
    return mbedtls_platform_set_calloc_free(allocate,release);
}

int p208_arena_clean(void)
{
    p208_peer=0;
    for (int i=0;i<2;i++)
        if (memory[i].live || scan(i,0,NULL)!=capacity[i]-8 || corrupt) return -EFAULT;
    return 0;
}
