/* Included in system_app_shell.c to share the legacy BOOT/PAIR state,
 * READY polarity and fault latch. init has already negotiated BOOT V2. */
#include "adapter.h"
extern int p209_tx_park(bool);
static const struct device *spi217_dev;
#if P4_V219_DVFS || P4_V219_MEMORY
#include <dvfs.h>
#include <soc.h>
static struct {
    uint32_t before, enter, grants, sum, peak, spi, blocks;
} speed219;

static int release219(int rc)
{
    unsigned exit_hz = soc_freq_get_cpu_freq();
    int drop = dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE, "P4V219");
    unsigned after = soc_freq_get_cpu_freq();
    if (!rc) rc = drop;
    printk("V219 CPU before=%u enter=%u exit=%u after=%u rc=%d\n",
           speed219.before, speed219.enter, exit_hz, after, rc);
    printk("V219 READY grants=%u sum=%u peak=%u pre=%u post=%u spi=%u blocks=%u\n",
           speed219.grants, speed219.sum, speed219.peak,
           speed219.grants ? s_ready_diag.pre_max : 0, speed219.grants ? s_ready_diag.post_max : 0,
           speed219.spi, speed219.blocks);
    return rc;
}
#endif

#if P4_V219_MEMORY
#include "epd_se0390nqz02.h"
extern int memory219(unsigned);
static struct sfile_sender boot219;

static int shell_memory219(const struct shell *sh, size_t argc, char *argv[])
{
    static const char *const modes[] = {"1", "2", "16", "full"};
    unsigned index = 0;
    if (argc != 2) return -EINVAL;
    while (index < 4 && strcmp(argv[1], modes[index])) ++index;
    if (index == 4) return -EINVAL;
    if (k_mutex_lock(&p4_local_lock, K_NO_WAIT)) return -EBUSY;
    int rc = epd_transfer_begin();
    unsigned run = 0x21900000u | (k_cycle_get_32() & 0xffffcu) | index;
    printk("V219R BEGIN run=%08x mode=%s\n",run,argv[1]);
    if (!rc) {
        memset(&boot219,0,sizeof boot219);
        boot219.shell = sh;
        boot219.tid = run;
        rc = memory219(run);
        epd_transfer_end();
    }
    k_mutex_unlock(&p4_local_lock);
    printk("V219R END run=%08x rc=%d %s\n",run,rc,rc ? "FAIL" : "PASS");
    return rc;
}
SHELL_CMD_ARG_REGISTER(p4219ring, NULL, "Memory fixture 1|2|16|full", shell_memory219, 2, 0);
#endif
int p4_v217_bus_begin(void)
{
    struct spi_config cfg = {
        .frequency = SFILE_HTTPS_HZ,
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8)
    };
    spi217_dev = device_get_binding(CONFIG_SPI_2_NAME);
#if P4_V219_MEMORY
    if (!spi217_dev || sfile_boot_hard_fault || !boot219.tid) return -ENOLINK;
#else
    if (!spi217_dev || !sfile_pair_mode || s_ready_faulted) return -ENOLINK;
#endif
#if P4_V219_DVFS || P4_V219_MEMORY
    int rc = sys_wake_lock(FULL_WAKE_LOCK);
    if (rc) return rc;
    memset(&speed219, 0, sizeof speed219);
    speed219.before = soc_freq_get_cpu_freq();
    rc = dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE, "P4V219");
    if (rc) {
        sys_wake_unlock(FULL_WAKE_LOCK);
        return rc;
    }
    speed219.enter = soc_freq_get_cpu_freq();
#if P4_V219_MEMORY
    rc = swap_ready_begin_internal(true);
#else
    rc = swap_ready_begin();
#endif
#else
    sys_wake_lock(FULL_WAKE_LOCK);
    int rc = swap_ready_begin();
#endif
    if (!rc) {
#if P4_V219_MEMORY
        int boot = swap_ready_boot_probe();
        if (boot < 0 || (!boot && (s_ready_faulted || !sfile_pair_mode))) rc = -ENOLINK;
        else {
            s_swap_circular_used = s_swap_file_used = true;
            boot219.dev = spi217_dev;
            rc = spi_acts_spi2_circular_open(spi217_dev, &cfg);
            if (!rc && boot) {
                rc = sfile_boot_sync(&boot219);
                if (rc > 0) rc = -ENOLINK;
                if (rc && spi_acts_spi2_circular_close(spi217_dev)) sfile_boot_hard_fault = true;
            }
        }
#else
        if (swap_ready_boot_probe() != 0) rc = -ENOLINK;
        else rc = spi_acts_spi2_circular_open(spi217_dev, &cfg);
#endif
        if (rc) swap_ready_end(rc);
    }
#if P4_V219_DVFS || P4_V219_MEMORY
    if (rc) rc = release219(rc);
#endif
    if (rc) sys_wake_unlock(FULL_WAKE_LOCK);
    return rc;
}

int p4_v217_bus_end(int failed)
{
    int rc = spi_acts_spi2_circular_close(spi217_dev);
#if P4_V219_MEMORY
    if (rc) sfile_boot_hard_fault = true;
#endif
    rc = swap_ready_end(rc ? rc : failed);
#if P4_V219_DVFS || P4_V219_MEMORY
    rc = release219(rc);
#endif
    sys_wake_unlock(FULL_WAKE_LOCK);
    return rc;
}

#if P4_V219_OVERLAP
static uint32_t grant_start219;
static bool grant_started219;

void p4_v219_grant_start(uint32_t start_ms)
{
    grant_start219 = start_ms;
    grant_started219 = true;
}
#endif

int p4_v217_grant(void)
{
    uint32_t us;
#if P4_V219_DVFS || P4_V219_MEMORY
    us = 0;
#endif
#if P4_V219_OVERLAP
    /* Count the preparation against this same READY deadline. */
    unsigned elapsed = grant_started219 ? k_uptime_get_32() - grant_start219 : 0;
    grant_started219 = false;
    if (elapsed >= 1500u) return -ETIMEDOUT;
    int rc = swap_ready_wait_timeout(&us, 1500u - elapsed);
#else
    int rc = swap_ready_wait_timeout(&us, 1500);
#endif
#if P4_V219_DVFS || P4_V219_MEMORY
    ++speed219.grants;
    speed219.sum += us;
    if (us > speed219.peak) speed219.peak = us;
#endif
    if (!rc) swap_ready_consume();
    return rc;
}

int p4_v217_rate(unsigned hz)
{
    uint32_t rate, reg;
    int rc = spi_acts_spi2_circular_set_rate(spi217_dev, hz);
    return rc ? rc : sfile10_read_clock(hz, &rate, &reg);
}

int p4_v217_block(const uint8_t *tx, uint8_t *rx)
{
#if P4_V219_DVFS || P4_V219_MEMORY
    uint32_t t0 = k_cycle_get_32();
    int rc = spi_acts_spi2_circular_transfer(spi217_dev, tx, rx);
    speed219.spi += k_cyc_to_us_floor32(k_cycle_get_32() - t0);
    ++speed219.blocks;
    return rc;
#else
    return spi_acts_spi2_circular_transfer(spi217_dev, tx, rx);
#endif
}

int p4_v217_lease(bool park)
{
    return p209_tx_park(park);
}
