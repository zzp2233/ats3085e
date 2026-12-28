#pragma once
#include <stdint.h>
#include <stdbool.h>

struct p4_work;
struct p4_record;

enum p4_intent { P4_BOUND, P4_PUT_INTENT, P4_COMPLETE_INTENT, P4_DONE };
struct p4_checkpoint {
    uint32_t phase, start, end;
    uint8_t source[32], session[32], upload[32];
};
struct p4_durable {
    struct p4_checkpoint current;
    bool bound;
    char id[15];
    uint32_t entries;
    uint8_t head[32];
};
int p4_checkpoint_open(struct p4_work *, const struct p4_record *);
int p4_checkpoint_authority(struct p4_work *, int done);
int p4_checkpoint_save(struct p4_work *, enum p4_intent, uint32_t start, uint32_t end);
