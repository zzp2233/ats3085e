#pragma once
#include <kernel.h>
#include <stddef.h>
#include <stdint.h>
#define TOTAL 3393986u
#define CHUNK 4096u
#define TICK() k_cycle_get_32()
#define US(t) ((unsigned)((t)/32u))
#define CHECK(x) do {int err_=(x); if(err_) return err_;} while(0)
enum { SW, HW16, BATCH };
enum { FUNCTION, NAME_FAIL, TAG_FAIL, STREAM, LOOP, SERIAL, PIPE, LIMIT, REOPEN };
struct perf {
    unsigned bytes, blocks, tail, records, wire, bio, short_io, wants, consumed;
    unsigned full, resumed, down, rejected, closed, depth, waits, valid;
    uint64_t elapsed, body, read, write, peer, open, drain, close, wait, copy;
    uint64_t resumed_time, first, body_peer, service;
    unsigned io_calls, reads, suite, body_calls, body_bulk, body_bytes;
};
struct dma_stats {
    unsigned calls, bytes, single, bulk, tail, last, grants, releases, mask, timeouts;
    uint64_t cycles, lock, copy;
    int error, unsafe;
};
struct arena_stats { unsigned peak, largest, min_free, failed, live; };
extern struct dma_stats hw;
extern struct perf perf;
extern struct arena_stats memory[2];
extern int p208_peer, backend;
extern uint8_t source[16384];
extern int entropy_failed;
int p208_check(void);
int p208_seed(void *, unsigned char *, size_t);
int p208_backend(void);
int p208_kat(void);
int p208_gcm(unsigned size, unsigned length);
int p208_nor(int action, unsigned char *buf, unsigned n);
enum { OPEN, READ, CLOSE, RAW_READ };
int p208_session(int action);
int p208_arena_init(void);
int p208_arena_clean(void);
int p208_probe_file(void);
int p208_read_only(void);
void p208_fill(unsigned char *, unsigned);
void p208_wipe(void);
