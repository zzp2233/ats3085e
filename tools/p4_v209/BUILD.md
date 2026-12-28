# P4_V2_0 · V2.0.9 · L25 构建索引

ATS main 派工 121a280，实际 0c81a4fed390aff63c2c5b36c979192db251f47e。UMA main 派工 63cc27b，实际 1734bd0351b8856cda1b1ec15cfaab78cfa2a63a。两笔前进均为用户已提交的自动烧录工具。当前工作区直接构建，均带未提交改动。用户已有派工单 docs/P4_V2_0_V2.0.9_UMA503双向TCP与背压验证派工单.md 未改，未纳入补丁。

[归档根目录](file:///D:/ats3085e/artifacts/board_test/V2/P4_V2_0/V2.0.9/) 下 evidence/ATS.txt、UMA.txt 按文件列出哈希，各自同名 .patch 和 .zip 包含修改和新增源码。仅在本机保留 ELF、BIN、SDK 输出、构建期隔离测试身份和串口原件。主目录仅有两只可刷包，SHA256SUMS.txt 绑定包与工具。此前调试版本在 .local/t209/r1、r2、r3、r4 隔离，不用于交付。

| 目标 | 实际文件 | 字节 | SHA-256 |
|---|---|---:|---|
| ext_nor | P4_V2_0_V2.0.9_DIAG_ATS3085E_HEADLESS_TCP_KEEP_NOR.fw | 15731712 | 0733ab2a40ab9dd5a98632da5de1b79b1658836c2f070ca298f97f45743a9f99 |
| V7 | P4_V2_0_V2.0.9_DIAG_UMA503_TCP_APP_ONLY.zip | 3506260 | 432f56db0f4240301e46693beaa66a83773166d05146ad46b9f0dd55fa295705 |

pair 6177876c，ATS 42f2d5af0bd2，UMA 4dc4e41cd588，v209 plan 1。pair 沿用 UMA 已烧版本对应的首次匹配摘要，条件是 UMA 源码、wire.h 和用例表不变。ATS 后三次修订仅涉及本地 DMA 时序和日志。最终采集器还会拒绝旧 ATS build。重建会重新生成临时隔离 CA、叶证书和测试时间，因此需重新核验成品哈希。未使用业务密钥。

## 本机命令

工作目录 D:\ats3085e，Zephyr 2.7、GNU Arm 9.3.1、Python 3.9.13、pyelftools 0.32、Unicorn 2.1.4（.local/epd_testlib），串口使用 Actions SDK Python 3.8 和 pyserial 3.5。UMA 用 SDK 自带 gnumake 和 Arm GCC。实际隔离输出 a10、u9 已存在，重建用下列新目录。仅离线运行。

~~~powershell
$env:PYTHONUTF8='1'
$v='tools/p4_v209'
$w='D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/p4_v209'
$ab='.local/t209/ats_rebuild'
$ub='.local/t209/uma_rebuild'
py -3.9 -B $v/manifest.py
py -3.9 -B $v/build.py --output $ab
py -3.9 -B $v/verify.py $ab
python -B $w/release.py bench $ub
python -B $w/release.py pack $ub
py -3.9 -B $v/wiretest.py $ab/zephyr/zephyr.elf $ub/tmp/image/app.elf .local/t209/new_golden.txt
py -3.9 -B $v/emulate.py $ub/tmp/image/app.elf
py -3.9 -B $v/looptest.py $ub/tmp/image/app.elf
py -3.9 -B $v/regress.py
~~~

实际审核用 py -3.9 -B tools/p4_v209/verify.py .local/t209/a10，双端 ELF 试验使用 .local/t209/a10/zephyr/zephyr.elf 和 .local/t209/u9/tmp/image/app.elf。归档工具 archive.py .local/t209/a10 .local/t209/u9 核对已放入主目录的最终包。离线日志解析用 python -B analyze.py <复制到新目录的两份日志所在目录>，避免改动原件。

- ATS 的 a10.log、a10.verify、a10/build.ninja、a10/zephyr 下的 .config、zephyr.elf、zephyr.map、zephyr.bin 和 a10/_firmware 为证据。P4_TCP_BENCH=ON，使用 W52 裁剪和无屏保护，禁止同时开启 L24、产品上传、外部密钥或额外配置。保留蓝牙、录音、阅读资源、任务看门狗和充电。测试对端使用独立 49152 B 池。
- UMA 的 u9/tmp 下 command.txt、build.log、macros.txt、nm.txt、asm.txt、demo/obj/demo_spi.su 和 image/app.{elf,map,bin} 为证据。P4_V209=1、BOOT_SYNC、FILE10_MIXED、MIXED_REAL=0，SSP2 RX30/TX29。生成头仅 AID 在 ATS 后续修订中变化，UMA 不引用 AID。CP 2383872 B，SHA-256 5c71f168ba5fe594cf6f8161818501ac64e472bcf558ae13925912c4496ce6c2，另验 R10 参考 ZIP。arelease 内部容器限隔离目录，交付取 checked.zip。
- 日常对照 ad3 为 W52、P4_LOCAL_UPLOAD、P4_READER、P4_W52_TRIM、dummy.bin 占位输入，ad3.last.log 为最终 SPI 和蓝牙驱动增量重链。ud3 为 release.py daily 的原 R10 组合。两者均不提供烧录包。

## 分仓改动及中文提交建议

**ATS**　建议标题「P4 V2.0.9：接入双向 SPI 诊断、批量 TLS 记录供数和 L25 一键采集」。应用 CMakeLists.txt、src/main/system_app_main.c 增加互斥构建和启动标记。zephyr/drivers/spi/spi_acts_spi2_circular.h 管理 TX 停放与恢复。zephyr/drivers/bluetooth/bt_drv.c 仅在 L25 关闭蓝牙密钥与报文转储。tools/p4_v208/bench.cmake、session.c 仅为 L25 接入新入口和真实记录出口。新增 tools/p4_v209/ 的 host.c、wire.h、pair209.h、manifest.py、manifest.json 管理调度与帧契约，build.py、verify.py、archive.py 负责构建检查归档，L25.cmd、capture.py、analyze.py、receiver.py、compare.py 负责现场和对账，regress.py、wiretest.py、emulate.py、looptest.py 负责离线测试，BUILD.md、VERIFY.md、BOARD_TEST.md、PROTOCOL.md、memory.csv 保留索引、实测及复现说明。

**UMA**　建议标题「P4 V2.0.9：增加有界双向 TCP 任务、独立 P4T 供数及 APP_ONLY 校验」。startup/app_release/app_main/app_main.c、config/common/makefile.mk 隔离产品功能，demo/demo_spi.c、demo/spi_link_dma_circular.h 接入任务、配对和 DMA。新增 tools/p4_v209/wire.h、slave209.inc、socket209.inc 和 release.py 实现线协议、队列、非阻塞 TCP、本机监听、独立源与厂商封包。提交正文应注明 L25 本地回环未通过、实网未执行，避免据此放行迁移。
