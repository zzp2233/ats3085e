/* Storage for a capacity experiment, no transport implementation. */
#include <kernel.h>
struct p206_extras {
    unsigned char batch[2][5120];
    unsigned char input[4096];
    unsigned char inbound[2048];
    unsigned char control[256];
    struct k_thread worker;
};
struct p206_extras p206_extra __aligned(32);
