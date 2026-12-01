/* FILE10 transport envelope. Include after spi_link_file_protocol.h. */
#ifndef SPI_LINK_FILE_BATCH_PROTOCOL_H
#define SPI_LINK_FILE_BATCH_PROTOCOL_H

#define SFILE10_SLOTS 10u
#define SFILE10_HZ 12800000u
#define SFILE10_HELLO 20u
#define SFILE10_COOKIE 0x46313003u
#define SFILE10_GROUP_MAX 200u
#define SFILE10_BITMAP ((SFILE10_GROUP_MAX + 7u) / 8u)
#define SFILE10_ACK_GROUP (2u + SFILE10_BITMAP)
#define SFILE10_ACK_BYTES (SFILE10_ACK_GROUP + 1u)
#define SFILE10_ENVELOPE 496u
#define SFILE10_SEQUENCE 500u
#define SFILE10_ACK_CRC 1u
#define SFILE10_ACK_DROP 2u

/* The envelope has its own CRC: a bad DATA CRC must not change the number
 * of clocks authorized by READY. Envelope corruption fails closed. The
 * sequence also distinguishes a complete ring wrap from an idle old ring. */
static inline void sfile10_stamp(uint8_t *p, uint32_t sequence, unsigned int count, unsigned int slot)
{
    sfile_put32(p + SFILE10_ENVELOPE, SFILE10_COOKIE);
    sfile_put32(p + SFILE10_SEQUENCE, sequence);
    p[504] = (uint8_t)count;
    p[505] = (uint8_t)slot;
    sfile_put16(p + 506, swap_crc(p + SFILE10_ENVELOPE, 10u));
    p[508] = p[509] = 0;
}

static inline bool sfile10_envelope_valid(const uint8_t *p, uint32_t sequence, unsigned int slot)
{
    return sfile_u32(p + SFILE10_ENVELOPE) == SFILE10_COOKIE &&
           sfile_u32(p + SFILE10_SEQUENCE) == sequence && p[504] >= 2u &&
           p[504] <= SFILE10_SLOTS && p[505] == slot && slot < p[504] &&
           swap_u16(p + 506) == swap_crc(p + SFILE10_ENVELOPE, 10u);
}

#endif
