# V2.0.11 L27 · V7 最小接入

仅在 UMA 当前工程当前分支同步同路径的 wire.h、slave211.inc、pair211.h，按字节复制，禁止换行转换。ATS 的 manifest.py 由 wire.h、slave211.inc、生成器和 20 项计划派生 v211 pair ee98dc66 与 U 9e589fe60acb。U 标识接口实现，实际集成树及成品另用完整 SHA-256 绑定。禁止沿用 L26 包或改动其文件。

1. makefile.mk 参照 P4_V210 增加独立 P4_V211=1，互斥旧诊断和业务开关，要求 EXTERNAL_BUILD_ROOT，原 packed/BOOT 宏不变，include 仅指新路径。app_main.c、demo_spi.c 在 L25/L26 公用诊断条件并入 P4_V211，保留 ss209 和 8192 栈。
2. demo/spi_link_dma_circular.h 同样扩展正负公用条件。三个 L26 专属分支前插入 P4_V211，分别包含 pair211.h、slave211.inc 和调用 bench211(ss209)。保留 BOOT 身份回填、CRC、DMA/guard、唤醒与故障清理。无需网络。控制 Answer 452 B，受限档只保留一个 9600 B 窗，ARM 后消费 257 B，POLL 按 200 Hz 时基暂停再短吃，或到期 -110 后显式 CANCEL、CLOSE。FETCH 重取不推进。
3. 新 tools/p4_v211/release.py 参照原版 bench/pack/daily，核验三文件与 ATS 同字节。只在 UMA 仓隔离输出，建议 .local/t211/u1/tmp/image/app.{elf,bin}，保留 map、宏、命令、源码哈希、nm、栈、构建日志及 APP_ONLY zip，回报实际绝对路径与哈希。保留 Group 0 白名单且仅 Group 7 app 写入。不操作设备、占用检查或网络。若编译需改共享文件先反馈。
