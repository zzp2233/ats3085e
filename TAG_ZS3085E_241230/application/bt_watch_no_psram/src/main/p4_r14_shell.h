BUILD_ASSERT(sizeof(struct p4_local_job) <= 8536u);
#include "p4_upload_watermarks.h"
#include "launcher_app.h"
#include "p4_clock.h"

static void r14_log(const struct shell *sh, const char *phase, const struct r14_sample *s, uint32_t ms)
{
    shell_print(sh, "P4R14 %s active=%u focus=%u req=%u cb=%u work=%u paint=%u layout=%u blocked=%u invalid=%u fault=%u ms=%u",
                phase, s->active, s->focused, s->requested, s->cb, s->work, s->paint,
                s->layout, s->blocked, s->invalid, s->fault, ms);
}

static int shell_p4clock(const struct shell *sh, size_t argc, char *argv[])
{
    struct r14_sample s;
    if (argc != 1)
        return -EINVAL;
    r14_snapshot(&s);
    r14_log(sh, "STATUS", &s, k_uptime_get_32());
    return s.fault ? -EIO : 0;
}

static __attribute__((noinline)) int r14_mode(size_t argc, char *argv[])
{
    if (argc != 3 || strcmp(argv[1], "8"))
        return 0;
    if (!strcmp(argv[2], "ready-1s"))
        return 1;
    if (!strcmp(argv[2], "ready-off") || !strcmp(argv[2], "ready"))
        return 2;
    return 0;
}

struct r14_run {
    struct r14_sample before, after;
    uint32_t begin, end, finish;
    int setup, clean;
};

static __attribute__((noinline)) void r14_report(const struct shell *sh, struct r14_run *r,
                                                 int mode, uint32_t tid, uint32_t start)
{
    struct r14_sample *a = &r->after, *b = &r->before;
    r14_log(sh, "PRE", b, r->begin);
    r14_log(sh, "OFF", a, r->finish);
    shell_print(sh, "P4R14 RUN tid=%u mode=%s period=%u effective=%u rtc=unused setup=%d clean=%d cb=%u work=%u paint=%u invalid=%u",
                tid, mode == 1 ? "A" : "B", mode == 1 ? 1000 : 0,
                mode == 1 && !r->setup && !a->invalid, r->setup, r->clean,
                a->cb-b->cb, a->work-b->work, a->paint-b->paint, a->invalid);
    shell_print(sh, "P4R14 TIME tid=%u enter=%u transfer=%u exit=%u total=%u",
                tid, start-r->begin, r->end-start, r->finish-r->end, r->finish-r->begin);
}


static __attribute__((noinline)) void r11_report(const struct shell *sh, uint32_t tid, int ret)
{
    struct r11_trace *d = &r11_storage.trace;
    shell_print(sh, "P4R11 DMA tid=%u batches=%u overflow=%u read65=%u extra=%u ret=%d",
                tid, d->batches, d->overflow, d->cost, d->overhead, ret);
    for(unsigned int i = 0; i < ARRAY_SIZE(d->m); ++i) {
        const struct r11_metric *m = &d->m[i];
        shell_print(sh, "P4R11 SEG i=%u n=%u cy=%u max=%u frame=%u slow=%u slowcy=%u",
                    i, m->n, m->cycles, m->peak, m->peak_frame, m->slow, m->slow_cycles);
    }
    r12_report(sh, tid);
    p4_clear_memory(d, sizeof(*d));
}
BUILD_ASSERT((P4_GAP_FILE_BYTES + SFILE_GROUP * SFILE_DATA_BYTES - 1u) /
             (SFILE_GROUP * SFILE_DATA_BYTES) == P4_WAIT_GROUPS);
#if P4_FILE10_PACKED_SHORT
static int shell_p4packed(const struct shell *sh, size_t argc, char *argv[])
{
    /* Full-size offline runs use START_SHORT only. No manifest, URL or HTTP. */
    const int mode = r14_mode(argc, argv);
    const bool full = argc == 3u && !strcmp(argv[1], "8") &&
                      (!strcmp(argv[2], "full") || mode || !strcmp(argv[2], "burst"));
    if(argc < 3u || argc > 4u || (!full && strcmp(argv[1], "4") && strcmp(argv[1], "8")) ||
       (argc == 4u && strcmp(argv[3], "crc")))
        return -EINVAL;
    uint32_t size;
    if(full)
        size = P4_GAP_FILE_BYTES;
    else if(!strcmp(argv[2], "first"))
        size = 10u * SFILE_DATA_BYTES;
    else if(!strcmp(argv[2], "tail"))
        size = 20u * SFILE_DATA_BYTES + 386u;
    else if(!strcmp(argv[2], "groups"))
        size = 120u * SFILE_DATA_BYTES + 386u;
    else
        return -EINVAL;
    if(argc == 4u && size < 18u * SFILE_DATA_BYTES)
        return -EINVAL;

    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
        return -EBUSY;
    struct p4_local_job *job = k_heap_alloc(&sys_mem_pool, sizeof(*job), K_NO_WAIT);
    if(!job)
    {
        k_mutex_unlock(&p4_local_lock);
        return -ENOMEM;
    }
    p4_spi_bind(&job->spi, sh);
    fs_file_t_init(&job->source.file);
    const char *path = full ? "/NOR:/p4large35.m4a" : "/NOR:/p4pack.bin";
    int ret = fs_open(&job->source.file, path, FS_O_READ);
    if(!ret)
    {
        job->source.position = 0;
        struct p4_record *record = &job->spi.record;
        record->size = size;
        job->source.size = size;
        record->source = &job->source;
        record->read = p4_local_read;
        struct p4_spi_context *c = &job->spi.context;
        c->source.record = record;
        struct sfile_sender *sender = &c->sender;
        sender->delivery_command = P4_FILE10_START_SHORT;
        sender->size = size;
        sender->source = &c->source;
        sender->read_block = p4_spi_read;
        sender->bad_block = UINT32_MAX;
        sender->put_file10 = true;
        sender->file10_hz = !strcmp(argv[1], "4") ? SFILE_HTTPS_HZ : P4_FILE10_DATA_HZ;
        sender->file10_frames = (uint8_t (*)[SWAP_BLOCK_SIZE])job->spi.work.response;
        sender->file10_test = argc == 4u ? P4_FILE10_BAD_DATA : P4_FILE10_NORMAL;
        if(full)
        {
            sender->file10_hz = P4_WAIT_TRIAL_HZ;
            sender->wait_log = k_heap_alloc(&sys_mem_pool, sizeof(*sender->wait_log), K_NO_WAIT);
            if(!sender->wait_log)
                ret = -ENOMEM;
            else
            {
                memset(p4_wait_static, 0, sizeof(p4_wait_static));
                memset(sender->wait_log, 0, sizeof(*sender->wait_log));
                sender->wait_log->candidate = strcmp(argv[2], "full") != 0;
                sender->wait_log->burst = !strcmp(argv[2], "burst");
            }
        }
        const bool trace = mode && !ret;
        struct r14_run trial;
        if(trace) {
            r11_init();
            r14_snapshot(&trial.before);
            trial.begin = k_uptime_get_32();
            ret = trial.setup = r14_begin(mode == 1);
        }
        uint32_t start = k_uptime_get_32();
        if(!ret)
            ret = sfile_run_context(sh, sender, NULL, true, SFILE_HTTPS_HZ);
        if(trace) {
            trial.end = k_uptime_get_32();
            trial.clean = trial.setup ? 0 : r14_end();
            trial.finish = k_uptime_get_32();
            r14_snapshot(&trial.after);
            if(!ret)
                ret = trial.clean;
        }
        if(full && sender->wait_log)
        {
            struct p4_wait_log *d = sender->wait_log;
            unsigned int skip = 0;
            for(unsigned int g = 0; g < P4_WAIT_GROUPS; ++g)
                skip += p4_wait_group(d, g)->skipped;
            if(!ret && (d->overflow || d->count != P4_WAIT_GROUPS || d->missing ||
                        gap_host.overflow || gap_host.later_n != 636u || sender->resent ||
                        sender->file10_credits != 707u || sender->invalid_replies ||
                        skip != (d->candidate ? 70u : 0u)))
                ret = -EBADMSG;
            shell_print(sh, "P4R8 LOCAL tid=%u mode=%s ms=%u groups=%u skip=%u ret=%d",
                        sender->tid, argv[2], k_uptime_get_32() - start, d->count, skip, ret);
            gap_host.enabled = false;
            p4_clear_memory(d, sizeof(*d));
            k_heap_free(&sys_mem_pool, d);
            sender->wait_log = NULL;
        }
        if(trace) {
            r14_report(sh, &trial, mode, sender->tid, start);
            r11_report(sh, sender->tid, ret);
        }
        const int closed = fs_close(&job->source.file);
        if(!ret && argc == 4u && (!sender->file10_test_fired || sender->resent != 1u))
            ret = -EBADMSG;
        if(!ret)
            ret = closed;
        shell_print(sh, "P4 PACK SHORT tid=%u hz=%u bytes=%u groups=%u credits=%u resent=%u crc32=%08x ret=%d %s",
                    sender->tid, sender->file10_hz, size, sender->groups, sender->file10_credits, sender->resent,
                    sender->crc ^ UINT32_MAX, ret, ret ? "FAIL" : "PASS");
    }
    else
    {
        shell_error(sh, "P4 PACK SHORT %s ret=%d", path, ret);
    }
    p4_clear_memory(job, sizeof(*job));
    k_heap_free(&sys_mem_pool, job);
    k_mutex_unlock(&p4_local_lock);
    return ret;
}
#endif

static __attribute__((noinline)) void p4_wait_report(const struct shell *sh, struct p4_wait_log *d)
{
    unsigned int first = 0, repeat = 0, skipped = 0;
    uint32_t sum[3] = {0}, peak[3] = {0}, group[3] = {0};
    static const char *const names[] = {"sleep", "ready", "ack"};
    shell_print(sh, "P4W BEGIN tid=%u mode=%s groups=%u", d->tid,
                d->candidate ? "first-ready" : "original", d->count);
    for(unsigned int i = 0; i < d->count; ++i)
    {
        struct p4_wait_row *r = p4_wait_group(d, i);
        bool last = i + 1u == P4_WAIT_GROUPS;
        shell_print(sh, "P4W %s g=%u busy=%u skip=%u sleep_us=%u ready_us=%u ack_us=%u ok=%u",
                    last ? "LAST" : "G", i + 1u, r->busy, r->skipped, r->sleep_us, r->ready_us, r->ack_us, r->ok);
        if(last)
            continue;
        first += !!r->busy;
        repeat += r->busy - !!r->busy;
        skipped += r->skipped;
        uint32_t values[] = {r->sleep_us, r->ready_us, r->ack_us};
        for(unsigned int j = 0; j < ARRAY_SIZE(values); ++j)
        {
            p4_wait_add(d, &sum[j], values[j]);
            if(r->busy && (j != 2u || r->ok) && (!group[j] || values[j] > peak[j]))
            {
                group[j] = i + 1u;
                peak[j] = values[j];
            }
        }
    }
    shell_print(sh, "P4W MAIN tid=%u first=%u repeat=%u skip=%u", d->tid, first, repeat, skipped);
    for(unsigned int j = 0; j < ARRAY_SIZE(names); ++j)
        shell_print(sh, "P4W M tid=%u stage=%s sum_us=%u max_us=%u g=%u",
                    d->tid, names[j], sum[j], peak[j], group[j]);
    shell_print(sh, "P4W REPAIR missing=%u n=%u first=%u busy=%u sleep_us=%u ready_us=%u ack_us=%u",
                d->missing, d->retries, d->repair_first, d->repair.busy, d->repair.sleep_us,
                d->repair.ready_us, d->repair.ack_us);
    shell_print(sh, "P4W END tid=%u control=%d g=%u put=%d overflow=%u", d->tid, d->control_error,
                d->error_group, d->put_error, d->overflow);
}

static const char *p4_sample_status(void)
{
    if(p4_put.retried || p4_put.attempts > 1u)
        return "INVALID_RETRY";
    if(!p4_put.wait_tid)
        return "INVALID_NO_FULL_PUT";
    if(!p4_put.business_ok || !p4_put.success || p4_put.first_failed)
        return "INVALID_RESULT";
    if(p4_put.success != p4_put.wait_tid || p4_put.success != gap_host.tid)
        return "INVALID_HOST_TID";
    return p4_put.incomplete ? "INVALID_LEDGER" : "CHECK_PEER";
}

static int shell_p4uploadfile(const struct shell *sh, size_t argc, char *argv[])
{
#if P4_INIT_TRACE
    const uint32_t command_uptime_ms = k_uptime_get_32();
#endif
    bool group200 = argc == 4u && !strcmp(argv[3], "--group200");
    bool file10_test_arg = false;
    bool rate_arg = false;
#if P4_FILE10_PACKED_REAL
    uint32_t packed_hz = SFILE_HTTPS_HZ;
    if(argc > 4u)
    {
        shell_error(sh, "P4 FILE options are mutually exclusive (choose one packed rate or test)");
        return -EINVAL;
    }
    const bool burst = argc == 4u && !strcmp(argv[3], "--packed8-first-ready-burst");
    const bool first_ready8 = burst || (argc == 4u && !strcmp(argv[3], "--packed8-first-ready"));
    if(argc == 4u)
    {
        if(!strcmp(argv[3], "--packed4"))
        {
            rate_arg = true;
            packed_hz = SFILE_HTTPS_HZ;
        }
        else if(first_ready8 || !strcmp(argv[3], "--packed8"))
        {
            rate_arg = true;
            packed_hz = P4_WAIT_TRIAL_HZ;
        }
    }
#endif
#if P4_FILE10_PUT
    enum p4_file10_test file10_test = P4_FILE10_NORMAL;
    if(argc == 4u)
    {
        if(!strcmp(argv[3], "--file10-crc"))
            file10_test = P4_FILE10_BAD_DATA;
        else if(!strcmp(argv[3], "--file10-ack"))
            file10_test = P4_FILE10_DROP_ACK;
        else if(!strcmp(argv[3], "--file10-stall"))
            file10_test = P4_FILE10_STALL;
    }
#if P4_PINGPONG_REAL
    uint16_t pp_flags = 0;
    const char *pp_fault = NULL;
    if(argc == 4u && !strncmp(argv[3], "--pp-", 5u))
    {
        const char *mode = argv[3] + 5;
        if(!strcmp(mode, "off"))
            pp_flags = P4PP_COMPARE;
        else if(!strcmp(mode, "on") || !strncmp(mode, "on-", 3u))
        {
            pp_flags = P4PP_COMPARE | P4PP_ON;
            if(!strcmp(mode, "on-crc"))
                file10_test = P4_FILE10_BAD_DATA;
            else if(!strcmp(mode, "on-ack"))
                file10_test = P4_FILE10_DROP_ACK;
            else if(!strcmp(mode, "on-stall"))
                file10_test = P4_FILE10_STALL;
            else if(!strcmp(mode, "on-put-lost") || !strcmp(mode, "on-complete-lost"))
                pp_fault = mode + 3;
            else if(strcmp(mode, "on"))
                return -EINVAL;
        }
        else
            return -EINVAL;
        rate_arg = true;
    }
#endif
    file10_test_arg = file10_test != P4_FILE10_NORMAL;
    if(group200)
    {
        shell_error(sh, "P4B1 requires 100-block groups");
        return -EINVAL;
    }
#endif
#ifdef P4_LOCAL_FAULT_TEST
    bool pause = argc == 4u && !strcmp(argv[3], "pause-after-part");
    int fault = argc == 4u && !pause && !group200 && !file10_test_arg && !rate_arg ? p4_fault_mode(argv[3]) : 0;
#if P4_PINGPONG_REAL
    if(pp_fault)
        fault = p4_fault_mode(pp_fault);
#endif
    if(argc < 3u || argc > 4u ||
       (argc == 4u && !pause && !group200 && !file10_test_arg && !rate_arg &&
        fault != P4_FAULT_PUT_BEFORE && fault != P4_FAULT_PUT_LOST &&
        fault != P4_FAULT_COMPLETE_LOST))
    {
        shell_error(sh, "Usage: app p4uploadfile <m4a path> <manifest path> "
                        "[--group200|put-before|put-lost|complete-lost|pause-after-part]");
        return -EINVAL;
    }
#else
    if(argc != 3u && !group200 && !file10_test_arg && !rate_arg)
    {
        shell_error(sh, "Usage: app p4uploadfile <m4a path> <manifest path> [--group200]");
        return -EINVAL;
    }
#endif

    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
    {
        shell_error(sh, "P4 FILE upload already running");
        return -EBUSY;
    }

    int ret;
    memset(&p4_put, 0, sizeof(p4_put));
    memset(&gap_host, 0, sizeof(gap_host));
    struct p4_wait_log *wait_log = NULL;
    const size_t job_bytes = sizeof(struct p4_local_job);
    struct p4_local_job *job = k_heap_alloc(&sys_mem_pool, job_bytes, K_NO_WAIT);
    if(!job)
    {
        k_mutex_unlock(&p4_local_lock);
        shell_error(sh, "P4 FILE work allocation failed need=%u ret=%d", (unsigned int)job_bytes, -ENOMEM);
        return -ENOMEM;
    }
    p4_spi_bind(&job->spi, sh);
    job->spi.context.group200 = group200;
#if P4_FILE10_PUT
    job->spi.context.file10_test = file10_test;
#if P4_PINGPONG_REAL
    job->spi.context.pp_flags = pp_flags;
#endif
#if P4_FILE10_PACKED_REAL
    job->spi.context.file10_hz = packed_hz;
    if(p4_wait_rate(packed_hz))
    {
        /* Allocate after the large job so small free chunks remain usable.
         * A missing diagnostic block must not silently change the selected mode. */
        wait_log = k_heap_alloc(&sys_mem_pool, sizeof(*wait_log), K_NO_WAIT);
        if(!wait_log)
        {
            shell_error(sh, "P4 FILE wait log allocation failed need=%u", (unsigned int)sizeof(*wait_log));
            ret = -ENOMEM;
            goto release;
        }
        memset(p4_wait_static, 0, sizeof(p4_wait_static));
        memset(wait_log, 0, sizeof(*wait_log));
        wait_log->candidate = first_ready8;
        wait_log->burst = burst;
        job->spi.context.wait_log = wait_log;
    }
#endif
#endif
    job->spi.io.init_progress = p4_local_init_progress;
#ifdef P4_LOCAL_FAULT_TEST
    job->spi.context.pause_after_part = pause;
    if(fault)
    {
        job->spi.context.fault.mode = (unsigned int)fault;
        job->spi.io.request = p4_spi_test_request;
    }
#endif
    ret = p4_local_manifest(&job->source, &job->spi.record, argv[2], job->spi.work.response);
    if(ret)
    {
        shell_error(sh, "P4 FILE manifest ret=%d", ret);
        goto release;
    }

    fs_file_t_init(&job->source.file);
    ret = fs_open(&job->source.file, argv[1], FS_O_READ);
    if(ret)
    {
        shell_error(sh, "P4 FILE source open ret=%d", ret);
        goto release;
    }
    struct p4_record *record = &job->spi.record;
    ret = fs_seek(&job->source.file, 0, FS_SEEK_END);
    if(!ret && fs_tell(&job->source.file) != (off_t)record->size)
    {
        shell_error(sh, "P4 FILE source size differs from manifest");
        ret = P4_ERR_SOURCE;
    }
    if(!ret)
    {
        ret = fs_seek(&job->source.file, 0, FS_SEEK_SET);
    }
    if(!ret)
    {
        job->source.position = 0;
        shell_print(sh, "P4 FILE begin id=%s bytes=%u part_size=%u", record->local_id,
                    record->size, record->part_size);
#if P4_INIT_TRACE
        shell_print(sh, "P4INIT T id=%s host_uptime_ms=%u", record->local_id, command_uptime_ms);
#endif
#ifdef P4_LOCAL_FAULT_TEST
        if(fault)
        {
            shell_print(sh, "P4 FILE INJECT armed=%u mode=%s", (unsigned int)fault, argv[3]);
        }
#endif
        if(!wait_log && (argc == 3u || (rate_arg && !pp_flags)) &&
           record->size == P4_GAP_FILE_BYTES)
        {
            memset(&gap_host, 0, sizeof(gap_host));
            gap_host.enabled = true;
        }
#if defined(P4_LOCAL_DEVICE_KEY)
        ret = p4_upload_run(&job->spi.work, p4_local_spec, record, p4_local_key, sizeof(p4_local_key), &job->spi.io);
#elif defined(P4_EMBEDDED_VALIDATION)
        ret = p4_upload_run(&job->spi.work, p4_local_spec, record, p4_fixture_key, p4_fixture_key_size, &job->spi.io);
#else
        shell_error(sh, "P4 FILE device key missing in this build (P4_DEVICE_KEY_FILE)");
        ret = -EACCES;
#endif
#ifdef P4_LOCAL_FAULT_TEST
        if(pause && !ret)
        {
            shell_error(sh, "P4 FILE REBOOT_WINDOW not reached; server must confirm a partial upload");
            ret = -ENODATA;
        }
        if(fault)
        {
            unsigned int fired = job->spi.context.fault.fired;
            shell_print(sh, "P4 FILE INJECT armed=%u fired=%u upload_ret=%d", (unsigned int)fault, fired, ret);
            if(!ret && fired != (unsigned int)fault)
            {
                ret = -ENODATA;
            }
        }
#endif
#if P4_FILE10_PUT
        if(!ret && file10_test_arg && !job->spi.context.file10_test_fired)
        {
            shell_error(sh, "P4B1 requested fault did not run");
            ret = -ENODATA;
        }
#endif
    }
    int closed = fs_close(&job->source.file);
    if(closed)
    {
        shell_error(sh, "P4 FILE source close ret=%d", closed);
    }
    p4_upload_watermarks(sh, record->local_id);
    shell_print(sh, "P4 FILE result id=%s bytes=%u ret=%d %s", record->local_id,
                record->size, ret, ret ? "FAIL" : "PASS");
    if(gap_host.enabled && (!wait_log || p4_put.wait_tid))
        gap_host_report(sh);
    gap_host.enabled = false;
    if(wait_log)
    {
        if(p4_put.wait_tid)
            p4_wait_report(sh, wait_log);
        p4_put.business_ok = !ret && !closed;
        p4_put.incomplete = wait_log->count != P4_WAIT_GROUPS || wait_log->overflow ||
            wait_log->missing || wait_log->retries || wait_log->control_error ||
            wait_log->put_error || gap_host.overflow || gap_host.count[GAP_ACK] != P4_WAIT_GROUPS;
        shell_print(sh, "P4R RESULT business=%d puts=%u failed=%u success=%u retry=%u",
                    ret, p4_put.attempts, p4_put.first_failed, p4_put.success, p4_put.retried);
        shell_print(sh, "P4R HOST wait=%u g4=%u sample=%s", p4_put.wait_tid, gap_host.tid,
                    p4_sample_status());
    }

release:
    if(wait_log)
    {
        p4_clear_memory(p4_wait_static, sizeof(p4_wait_static));
        p4_clear_memory(wait_log, sizeof(*wait_log));
        k_heap_free(&sys_mem_pool, wait_log);
    }
    p4_clear_memory(p4_local_spec, sizeof(p4_local_spec));
    p4_clear_memory(job, job_bytes);
    k_heap_free(&sys_mem_pool, job);
    k_mutex_unlock(&p4_local_lock);
    return ret;
}

#include "p4_gap_dump.h"
