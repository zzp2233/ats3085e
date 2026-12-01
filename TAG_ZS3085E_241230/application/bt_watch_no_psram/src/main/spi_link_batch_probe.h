/* Included after the file protocol and READY implementation. */
#include "spi_link_batch_protocol.h"

#define SPI_BATCH_INDEX_BITS 16u
#define SPI_BATCH_MAX_RUNS 1000u
#define SPI_BATCH_RUN_GAP_MS 50u

_Static_assert(SPI_BATCH_BLOCKS <= (1u << SPI_BATCH_INDEX_BITS), "batch index must fit the CRC template");

static uint16_t spi_batch_template(uint8_t *frame, uint16_t *index_delta)
{
    memset(frame, 0, SWAP_BLOCK_SIZE);
    for(unsigned int byte = 0; byte < SFILE_DATA_BYTES; ++byte)
    {
        frame[SFILE_HEADER + byte] = (uint8_t)(byte * 29u);
    }
    sfile_put32(frame + SFILE_PAIR_WITNESS_OFFSET, SFILE_PAIR_WITNESS);
    sfile_frame(frame, SFILE_MASTER, SFILE_DATA, SPI_BATCH_ID, 0, SPI_BATCH_SLOTS, SFILE_DATA_BYTES);
    uint16_t base_crc = swap_u16(frame + SFILE_CRC_OFFSET);

    /* The payload and all header fields except index are constant. The XOR
     * difference in CRC for each index bit can be combined linearly. */
    for(unsigned int bit = 0; bit < SPI_BATCH_INDEX_BITS; ++bit)
    {
        sfile_frame(frame, SFILE_MASTER, SFILE_DATA, SPI_BATCH_ID, 1u << bit, SPI_BATCH_SLOTS, SFILE_DATA_BYTES);
        index_delta[bit] = base_crc ^ swap_u16(frame + SFILE_CRC_OFFSET);
    }
    return base_crc;
}

static void spi_batch_set_index(uint8_t *frame, unsigned int index, uint16_t crc, const uint16_t *index_delta)
{
    sfile_put32(frame + 8, index);
    for(unsigned int bit = 0; index; ++bit, index >>= 1)
    {
        if(index & 1u)
        {
            crc ^= index_delta[bit];
        }
    }
    sfile_put16(frame + SFILE_CRC_OFFSET, crc);
}

static bool spi_batch_used;

/* On failure, reuse the now-unused TX allocation and retain it until reboot.
 * No extra static SRAM, shell stack, or failure-time allocation is needed. */
struct spi_batch_fault {
    bool valid;
    unsigned int round, index, batch_slot;
    uint32_t dma_completed;
    int dma_ret, close_ret;
    uint8_t ack[SWAP_BLOCK_SIZE], dma[SWAP_BLOCK_SIZE];
};
_Static_assert(sizeof(struct spi_batch_fault) <= SPI_BATCH_SLOTS * SWAP_BLOCK_SIZE,
               "fault snapshot must fit in the stopped TX allocation");
static struct spi_batch_fault *spi_batch_first_bad;

static void spi_batch_bad_field(const struct shell *sh, const char *field,
                                uint32_t actual, uint32_t expected)
{
    if(actual != expected)
    {
        shell_print(sh, "SPI BATCH10 ACK_CHECK %s actual=%08x expected=%08x FAIL",
                    field, (unsigned int)actual, (unsigned int)expected);
    }
}

static void spi_batch_dump_bad(const struct shell *sh)
{
    const uint8_t *p = spi_batch_first_bad->ack;
    unsigned int len = swap_u16(p + 14);

    shell_print(sh, "SPI BATCH10 FIRST_BAD round=%u index=%u frame=%u batch_slot=%u close_ret=%d",
                spi_batch_first_bad->round, spi_batch_first_bad->index, spi_batch_first_bad->index + 1u,
                spi_batch_first_bad->batch_slot, spi_batch_first_bad->close_ret);
    spi_batch_bad_field(sh, "direction", p[0], SFILE_SLAVE);
    spi_batch_bad_field(sh, "version", p[1], SFILE_VERSION);
    spi_batch_bad_field(sh, "reserved", p[3], 0u);
    spi_batch_bad_field(sh, "command", p[2], SFILE_ACK);
    spi_batch_bad_field(sh, "id", sfile_u32(p + 4), SPI_BATCH_ID);
    spi_batch_bad_field(sh, "blocks", sfile_u32(p + 8), SPI_BATCH_BLOCKS);
    spi_batch_bad_field(sh, "slots", swap_u16(p + 12), SPI_BATCH_SLOTS);
    spi_batch_bad_field(sh, "length", len, 4u);
    spi_batch_bad_field(sh, "payload_crc32", sfile_u32(p + SFILE_HEADER), SPI_BATCH_CRC);
    if(len <= SFILE_DATA_BYTES)
    {
        unsigned int received = swap_u16(p + SFILE_CRC_OFFSET);
        unsigned int calculated = swap_crc(p, SFILE_HEADER + len);
        shell_print(sh, "SPI BATCH10 ACK_CRC16 received=%04x calculated=%04x %s",
                    received, calculated, received == calculated ? "PASS" : "FAIL");
    }
    else
    {
        shell_print(sh, "SPI BATCH10 ACK_CRC16 received=%04x calculated=unavailable length=%u max=%u",
                    (unsigned int)swap_u16(p + SFILE_CRC_OFFSET), len, SFILE_DATA_BYTES);
    }
    shell_print(sh, "SPI BATCH10 ACK_BEGIN bytes=%u", SWAP_BLOCK_SIZE);
    shell_hexdump(sh, p, SWAP_BLOCK_SIZE);
    shell_print(sh, "SPI BATCH10 ACK_END");
    shell_print(sh, "SPI BATCH10 DMA_SNAPSHOT ret=%d completed=%u",
                spi_batch_first_bad->dma_ret, (unsigned int)spi_batch_first_bad->dma_completed);
    if(!spi_batch_first_bad->dma_ret)
    {
        unsigned int differences = 0, first = SWAP_BLOCK_SIZE;
        for(unsigned int i = 0; i < SWAP_BLOCK_SIZE; ++i)
        {
            if(p[i] != spi_batch_first_bad->dma[i])
            {
                if(!differences)
                {
                    first = i;
                }
                ++differences;
            }
        }
        shell_print(sh, "SPI BATCH10 DMA_COMPARE slot=%u different_bytes=%u first_offset=%u (512=none)",
                    (unsigned int)((spi_batch_first_bad->dma_completed - 1u) & 1u), differences, first);
        shell_print(sh, "SPI BATCH10 DMA_BEGIN bytes=%u", SWAP_BLOCK_SIZE);
        shell_hexdump(sh, spi_batch_first_bad->dma, SWAP_BLOCK_SIZE);
        shell_print(sh, "SPI BATCH10 DMA_END");
    }
}

static int spi_batch_run(const struct shell *sh, uint32_t *run_ms, unsigned int round, bool fault_trigger)
{
    const struct device *dev;
    const struct spi_config config = {
        .frequency = SPI_BATCH_HZ,
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8),
    };
    uint8_t (*tx)[SWAP_BLOCK_SIZE];
    uint16_t index_delta[SPI_BATCH_INDEX_BITS], base_crc;
    uint32_t start, elapsed = 0, wait_us;
    unsigned int blocks = 0;
    bool captured = false;
    int ret, cleanup;
#ifndef SPI_LINK_BATCH_FAULT_GPIO
    (void)fault_trigger;
#endif

    if(spi_batch_first_bad || (s_ready_used && !spi_batch_used) || s_swap_file_used)
    {
        return -EPERM;
    }

    dev = device_get_binding(CONFIG_SPI_2_NAME);
    if(!dev)
    {
        return -ENODEV;
    }
    tx = k_heap_alloc(&sys_mem_pool, SPI_BATCH_SLOTS * SWAP_BLOCK_SIZE, K_NO_WAIT);
    if(!tx)
    {
        return -ENOMEM;
    }

    base_crc = spi_batch_template(tx[0], index_delta);
    for(unsigned int slot = 1; slot < SPI_BATCH_SLOTS; ++slot)
    {
        memcpy(tx[slot], tx[0], SWAP_BLOCK_SIZE);
    }

    sys_wake_lock(FULL_WAKE_LOCK);
    ret = swap_ready_begin();
    if(ret)
    {
        goto release;
    }
    spi_batch_used = true;
    ret = spi_acts_spi2_circular_open(dev, &config);
    if(ret)
    {
        goto release_ready;
    }

    start = k_uptime_get_32();
    while(blocks < SPI_BATCH_BLOCKS)
    {
        for(unsigned int slot = 0; slot < SPI_BATCH_SLOTS; ++slot)
        {
            spi_batch_set_index(tx[slot], blocks + slot, base_crc, index_delta);
        }

        ret = swap_ready_wait(&wait_us);
        if(ret)
        {
            break;
        }
        swap_ready_consume();
        for(unsigned int slot = 0; slot < SPI_BATCH_SLOTS; ++slot)
        {
            ret = spi_acts_spi2_circular_transfer(dev, tx[slot], s_swap_rx);
            if(ret)
            {
                break;
            }
            /* The first reply identifies the experimental mode before the host
             * spends the rest of the batch credit. */
            if(!sfile_valid(s_swap_rx, SFILE_SLAVE) || s_swap_rx[2] != SFILE_ACK ||
               sfile_u32(s_swap_rx + 4) != SPI_BATCH_ID || sfile_u32(s_swap_rx + 8) != SPI_BATCH_BLOCKS ||
               swap_u16(s_swap_rx + 12) != SPI_BATCH_SLOTS || swap_u16(s_swap_rx + 14) != 4u ||
               sfile_u32(s_swap_rx + SFILE_HEADER) != SPI_BATCH_CRC)
            {
#ifdef SPI_LINK_BATCH_FAULT_GPIO
                if(fault_trigger)
                {
                    /* Raise the marker before copying the ACK or logging. */
                    sys_write32(1u << (SPI_LINK_BATCH_FAULT_GPIO % 32u), GPION_BSR(SPI_LINK_BATCH_FAULT_GPIO));
                }
#endif
                if(!spi_batch_first_bad)
                {
                    spi_batch_first_bad = (struct spi_batch_fault *)tx;
                    memset(spi_batch_first_bad, 0, sizeof(*spi_batch_first_bad));
                    memcpy(spi_batch_first_bad->ack, s_swap_rx, SWAP_BLOCK_SIZE);
                    spi_batch_first_bad->dma_ret = spi_acts_spi2_circular_snapshot(
                        dev, spi_batch_first_bad->dma, &spi_batch_first_bad->dma_completed);
                    spi_batch_first_bad->round = round;
                    spi_batch_first_bad->index = blocks;
                    spi_batch_first_bad->batch_slot = slot;
                    spi_batch_first_bad->valid = true;
                    captured = true;
                }
                ret = -EBADMSG;
                break;
            }
            ++blocks;
        }
        if(ret)
        {
            break;
        }
    }
    if(!ret)
    {
        /* The 503 grants this token only after CRC32 and DMA rearm succeed.
         * Leave it unconsumed for the next invocation of spi2batch. */
        ret = swap_ready_wait(&wait_us);
    }
    elapsed = k_uptime_get_32() - start;

    cleanup = spi_acts_spi2_circular_close(dev);
    if(captured)
    {
        spi_batch_first_bad->close_ret = cleanup;
    }
    if(!ret)
    {
        ret = cleanup;
    }
release_ready:
    ret = swap_ready_end(ret);
release:
    sys_wake_unlock(FULL_WAKE_LOCK);
    if(!captured)
    {
        k_heap_free(&sys_mem_pool, tx);
    }
    *run_ms = elapsed;
    if(captured)
    {
        spi_batch_dump_bad(sh);
    }
    shell_print(sh, "SPI BATCH10 V1.9 blocks=%u bytes=%u ms=%u Bps=%u expected_crc=%08x ret=%d %s",
                blocks, blocks * SFILE_DATA_BYTES, elapsed,
                !ret && elapsed ? (uint32_t)((uint64_t)blocks * SFILE_DATA_BYTES * 1000u / elapsed) : 0u,
                (unsigned int)SPI_BATCH_CRC, ret, ret ? "FAIL" : "PASS");
    return ret;
}

static int shell_spi2batch(const struct shell *sh, size_t argc, char *argv[])
{
    uint32_t elapsed;

    if(argc == 1u)
    {
        return spi_batch_run(sh, &elapsed, 1u, false);
    }
    bool fault_trigger = false;
#ifdef SPI_LINK_BATCH_FAULT_GPIO
    uint32_t saved_ctl = 0;
    if(argc == 3u && !strcmp(argv[2], "trigger"))
    {
        fault_trigger = true;
    }
#endif
    if(argc != 2u && !fault_trigger)
    {
        return -EINVAL;
    }
    unsigned int rounds = 0;
    for(const char *p = argv[1]; *p; ++p)
    {
        if(*p < '0' || *p > '9')
        {
            return -EINVAL;
        }
        rounds = rounds * 10u + (unsigned int)(*p - '0');
        if(rounds > SPI_BATCH_MAX_RUNS)
        {
            return -EINVAL;
        }
    }
    if(!rounds)
    {
        return -EINVAL;
    }

    const uint64_t payload_ms = (uint64_t)SPI_BATCH_BLOCKS * SFILE_DATA_BYTES * 1000u;
    const uint32_t limit10_ms = (uint32_t)(payload_ms / 1250000u);
    const uint32_t limit11_ms = (uint32_t)(payload_ms / 1375000u);
    uint64_t total_ms = 0;
    uint32_t min_ms = UINT32_MAX, max_ms = 0;
    unsigned int passed = 0, below10 = 0, at11 = 0;
    int ret = 0;

#ifdef SPI_LINK_BATCH_FAULT_GPIO
    if(fault_trigger)
    {
        if(spi_batch_first_bad)
        {
            return -EPERM;
        }
        const unsigned int pin = SPI_LINK_BATCH_FAULT_GPIO;
        saved_ctl = sys_read32(GPION_CTL(pin));
        if(saved_ctl & (GPIO_CTL_MFP_MASK | GPIO_CTL_GPIO_OUTEN | GPIO_CTL_GPIO_INEN | GPIO_CTL_INTC_EN))
        {
            shell_error(sh, "SPI BATCH10 trigger GPIO%u busy", pin);
            return -EBUSY;
        }
        sys_write32(1u << (pin % 32u), GPION_BRR(pin));
        sys_write32(saved_ctl | GPIO_CTL_GPIO_OUTEN, GPION_CTL(pin));
        shell_print(sh, "SPI BATCH10 FAULT_TRIGGER GPIO%u rising", pin);
    }
#endif

    for(unsigned int round = 1; round <= rounds; ++round)
    {
        shell_print(sh, "SPI BATCH10 AUTO round=%u/%u", round, rounds);
        ret = spi_batch_run(sh, &elapsed, round, fault_trigger);
        if(ret)
        {
            break;
        }

        ++passed;
        total_ms += elapsed;
        if(elapsed < min_ms)
        {
            min_ms = elapsed;
        }
        if(elapsed > max_ms)
        {
            max_ms = elapsed;
        }
        below10 += !elapsed || elapsed > limit10_ms;
        at11 += elapsed && elapsed <= limit11_ms;
        if(round < rounds)
        {
            /* Give the 503 time to print its round summary before the
             * next measured run starts. READY is held across this gap. */
            k_msleep(SPI_BATCH_RUN_GAP_MS);
        }
    }

#ifdef SPI_LINK_BATCH_FAULT_GPIO
    if(fault_trigger)
    {
        const unsigned int pin = SPI_LINK_BATCH_FAULT_GPIO;
        sys_write32(saved_ctl, GPION_CTL(pin));
        sys_write32(1u << (pin % 32u), GPION_BRR(pin));
    }
#endif
    shell_print(sh, "SPI BATCH10 AUTO requested=%u passed=%u min_ms=%u avg_ms=%u max_ms=%u below10=%u at11=%u ret=%d %s",
                rounds, passed, passed ? min_ms : 0u, passed ? (uint32_t)(total_ms / passed) : 0u,
                max_ms, below10, at11, ret, ret ? "STOP" : "DONE");
    return ret;
}
