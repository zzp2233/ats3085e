#pragma once

enum p218_stamp { P218_TLS0, P218_TLS1, P218_BODY0, P218_BODY1, P218_REPLY };
void p218_begin(void);
void p218_stamp(enum p218_stamp stage);
void p218_confirm(void);
void p218_end(void);
void p218_calibrate(void);
