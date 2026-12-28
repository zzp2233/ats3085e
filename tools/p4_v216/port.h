#pragma once
#include "client.h"

/* Local model only. One caller owns this handle through close, including
 * failed opens. Select explicitly and supply bounded synchronous callbacks.
 * No DNS name, port or descriptor is forwarded to UMA. */
struct p4_v216_channel {
    unsigned selected, window;
    int (*exchange)(const void *request, const void *slots, void *answer);
    int (*cancelled)(void);
    /* Outputs. Snapshot before reusing the handle. Even a clean drain is
     * not a business receipt. Never replay a send when reconcile is set. */
    unsigned run, reconcile, released;
#if P4_V220_RECOVERY
    bool open_deadline;
#endif
};
extern const struct p4_tls_transport p4_v216_transport;
