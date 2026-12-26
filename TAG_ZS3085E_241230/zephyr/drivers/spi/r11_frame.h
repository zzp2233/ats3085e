/* One synchronous driver invocation, armed by the owner of the SPI session. */
#pragma once
#include <stdint.h>
struct r11_frame {
    uint32_t t[8];
    uint32_t last_poll, longest_poll;
};
extern struct r11_frame *r11_active;
