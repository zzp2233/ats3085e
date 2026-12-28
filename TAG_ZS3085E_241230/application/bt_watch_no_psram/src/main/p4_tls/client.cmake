if(NOT CONFIG_SE OR NOT CONFIG_DMA OR CONFIG_AES_ACTS OR CONFIG_PSRAM_SIZE
   OR CONFIG_FS_FATFS_MOUNT_MKFS OR CONFIG_FS_FATFS_MKFS OR CONFIG_P4_TLS_BENCH
   OR NOT CONFIG_STACK_SENTINEL OR NOT CONFIG_INIT_STACKS OR NOT CONFIG_THREAD_STACK_INFO)
  message(FATAL_ERROR "Invalid L28 RAM, storage, SE or stack protection")
endif()
set(client "${CMAKE_CURRENT_LIST_DIR}")
get_filename_component(p4tools "${CMAKE_CURRENT_SOURCE_DIR}/../../../tools" ABSOLUTE)
get_filename_component(tls "${CMAKE_CURRENT_SOURCE_DIR}/../../thirdparty/crypto/mbedtls/mbedtls" ABSOLUTE)
set(units "${client}/client.c" "${client}/http.c" "${client}/l25.c" "${client}/hardware.c")
if(P4_V217)
  zephyr_compile_definitions(P4_V217=1)
  target_include_directories(app PRIVATE "${p4tools}")
  list(APPEND units "${p4tools}/p4_v217/adapter.c" "${p4tools}/p4_v217/frame.c")
endif()
if(P4_V216 OR P4_V217)
  list(APPEND units "${p4tools}/p4_v216/port.c")
  zephyr_ld_options(-Wl,-u,p4_v216_transport)
endif()
foreach(unit aes asn1parse asn1write bignum cipher cipher_wrap ctr_drbg ecdh ecdsa ecp ecp_curves gcm md memory_buffer_alloc oid pk pk_wrap pkparse platform platform_util rsa rsa_internal sha256 sha512 ssl_ciphersuites ssl_cli ssl_msg ssl_tls x509 x509_crt)
  list(APPEND units "${tls}/library/${unit}.c")
endforeach()
set_source_files_properties(${units} PROPERTIES
  INCLUDE_DIRECTORIES "${client};${client}/..;${tls}/include;${p4tools}/p4_v208;${p4tools}/p4_v209"
  COMPILE_DEFINITIONS "MBEDTLS_CONFIG_FILE=\"tls_config.h\"" COMPILE_OPTIONS "-fstack-usage")
# Select the existing bounded DMA and GCM hooks only in these two units.
set(driver "${ZEPHYR_BASE}/drivers/se/aes.c")
set_source_files_properties("${driver}" PROPERTIES INCLUDE_DIRECTORIES "${p4tools}/p4_v208"
  COMPILE_DEFINITIONS "CONFIG_AES_DMA=1;CONFIG_P4_TLS_BENCH=1" COMPILE_OPTIONS "-fstack-usage")
set_property(SOURCE "${tls}/library/gcm.c" APPEND PROPERTY COMPILE_DEFINITIONS CONFIG_P4_TLS_BENCH=1)
zephyr_compile_definitions(P4_ATS_TLS=1)
target_sources(app PRIVATE ${units} "${driver}")
# Public, callable without registering a shell command or changing p4_spi_request.
zephyr_ld_options(-Wl,-u,p4_tls_release -Wl,-u,p4_tls_request -Wl,-u,p4_l25_transport -Wl,-u,p4_upload_run)
