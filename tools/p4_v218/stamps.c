/* Short UART markers. Host timestamps complete lines from both UARTs on one counter. */
#include <kernel.h>
#include <sys/printk.h>
#include "stamps.h"

static bool measuring;

static void mark(const char *source, const char *event)
{
    printk("V218 %s %s t=%u\n", source, event, k_uptime_get_32());
}

void p218_begin(void)
{
    measuring = true;
    mark("H", "START");
}

void p218_stamp(enum p218_stamp stage)
{
    static const char *const names[] = {"TLS0", "TLS1", "BODY0", "BODY1", "REPLY"};
    if (measuring) mark("B", names[stage]);
}

void p218_confirm(void)
{
    if (measuring) mark("H", "CONFIRM");
}

void p218_end(void)
{
    mark("H", "END");
    measuring = false;
}

void p218_calibrate(void)
{
    for (unsigned i = 0; i < 12; ++i) {
        printk("V218 K CAL%u t=%u\n", i, k_uptime_get_32());
        k_msleep(20);
    }
}
