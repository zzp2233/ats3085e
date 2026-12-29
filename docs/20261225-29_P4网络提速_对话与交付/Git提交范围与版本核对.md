# L89/L90 版本核对与 Git 提交范围

**最新实测所用的 3085 源码已经在 `D:/ats3085e` 当前 `main` 中。** 按 L89 的构建输入清单逐项对比，**21/21** 字节摘要一致。其中 **14 个已跟踪文件有差异、2 个文件尚未跟踪、5 个输入已在 HEAD**。所以本次只整理文档和核对证据，3085 源码沿用用户当前工作区。ATS 当前基线 `f0cce10`，UMA 当前基线 `fd2ceb1`。两仓保持原分支，未暂存或提交。

## 配对和验证

| 证据 | ATS3085E W52 | UMA503 R10 |
| --- | --- | --- |
| 实测身份 | L89，版本 `1.00_2612291721`，连续环 LIVE、短应答和提前加密均开启 | L90 APP_ONLY，`P4_V219_TX_OVERLAP=1`，实机标记 `V219R UMA LIVE L90 CAP=02190087 SINGLE TX_OVERLAP` |
| 两端协议 | `0x02190087`，显式 ATS TLS 后才进入配对的正文加速方式 | `0x02190087`，收到已核验的一批后，在下批 DMA 接收时调度上一批发送 |
| 固件包 SHA-256 | `02b7ecba0b255727bbb49e98f99017ff172690ba10f5956fec5d84ad52cfb079` | `b825535fc285acfe41c1cb4b7a971362f7e79e4d6ac28ab3b6b5e41dbf294659` |
| 实测 ELF SHA-256 | `ada3793f5cbfc8fe51a3078a97a0c216d29b711ce847da6b711cd1fc1f549bf2` | `439777fb2305e314ed294f0f78485ea692479d928bf66fa00a294268a0d36904` |
| 当前工程核对 | L89 本机构建的 `w52.sha256` 21 项全匹配；归档固件包和 LIVE ELF 摘要匹配。独立查看链接开关、能力号、选路 6/6 和目标约束 7/7 | L90 `inputs.sha256` 65 项和 `package-inputs.sha256` 13 项分别全匹配；本机离线复跑的 L90 对端 ELF 与发布归档 ELF 摘要一致 |
| 本次复验 | 预加密额度、尾块、输出、超时和截止窗口边界离线通过 | 与 L89 模型联调，19 种延后发送边界离线通过 |

`L89/build.json` 的 `inputs` 记录的是厂商包 `bin_orig` 打包输入，当前源码逐项核验使用 `w52.sha256`。两种摘要对应不同文件集合。本次核对使用已有产物，未重新编译、打包、烧录或联网。

L89 单笔 **2.662 Mbps**，搭配 L90 后单笔 **3.430 Mbps**。L91–L98 同一测试配对四笔旧路、四笔新路均成功，正文中位速率 **0.957→3.403 Mbps**，整笔 **53.967→25.635 s**。L101 已退出性能镜像，旧路继续作为产品默认。SPI 首错、真切电、整机功耗和发布条件仍见阶段报告。[L89 构建回执](<../../artifacts/board_test/V2/P4_V2_0/V2.0.19/L89/build.json>) · [L90 先导](<../../artifacts/board_test/V2/P4_V2_0/V2.0.19/L90/RESULTS.md>) · [L91–L98 对照](<../../artifacts/board_test/V2/P4_V2_0/V2.0.18/RESULTS-L91-L98.md>) · [L101 恢复](<../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L101/verified.pass>)

## ATS3085E 提速提交

本轮提速提交为 605b298190e6b0dcbc8911c2cc4d5b87935c5ea7，共 12 个文件。它包含 W52 连续环、短应答、TLS 提前加密、构建档位、无密钥测试夹具及 4 KB Shell 配置。CMake 只纳入提速档位的差异。V2.0.20 的 DONE 回查、SCLK 和响应丢失诊断、V2.0.22 的发布命令限制及本机验收脚本留在工作区。历史实测数据对应当时的 L89/L90 配对固件。

## ATS3085E 冻结输入与原审核范围

建议先准备一笔“复现实测提速配对”的功能提交。以下列出冻结 L89 输入中当前相对 HEAD 有变化的准确文件。`app/` 表中指 `TAG_ZS3085E_241230/application/bt_watch_no_psram/`。

| 范围 | 纳入检查的文件 |
| --- | --- |
| TLS 正文与板间协议 | `app/src/main/p4_tls/client.c`、`app/src/main/p4_tls/tls_config.h`、`tools/p4_v216/port.c`、`tools/p4_v216/wire.h`、`tools/p4_v217/adapter.h`、`tools/p4_v217/frame.c`、`tools/p4_v217/spi217.inc`、新增 `tools/p4_v219/ring.h` |
| 构建档位 | `app/CMakeLists.txt`、`tools/p4_v217/build.py`、新增 `tools/p4_v222/shell_stack.conf`。该最后一个文件虽放在 V222 工具目录，实际列入 L89 冻结构建，Shell 栈为 4096 B |
| 同文件的功能差异，建议分块评审 | `app/src/main/p4_upload.c`、`p4_upload.h`、`spi_link_p4.h`、`spi_link_file_host.h`、`system_app_shell.c`。选入与 L89 配对及受保护入口互相依赖的变化；发布命令限制、专项注错及恢复取证按用途另分。精确复刻本附表的 21 项摘要则需要对应冻结文件的完整字节 |
| 已在基线的输入 | `app/src/main/p4_checkpoint.c`、`spi_link_p4_local.h`、`p4_tls/l25.c`、`p4_tls/hardware.c`、`tools/p4_v217/adapter.c`。这些已存在于 HEAD，不需要作为新增写入 |
| 构建和离线验收工具 | `tools/p4_v219/live_ring_build.py`、`mother.py` 及其实际依赖；`ring_overlap_review.py`、`overlap_guards.py`、`overlap_faults.py`、`ring_schedule_review.py` 等验证工具可随对应能力另交测试提交。按 [114 项文件表](VSCode_114项文件逐条说明.md)选择，避免整目录一并加入 |

精确复刻 L89 的文件快照和按功能拆分提交是两个审核口径，当前保留两者证据。若按块拆出共同文件里的其他阶段差异，最终候选应先重新做无凭据构建及双端正常、异常路径回归，再决定是否引用原版速度作为交付结果。上述范围是评审清单，尚未生成或暂存一个经过复建验证的独立提交。

## UMA503 配套提交范围

**L90 的发送调度留在 UMA503 工程。** 优先评审 `tools/p4_v217/ring219.h`、`ring219.inc`、`slave217.inc`、`build217.py`、`live_ring219.py`，以及 `tools/p4_v212/{l25_212.c,stream212.c,stream212.h}`、`tools/p4_v216/{wire.h,owner216.c}`。构建和启动证据涉及 `startup/app_release/config/common/makefile.mk`、`startup/app_release/app_main/{Makefile,app_main.c}`。RAM 热点、CRC 表与 packed 接收的配套依赖也核对 `startup/app_release/third_party/mbedtls/library/p4_tables.inc`、`startup/app_release/demo/{spi_link_dma_slave.h,spi_link_p4_packed_rx.h}`。分块时按 L90 的 65 项输入、13 项封包输入与编译定义核对依赖闭包。`fixture219.h`、`memory219.inc`、`profile219.h` 等诊断和计时配套可随对应构建测试另交。

`spi_link_dma_circular.h`、`tools/p4_v217/pair_trace.inc` 与已有 `tools/p4_v220/` 里有独立 SPI 首错诊断，保留现状，按单独目的审核。共享线协议或能力号变更，应两仓配套审查。

## 单独提交或保留的事项

- **文档提交**包含本归档首页、会话索引、阶段报告、114 项清单、拟提交说明以及原 `docs/README.md` 导航、文档和资产移位。本机对话正文和截图副本放在归档的忽略目录。
- **SPI 首错和防重复验收**与 **V2.0.21 长稳／V2.0.22 发布隔离**建议各按功能提交。涉及 `.c` 等共用文件先分块审核。已有 `tools/ats3085e_bench.py`、`tools/p4_v217/real.py`、`tools/p4_v220/vendor_package.py`、第一轮首错回放与诊断改动均按原样保留。
- **本机证据**包括 `.la/1798513501/data.bin`、`.local/`、原始 `artifacts/`、临时认证配置、设备快照、原始对话和截图，不进入源码提交。归档通过索引引用原件。

拟用 UTF-8 提交正文分别见 [ATS3085E](commit-message-ATS3085E.txt) · [UMA503](commit-message-UMA503.txt) · [文档整理](commit-message-docs.txt)。
