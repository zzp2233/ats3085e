# P4_V2_0 · V2.0.11 · L27 离线构建与来源

两仓 main 当前工作区均含既有未提交改动。构建在各自原工程进行，归档快照只用于审计。未暂存、提交、切分支或建 worktree。

|包|字节|SHA-256|
|---|---:|---|
|[ATS3085E KEEP_NOR](P4_V2_0_V2.0.11_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw)|15731712|6ca84b0c8cfe009545f9623cd260ce9f3f39c280f7b42eac011c6cde3f52ff08|
|[UMA503-V7 APP_ONLY](P4_V2_0_V2.0.11_DIAG_UMA503_SPI_APP_ONLY.zip)|3494502|2539e24bc121585aea484d5599e44c3031fa0a23bc88c189ae40fedacc6f6def|

- ATS main `0c81a4fed390aff63c2c5b36c979192db251f47e`，版本 1.00_2612272319。见 [源码索引](evidence/ATS.txt)、[现有文件相对 L26 的增量](evidence/ATS-from-L26.patch) 和 [新增工具](evidence/source/ATS/tools/p4_v211/)。应用 CMake 与 system_app_main.c 选择无屏入口，驱动 spi_acts_spi2_circular.h 增加独立分段路径，p4_v208 的 bench.cmake、session.c、crypto.c 仅在 P4_PIPE_BENCH 接入。既有 bt_drv.c、tls208.h 及 L25/L26 工具无本轮编辑。
- UMA main `1734bd0351b8856cda1b1ec15cfaab78cfa2a63a`，由 UMA 执行对话在 UMA 原仓接入与构建，本对话仅只读复核和收包。见 [源码索引](evidence/UMA.txt)、[增量](evidence/UMA-from-L26.patch)、[构建命令](evidence/UMA/command.txt)、[封包命令](evidence/UMA/package.txt) 和 [814 项构建输入](evidence/UMA/sources.sha256)。app_main.c、makefile.mk、demo_spi.c、spi_link_dma_circular.h 负责独立开关、启动与回收，tools/p4_v211/release.py 负责构建和封包。
- [计划](manifest.json) 的 v211 pair ee98dc66、U 9e589fe60acb 固定共享实现与顺序。wire.h、slave211.inc、pair211.h 两仓同字节。ATS 另嵌 A 2f9cbc1481c7。短标识用于诊断配对，完整来源和包身份用 SHA-256 查验。重建改动需更新相应身份和成品清单，禁止以旧配对发新包。
- [本地证据索引](evidence/local.sha256) 及 [总清单](SHA256SUMS.txt) 登记实际输出。ATS .local/t211/a1、ad1，UMA .local/v211/u1、daily。归档包含两端 ELF/BIN/map、配置、命令、日志、快照及独立核验。禁止用厂商全量中间包上板。

## 只读复核

L27 已封存。首版 [111 项清单](evidence/recovery/initial.sha256) 对应固件交付时的 [ATS 工程快照](evidence/source/ATS/tools/p4_v211/)。[采集版 117 项清单](evidence/capture/SHA256SUMS.txt) 中已更新的同名脚本、三份文档和内存表按 evidence/capture/ 快照核对，其余按归档根核对。原 [归档脚本](evidence/recovery/archive.py) 保留。当前 [归档核验脚本](evidence/review/archive.py) 与 [工具索引](evidence/review/ATS.sha256) 对应封存版。两包、端点源码、配对和原始记录不变。

[原件索引](recovery.sha256) 按 ATS 仓根相对路径冻结下载与首段共 20 项。现场已唯一发令，保留两段及所有预留。复核需要本机原始回执、归档双录和 V2.0.10 的 fresh_03。前两条 Python 命令仅需 3.8 以上标准库。第三条需 pyelftools，核对 ATS 当前源码、构建留存和归档内 UMA 快照，不访问 UMA 工作区。

~~~powershell
Set-Location D:\ats3085e
py -3.9 -B -X utf8 tools/p4_v211/review.py
py -3.9 -B -X utf8 tools/p4_v211/review_test.py
py -3.9 -B -X utf8 tools/p4_v211/archive.py --ats-only
~~~

复核程序只读重算并比较已封存的 CSV 和 JSON。历史回放使用冻结的解析器重现首错，再用现版原位读取同一批文件。反例只在内存变异。禁止覆盖 logs 和 review/L27_02。

## 构建阶段的深入复核记录

在 ATS 工程根运行。第一条仅需 Windows 和 Python 3.8 以上标准库。深入复核使用 Python 3.9、pyelftools、.local/epd_testlib 内 Unicorn、本机 GNU Arm 9 和 SDK，双仓原位。模拟用 Python 自带的 libcrypto-1_1.dll。每条有异常均停止。

~~~powershell
Set-Location D:\ats3085e
$v='tools/p4_v211'
$d='.local/t211'
$u='D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644'
$aelf="$d/a1/zephyr/zephyr.elf"
$uelf="$u/.local/v211/u1/tmp/image/app.elf"
& "$v/L27.cmd" --offline
py -3.9 -B -X utf8 "$v/archive.py"
py -3.9 -B -X utf8 "$v/verify.py" "$d/a1"
py -3.9 -B -X utf8 "$v/audit.py"
py -3.9 -B -X utf8 "$v/review_test.py"
py -3.9 -B -X utf8 "$v/wiretest.py" $aelf $uelf "$d/golden-$([guid]::NewGuid()).txt"
py -3.9 -B -X utf8 "$v/tlscheck.py" $aelf
py -3.9 -B -X utf8 "$v/linktest.py" $aelf $uelf
py -3.9 -B -X utf8 "$v/linktest.py" $aelf $uelf --tls
~~~

## 从两仓重建

沿用上段变量，核对源码后在各自仓库输出到新目录。UMA 命令由具备 UMA 写权限的执行端运行。原 ATS 工程使用 P4_PIPE_BENCH=ON，复用原 TLS 配置和硬件 AES 批量。UMA 使用 P4_V211=1 和 EXTERNAL_BUILD_ROOT。日常 ATS 对照仅在独立输出中用全零占位文件，不读取产品密钥。复建时间戳和包哈希可能变化，禁止覆盖本次交付。

~~~powershell
$r=[guid]::NewGuid().ToString('N')
py -3.9 -B -X utf8 "$v/build.py" bench --output "$d/$r"
py -3.9 -B -X utf8 "$v/build.py" pack --output "$d/$r"
py -3.9 -B -X utf8 "$v/verify.py" "$d/$r"
py -3.9 -B -X utf8 "$v/build.py" daily --output "$d/daily-$r"
Set-Location $u
py -3.9 -B -X utf8 tools/p4_v211/release.py bench ".local/v211/$r"
py -3.9 -B -X utf8 tools/p4_v211/release.py pack ".local/v211/$r"
py -3.9 -B -X utf8 tools/p4_v211/release.py daily ".local/v211/daily-$r"
~~~

归档脚本默认只核验。已有现场日志目录，禁止重新组装。从归档根目录运行 `py -3.9 -B -X utf8 analyze.py logs/L27_02` 可单独核对现场双录与索引，仅输出重算结果，保留原件。
