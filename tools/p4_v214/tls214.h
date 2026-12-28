#pragma once
#if !P4_ECHO_BENCH
#error Isolated diagnostic only
#endif
#define MBEDTLS_SSL_SRV_C
#define MBEDTLS_X509_CREATE_C
#define MBEDTLS_X509_CRT_WRITE_C
#define MBEDTLS_PK_WRITE_C
#ifdef P214_GENERIC_AES
#undef CONFIG_P4_TLS_BENCH
#endif
#include "tls_config.h"
