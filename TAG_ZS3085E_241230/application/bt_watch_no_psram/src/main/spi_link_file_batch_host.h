/* FILE10: existing file semantics over bounded, variable-length DMA credits. */
#include "spi_link_file_batch_protocol.h"

struct sfile10_batch_timing {
    uint64_t ready_us, exchange_us;
    uint32_t waits, ready_max_us;
};

struct sfile10_sender {
    struct sfile_sender file;
    uint8_t (*tx)[SWAP_BLOCK_SIZE];
    struct sfile10_batch_timing data_timing, control_timing;
    struct sfile_data_timing prepare_timing;
    uint64_t prepare_us, envelope_us;
    uint32_t sequence, batches, ready_us, invalid_acks, control_retries;
    uint32_t final_ready_us;
    unsigned int group_limit;
    bool link_failed;
};

static bool sfile10_used;
static uint32_t sfile10_next_sequence = 1u, sfile10_next_tid = 1u;

static int sfile10_exchange(struct sfile10_sender *b, unsigned int count,
                            struct sfile10_batch_timing *timing)
{
    uint32_t waited;
    int ret;

    if(count < 2u || count > SFILE10_SLOTS || !b->sequence || b->link_failed)
    {
        return -EINVAL;
    }
    uint32_t started = k_cycle_get_32();
    for(unsigned int slot = 0; slot < count; ++slot)
    {
        sfile10_stamp(b->tx[slot], b->sequence, count, slot);
    }
    b->envelope_us += k_cyc_to_us_floor32(k_cycle_get_32() - started);
    ret = swap_ready_wait_timeout(&waited, 2000u);
    b->ready_us += waited;
    timing->ready_us += waited;
    ++timing->waits;
    if(waited > timing->ready_max_us) timing->ready_max_us = waited;
    if(!ret)
    {
        swap_ready_consume();
        started = k_cycle_get_32();
        for(unsigned int slot = 0; slot < count; ++slot)
        {
            ret = spi_acts_spi2_circular_transfer(b->file.dev, b->tx[slot], s_swap_rx);
            if(ret) break;
            ++b->file.transfers;
        }
        timing->exchange_us += k_cyc_to_us_floor32(k_cycle_get_32() - started);
    }
    if(ret)
    {
        b->link_failed = true;
        return ret;
    }
    ++b->sequence;
    ++b->batches;
    return 0;
}

/* Commands are idempotent under the same tid/index/request. A corrupted or
 * missing reply causes another QUERY, then a bounded resend of the command.
 * Always finish the two-frame credit before inspecting the reply. */
static int sfile10_control(struct sfile10_sender *b, uint8_t command, uint32_t index,
                           const uint8_t *body, unsigned int length)
{
    struct sfile_sender *x = &b->file;
    uint32_t start = k_uptime_get_32();
    uint32_t timeout = command == SFILE_FINISH ? 120000u : 2000u;
    unsigned int missed = 0;
    bool verifying = false;
    if(++x->request == 0) ++x->request;

    for(unsigned int attempt = 0; ; ++attempt)
    {
        bool send_command = !verifying && !(attempt % 4u);
        if(send_command && length) memcpy(b->tx[0] + SFILE_HEADER, body, length);
        sfile_frame(b->tx[0], SFILE_MASTER, send_command ? command : SFILE_QUERY,
                    x->tid, index, x->request, send_command ? length : 0);
        sfile_frame(b->tx[1], SFILE_MASTER, SFILE_QUERY, x->tid, index, x->request, 0);
        int ret = sfile10_exchange(b, 2u, &b->control_timing);
        if(ret) return ret;
        if(attempt > 1u) ++b->control_retries;

        bool matches;
        if(command == SFILE10_HELLO)
        {
            matches = sfile_valid(s_swap_rx, SFILE_SLAVE) && s_swap_rx[2] == SFILE10_HELLO &&
                      sfile_u32(s_swap_rx + 4) == x->tid && !sfile_u32(s_swap_rx + 8) &&
                      swap_u16(s_swap_rx + 12) == x->request && swap_u16(s_swap_rx + 14) == 4u &&
                      sfile_u32(s_swap_rx + SFILE_HEADER) == SFILE10_COOKIE;
            if(matches) return 0;
        }
        else
        {
            matches = s_swap_rx[2] == SFILE_ACK && sfile_u32(s_swap_rx + 4) == x->tid &&
                      sfile_u32(s_swap_rx + 8) == index && swap_u16(s_swap_rx + 12) == x->request &&
                      swap_u16(s_swap_rx + 14) == SFILE10_ACK_BYTES && s_swap_rx[SFILE_HEADER] == command &&
                      sfile_valid(s_swap_rx, SFILE_SLAVE);
            if(matches && s_swap_rx[SFILE_HEADER + 1] != SFILE_BUSY)
            {
                int status = s_swap_rx[SFILE_HEADER + 1];
                if(status == SFILE_OK && (command == SFILE_START || command == SFILE_START_RAM))
                {
                    unsigned int group = s_swap_rx[SFILE_HEADER + SFILE10_ACK_GROUP];
                    if(group != SFILE_GROUP && group != SFILE10_GROUP_MAX) return -EBADMSG;
                    b->group_limit = group;
                }
                return status;
            }
            if(matches) verifying = true;
        }
        if(!sfile_valid(s_swap_rx, SFILE_SLAVE)) ++b->invalid_acks;
        missed = matches ? 0u : missed + 1u;
        if(missed >= 16u || (uint32_t)(k_uptime_get_32() - start) >= timeout) break;
    }
    return -ETIMEDOUT;
}

static int sfile10_flush(struct sfile10_sender *b, unsigned int count)
{
    if(!count) return 0;
    if(count == 1u)
    {
        sfile_frame(b->tx[1], SFILE_MASTER, SFILE_IDLE, b->file.tid, 0, 0, 0);
        count = 2u;
    }
    return sfile10_exchange(b, count, &b->data_timing);
}

static int sfile10_body(struct sfile10_sender *b)
{
    struct sfile_sender *x = &b->file;
    uint32_t blocks = (x->size + SFILE_DATA_BYTES - 1u) / SFILE_DATA_BYTES;
    if(!b->group_limit) return -EINVAL;
    for(uint32_t first = 0; first < blocks; first += b->group_limit)
    {
        unsigned int remaining = blocks - first;
        unsigned int count = remaining < b->group_limit ? remaining : b->group_limit;
        uint8_t bitmap[SFILE10_BITMAP] = {0};
        for(unsigned int round = 0; ; ++round)
        {
            unsigned int staged = 0;
            for(unsigned int i = 0; i < count; ++i)
            {
                if(round && sfile_bit(bitmap, i)) continue;
                uint32_t started = k_cycle_get_32();
                int ret = sfile_prepare_data_measured(x, b->tx[staged], first + i, round != 0, &b->prepare_timing);
                b->prepare_us += k_cyc_to_us_floor32(k_cycle_get_32() - started);
                if(ret) return ret;
                if(++staged == SFILE10_SLOTS)
                {
                    ret = sfile10_flush(b, staged);
                    if(ret) return ret;
                    staged = 0;
                }
            }
            int ret = sfile10_flush(b, staged);
            if(ret) return ret;
            ret = sfile10_control(b, SFILE_GROUP_END, first, NULL, 0);
            if(ret == SFILE_OK) break;
            if(ret != SFILE_MISSING) return ret;
            if(round == 3u) return -EBADMSG;
            memcpy(bitmap, s_swap_rx + SFILE_HEADER + 2u, sizeof(bitmap));
        }
        ++x->groups;
    }
    return 0;
}

static int sfile10_run(const struct shell *sh, struct sfile_sender file, const char *name,
                       uint8_t fault, bool force_flash)
{
    const struct spi_config config = {
        .frequency = SFILE10_HZ,
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8),
    };
    struct sfile10_sender b = {.file = file, .sequence = sfile10_next_sequence};
    unsigned int name_len = name ? strlen(name) : 0u;
    uint8_t params[4u + SFILE_NAME_MAX];
    uint32_t start = 0, elapsed = 0;
    bool crc_sram = false;
    uint32_t *pattern = NULL;
    int ret, cleanup;

    if((s_ready_used && !sfile10_used) || s_ready_faulted ||
       (name && !sfile_name_valid((const uint8_t *)name, name_len))) return -EPERM;
    b.file.dev = device_get_binding(CONFIG_SPI_2_NAME);
    if(!b.file.dev) return -ENODEV;
    b.tx = k_heap_alloc(&sys_mem_pool, SFILE10_SLOTS * SWAP_BLOCK_SIZE, K_NO_WAIT);
    if(!b.tx) return -ENOMEM;
    memset(b.tx, 0, SFILE10_SLOTS * SWAP_BLOCK_SIZE);
    b.file.shell = sh;
    b.file.tid = sfile10_next_tid++;
    b.file.crc = UINT32_MAX;
    if(!b.file.tid || !b.sequence)
    {
        k_heap_free(&sys_mem_pool, b.tx);
        return -EOVERFLOW;
    }
    sys_wake_lock(FULL_WAKE_LOCK);
    ret = swap_ready_begin();
    if(ret) goto release;
    sfile10_used = s_swap_file_used = true;
    ret = spi_acts_spi2_circular_open(b.file.dev, &config);
    if(ret) goto ready_end;
    start = k_uptime_get_32();
    if(!force_flash)
    {
        b.file.crc_cache = k_heap_alloc(&sys_mem_pool, sizeof(*b.file.crc_cache), K_NO_WAIT);
        if(b.file.crc_cache)
        {
            sfile10_crc_cache_init(b.file.crc_cache);
            crc_sram = true;
        }
    }
    if(!name)
    {
        pattern = k_heap_alloc(&sys_mem_pool, SFILE10_PATTERN_WORDS * sizeof(*pattern), K_NO_WAIT);
        if(pattern)
        {
            sfile10_init_pattern(pattern);
            b.file.source = pattern;
            b.file.read_block = sfile10_read_generated;
        }
    }

    sfile_put32(params, SFILE10_COOKIE);
    params[4] = fault;
    ret = sfile10_control(&b, SFILE10_HELLO, 0, params, 5u);
    if(!ret)
    {
        sfile_put32(params, b.file.size);
        if(name_len) memcpy(params + 4, name, name_len);
        ret = sfile10_control(&b, name ? SFILE_START : SFILE_START_RAM, 0, params, 4u + name_len);
    }
    if(!ret) ret = sfile10_body(&b);
    if(!ret)
    {
        sfile_put32(params, b.file.crc ^ UINT32_MAX);
        ret = sfile10_control(&b, SFILE_FINISH, 0, params, 4u);
    }
    if(!ret)
    {
        /* Leave the next credit unconsumed for the next shell invocation. */
        ret = swap_ready_wait_timeout(&b.final_ready_us, 2000u);
        b.ready_us += b.final_ready_us;
    }
    elapsed = k_uptime_get_32() - start;
    if(ret && !b.link_failed)
    {
        (void)sfile10_control(&b, SFILE_ABORT, 0, NULL, 0);
    }
    sfile10_next_sequence = b.sequence;
    cleanup = spi_acts_spi2_circular_close(b.file.dev);
    if(!ret) ret = cleanup;
ready_end:
    ret = swap_ready_end(ret);
release:
    sys_wake_unlock(FULL_WAKE_LOCK);
    if(crc_sram) k_heap_free(&sys_mem_pool, b.file.crc_cache);
    bool word_source = pattern != NULL;
    if(word_source) k_heap_free(&sys_mem_pool, pattern);
    k_heap_free(&sys_mem_pool, b.tx);
    uint32_t bps = !ret && elapsed ? (uint32_t)((uint64_t)b.file.size * 1000u / elapsed) : 0u;
    shell_print(sh, "SPI FILE10 V1.6 tid=%u bytes=%u ms=%u Bps=%u crc32=%08x frames=%u batches=%u ready_us=%u resent=%u ack_bad=%u retries=%u ret=%d %s",
                b.file.tid, b.file.size, elapsed, bps, b.file.crc ^ UINT32_MAX,
                b.file.transfers, b.batches, b.ready_us, b.file.resent, b.invalid_acks,
                b.control_retries, ret, ret ? "FAIL" : "PASS");
    shell_print(sh, "SPI FILE10 bad_block=%u repaired=%u ack_fault=%u target10=%s limit_ms=%u",
                b.file.bad_block, b.file.repaired_bad_block, fault,
                bps >= 1250000u ? "PASS" : "BELOW", (uint32_t)((uint64_t)b.file.size * 8u / 10000u));
    shell_print(sh, "SPI FILE10 HOST tid=%u data_waits=%u data_ready_us=%llu data_max_us=%u data_exchange_us=%llu",
                b.file.tid, b.data_timing.waits, (unsigned long long)b.data_timing.ready_us,
                b.data_timing.ready_max_us, (unsigned long long)b.data_timing.exchange_us);
    shell_print(sh, "SPI FILE10 HOST tid=%u ctl_waits=%u ctl_ready_us=%llu ctl_max_us=%u ctl_exchange_us=%llu",
                b.file.tid, b.control_timing.waits, (unsigned long long)b.control_timing.ready_us,
                b.control_timing.ready_max_us, (unsigned long long)b.control_timing.exchange_us);
    shell_print(sh, "SPI FILE10 HOST tid=%u prepare_us=%llu envelope_us=%llu final_ready_us=%u group=%u",
                b.file.tid, (unsigned long long)b.prepare_us, (unsigned long long)b.envelope_us,
                b.final_ready_us, b.group_limit);
    shell_print(sh, "SPI FILE10 HOST tid=%u source_us=%llu checksum_us=%llu crc_mem=%s source=%s",
                b.file.tid, (unsigned long long)b.prepare_timing.source_us,
                (unsigned long long)b.prepare_timing.checksum_us, crc_sram ? "sram" : "flash",
                name ? "file" : (word_source ? "word" : "byte"));
    if(b.data_timing.waits || b.control_timing.waits)
    {
        shell_print(sh, "SPI FILE10 HOST tid=%u ready_irq_pairs=%u ready_pre_irq_us=%llu ready_post_irq_us=%llu",
                    b.file.tid, s_ready_diag.n, (unsigned long long)s_ready_diag.pre_us,
                    (unsigned long long)s_ready_diag.post_us);
    }
    return ret;
}

static bool sfile10_number(const char *s, uint32_t *value)
{
    uint32_t n = 0;
    if(!*s) return false;
    do {
        if(*s < '0' || *s > '9' || n > (UINT32_MAX - (unsigned int)(*s - '0')) / 10u) return false;
        n = n * 10u + (unsigned int)(*s++ - '0');
    } while(*s);
    *value = n;
    return true;
}

static int shell_spi2ram10(const struct shell *sh, size_t argc, char *argv[])
{
    struct sfile_sender x = {.read_block = sfile_read_generated, .bad_block = UINT32_MAX};
    uint32_t blocks;
    uint8_t fault = 0;
    bool force_flash = false;
    if(argc < 2u || argc > 5u || !sfile10_number(argv[1], &blocks) || !blocks || blocks > 10000u) return -EINVAL;
    for(unsigned int i = 2; i < argc; ++i)
    {
        if(!strcmp(argv[i], "--ack-crc") && !fault) fault = SFILE10_ACK_CRC;
        else if(!strcmp(argv[i], "--ack-drop") && !fault) fault = SFILE10_ACK_DROP;
        else if(!strcmp(argv[i], "--crc-flash") && !force_flash) force_flash = true;
        else if(x.bad_block != UINT32_MAX || !sfile10_number(argv[i], &x.bad_block) || x.bad_block >= blocks) return -EINVAL;
    }
    x.size = blocks * SFILE_DATA_BYTES;
    return sfile10_run(sh, x, NULL, fault, force_flash);
}

static int shell_spi2file10(const struct shell *sh, size_t argc, char *argv[])
{
    struct sfile_file_source source = {0};
    struct sfile_sender x = {.read_block = sfile_read_file, .source = &source, .bad_block = UINT32_MAX};
    if(argc != 3u) return -EINVAL;
    fs_file_t_init(&source.file);
    int ret = fs_open(&source.file, argv[1], FS_O_READ);
    if(ret) return ret;
    ret = fs_seek(&source.file, 0, FS_SEEK_END);
    if(!ret)
    {
        off_t size = fs_tell(&source.file);
        if(size < 0 || (uint64_t)size > SFILE_MAX_SIZE) ret = -EFBIG;
        else
        {
            x.size = (uint32_t)size;
            ret = fs_seek(&source.file, 0, FS_SEEK_SET);
            if(!ret) ret = sfile10_run(sh, x, argv[2], 0, false);
        }
    }
    int cleanup = fs_close(&source.file);
    return ret ? ret : cleanup;
}
