set(diag "${CMAKE_CURRENT_LIST_DIR}")
get_filename_component(lib "${diag}/../../TAG_ZS3085E_241230/thirdparty/crypto/mbedtls/mbedtls" ABSOLUTE)
set(units "${diag}/bench.c" "${diag}/session.c" "${diag}/arena.c" "${diag}/crypto.c")
foreach(unit aes asn1parse asn1write bignum cipher cipher_wrap ctr_drbg ecdh ecdsa ecp ecp_curves gcm md oid pk pk_wrap pkparse pkwrite platform platform_util rsa rsa_internal sha256 sha512 ssl_cache ssl_ciphersuites ssl_cli ssl_msg ssl_srv ssl_tls x509 x509_crt)
  list(APPEND units "${lib}/library/${unit}.c")
endforeach()
set_source_files_properties(${units} PROPERTIES INCLUDE_DIRECTORIES "${diag};${lib}/include;${CMAKE_BINARY_DIR}"
  COMPILE_DEFINITIONS "MBEDTLS_CONFIG_FILE=\"tls208.h\"" COMPILE_OPTIONS "-fstack-usage")
foreach(unit ssl_cli ssl_msg ssl_srv ssl_tls)
  set_property(SOURCE "${lib}/library/${unit}.c" APPEND PROPERTY COMPILE_OPTIONS "-include" "${diag}/limits208.h")
endforeach()
set_property(SOURCE "${diag}/bench.c" APPEND PROPERTY INCLUDE_DIRECTORIES "${ZEPHYR_BASE}/lib/os")
set(driver "${ZEPHYR_BASE}/drivers/se/aes.c")
set_source_files_properties("${driver}" PROPERTIES INCLUDE_DIRECTORIES "${diag}"
  COMPILE_DEFINITIONS CONFIG_AES_DMA=1 COMPILE_OPTIONS "-fstack-usage")
# The SoC TRNG, Bluetooth entropy path and AES must own the same SE mutex.
zephyr_compile_definitions(P4_SHA_OFFLINE=1)
target_sources(app PRIVATE ${units} "${driver}")
