/* Only the diagnostic TLS engine uses a 16 KiB sender on the server side.
 * Single worker selects the endpoint before setup, I/O, reset and free. */
#include "mbedtls/ssl_internal.h"
extern int p208_peer;
#undef MBEDTLS_SSL_OUT_CONTENT_LEN
#define MBEDTLS_SSL_OUT_CONTENT_LEN (p208_peer ? 16384u : 4096u)
