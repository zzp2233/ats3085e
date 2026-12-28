# SPDX-License-Identifier: Apache-2.0
# 本文件是 bt_watch_no_psram 应用的 CMake 入口。它接入 Zephyr、链接板上使用的测试库，再进入 src 选择源码。

#list(APPEND ZEPHYR_EXTRA_MODULES ${CMAKE_CURRENT_SOURCE_DIR}/../../modules/framework)


cmake_minimum_required(VERSION 3.13.1)

option(P4_V217_LIVE "Allow explicitly selected recording PUT to the approved slot" OFF)
option(P4_V220_RECOVERY "Persistent recording upload recovery" OFF)
if(P4_V220_RECOVERY AND (NOT P4_V217 OR P4_V218_MEASURE))
  message(FATAL_ERROR "V220 requires V217 with measurement disabled")
endif()
option(P4_V218_MEASURE "W52 single-clock board comparison" OFF)
if(P4_V218_MEASURE AND (NOT P4_V217 OR P4_V217_QUIET_TRACE))
  message(FATAL_ERROR "V218 requires the W52 V217 comparison or keyless test configuration")
endif()
option(P4_V217 "Isolated W52 recording PUT via ATS TLS and SPI2" OFF)
option(P4_V217_QUIET_TRACE "Keyless W52 synthetic FINISH/QUERY board probe" OFF)
if(P4_V217_QUIET_TRACE AND (NOT P4_V217 OR P4_V217_LIVE OR P4_DEVICE_KEY_FILE))
  message(FATAL_ERROR "QUIET trace requires a keyless V217 diagnostic build")
endif()
option(P4_V216 "V2.0.16 local transparent stream model only" OFF)
option(P4_ATS_TLS "L28 offline PUT client, no automatic binding" OFF)
option(P4_ECHO_BENCH "L30 isolated TLS endpoints over SPI echo" OFF)
option(P4_PIPE_BENCH "L27 bounded TLS/SPI diagnostic" OFF)
option(P4_SPI_BENCH "L26 local SPI READY diagnostic" OFF)
option(P4_TCP_BENCH "L25 headless SPI TCP bench" OFF)
option(P4_TLS_BENCH "L24 standalone in-memory TLS diagnostic" OFF)
option(P4_LOCAL_UPLOAD "Enable P4 upload from a local recording and manifest" OFF)
option(P4_READER "P4 FILE10 reader with clock refresh disabled" OFF)
option(P4_R14_DIAG "Enable R14 comparison commands and scheduler tracing" OFF)
option(P4_W52_TRIM "Keep W52 board policy without watch sensors" OFF)
option(P4_R15_TRIM "Remove watch sensors on the P4 reader" OFF)
if(P4_R14_DIAG)
  set(P4_READER ON)
  set(P4_LOCAL_FAULT_TEST ON)
endif()
if(P4_READER)
  set(P4_LOCAL_UPLOAD ON)
endif()
set(p4_local_board "${BOARD}")
if(NOT p4_local_board)
  set(p4_local_board "${CACHED_BOARD}")
endif()
if(NOT p4_local_board)
  set(p4_local_board "$ENV{BOARD}")
endif()
if(P4_V217_LIVE)
  get_filename_component(p217_root "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)
  if(NOT P4_V217 OR NOT P4_DEVICE_KEY_FILE STREQUAL "${p217_root}/.local/p4_local_direct/device_key.bin"
      OR NOT EXISTS "${P4_DEVICE_KEY_FILE}")
    message(FATAL_ERROR "V217 requires the approved local W52 signing path")
  endif()
  set(p217_ca "${p217_root}/artifacts/p3_sheca_20261123/object_root.der")
  file(SHA256 "${p217_ca}" p217_sha)
  if(NOT p217_sha STREQUAL "9bea11c976fe014764c1be56a6f914b5a560317abd9988393382e5161aa0493c")
    message(FATAL_ERROR "V217 requires the existing UCA root")
  endif()
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${p217_ca}")
  file(READ "${p217_ca}" p217_hex HEX)
  string(REGEX REPLACE "([0-9a-f][0-9a-f])" "0x\\1," p217_bytes "${p217_hex}")
  file(WRITE "${CMAKE_BINARY_DIR}/p217_ca.h" "static const uint8_t p217_root_der[] = {${p217_bytes}};\n")
endif()
if(P4_V217 AND (P4_V216 OR NOT P4_ATS_TLS OR NOT P4_W52_TRIM OR NOT P4_READER
    OR P4_ECHO_BENCH OR P4_PIPE_BENCH OR P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH
    OR P4_R15_TRIM OR P4_R14_DIAG OR P4_LOCAL_FAULT_TEST OR P4_BUNDLE_DIR
    OR (P4_DEVICE_KEY_FILE AND NOT P4_V217_LIVE)))
  message(FATAL_ERROR "V217 requires an isolated P4_ATS_TLS W52 reader")
endif()
if(P4_V216 AND (NOT P4_ATS_TLS OR NOT P4_W52_TRIM OR NOT P4_READER
    OR P4_ECHO_BENCH OR P4_PIPE_BENCH OR P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH
    OR P4_R15_TRIM OR P4_R14_DIAG OR P4_LOCAL_FAULT_TEST OR P4_BUNDLE_DIR OR P4_DEVICE_KEY_FILE))
  message(FATAL_ERROR "V216 requires an isolated keyless P4_ATS_TLS W52 reader")
endif()
if(P4_ECHO_BENCH)
  if(P4_ATS_TLS OR P4_PIPE_BENCH OR P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH OR EXTRA_CONF_FILE)
    message(FATAL_ERROR "L30 requires a standalone build")
  endif()
  set(P4_SPI_BENCH ON)
endif()
if(P4_ATS_TLS)
  if(P4_PIPE_BENCH OR P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH
     OR NOT P4_W52_TRIM OR NOT P4_READER OR P4_R15_TRIM OR EXTRA_CONF_FILE
     OR (NOT P4_V217_LIVE AND (P4_DEVICE_KEY_FILE OR EXISTS "${CMAKE_BINARY_DIR}/src/main/p4_local_key.h")))
    message(FATAL_ERROR "L28 requires a separate keyless W52 reader build")
  endif()
  list(APPEND OVERLAY_CONFIG "${CMAKE_CURRENT_LIST_DIR}/src/main/p4_tls/client.conf")
endif()
if(P4_PIPE_BENCH)
  if(P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH OR EXTRA_CONF_FILE)
    message(FATAL_ERROR "L27 requires a standalone build")
  endif()
  # Reuse the headless overlay and TLS controls without changing cached defaults.
  set(P4_SPI_BENCH ON)
endif()
if(P4_SPI_BENCH AND (P4_TCP_BENCH OR P4_TLS_BENCH OR EXTRA_CONF_FILE))
  message(FATAL_ERROR "L26 requires an isolated configuration")
endif()
if(P4_TCP_BENCH AND P4_TLS_BENCH)
  message(FATAL_ERROR "Select only L24 or L25")
endif()
if(P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH)
  if(NOT p4_local_board STREQUAL "ats3085e_dev_watch_ext_nor" OR P4_LOCAL_UPLOAD
     OR P4_W52_TRIM OR P4_R15_TRIM OR P4_R14_DIAG OR P4_READER OR P4_DEVICE_KEY_FILE
     OR P4_LOCAL_FAULT_TEST OR P4_BUNDLE_DIR OR EPD_UTF8_TRIAL OR OVERLAY_CONFIG
     OR EXISTS "${CMAKE_BINARY_DIR}/src/main/p4_local_key.h")
    message(FATAL_ERROR "L24 requires isolated, keyless ext_nor configuration")
  endif()
  set(OVERLAY_CONFIG "p4_local_ext_nor.conf;epd_se0390nqz02.conf;epd_se0368nqw52.conf;epd_v193_w52.conf;p4_w52_trim.conf;p4_watch_sensors_off.conf;p4_tls_bench.conf")
  if(P4_ECHO_BENCH)
    list(APPEND OVERLAY_CONFIG "${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v214/echo.conf")
  endif()
endif()
if(P4_LOCAL_UPLOAD AND p4_local_board MATCHES "^ats3085e_dev_watch_ext_nor(_i8)?$")
  list(INSERT OVERLAY_CONFIG 0 "${CMAKE_CURRENT_LIST_DIR}/p4_local_ext_nor.conf")
endif()
if(P4_R15_TRIM)
  if(NOT P4_R14_DIAG OR NOT p4_local_board STREQUAL "ats3085e_dev_watch_ext_nor")
    message(FATAL_ERROR "R15 requires the P4 diagnostic reader on ats3085e_dev_watch_ext_nor")
  endif()
  list(APPEND OVERLAY_CONFIG "${CMAKE_CURRENT_LIST_DIR}/p4_r15_trim.conf")
elseif(P4_W52_TRIM)
  if(NOT p4_local_board STREQUAL "ats3085e_dev_watch_ext_nor" OR P4_R14_DIAG
     OR P4_LOCAL_FAULT_TEST OR P4_BUNDLE_DIR OR EPD_UTF8_TRIAL OR NOT P4_LOCAL_UPLOAD
     OR (NOT P4_ATS_TLS AND (NOT P4_DEVICE_KEY_FILE OR NOT EXISTS "${P4_DEVICE_KEY_FILE}")))
    message(FATAL_ERROR "W52 trim requires ext_nor, local key and non-diagnostic P4")
  endif()
  list(APPEND OVERLAY_CONFIG "${CMAKE_CURRENT_LIST_DIR}/p4_w52_trim.conf")
endif()
if(P4_R15_TRIM OR P4_W52_TRIM)
  list(APPEND OVERLAY_CONFIG "${CMAKE_CURRENT_LIST_DIR}/p4_watch_sensors_off.conf")
endif()

# 沿 ZEPHYR_BASE 查找当前 SDK 的构建规则，Zephyr 在配置阶段提供 app 目标。
find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(bt_watch_no_psram)

if(P4_SPI_BENCH OR P4_TCP_BENCH OR P4_TLS_BENCH)
  if(P4_SPI_BENCH)
    zephyr_compile_definitions(P4_SPI_BENCH=1)
    target_compile_definitions(app PRIVATE SPI_LINK_BOOT_SYNC=1)
    if(P4_ECHO_BENCH)
      zephyr_compile_definitions(P4_ECHO_BENCH=1)
    elseif(P4_PIPE_BENCH)
      zephyr_compile_definitions(P4_PIPE_BENCH=1)
      target_include_directories(app PRIVATE "${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v211")
    else()
      target_include_directories(app PRIVATE "${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v210")
    endif()
  elseif(P4_TCP_BENCH)
    zephyr_compile_definitions(P4_TCP_BENCH=1)
    target_compile_definitions(app PRIVATE SPI_LINK_BOOT_SYNC=1)
    target_include_directories(app PRIVATE "${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v209")
  endif()
  if(NOT CONFIG_P4_TLS_BENCH OR NOT CONFIG_SE OR NOT CONFIG_DMA OR CONFIG_AES_ACTS
     OR CONFIG_FS_FATFS_MOUNT_MKFS OR CONFIG_FS_FATFS_MKFS OR CONFIG_PSRAM_SIZE
     OR NOT CONFIG_EPD_W52_READER OR NOT CONFIG_EPD_SE0368NQW52 OR CONFIG_EPD_PDF_SHELF_BOOT
     OR CONFIG_INPUT_DEV_ACTS_TP_KEY OR NOT CONFIG_P4_W52_TRIM OR CONFIG_SENSOR_MANAGER
     OR CONFIG_SENSOR_SERVICE OR CONFIG_SENSOR_HAL OR CONFIG_SENSOR_ALGO OR CONFIG_UI_MANAGER
     OR NOT CONFIG_BT_BAS OR NOT CONFIG_AUDIO OR NOT CONFIG_SYS_WAKELOCK OR NOT CONFIG_USB_MASS_STORAGE)
    message(FATAL_ERROR "Invalid L24 product load")
  endif()
  if(P4_ECHO_BENCH)
    include("${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v214/echo.cmake")
  else()
    include("${CMAKE_CURRENT_LIST_DIR}/../../../tools/p4_v208/bench.cmake")
  endif()
elseif(CONFIG_P4_TLS_BENCH)
  message(FATAL_ERROR "Use P4_TLS_BENCH for the L24 overlay")
elseif(P4_W52_TRIM)
  if(NOT CONFIG_P4_W52_TRIM OR CONFIG_P4_R15_TRIM OR P4_R15_TRIM
     OR NOT CONFIG_EPD_SE0390NQZ02 OR NOT CONFIG_EPD_SE0368NQW52
     OR NOT CONFIG_EPD_W52_READER OR CONFIG_EPD_SE0368NQW52_PREVIEW
     OR CONFIG_EPD_PDF_SHELF_BOOT OR NOT CONFIG_EPD_SPI3 OR CONFIG_EPD_SPI3_DMA
     OR NOT CONFIG_EPD_SPI3_HZ EQUAL 4000000 OR NOT CONFIG_EPD_SPI3_COLUMNS EQUAL 4
     OR CONFIG_INPUT_DEV_ACTS_TP_KEY OR CONFIG_UI_MANAGER OR CONFIG_LVGL
     OR CONFIG_SENSOR_MANAGER OR CONFIG_SENSOR_SERVICE OR CONFIG_SENSOR_HAL
     OR CONFIG_SENSOR_ALGO OR CONFIG_SENSOR_TASK_POLL OR NOT CONFIG_SENSOR
     OR NOT CONFIG_GPIO OR NOT CONFIG_I2C OR NOT CONFIG_SLEEP_FUNC_IN_SRAM
     OR NOT CONFIG_BT_BAS OR NOT CONFIG_AUDIO OR NOT CONFIG_RTC_ACTS
     OR NOT CONFIG_SYS_WAKELOCK OR NOT CONFIG_SHELL OR NOT CONFIG_FILE_SYSTEM)
    message(FATAL_ERROR "Invalid W52 panel, sensor, peripheral or sleep configuration")
  endif()
elseif(CONFIG_P4_W52_TRIM)
  message(FATAL_ERROR "Select the W52 overlay with P4_W52_TRIM=ON")
endif()

if(P4_R15_TRIM)
  if(NOT CONFIG_P4_R15_TRIM OR CONFIG_SENSOR_MANAGER OR CONFIG_SENSOR_SERVICE
     OR CONFIG_SENSOR_HAL OR CONFIG_SENSOR_ALGO OR CONFIG_EPD_SPI3
     OR NOT CONFIG_SENSOR OR NOT CONFIG_GPIO OR NOT CONFIG_I2C
     OR NOT CONFIG_INPUT_DEV_ACTS_TP_KEY OR NOT CONFIG_SLEEP_FUNC_IN_SRAM)
    message(FATAL_ERROR "Invalid R15 sensor, touch or sleep configuration")
  endif()
elseif(CONFIG_P4_R15_TRIM)
  message(FATAL_ERROR "Select the reader overlay with P4_R15_TRIM=ON")
endif()

# 下列头文件目录对 app 自身有效，供预编译蓝牙生产测试库的调用端编译。
target_include_directories(app PRIVATE
	./prebuild/bt_production_test
)

# 把生产测试库列入 app 的链接接口，让最终固件链接时可以解析其中的符号。
target_link_libraries(app INTERFACE ${CMAKE_CURRENT_LIST_DIR}/prebuild/bt_production_test/libbt_test.a)

# 下一层根据 Kconfig 值选择应用子目录，主应用代码位于 src/main。
if(P4_READER)
  # The SPI entropy adapter and the SoC TRNG driver must share the SHA mutex.
  if(P4_V217_QUIET_TRACE)
    zephyr_compile_definitions(P4_V217_QUIET_TRACE=1)
  endif()
  zephyr_compile_definitions(P4_SHA_OFFLINE=1)
  target_compile_definitions(app PRIVATE P4_READER=1 SPI_LINK_BOOT_SYNC=1
    P4_FILE10_PUT=1 P4_FILE10_PACKED_REAL=1 P4_FILE10_DATA_HZ=8000000u)
  if(P4_W52_TRIM)
    target_compile_definitions(app PRIVATE P4_FILE10_PACKED_SHORT=1)
  endif()
  if(P4_R14_DIAG)
    if(NOT CONFIG_RTC_ACTS OR NOT CONFIG_UI_MANAGER)
      message(FATAL_ERROR "R14 clock comparison requires the watch UI and RTC")
    endif()
    zephyr_compile_definitions(P4_R14_DIAG=1)
    zephyr_ld_options(-Wl,--wrap=z_thread_mark_switched_in)
    target_compile_definitions(app PRIVATE P4_FILE10_PACKED_SHORT=1 P4_PINGPONG_REAL=1)
    target_include_directories(app PRIVATE src/launcher ${ZEPHYR_BASE}/lib ${ZEPHYR_BASE}/drivers/spi)
  endif()
endif()
if(P4_ATS_TLS)
  if(P4_V217_LIVE)
    target_compile_definitions(app PRIVATE P4_V217_LIVE=1)
    target_include_directories(app PRIVATE "${CMAKE_BINARY_DIR}")
  endif()
  include("${CMAKE_CURRENT_LIST_DIR}/src/main/p4_tls/client.cmake")
  if(P4_V220_RECOVERY)
    zephyr_compile_definitions(P4_V220_RECOVERY=1)
    target_sources(app PRIVATE src/main/p4_checkpoint.c)
  endif()
  if(P4_V218_MEASURE)
    target_compile_definitions(app PRIVATE P4_V218_MEASURE=1)
    target_sources(app PRIVATE "${p4tools}/p4_v218/stamps.c")
  endif()
endif()
add_subdirectory(src)

# 启用栈保护时，通过当前 Zephyr 库的编译选项定义 APP_BT_WATCH 并要求 GCC 检查所有函数栈。
if(CONFIG_STACK_CANARIES)
	zephyr_library_compile_options(-DAPP_BT_WATCH -fstack-protector-all)
endif()

if(P4_READER)
  set_property(SOURCE src/main/p4_upload.c APPEND PROPERTY COMPILE_DEFINITIONS
    P4_SHA_RELEASE=1 P4_SHA_RELEASE_HW=1)
  set_property(SOURCE src/main/p4_upload.c APPEND PROPERTY INCLUDE_DIRECTORIES "${ZEPHYR_BASE}/lib")
  set_property(SOURCE src/main/system_app_shell.c src/main/p4_upload.c APPEND PROPERTY COMPILE_OPTIONS -fstack-usage)
endif()
