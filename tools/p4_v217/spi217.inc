/* Included in system_app_shell.c to share the legacy BOOT/PAIR state,
 * READY polarity and fault latch. init has already negotiated BOOT V2. */
#include "adapter.h"
extern int p209_tx_park(bool);
static const struct device *spi217_dev;

int p4_v217_bus_begin(void)
{
    struct spi_config cfg = {
        .frequency = SFILE_HTTPS_HZ,
        .operation = SPI_OP_MODE_MASTER | SPI_MODE_CPOL | SPI_MODE_CPHA | SPI_WORD_SET(8)
    };
    spi217_dev = device_get_binding(CONFIG_SPI_2_NAME);
    if (!spi217_dev || !sfile_pair_mode || s_ready_faulted) return -ENOLINK;
    sys_wake_lock(FULL_WAKE_LOCK);
    int rc = swap_ready_begin();
    if (!rc) {
        if (swap_ready_boot_probe() != 0) rc = -ENOLINK;
        else rc = spi_acts_spi2_circular_open(spi217_dev, &cfg);
        if (rc) swap_ready_end(rc);
    }
    if (rc) sys_wake_unlock(FULL_WAKE_LOCK);
    return rc;
}

int p4_v217_bus_end(int failed)
{
    int rc = spi_acts_spi2_circular_close(spi217_dev);
    rc = swap_ready_end(rc ? rc : failed);
    sys_wake_unlock(FULL_WAKE_LOCK);
    return rc;
}

int p4_v217_grant(void)
{
    uint32_t us;
    int rc = swap_ready_wait_timeout(&us, 1500);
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
    return spi_acts_spi2_circular_transfer(spi217_dev, tx, rx);
}

int p4_v217_lease(bool park)
{
    return p209_tx_park(park);
}
