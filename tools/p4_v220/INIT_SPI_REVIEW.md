# P4_V2_0 · V2.0.18 / V2.0.20 接续验收

2026-12-29。ATS `main@f0cce10`，UMA `main@fd2ceb1`。V218 八笔仍为 3 成功、4 笔首次 INIT 失败、L35 无板端终态；L35 的独立 GET 为 0 B，整组 `NO_COMPARISON`。V220 两个新事务各有一次 PUT、一次 COMPLETE、权威 SYNC_SUCCESS，冷启后板端读回 DONE 仍待验。以下时间从各笔 START（V218）或 FILE begin（V220）计至宿主收到对应串口行。它们不能作为 READY、CS 或时钟边沿的时刻。[V218 定稿](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/ACCEPTANCE.md) · [V220 定稿](RESULTS.md)

## 双端最早可证的故障

| 笔次 / 入口 | W52 观测，毫秒 | R10 观测与归因上限 |
|---|---|---|
| L33 显式 ATS_TLS | 958.4 首次 HOST 4 对，10186.8 为 11 对、INIT −1002 | 10098.2 首次 RECOVERY begin。10199.4 第二次已晚于主端失败，不能算首错。 |
| L34 显式 ATS_TLS | 958.7 首次 4 对，10337.5 为 12 对、INIT −1002 | 10247.9 首次 RECOVERY begin，随后 end。 |
| L38 默认 LEGACY | 959.4 首次 4 对，36300.5 为 7 对、INIT −1002 | 采集计数 COM6 有 78 行，白名单输出没有本笔从端首错。−216、−217 或 TLS 结果均无法从此档确定。 |
| L39 显式 ATS_TLS | 957.6 首次 4 对，10316.7 为 INIT −1002，末次 HOST 为 10 对 | 10222.7 首次 RECOVERY begin，随后 end。 |
| L40 DONE 普通默认入口 | 609.9 SOURCE，36285.4 INIT −1002 | 本笔报告确认 partial_pair −216。四条 FAT、独立链尾和宿主 DONE 已核验。 |
| L40 DONE 只对账入口 | 608.0 SOURCE，36294.9 INIT −1002 | 单独发令的第二笔也记录 partial_pair −216。该入口源码选择 route=1，使用低频 POST；普通默认入口为 route=0。两种配置均出现此保护。 |
| L41 恢复后首次默认入口，供对照 | 606.3 SOURCE，10246.9 INIT −1002 | 长 QUIET 后 REARM=0，第二槽见证与右移两位相符，−217 后双方 RESYNC。此后另一次有锁恢复完成上传。 |
| L41 DONE 默认入口 | 610.8 SOURCE，130406.6 INIT −1002 | TLS 完成、QUIET REARM=0，其后 partial_pair −216、SPI DMA 挂起，主端等下一 READY 超时。此前仅重启 W52 的门检未发时钟，属于不同尝试。 |

L33/34/39 的原始采集只保留 `SPI RX RECOVERY begin/end`。R10 TIMING 源码中 begin 的唯一打印点在 −217 分支，且要通过两槽守卫、两个非零见证、无在途恢复或 worker 持组及稳定边界复核。可据此分类这三笔；每槽具体字、首次异常 bit、最后一次 arm 时刻和 READY 电平都已被过滤。L40 的公开事务 TSV 只保存业务事件，逐笔 −216 依据是同笔板测报告；其中对两次 DONE 的描述未逐笔给出槽内字节数、arm 到故障的耗时或实测电平。L41 的两种故障分属两笔。[L33](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/L33/events.tsv) · [L34](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/L34/events.tsv) · [L38](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/L38/events.tsv) · [L39](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/L39/events.tsv) · [V218 过滤器](../p4_v218/live.py) · [L40 板测](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/RESULTS.md) · [L40 时间](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/client-events.tsv) · [L41 板测](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/RESULTS.md)

## 实装来源与 POST 路由

| 实测组 | W52 | R10 |
|---|---|---|
| V218 L32–39 | 1.00_2612282236，UART 计时包 SHA-256 前缀 `e24d20943105`，LIVE、MEASURE 开，QUIET_TRACE 关；ELF `353baa376d27` | V218 TIMING APP_ONLY，ZIP `3e662face717`，app `055b87a192cb`，ELF `e8c9b9047b37` |
| V220 L40–41 | 1.00_2612282347，实际厂商 KEEP_NVRAM 包 `b5043ecf7651`，实读 APP `03b5cbfb25d7`，ELF `4c9fda55f3c7`；LIVE、RECOVERY 开，MEASURE、QUIET_TRACE 关 | V217 LIVE APP_ONLY，ZIP `90ec9377ff1d`，app `bdf9099ca9e5`，ELF `176548d953a8` |

两轮 W52 共用 `spi_link_p4.h` 的 POST 条件和 `spi_link_file_host.h` 的 pad helper。V218 加入计时，V220 以 FAT/NVRAM 业务保护替代计时。R10 的 `058c225..fd2ceb1` 在应用构建及源码中改动 makefile.mk 和 spi_link_https.c，加可选旧路 PUT 计时；两轮的 DMA 配对接收逻辑相同。离线脚本逐一核对了上表四份 ELF 的完整 SHA-256。[W52/R10 计时包](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/evidence/flash_receipts.txt) · [W52 实物回读](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/VENDOR_RESULT.md) · [V220 两端构建清单](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/offline/pair.sha256)

在两版实际 W52 ELF 的 `p4_spi_request` 喂入无凭据合成 POST。默认路请求 4 MHz，GPIO60 保持 0x3103；显式路与只对账路的内存 POST 进入 helper，要求 SPI2 复用、写入并读回 0x1103、请求 2.3 MHz。传输成功和注入传输错误均恢复 0x3103；模拟错误复用时传输调用数为零。L31_16 实物读到 HOSC/14 即 2,285,714 Hz，正常与注错后 pad 均恢复，时钟寄存器在本次 POST 后仍为 0x0d。下一事务重新选频。L31_17 的改动没有给默认路 POST 统一改档。三笔走过 helper 的 V218 仍发生 −217，故无法把扩大 helper 覆盖面作为现场修复。[L31_16 测量](../../artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_16/measurements.tsv) · [L31_17 源码边界](../../artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_17/CHANGES.md)

## 最后一轮 arm 与离线正反例

R10 在 worker 返回后复位 SSP、发布 TX、清两槽见证和首槽状态，再按原首槽装载 RX/TX。双快照证明 RX 尚在起点、TX 已预填后才翻转 READY。REARM=0 证明 SDK 发布成功；主端每对第一槽等待令牌，第二槽沿用同一次授权。完整圈返回后的下一描述符又可显示 RX 余 512，须连同描述符后继、TX 预取、FIFO、见证字解释。−216 的 `partial_pair` 是空闲恢复被拒的上下文名，判据为多个状态位的“或”；单凭此词不能推断精确丢了多少字节。

采用 L31_16 独立诊断固件的 277 B 固定发生器和固定 4 B 响应。本次用原 `run_quiet.decode` 离线解码 L31_16 六笔 COM4/6，每笔 ATS/UMA 两方向各 1024 B 全部与归档二进制一致。正例 QUIET 为 9260 ms，首个 FINISH 等待 9293145 µs，紧接 QUERY 的第二槽等待为 0。重装前已停止的 STOP 快照为 RUN=0/0，整对交还时 RETURN 为 RUN=1/1、EOR=1，均为 RX 余 512、TX 余 488。注错笔等待 9289694 µs。原四向字节仍匹配，首槽见证只翻一位且应用帧 CRC 有效，实板 W52 −77、R10 −217；后两笔干净 POST 都通过。[原合成接收器和采集脚本](../../artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_16/run_pair.py)

| 输入或故障条件 | 实际执行的保护与结果 |
|---|---|
| 原干净 FINISH/QUERY | 两份 R10 ELF 的 `lc_receive` 均返回 0，无重建。 |
| 原注错或只替换第二槽见证 | 两份 R10 均在稳定边界复读后记录 −217，首错区冻结正确的两槽；受控重建一次后返回 2，主循环跳过本对业务。L31_01 的公开字 `a35ce719/28d77906` 与按传输字节顺序延后 0/2 bit 唯一相符（搜索 0–16 bit，前方为零填充）。只改后四字节即可触发分类，无需假定整槽平移。 |
| 首槽已到，次槽到 1 B 后描述符位置恒定 | 两版 ELF 的实际边界函数均拒绝交还，轮询经过 20 个模拟 tick（额定 100 ms），首槽已见，空闲恢复返回 partial_pair −216，重建零次。1 B 是反例输入，现场实际字节数未知。 |
| W52 传输边界返回 −77 或 −110 | 两版实际请求函数、两种 POST 路由均返回 −1002。各自只有一次传输调用。成功对照在同一边界交回完整的合成响应，返回 0。 |

这里隔离执行两端函数。R10 的寄存器数据、tick、缓存操作、硬件故障检查和重建边界受控，W52 的下层传输与响应受控。归档四向帧来自实板；此回放验证分类、防护和返回传播，尚未从干净输入自然生成实物异常。当前没有证据把起因定为 W52 的发送时序、R10 的 SSP/DMA 可见性或引脚电气异常。

另以 V220 无凭据 W52 ELF 和 R10 LIVE ELF 重跑完整冷启/歧义矩阵。已有完成记录且受控服务确认为 DONE 时，两路均为返回 0、INIT 一次、PUT/COMPLETE 零次；INIT 或释放失败均返回 −1002、PUT/COMPLETE 零次。部分进度、回执未知、链尾丢失及损坏等断言均通过。V218 无凭据双 ARM 13 项、采集 5 项、V220 桌面 13 项、模拟串口 2 项通过。

```powershell
py -3.9 -B -X utf8 tools/p4_v220/init_spi_replay.py
py -3.9 -B -X utf8 tools/p4_v220/verify_pairtrace_patch.py
py -3.9 -B -X utf8 tools/p4_v220/verify.py .local/v220/final/model/zephyr/zephyr.elf .local/v220/final/peer/image/app.elf
```

## 台架与桌面审核停点

本次本机核对物理 USB 位置与 COM4/5/6 角色，三口同时独占成功。W52 `app -h` 列出 `p4local`、`p4reconcile`，未列 `p4quiet`。由既有只读读页函数复核 APP 首、中、末各 512 B，与 L40 完整 APP 回执所绑定的构建输出一致。503 正常 USB，AT 型号相符，CFUN=1、CEREG 已注册、CGATT=1。最后三口关闭。本次无烧录、复位、真实业务、宿主 GET 或台架合成 POST。L41 交还时已经完成 p4local 的全长、CRC、零重传门检；暖板再跑该命令也不能产生 HTTPS QUIET 后的合成 FINISH/QUERY。[交还回执](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/released.pass)

原 UMA 合成镜像的 `fixture_take_pair` 仅在轮询返回 0 或 −217 时取样。−216 时循环进入停机，原 `Q217 END` 无法给出这次超时的首对。工作期间，UMA 的 `startup/app_release/demo/spi_link_dma_circular.h` 和 `tools/p4_v217/pair_trace.inc` 出现并行工作区修改。本执行端只读 UMA。随附补丁取自这两项对 fd2ceb1 的实际差异，桌面已有相同差异时只核验。它在已验证的合成 HTTPS 作业上复用最终预填检查的第二份快照，记录软件 READY 翻转前后电平，在 partial_pair 超时且 DMA 确实停止后报告原超时快照和描述符后继，没有新增 READY 或半帧接收成功分支。[补丁快照](uma_pairtrace_timeout.patch)

在 ATS 临时输出目录对 fd2ceb1 的两份原件做 `git apply --check`，再用原 SDK 命令、其余库及当前工程配套源码编译重链。原诊断 ELF/BIN 逐字节符合 L31_11，补丁版 ELF 为 `379f5ae2b9144fc7660701161c3a57c17142bc0bb15f0becd99b75c8799586b0`，BIN 为 `866b0fbe1aa367f0a4ba627c8b9715684ecbdc049f21fa81eef59b4ef755d801`。LIVE 的 demo_spi.o 前后 SHA-256 同为 `f94cfa96d20d36261523d78803b25064f0a0ea8deb6c5d723128dbd74f8c4d95`。该快照已编译，运行时诊断输出尚未由本次实板验证。交付复核期间主机出现 ROMModify 进程，其目标未经本执行端核实；此前的串口独占成功仅代表预检时刻。[离线编译核验](verify_pairtrace_patch.py)

**最小下一步交桌面决定。** 若批准一次原接线双端合成诊断，W52 须采用 L31_16 无凭据诊断 APP 并先核验厂商实际写入计划同时保留 FAT 与用户 NVRAM，R10 用上述 TRACE 的 APP_ONLY。历史 KEEP_NOR 标签单独不足以证明保留 `0x1ee000+0x2000`。由同一采集进程核对两端诊断身份，保留原白名单字段，并收取 `Q217 PARTIAL/NEXT`、`Q217_PREFILL/TIMEOUT` 的固定数值字段及 ATS 两槽 selected/completed。首笔只用一个干净固定 277 B 长 POST。−216 时以已冻结的寄存器及停机回执收束，不能等完整帧的 END 或把缺失槽当成功。干净通过只计一次正例。此门需另行准入；当前没有待烧或待复制的板端文件。[既有合成范围](../../artifacts/board_test/V2/P4_V2_0/V2.0.17/L31_11/L31_11_REVIEW.md) · [保留用户区验法](VENDOR.md)

生产修复须由可重复的首错支持。其后 V218 另开新 ID 的配对组。V220 须在另行批准的事务完成并冷启后，取得板端权威 INIT 的 done=1、正确的全量连续进度、终态成功、零重复 PUT/COMPLETE，并复核 FAT 链与独立链尾。原 L32–L41 的 ID、锁、结果和清单继续作为历史证据。
