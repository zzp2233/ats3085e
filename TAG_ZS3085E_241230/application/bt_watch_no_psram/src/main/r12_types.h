/* Append to the R11 offline-only union member, under p4_local_lock. */
#pragma once
struct r12_thread {
    struct k_thread *thread;
    uint32_t n, cycles, peak, frame, slow;
    char name[16];
};
struct r12_irq {
    uint32_t n, cycles, peak, frame;
};
struct r12_slot {
    uint32_t away, irq, largest, who;
};
struct r12_coincidence {
    uint32_t n, away, irq, switched, peak_away, peak_irq, who;
};
struct r12_data {
    struct r12_thread threads[18];
    struct r12_irq irq[64];
    struct r12_slot slots[10];
    struct r12_coincidence stage[10];
    struct k_thread *owner;
    uint32_t frame, index, stamp, previous_irq, running, nested, error, switches;
    volatile uint32_t inside;
};
BUILD_ASSERT(CONFIG_NUM_IRQS == 64);
BUILD_ASSERT(CONFIG_THREAD_MAX_NAME_LEN >= 16);
