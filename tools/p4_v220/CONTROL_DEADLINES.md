# P4_V2_0 · V2.0.20 · 控制等待与本地首错复核

2026-12-29。只读核对 V2.0.18 的 L53、V2.0.19 的 L67、V2.0.21 的 L71 与 L72，未改固件、未连接设备、未请求平台。

## 36 秒与 130 秒的来源

两个实装 W52 ELF 都给网络 GROUP_END 35 秒、FINISH 120 秒。L53 的时间线符合等待 GROUP_END，L67 符合等待下一步 FINISH。两次都是首次 INIT 控制报文出错，尚未开始上传录音。这里的 FINISH 是 SPI 请求的结束帧，不能算作业务 COMPLETE。两次独立 GET 均显示 SYNCING、累计和连续进度均为 0。

| 时段 | [L53](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/L53/diagnostic.tsv) | [L67](../../artifacts/board_test/V2/P4_V2_0/V2.0.19/L67/diagnostic.tsv) |
|---|---:|---:|
| ATS 整笔用时 | 36.466217 秒 | 130.154242 秒 |
| COM6 REARM 至 partial_pair | 139.213 毫秒 | 142.052 毫秒 |
| RX / TX 剩余计数 | 2 / 480 | 511 / 488 |
| SPI DMA 任务挂起至 ATS 打印控制对数 | 25.933783 秒 | 119.702328 秒 |
| ATS HTTP 已完成的对、块 | 8 对、16 块 | 9 对、18 块 |
| 预算参照点至 ATS 打印控制对数 | QUIET begin 后 35.007893 秒 | 首次 REARM 后 120.042969 秒 |

L53 在普通组的 35 秒内已经用去约 8.74 秒处理网络静默。L67 在首次重装前经过约 9 秒，然后又经历了 FINISH 的独立预算。两笔实板 UART 白名单没有保存最后一帧的命令字节，阶段由时间锚点、累计对数和链接程序交叉判断。串口时间为电脑收到完整日志行的时刻，不能当作物理边沿时间。DMA 剩余计数不能单独确定偏移方向、丢失时钟数或电气根因。

复核程序从一次性锁核对交付文件的 SHA-256，再按交付清单核对 ELF。它执行真实的 `sfile_control`、`sfile_exchange` 和 `sfile_wait_ready`，用模拟的毫秒时钟、物理块和 GPIO 等待边界制造第二次 READY 超时。第一对只发命令和 QUERY，各模拟用时 2 毫秒。下一次等待分别只剩 34996、119996 毫秒，两个 ELF 均返回 -110 并锁存链路错误。该重放验证超时规则，不推断现场每个字节。

### 为什么没有缩短等待

- ATS 的 [控制层](../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h) 在同一控制命令内共享截止时间。503 的 `spi_link_dma_circular.h` 中 `lc_https_quiet` 按普通组 6000 tick、结束 23000 tick 保留约 30 秒和 115 秒。QUIET 期间必须保持 READY，不得提前向仍由 worker 持有的缓冲区发送新数据。
- 503 的 HTTPS 读阶段虽有 2400 tick、约 12 秒的检查，worker 还需执行协议处理、关闭套接字、资源释放和交还。无法据此证明整个 FINISH 的 READY 在 12 秒内必达。收到 -216 后 R10 走停止流程，`demo_spi.c` 返回到 `OSATaskSuspend`。ATS 经 GPIO61 只观察授权电平，正常静默与挂起可呈现相同电平。COM6 错误日志由电脑接收。
- 因此保留正常窗口及故障隔离，不补时钟，不重送 PUT、COMPLETE，不依赖主机发送停机回执。

## 板间侧带现状

| 路径 | 可核查证据与结论 |
|---|---|
| SPI 与 READY | [P4 接线表](../../docs/20261125_65e733d_P4板端上传/ATS3085E与UMA503_P4板端录音上传调试复盘_20261123-25.md#L31) 列出 ATS GPIO57～60 四线及 GPIO61 接 UMA GPIO50。READY 方向为 503 到 ATS，没有独立错误位。 |
| AT 主串口 | [历史 UART2 接线](../../docs/20261114_d4336d7_SPI接入/UMA503-V7_接入ATS3085E_全程BUG复盘.md#L2723) 为 ATS GPIO53 输出到 MAIN_RXD 17、GPIO54 接 MAIN_TXD 18。[板级映射](../../TAG_ZS3085E_241230/zephyr/boards/arm/ats3085e_dev_watch_ext_nor/board.c#L43) 仍有 UART2，两个实装 ELF 均有 shell_at2tx 和 uart2_acts_irq_config。近期 [采集器](../p4_v218/capture.py) 与 [L72 流程](../p4_v221/board_series.py) 由电脑 COM5 操作 AT 口。缺少当前跳线及单一发送端的证明，不能把历史直连当作当前可用的设备内复位通道。普通 AT 应答也不能证明 SPI 任务仍在运行。 |
| RESET、供电、PWRKEY | [历史电源说明](../../docs/20261114_d4336d7_SPI接入/UMA503-V7_接入ATS3085E_全程BUG复盘.md#L72) 记录 PWRKEY 保持原厂，USB 上电自动开机。现有接线记录和板级代码未证实 ATS 有控制 503 RESET、PWRKEY 或供电开关的独立连线。没有据此操作 GPIO。 |

## L71 首错与 L72 连续传输

[L71](../../artifacts/board_test/V2/P4_V2_0/V2.0.21/L71/events.tsv) 沿用 [L70](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L70/verified.pass) 完成长文件检查后的会话，事务号 1036109438 增至 1036109439。首轮只发出 4 对 8 块，0 组、0 个数据授权。503 日志先后出现 RX RECOVERY begin / end，约相隔 50.173 毫秒；W52 随后返回 -77。R10 仅在 -217 且满足双槽保护条件时打印该恢复入口，区别于 L53 与 L67 的 -216 挂起。白名单截断了恢复返回码，未记录双方 RESYNC 成功确认，也没有数据线采样。只能定位到进入正常分组传输前的控制交换，不能判定具体错位点或归因于暖机。

[L72](../../artifacts/board_test/V2/P4_V2_0/V2.0.21/L72/events.tsv) 重启两端，重新配对后从 532467794 连续到 532467805，共 12 次完整离线传输，每次 3393986 B、71 组、707 次数据授权、零重发，双方 CRC32 均为 6abe20cd。总计 40727832 B、4320 对、93483 块。第一次额外含 3 个启动同步帧。Shell 未用栈从 3052 B 到 2740 B，第 1、6、12 次后稳定，四组堆快照与起始相同。该组证明新启动后连续 12 次本地传输成功，L71 暖机首错仍单独计失败。不能由此推算公网链路误码率。

## 复核入口

在工程根目录运行 `py -3.9 -B -X utf8 tools/p4_v220/control_deadlines.py`。需要保留 `.local/v219/final4k/base/w52` 与 `.local/v219/dvfs4k/base/w52` 的 ELF。[脚本](control_deadlines.py) · [运行结果](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/spi_fix/deadlines/replay.log)。
