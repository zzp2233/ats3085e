#pragma once
/* Single-core R14 diagnostic. Never program or cancel a shared RTC alarm. */
struct r14_sample {
    uint32_t cb, work, paint, layout, blocked;
    uint16_t requested;
    uint8_t focused:1, active:1, invalid:1, fault:1, measuring:1, drawing:1;
};
void r14_snapshot(struct r14_sample *out);
int r14_begin(bool one);
int r14_end(void);
void r14_focus(bool on, uint16_t period);
bool r14_draw(uintptr_t token);
void r14_done(bool layout, int ret);
