/* P4_V2_0 V2.0.16. Include AFTER the existing L25 pair209 wire.h. */
#ifndef P4_V216_WIRE_H
#define P4_V216_WIRE_H
#define PAIR216 0x50321601u
#define PROTO216 216u
#define CAP216 0x02160001u
#define TARGET216 1u
enum { V216_EMPTY, V216_PENDING, V216_DRAINED }; /* control Answer.stamp */
_Static_assert(sizeof(Request)==60 && sizeof(Answer)==464, "L25 ABI");
static inline Request control216(unsigned run, unsigned win, unsigned op,
                                 unsigned seq, unsigned ack)
{
    Request q = {PAIR216, PROTO216, run, gen209(run, TARGET216), TARGET216,
                 seq, op, ack, 0, 0, win, 0, 0, 0, CAP216};
    return q;
}
/* One synchronous local transaction, immutable inputs through return.
 * Only ARM takes 10 x 512 bytes. Negative return invalidates the answer. */
int uma216_exchange(const void *request, const void *slots, void *answer);
/* Single UMA owner task calls periodically even if ATS goes silent. */
int uma216_tick(unsigned run);
#endif
