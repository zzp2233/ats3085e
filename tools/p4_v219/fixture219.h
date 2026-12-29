/* The wire carries only a bounded case id and a freshness nonce. */
#pragma once
#define FIXTURE219 0x21900000u
static const unsigned lengths219[] = {4800, 9600, 76800, PLAIN};
static const unsigned checks219[] = {0xb1f7b82c, 0xf9b60936, 0x67746a87, 0x4d12f801};
#if P4_V219_COMPACT
#define FIXTURE219_BATCH 4637u /* Full L90 TLS wire record length, using fixed bytes. */
#else
#define FIXTURE219_BATCH UP209
#endif
static inline Request arm219(unsigned run, unsigned seq, unsigned off) {
    Request q = {PAIR_ID, PROTO, run, gen209(run,TARGET216), TARGET216,
                 seq, X_ARM, 0, off, small209(FIXTURE219_BATCH, lengths219[run&3]-off), 2, 0, 0, 0, 0};
    return q;
}
