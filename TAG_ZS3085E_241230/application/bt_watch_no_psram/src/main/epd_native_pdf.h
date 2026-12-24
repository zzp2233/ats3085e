#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef CONFIG_EPD_W52_READER
#define EPD_PDF_FILE "CM33538.PDF"
#define EPD_PDF_PATH "/NOR:/" EPD_PDF_FILE
int epd_pdf_profile_matches(const char *name, const uint8_t *digest, unsigned pages);
#endif

/* Called by the panel worker only, with DMA idle and no open book. */
int epd_native_pdf(const char *spec, uint8_t *block, size_t capacity, uint8_t *frame);
