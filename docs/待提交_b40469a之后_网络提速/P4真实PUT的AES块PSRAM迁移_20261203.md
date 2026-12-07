# UMA503-V7 真实 PUT AES 块 PSRAM 迁移

## 2026-12-03 三笔实机结果

**C 通过本轮门槛，提交供发布评审。** 历史 A 的 AEAD 中位数为 6.360 s，C 为 **4.510 s**，下降 **29.1%**，低于 5.088 s 门槛。正文写入中位数从 6.445 s 降至 **4.615 s**，下降 **28.4%**。SDK send 中位数两组均为 75 ms。提交评审的是本轮实测包，ZIP SHA-256 为 `b0e3dd13e9bad93a28acb8f2334d3d8c251f9ffe71b9977688a08f358922bfe5`。 [503 发布候选包](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/UMA503_P4_PUT_AEAD_PSRAM_C.zip) · [逐组复算与原始行号](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/run_0947_analysis.json)

| 样本 / PUT tid | PUT 握手及耗时 | AEAD（ms） | 正文 w（ms） | send（ms） | 剩余（ms） | PUT 阶段（ms） | 端到端（ms） |
|---|---|---:|---:|---:|---:|---:|---:|
| q100_c1 / 1609969166 | 完整，cache=miss，10,425 ms | 4,510 | 4,615 | 80 | 25 | 17,413 | 32,765 |
| q100_c2 / 1609969173 | 完整，cache=offered resumed=0，10,675 ms | 4,505 | 4,600 | 75 | 20 | 17,737 | 23,347 |
| q100_c3 / 1609969180 | 完整，cache=offered resumed=0，10,725 ms | 4,510 | 4,625 | 70 | 45 | 17,755 | 22,861 |
| **C 中位数** | 完整 | **4,510** | **4,615** | **75** | **25** | **17,737** | — |
| C 范围 | — | 4,505–4,510 | 4,600–4,625 | 70–80 | 20–45 | 17,413–17,755 | — |
| **历史 A 中位数** | 完整 | **6,360** | **6,445** | **75** | **15** | **18,438** | — |
| 历史 A 范围 | — | 6,320–6,365 | 6,445–6,455 | 70–80 | 5–55 | 18,111–18,445 | — |

- 三笔各有真实 PUT HTTP 200、最终 PASS，均为 `0xc02f`、六组、100 块。初次命令将 `rec01.m4a` 输入成了 `ec01.m4a`，源文件打开失败。改正路径后才开始 q100_c1 的有效样本。 [COM4 首笔](/C:/Users/PC/Documents/log/20261203/COM4_2026_12_03.09.47.13.576.txt:2034) · [COM4 第三笔结束](/C:/Users/PC/Documents/log/20261203/COM4_2026_12_03.09.47.13.576.txt:3218)
- 运行时读到 `SCTLR=00e7187d`，XIP 区 3 属性 `00000308`，PSRAM 区 4 属性 `00000303`，与 ABC 板测属性一致。RAM 运行地址 `0x7e042b84`、Flash 装载地址 `0x8037c3a4` 与链接图一致。启动复制检查和实际 PSRAM AES KAT 通过。三笔每组 `P4C G ram=calls`，各 **17/17** 条记录采用迁移路径。静态应用 RAM 余 864 B，三笔均取得完整 P4AE 明细。 [COM6 启动复制与 KAT](/C:/Users/PC/Documents/log/20261203/COM6_2026_12_03.09.47.44.385.txt:168) · [C 链接布局](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/layout_verification.json)
- 18 组 `rc=0`、`bad=0`、`flags=0`，均满足 `ag + sm ≤ w`，各条明文长度等于对应的 `ssl_write` 返回值。逐组记录 tick 累加与 AEAD 汇总一致，满组 G1/G2 与 P4AE 的 w 和 send 也一致。每笔成功明文和接受字节分别合计 265,113 B，记录分布为 16,384 B × 11、15,232 B × 5、8,729 B × 1。三笔 SPI 重发为零。 [COM6 首组明细](/C:/Users/PC/Documents/log/20261203/COM6_2026_12_03.09.47.44.385.txt:174) · [COM6 第三笔最终响应](/C:/Users/PC/Documents/log/20261203/COM6_2026_12_03.09.47.44.385.txt:792)

端到端按四个 HTTP 请求的完整／恢复及缓存状态逐笔匹配。q100_c1 与 q100_17 都是首个 POST 和 PUT 完整握手，两个后续 POST 恢复，端到端 **32.765 s 对 32.076 s，增加 0.689 s**。q100_c2/c3 与 q100_16 都是所有 POST 恢复，PUT 尝试恢复后完整握手，端到端 **23.347 s、22.861 s 对 24.185 s**，分别减少 **0.838 s、1.324 s**。这两笔共用一笔匹配的历史 A。q100_15 的首个 POST 恢复、PUT cache miss，缺少同状态 C。 [四段握手与配对数据](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/run_0947_analysis.json)

本轮计时为 5 ms OSA 墙钟，实际主频仍未核实。端到端包含握手和 API 各阶段的波动。服务端对象独立回读与 SHA-256 继续待验。

## 上板步骤

1. 将 [q100_c1.jsn](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/inputs/q100_c1.jsn)、[q100_c2.jsn](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/inputs/q100_c2.jsn)、[q100_c3.jsn](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/inputs/q100_c3.jsn) 复制到 3085E 的 `/NOR:/` 根目录。沿用同一份 `/NOR:/rec01.m4a`（265,113 B），然后退出 U 盘模式。如果复制流程需要重启 3085E，等它启动和 NOR 挂载完成。3085E 沿用已实测的 `ATS3085E_P4_GROUP_AB.fw`，本地归档 SHA-256 为 `1dd2186f6e11e62c9bab40d858c07103b9d6fa39326a3a90ddb4e3ca37604258`。
2. 开始记录 **COM4 和 COM6**，只给 503 烧录 [UMA503_P4_PUT_AEAD_PSRAM_C.zip](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/UMA503_P4_PUT_AEAD_PSRAM_C.zip)。等 COM6 出现 `SPI DMA READY` 且网络就绪。C 的 MPU、启动复制和 AES KAT 由 HTTPS worker 在第一笔 PUT 正文前执行。
3. 在 COM4 发送首笔命令。

   ```text
   app p4uploadfile /NOR:/rec01.m4a /NOR:/q100_c1.jsn
   ```

4. 首笔按下表验收。通过后在 COM4 逐条运行下面两笔。每笔等最终 `PASS` 再发送下一条，持续保存双端日志。若首笔遇到 `P4C … BLOCK`、`ram` 与 `calls` 不等、P4AE 缺项或业务报错，保留现场以便核对。

   ```text
   app p4uploadfile /NOR:/rec01.m4a /NOR:/q100_c2.jsn
   app p4uploadfile /NOR:/rec01.m4a /NOR:/q100_c3.jsn
   ```

清单 ID 依次为 `20261203100018`、`20261203100019`、`20261203100020`。内容字段与 q100_17 一致，已从本地源录音重算核对。源文件 SHA-256 为 `0230b21f0f543b247c19575314667a11920aab1159af4f850e0903dbb7454539`。服务端对象独立回读与 SHA-256 待验。

| 首笔核对项 | 日志条件 |
|---|---|
| PSRAM 核验 | COM6 出现 `P4C MPU`、`P4C MAP XIP`、`P4C MAP RAM v=7e042b84 l=8037c3a4`、`P4C C READY bytes=696` 和 `P4C KAT PASS`。历史 ABC 实机有效区属性为 XIP `00000308`、PSRAM `00000303`。这一轮读数随日志核实。 |
| 实际 PUT 与计数 | COM4 最终 `PASS`，`groups=6 group_blocks=100`。COM6 同一个 PUT `tid` 对应 `SPI HTTPS RESULT` HTTP 200 及六条 `P4C G`。各组 `ram=calls`，应依次为 3、3、3、3、3、2，合计 17。 |
| P4AE 正确性 | 同一 PUT 六组 `P4AE G` 到 `P4AE END` 齐全，`cs=c02f`、`rc=0`、`bad=0`、`flags=0`。各组 `ag + sm ≤ w`，成功明文和 `ssl_write` 正返回值各自合计 265,113 B。 |
| 记录分布 | 五个满组各为 16,384 + 16,384 + 15,232 B，尾组为 16,384 + 8,729 B。17 条的总频次为 16,384 B × 11、15,232 B × 5、8,729 B × 1。 |
| 握手与整轮 | 保留 COM6 的 `method=PUT`、`TLS ready`、G1/G2 和 `PP:`，以及 COM4 的 `P4 STAGE PUT`、`SPI HTTP FLOW`、`P4 FILE result`。 |

## 关闭版与历史 A

迁移开关 `P4_PUT_AES_PSRAM=1` 默认关闭，两种构建均通过。关闭版保留 `P4_PUT_AEAD_TIMING=1`，得到的 226,880 B `app.bin` 与已上板 PUT_AEAD 包逐字节一致。双方 SHA-256 均为 `a67b54d54ed25b328d5eb4e2d77d6f876ed65f5d595c13684011deeb8d070862`。按同板型、同 3085E 固件、同录音、同套件、默认 100 块和同口径复用 q100_15/16/17。 [关闭版与链接核对](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/layout_verification.json)

| 历史 A | AEAD（ms） | 正文 w（ms） | send（ms） | PUT 阶段（ms） | 端到端（ms） |
|---|---:|---:|---:|---:|---:|
| q100_15，完整握手 | 6,320 | 6,445 | 70 | 18,438 | 23,533 |
| q100_16，完整握手 | 6,360 | 6,455 | 80 | 18,445 | 24,185 |
| q100_17，完整握手 | 6,365 | 6,445 | 75 | 18,111 | 32,076 |
| 中位数 | **6,360** | **6,445** | **75** | **18,438** | — |
| 范围 | 6,320–6,365 | 6,445–6,455 | 70–80 | 18,111–18,445 | — |

q100_15/17 为 `cache=miss`，q100_16 为 `cache=offered resumed=0`。报告保留每笔完整或恢复状态及缓存信息。端到端比较取握手匹配的样本。 [历史原始证据与汇总](P4真实PUT记录层计时_20261203.md#三笔实机取证完成)

## 开启版范围与验收证据

- 仅当前 P4 worker 出站 TLS 1.2 `0xc02f` PUT 正文记录进入迁移路径。沿用 ABC C 的 ECB 回调和 AES 函数，在 AEAD 开始计时前切换该记录的 GCM 内层 ECB 入口，AEAD 停表后恢复，包括错误返回。握手、HTTP 首部、入站记录、收尾和其他连接仍调用原入口。计时窗、P4AE 结构、GROUP、会话恢复及 FILE10 配置沿用 PUT_AEAD。
- AES 块副本为 **696 B**，PSRAM VMA **`0x7e042b84`**、Flash LMA **`0x8037c3a4`**。位于 ABC 已验证的 OpenCPU `.data` 启动复制段内。C 的原 XIP 函数为 `0x8037d444`，两份机器码逐字节相同。与历史 A 对比，只有 AES 表地址的重定位字面量不同，指令和表符号一致。两处块函数与 A 的 32 B 边界内偏移均为 4 B。 [链接 map](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/slave/build/image/app.map:7051)
- AES `FSb`、`FT0..FT3` 和 `RCON` 仍在 PSRAM `.bss`，GHASH `last4` 仍在 QSPI XIP，各表仍只保留一份。加入启动复制段后，AES 表绝对 VMA 比 A 顺移 `0x2c0`，组内间距和 32 B 对齐保持一致。GHASH `last4` 从 `0x80388078` 链接到 `0x803883b0`。C 的 XIP 与 PSRAM AES 路径读同一份表。应用静态 RAM 使用 31,904 / 32,768 B，余 **864 B**。每组 P4AE 堆缓冲增 4 B，用于迁移成功记录计数。 [表与内存布局复核](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/layout_verification.json)
- 成品 ARM ELF 通过真实 `mbedtls_ssl_encrypt_buf` 入口测试，比较 A/C 的 17 条记录的密文和 tag。模拟器在 PSRAM 函数入口核对 C 的每一次 AES 块调用，并验证关闭记录采集时调用 XIP、AEAD 返回后恢复入口。公开 AES/GCM KAT、非整块尾部、低 32 位计数器进位和回绕通过。SDK 现有 25 项 HTTPS 回归检查通过。板上由同一 MPU/启动复制检查、实际 RAM AES KAT 和每组 `P4C G ram=calls` 确认迁移生效。 [成品 ARM 验证](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/verification.log)
- C 包内 `app.bin` SHA-256 为 `f6e667b0ae3ee0182df512617c3c15af26925911222993b951f48a6fbc3af6c9`，ZIP SHA-256 为 `b0e3dd13e9bad93a28acb8f2334d3d8c251f9ffe71b9977688a08f358922bfe5`。已核对与构建产物相同，并沿用实测 PUT_AEAD 系统载荷。 [封包校验](/D:/ats3085e/artifacts/spi_p4_put_psram_c_20261203/slave/package_verification.json)

| SDK 文件 | 用途 |
|---|---|
| `config/common/makefile.mk`、`config/common/app_linkscript_single_sim_xip.ld`、`demo/Makefile` | 默认关闭的迁移开关、条件编译和启动复制段落点。 |
| `third_party/mbedtls/library/aes.c`、`cipher_wrap.c` | C 与 ABC 共用已验证的 RAM 块副本、同构 ECB 包装和元数据。 |
| `demo/p4_aes_psram.c/.h`、`demo/p4_aes_gcm_bench.c` | 抽出并复用 ABC 的 MPU 与启动复制检查。 |
| `third_party/mbedtls/library/ssl_tls.c`、`common/include/p4_put_aead_timing.h`、`demo/spi_link_https.c` | 限定真实 PUT AEAD 的切换范围，计时外恢复和计数，首组前 KAT。 |
