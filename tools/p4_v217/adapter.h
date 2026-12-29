#pragma once
#include "p4_upload.h"

/* Local provisioning only. The init response cannot override this authority. */
struct p4_v217_profile {
    const uint8_t *key;
    unsigned key_size;
    const uint8_t *anchor;
    unsigned anchor_size;
    const char *host;
    unsigned port;
};
int p4_v217_select(unsigned argc, const char *option);
bool p4_v217_allowed(const char *host, unsigned port);
const struct p4_v217_profile *p4_v217_profile(void);
int p4_v217_upload(struct p4_work *, char *, const struct p4_record *, struct p4_io *);
int p4_v217_exchange(const void *, const void *, void *);
int p4_v217_start(void);
int p4_v217_stop(void);
int p4_v217_bus_begin(void);
int p4_v217_bus_end(int failed);
int p4_v217_grant(void);
#if P4_V219_OVERLAP
bool p4_tls_can_preseal219(unsigned length);
void p4_tls_preseal219(void);
void p4_v219_grant_start(uint32_t start_ms);
#endif
int p4_v217_rate(unsigned hz);
int p4_v217_block(const uint8_t *, uint8_t *);
int p4_v217_lease(bool park);
