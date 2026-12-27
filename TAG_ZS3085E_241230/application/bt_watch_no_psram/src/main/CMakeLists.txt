# SPDX-License-Identifier: Apache-2.0
# 本文件列出主应用编译进 app 的源文件，以及 P4 诊断构建额外使用的输入和宏。只有上层选择 main 时才会执行。

# 将本目录加入头文件搜索路径；实现写在头文件里时，归属包含它的 C 编译单元。
zephyr_include_directories(.)

# 主入口、启动器、输入和事件分派分别编译为目标文件。
target_sources(app PRIVATE system_app_main.c)
target_sources(app PRIVATE system_app_launcher.c)
target_sources(app PRIVATE system_app_input.c)
target_sources(app PRIVATE system_app_event.c)
# 音频策略受 CONFIG_AUDIO 控制，后面的提示音策略、事件映射及 FCC 入口随 main 一同编译。
target_sources_ifdef(CONFIG_AUDIO app PRIVATE system_audio_policy.c)
target_sources(app PRIVATE system_tts_policy.c)
target_sources(app PRIVATE system_event_map.c)
target_sources(app PRIVATE system_fcc_entry.c)
# Shell 命令表归入 system_app_shell.c.obj；其中的 CONFIG_SHELL、板级 CONFIG_SPI_2 和 CONFIG_FILE_SYSTEM 再决定是否登记 spi2ram。
if(NOT CONFIG_P4_TLS_BENCH)
  target_sources(app PRIVATE system_app_shell.c)
endif()

# 仅 EPD 诊断构建引入驱动与 Shell。
if(CONFIG_EPD_SE0390NQZ02)

  if(CONFIG_EPD_W52_READER OR
     (CONFIG_EPD_PDF_SHELF_BOOT AND CONFIG_EPD_SPI3 AND CONFIG_EPD_SPI3_COLUMNS EQUAL 600))
    target_sources(app PRIVATE epd_native_pdf.c)
    target_compile_definitions(app PRIVATE EPD_NATIVE_PDF=1)
  endif()

  # 图库 .bin 是离线生成的 540×800 1 bpp 列序数据。构建时转为 C include，作为只读数组内置。
  if(NOT CONFIG_EPD_SE0368NQW52_PREVIEW AND NOT CONFIG_EPD_SE0368NQW52)
    set(epd_packed_dir "${APPLICATION_SOURCE_DIR}/../../../docs/20261207_墨水屏/二次元图库/packed")
    foreach(picture IN ITEMS moon cat train)
      generate_inc_file_for_target(app "${epd_packed_dir}/${picture}.bin"
        "${CMAKE_CURRENT_BINARY_DIR}/epd_${picture}.inc")
    endforeach()
  endif()

  # 生成的 epd_*.inc 位于当前二进制目录，给编译器添加其搜索路径。
  target_include_directories(app PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")

  # 在 EPD 目标内加入书架、页面绘制、长文排版和 UTF-8 解码器。
  if(CONFIG_P4_TLS_BENCH)
    set(epd_shell)
  else()
    set(epd_shell epd_se0390nqz02_shell.c)
  endif()
  target_sources(app PRIVATE epd_se0390nqz02.c ${epd_shell} epd_shelf.c epd_reader_ui.c epd_txt_page.c epd_reflow.c reader_utf8/reader_utf8.cpp)

  target_sources(app PRIVATE
    epd_epub.cpp
    freeink/src/FreeInkBook.cpp
    freeink/src/epub/ZipCatalog.cpp
    freeink/src/epub/ImageProbe.cpp
    freeink/src/epub/XmlSax.cpp
    freeink/src/epub/PackageParsers.cpp
    freeink/src/css/Css.cpp
    freeink/src/layout/ChapterLayout.cpp
    freeink/src/render/ImageRenderer.cpp
    freeink/src/text/EntityFilter.cpp
    freeink/src/text/Hyphenator.cpp
    freeink/src/vendor/expat_xmlparse.c
    freeink/src/vendor/expat_xmlrole.c
    freeink/src/vendor/expat_xmltok.c
    freeink/src/vendor/miniz_impl.c
    freeink/src/vendor/pngle_impl.c
    freeink/src/vendor/tjpgd_impl.c
    freeink/src/vendor/unibreak_impl.c
  )
  target_include_directories(app PRIVATE freeink/include freeink/third_party/expat freeink/third_party/libunibreak freeink/third_party/pngle freeink/third_party/tjpgd)
  target_compile_definitions(app PRIVATE FREEINK_BOOK_SMALL=1)

  # 可选强制链接解码入口，用于量测代码占用。
  option(EPD_UTF8_TRIAL "Link the bounded UTF-8 decoder for resource measurement" OFF)
  if(EPD_UTF8_TRIAL)

    # 试验必须允许 C++ 编译，配置阶段发现缺失时立即停止。
    if(NOT CONFIG_CPLUSPLUS)
      message(FATAL_ERROR "EPD_UTF8_TRIAL requires CONFIG_CPLUSPLUS")
    endif()
    # 在 --gc-sections 下保留解码入口，以便独立量测。
    zephyr_link_libraries(-Wl,--undefined=reader_utf8_next)
  endif()
endif()

# File-backed P4 uploads can be built independently of the embedded test recording.
if(P4_LOCAL_UPLOAD OR P4_BUNDLE_DIR)
  target_sources(app PRIVATE p4_json.c p4_upload.c)
endif()
if(P4_LOCAL_UPLOAD)
  target_compile_definitions(app PRIVATE P4_LOCAL_UPLOAD=1)
  if(P4_INIT_TRACE)
    target_compile_definitions(app PRIVATE P4_INIT_TRACE=1)
  endif()
  option(P4_LOCAL_FAULT_TEST "Enable recovery test modes in p4uploadfile" OFF)
  if(P4_LOCAL_FAULT_TEST)
    target_compile_definitions(app PRIVATE P4_LOCAL_FAULT_TEST=1)
  endif()
  if(P4_DEVICE_KEY_FILE)
    file(SIZE "${P4_DEVICE_KEY_FILE}" p4_key_size)
    if(p4_key_size LESS 1 OR p4_key_size GREATER 128)
      message(FATAL_ERROR "P4_DEVICE_KEY_FILE must contain 1 to 128 raw key bytes")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${P4_DEVICE_KEY_FILE}")
    file(READ "${P4_DEVICE_KEY_FILE}" p4_key_hex HEX)
    string(REGEX REPLACE "([0-9a-f][0-9a-f])" "0x\\1," p4_key_bytes "${p4_key_hex}")
    file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/p4_local_key.h"
      "static const uint8_t p4_local_key[] = {${p4_key_bytes}};\n")
    target_include_directories(app PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
    target_compile_definitions(app PRIVATE P4_LOCAL_DEVICE_KEY=1)
  endif()
  target_compile_options(app PRIVATE -fstack-usage)
endif()

# 显式指定 P4_BUNDLE_DIR 才启用本地验证，样本和密钥由仓库外的目录提供。
# 普通构建不嵌入这些录音、凭据或专用上传命令。
if(P4_BUNDLE_DIR)
  # 要求外部目录提供可编译的样本源文件；缺失时在 CMake 配置阶段立即报错。
  if(NOT EXISTS "${P4_BUNDLE_DIR}/p4_fixture.c")
    message(FATAL_ERROR "P4_BUNDLE_DIR does not contain p4_fixture.c")
  endif()
  # 启用内嵌验证分支，并让编译器为本目标输出各函数的栈使用统计。
  target_compile_definitions(app PRIVATE P4_EMBEDDED_VALIDATION=1)
  target_compile_options(app PRIVATE -fstack-usage)
  # 三组独立诊断控制观测、持续传输和额外状态采集；持续传输同时启用诊断宏。
  if(P4_SPI_WITNESS_TEST)
    target_compile_definitions(app PRIVATE P4_SPI_WITNESS_TEST=1)
  endif()
  if(P4_SPI_SOAK)
    target_compile_definitions(app PRIVATE P4_SPI_SOAK=1 P4_SPI_DIAG=1)
  endif()
  if(P4_SPI_DIAG)
    target_compile_definitions(app PRIVATE P4_SPI_DIAG=1)
  endif()
  # 启动同步与射频测试各自向应用编译单元传入相应的条件宏。
  if(P4_SPI_BOOT_SYNC)
    target_compile_definitions(app PRIVATE SPI_LINK_BOOT_SYNC=1)
  endif()
  if(P4_RADIO_TEST)
    target_compile_definitions(app PRIVATE P4_RADIO_TEST=1)
  endif()
  # 指定测试频率时仅接收下列两个十进制赫兹值，未经检查的值不会传给编译器。
  if(DEFINED P4_SPI_TEST_HZ)
    if(NOT "${P4_SPI_TEST_HZ}" STREQUAL "2300000" AND NOT "${P4_SPI_TEST_HZ}" STREQUAL "4000000")
      message(FATAL_ERROR "P4_SPI_TEST_HZ must be 2300000 or 4000000")
    endif()
    target_compile_definitions(app PRIVATE P4_SPI_TEST_HZ=${P4_SPI_TEST_HZ})
  endif()
  # 加入外部样本的头文件和源文件，并编译本项目的 JSON 处理及上传状态机。
  target_include_directories(app PRIVATE "${P4_BUNDLE_DIR}")
  target_sources(app PRIVATE "${P4_BUNDLE_DIR}/p4_fixture.c")
endif()
# UI 的低电量、欢迎和关机界面在启用 UI 管理器时编译；随机输入测试有自己的开关。
target_sources_ifdef(CONFIG_UI_MANAGER app PRIVATE system_lpower_msgbox_view.c)
target_sources_ifdef(CONFIG_UI_MANAGER app PRIVATE system_welcome_view.c)
target_sources_ifdef(CONFIG_UI_MANAGER app PRIVATE system_goodbye_view.c)
target_sources_ifdef(CONFIG_MONKEY_TEST app PRIVATE system_monkey_test.c)

