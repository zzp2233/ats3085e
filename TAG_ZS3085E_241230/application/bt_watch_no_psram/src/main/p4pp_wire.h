#ifndef P4PP_WIRE_H
#define P4PP_WIRE_H

#define P4PP_COMPARE 0x2000u
#define P4PP_ON 0x4000u
#define P4PP_FLAGS (P4PP_COMPARE | P4PP_ON)
/* GROUP_END provisionally accepts the group and grants the next receive buffer. */
#define P4PP_RX_ACCEPTED 9u

#endif
