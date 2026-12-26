/* Explicit retrieval follows the upload command and its release of p4_local_lock. */
static int shell_p4gapdump(const struct shell *sh, size_t argc, char *argv[])
{
    ARG_UNUSED(argv);
    if(argc != 1u)
        return -EINVAL;
    if(k_mutex_lock(&p4_local_lock, K_NO_WAIT))
        return -EBUSY;
    struct sfile_sender *x = k_heap_alloc(&sys_mem_pool, sizeof(*x), K_NO_WAIT);
    if(!x)
    {
        shell_error(sh, "P4R FETCH sample=INVALID_ALLOC");
        k_mutex_unlock(&p4_local_lock);
        return -ENOMEM;
    }
    uint8_t reply[SFILE_DEVICE_INFO_BYTES] = {0};
    memset(x, 0, sizeof(*x));
    x->device_info = reply;
    x->delivery_command = SFILE_DEVICE_INFO;
    x->hold_ms = P4_GAP_DUMP_COOKIE;
    x->bad_block = UINT32_MAX;
    int ret = sfile_run_context(sh, x, NULL, true, P4_SPI_TEST_HZ);
    k_heap_free(&sys_mem_pool, x);
    if(!ret && reply[0] != P4_GAP_DUMP_ACK)
        ret = -EBADMSG;
    shell_print(sh, "P4G4 FETCH ret=%d status=%u tid=%u", ret, reply[1], sfile_u32(reply + 2));
    uint32_t peer = sfile_u32(reply + 2);
    const char *reason = ret ? "INVALID_FETCH" : reply[1] == 1 ? "INVALID_MISSING" :
        reply[1] == 2 ? "INVALID_PENDING" : reply[1] == 3 ? "INVALID_DUMPED" :
        reply[1] ? "INVALID_STATUS" : !peer ? "INVALID_MISSING" :
        peer != p4_put.success ? "INVALID_PEER_TID" : p4_sample_status();
    shell_print(sh, "P4R FETCH success=%u wait=%u g4=%u peer=%u sample=%s",
                p4_put.success, p4_put.wait_tid, gap_host.tid, peer, reason);
    k_mutex_unlock(&p4_local_lock);
    return ret;
}
