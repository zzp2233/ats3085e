/* P4_V2_0 V2.0.17. Include after L25 wire.h and V216 wire.h.
 * Existing SPI2 MODE3, BOOT V2 -> PAIR. Each READY edge grants ONE
 * identical 2x512 PAIR at 4 MHz or ONE packed 10x512 burst at 8 MHz.
 * Request PAIR -> [ARM only: FILE10, last MISO X_TOKEN] -> drain PAIR.
 * Read X_REPLY only in second MISO of drain. Drain is X_IDLE, NOT X_FETCH.
 * X_FETCH remains a separate V216 request for the last POLL/ARM answer.
 * Never replay ARM. Bad framing/timeout: stop clocks, outcome unknown.
 * Even denied well-framed ARM consumes ten slots. No implicit fallback.
 * Slot id=1 only, remote/ip/port=0. Close old traffic before OPEN.
 * CLOSE/CANCEL then drain before legacy traffic. One outstanding request.
 */
#ifndef P4_V217_WIRE_H
#define P4_V217_WIRE_H
#define PAIR_HZ217 4000000u
#define FILE_HZ217 8000000u
static inline void request217(uint8_t *p, const Request *q, int drain)
{
    memset(p, 0, 512);
    if (!drain) memcpy(p + 16, q, sizeof *q);
    make209(p, SFILE_MASTER, drain ? X_IDLE : q->op, q->gen, q->seq,
            q->id, drain ? 0 : sizeof *q);
}
static inline unsigned token217(const Request *q)
{
    return PAIR_ID ^ q->seq ^ q->gen;
}
/* FILE10 exactly V216 X_DATA with sfile10_stamp(p,q->off+1,10,k).
 * X_TOKEN u32 LE token217(q). X_REPLY 464 bytes. Both use make209,
 * gen/seq/id from q. Check Answer first 7 words (original for FETCH),
 * rxn <= 360, error == 0. CAP.ready=0 disables selection. */
#endif
