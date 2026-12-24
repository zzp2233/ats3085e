#ifndef EPD_EPUB_H
#define EPD_EPUB_H

#include "epd_se0390nqz02.h"
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif
bool epub_active(void);
bool epub_dirty(void);
unsigned epub_size(void);
int epub_prepare(enum epd_request op, unsigned value, const struct epd_reader_status *selection);
bool epub_commit(void);
void epub_abort(void);
void epub_close(void);
int epub_save(void);
int epub_title(bool links, unsigned index, unsigned *count, char *title, size_t capacity);
int epub_control(enum epd_request op);
#ifdef __cplusplus
}
#endif

#endif
