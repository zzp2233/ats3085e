set(diag "${CMAKE_CURRENT_LIST_DIR}")
if(CONFIG_DEBUG_RAMDUMP OR CONFIG_DEBUG_COREDUMP OR CONFIG_MAGIC_SYSRQ OR CONFIG_FAULT_DUMP)
  message(FATAL_ERROR "L30 must not dump volatile diagnostic state")
endif()
set(client "${CMAKE_CURRENT_SOURCE_DIR}/src/main/p4_tls")
get_filename_component(lib "${diag}/../../TAG_ZS3085E_241230/thirdparty/crypto/mbedtls/mbedtls" ABSOLUTE)
if(NOT CONFIG_STACK_SENTINEL OR NOT CONFIG_INIT_STACKS OR NOT CONFIG_THREAD_STACK_INFO)
  message(FATAL_ERROR "L30 stack evidence required")
endif()
set(units "${diag}/host.c" "${client}/client.c" "${client}/hardware.c" "${client}/http.c")
foreach(unit aes asn1parse asn1write bignum cipher cipher_wrap ctr_drbg ecdh ecdsa ecp ecp_curves gcm md memory_buffer_alloc oid pk pk_wrap pkparse pkwrite platform platform_util rsa rsa_internal sha256 sha512 ssl_ciphersuites ssl_cli ssl_msg ssl_srv ssl_tls x509 x509_crt x509_create x509write_crt)
  list(APPEND units "${lib}/library/${unit}.c")
endforeach()
set_source_files_properties(${units} PROPERTIES
  INCLUDE_DIRECTORIES "${diag};${client};${client}/..;${lib}/include;${diag}/../p4_v208;${CMAKE_BINARY_DIR};${ZEPHYR_BASE}/lib/os"
  COMPILE_DEFINITIONS "MBEDTLS_CONFIG_FILE=\"tls214.h\"" COMPILE_OPTIONS "-fstack-usage")
set_property(SOURCE "${client}/hardware.c" APPEND PROPERTY COMPILE_DEFINITIONS p4_tls_hw_clear=p214_clear)
# Match L29. Keep generic AES (including CTR_DRBG) on software. Only the
# AES-128 GCM bulk hook can use the L29 bounded DMA adapter.
set_property(SOURCE "${lib}/library/aes.c" APPEND PROPERTY COMPILE_DEFINITIONS P214_GENERIC_AES=1)
set(driver "${ZEPHYR_BASE}/drivers/se/aes.c")
set_source_files_properties("${driver}" PROPERTIES INCLUDE_DIRECTORIES "${diag}/../p4_v208"
  COMPILE_DEFINITIONS CONFIG_AES_DMA=1 COMPILE_OPTIONS "-fstack-usage")
zephyr_compile_definitions(P4_SHA_OFFLINE=1)
target_sources(app PRIVATE ${units} "${driver}")
