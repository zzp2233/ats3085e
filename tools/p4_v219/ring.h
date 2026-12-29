/* Keyless V219 experiment. Static MISO prefix throughout the packed run.
 * Keep the original token and its CRC at byte 510 untouched. Only write
 * whole cache lines at offsets [256, 1024) of the physical TX buffer. */
#pragma once
#define RING219_MAGIC 0x02190001u
#define RING219_PAYLOAD 352u
#define RING219_AT 128u
#define RING219_ARM (2u * sizeof(Request) + 4u)
#define RING219_HEAD 24u
#define RING219_NEXT 3u
#define RING219_TOKEN 4u
_Static_assert(RING219_AT + RING219_HEAD + RING219_PAYLOAD + 2u <= 510, "ring fragment");

static inline unsigned bytes219(unsigned index)
{
    return index == 2 ? 1024 - 2 * RING219_PAYLOAD :
           index < 2 ? RING219_PAYLOAD : 0;
}

static inline void header219(uint8_t *p, const Request *q, unsigned index)
{
    sfile_put32(p, RING219_MAGIC);
    sfile_put32(p+4, q->gen);
    sfile_put32(p+8, q->seq);
    sfile_put32(p+12, index);
    sfile_put32(p+16, q->off);
    sfile_put32(p+20, bytes219(index));
}
