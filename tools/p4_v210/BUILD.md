# P4_V2_0 · V2.0.10 · L26 构建和复核

2026-12-27 原机双端单次作业 run 4178503545 已完成，42/42 PASS。两只已安装包、首次下载的 [SHA256SUMS.txt](SHA256SUMS.txt) 和 [manifest.json](manifest.json) 原样保留。[DELIVERY.sha256](DELIVERY.sha256) 覆盖本目录除它自身之外的全部文件，包括三段现场记录、原 ZIP、复核输出和历史索引。实测判据见 [VERIFY.md](VERIFY.md)。勿重复烧录或发令。

|已装成品|字节|SHA-256|
|---|---:|---|
|[ATS KEEP_NOR](P4_V2_0_V2.0.10_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw)|15731712|a28d89823ea83dab647ec46427e7e921f6c204e80c061d8aeeb74a43eefbd112|
|[UMA V7 APP_ONLY](P4_V2_0_V2.0.10_DIAG_UMA503_SPI_APP_ONLY.zip)|3493716|c6dfa986df0bdcd9f50bddff7505d62376fde9f4c820a12fd9a7433916eed067|

## 来源和本次增量

两仓在 main 工作区直接构建，含未提交的 L25 基线。版本标识采用已安装 UMA 源码参与复算的 pair 0d4d638b、A 5e63ac246c15、U 8a45179a484e、v210 plan 1。ATS 版本 1.00_2612272204。归档用 [ATS 文件索引](evidence/ATS.txt)、[UMA 文件索引](evidence/UMA.txt) 和 [逐字节快照](evidence/source/) 固定已烧版本的源码和本次离线工具。两个 L25 工具目录均已与前次证据比对。早期预编译输出不参与验收。

**工作区已变化。** 本轮初查两仓原索引均一致。归档期间两仓出现并行修改和 p4_v211 文件，保留原状。[差异记录](evidence/worktree-drift.txt) 独立列出封存时的差异。为复核原配对，按 [输入顺序](evidence/pair-inputs.sha256) 补齐原索引之外的 16 个文件。优先使用烧录前快照，ATS 的 tools/p4_v208/crypto.c 取自下列 ATS 提交，其他缺项取自与摘要匹配的工作区。前 23 项为 ATS，后 13 项为 UMA，共用的 wire.h 和 manifest.py 各列两次。两端完整 SHA-256、42 项计划、pair 和两份 pair210.h 均与已烧版本相符。不可用当前工作区直接替代这组输入。

- ATS main `0c81a4fed390aff63c2c5b36c979192db251f47e`。[相对 L25 的差异](evidence/ATS-from-L25.patch) 涵盖应用 CMakeLists.txt、system_app_main.c 的开关及启动，bt_drv.c 的诊断日志限制，spi_acts_spi2_circular.h 的 TX 停放分支，以及 tools/p4_v208 的 bench.cmake、session.c、tls208.h。后者未列于 L25 差异清单，按该次 HEAD 比较。
- ATS [tools/p4_v210](evidence/source/ATS/tools/p4_v210/) 新增 host.c、wire.h、identity.inc、pair210.h、manifest.py/json、slave210.inc。build.py、preflight.py、verify.py 用于构建和核验。wiretest.py、tlscheck.py 分别运行链接镜像协议及握手仿真。audit.py 和 archive.py 负责独立复核和索引。bench.py、capture.py、analyze.py、regress.py 与 L26.cmd 负责受控采集及离线回归。操作单、构建说明、核验说明及内存表同步到归档根。
- UMA main `1734bd0351b8856cda1b1ec15cfaab78cfa2a63a`。[相对 L25 的差异](evidence/UMA-from-L25.patch) 在 app_main.c、makefile.mk、demo_spi.c、spi_link_dma_circular.h 增加独立 P4_V210 与任务入口。[tools/p4_v210](evidence/source/UMA/tools/p4_v210/) 含 README.md、release.py、slave210.inc、wire.h。两端同名协议及从端文件逐字节一致，实际 V7 来自 UMA 工程。此次续接只读复核 UMA，没有再次改动或安装。
- [本机构建及回执索引](evidence/local.sha256) 映射两端最终 ELF、BIN、map、配置、命令、构建记录、日常对照和原始烧录回执。大文件原位保留。ATS 为 [a1](file:///D:/ats3085e/.local/t210/a1/)，UMA 为 [u1/tmp](file:///D:/ats3085e/.local/t210/u1/tmp/)。[V7 编译](evidence/command.txt)、[封包](evidence/V7-package.txt)、[源码摘要](evidence/V7-sources.sha256)、[ATS 配置](evidence/ATS.config) 已留档。

## 正式归档与复算

现场输入仅取 [board_run_01](file:///D:/ats3085e/.local/t210/board_run_01/) 下三个独立目录层级。根目录直属 11 个文件保存在 [prepare_01](logs/L26_01/prepare_01/)，第二段 11 个文件在 [fresh_02](logs/L26_01/fresh_02/)，唯一实测 12 个文件在 [fresh_03](logs/L26_01/fresh_03/)。[34 个原件](logs/L26_01/SHA256SUMS.txt) 的文件名与字节均保持原样。两次准备未发令，各段 pre_A、pre_U 保持独立。原打包文件不含 pre 原文，另有 segments.sha256 校验。日志和 ZIP 仅限本机审阅。

本次复核在 ATS 的 tools/p4_v210 增加 [review.py](review.py)，修订 archive.py、BOARD_TEST.md、VERIFY.md、BUILD.md、memory.csv。没有更换采集器、分析器、协议、固件或配对。原入口 bench.py 先重启 ATS，现场独立控制流程对后两段改为先复位 V7。现场实现未随原件提供，以 [control.log](logs/L26_01/fresh_03/control.log)、[时间索引](logs/L26_01/fresh_03/timing.csv) 和原始双端日志为准。原入口的 [预检阻断](evidence/preflight.log) 仅是前期历史，不能替代实测。

[旧清单](evidence/history/pre-board/DELIVERY.sha256) 与变更前的文档和工具存于 [历史目录](evidence/history/pre-board/)。旧清单中未变的文件仍按原路径校验。新工具逐段固定全目录摘要，比对原件、归档件、内外清单和 ZIP，重建采集块偏移并检查时序。仅对 fresh_03 双日志调用原分析器，在 ATS 临时目录生成 CSV 与结论，均与原件逐字节一致。不得在原件或已封存目录直接运行会写报告的 analyze.py。

## 本机离线复核

从 ATS 工程根目录运行。Python 3.9 有 pyelftools，Unicorn 来自本机 .local/epd_testlib。原入口依赖 Actions SDK Python 3.8 和 pyserial 3.5。核验实测与总索引只需第一组命令，见 [本次复核输出](evidence/review.txt)。脚本严格校验两仓快照，另提示 WORKTREE DIFFERS。加 --strict-worktree 可强制现工作区也匹配，本次预期失败。后面的构建与仿真命令供追溯，依赖原版源码，未在实测后重建固件。

~~~powershell
Set-Location D:\ats3085e
py -3.9 -B -X utf8 tools/p4_v210/archive.py
~~~

~~~powershell
Set-Location D:\ats3085e
$v = 'tools/p4_v210'
$o = '.local/t210'
$golden = Join-Path $env:TEMP ('L26-' + [guid]::NewGuid() + '.txt')
py -3.9 -B -X utf8 "$v/verify.py" "$o/a1"
py -3.9 -B -X utf8 "$v/wiretest.py" "$o/a1/zephyr/zephyr.elf" "$o/u1/tmp/image/app.elf" $golden
py -3.9 -B -X utf8 "$v/tlscheck.py" "$o/a1/zephyr/zephyr.elf"
py -3.9 -B -X utf8 "$v/regress.py"
py -3.9 -B -X utf8 "$v/audit.py"
py -3.9 -B -X utf8 "$v/archive.py"
& "$v/L26.cmd" --offline
~~~

## 重建参考

以下仅记录原版工程的构建方法。双仓来源与已烧配对一致且严格核验通过后才适用，输出到全新目录。ATS 使用 Zephyr、GNU Arm 9 和 MinGW Makefiles，V7 使用原 SDK gnumake 与 Arm GCC。不得覆盖 a1、u1、已安装包或回执。重新编译的时间和版本字段可能改变，产物须单独核验。

~~~powershell
Set-Location D:\ats3085e
$v = 'tools/p4_v210'
$u = 'D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/p4_v210/release.py'
$r = '.local/t210/rebuild-' + [guid]::NewGuid()
py -3.9 -B -X utf8 "$v/build.py" bench --output "$r/ats"
py -3.9 -B -X utf8 "$v/build.py" pack --output "$r/ats"
py -3.9 -B -X utf8 "$v/verify.py" "$r/ats"
py -3.9 -B -X utf8 $u bench "$r/uma"
py -3.9 -B -X utf8 $u pack "$r/uma"
~~~

ATS 的 P4_SPI_BENCH=ON 与旧诊断、外部配置和产品入口隔离。UMA 的 P4_V210=1 要求独立输出。日常对照分别由 build.py daily 和 release.py daily 产生。复核范围与差异见 [独立检查](evidence/independent.txt)。正式记录存在时，archive.py 默认和 `--collect` 均仅核验，禁止重新覆盖档案。
