# P4_V2_0 · V2.0.19 R10 重装等待复核

**结论**　L66 的 834 批 FILE10 逐批切换控制和数据 DMA 布局，必经 1,668 次 SSP 复位和 3,336 次 `OSATaskSleep(1)`。每 tick 名义 5 ms，累计申请 16.68 s。实际睡眠还受 tick 相位、调度与系统服务实现影响。主机 READY 实测 33.954888 s，不能单靠这两个数字将全部等待归入复位。本轮没有改动 SSP 硬件复位时长、时钟或硬件检查。

## 调用链和分量

- UMA `tools/p4_v217/slave217.inc` 的 `burst217` 先调用 `p4_file10_prepare_ring`。十槽传输、收发校验和处理完成，`finish217` 调用 `p4_file10_resume_pair`。
- UMA `startup/app_release/demo/spi_link_p4_packed_rx.h` 第 142–144 行和 205–207 行，两次转换均调用 `lc_stop` 和 `lc_reset_ssp`。随后分别建立 packed 环和恢复 PAIR 描述符。
- 同目录 `spi_link_dma_circular.h` 第 507、518 行，APBC 复位置位和复位释放后各固定等待一次。第 428 行的等待只发生在 DMA 仍未 STOP 时。启动信标、QUIET 和 `ld_wake_wait` 的回退不属于这四次固定调用。
- `tools/p4_v219/reset.py` 执行实际 R10 计时 ELF 中两条转换路径和真实复位代码。模拟通道已经停稳、映射归属、APBC、FIFO 及 OSA，记录每次置位与释放期间的休眠请求。另测映射缺失、映射冲突、DMA 未停、时钟错误、复位置位回读错误、复位释放回读错误、FIFO 未就绪。七项均按原错误码拒绝。
- `L66/performance.tsv` 的 4,406 次授权、15,484 帧，按每次授权占两帧、FILE10 另加八帧复算，共 834 次数据授权与 3,572 次控制授权。控制 4 MHz、数据 8 MHz 的纯移位为 11.585536 s，SPI 函数累计 11.764537 s，两者相差 0.179001 s。

## 官方资料边界

本地 `D:/UMA503/UMA503-V7 OC资料/ASR1605 datasheet V1.0.pdf` 第 133 页 §9.5.4 描述 APB 外设功能复位、时钟和 APB 复位的操作顺序，没有列出 SSP2 硬件复位置位或释放所需的最小保持时间。第 256 页 §17.4.8 讨论主机波特率设置，切换后等待两个串行时钟再写 TX FIFO 的描述不能作为从机 APBC 复位的时间下限。另检索 UMA50X OpenCPU 硬件外设、系统通用 API 和 UMA503-V 硬件开发手册，未找到相应下限。

SDK 的 `um_osa_api.h` 将 `OSATaskSleep(1)` 转成 `OsaTaskSleep(1, NULL)`。链接版 `OsaTaskSleep` 通过运行时服务调用，ELF 不能证明每次调用的墙钟时长。逻辑分析仪应分开测 ARM 控制对末 CS 到数据首 CS、数据末 CS 到排空对首 CS，并与普通控制对的空隙比较，区分两次切环和普通等待。

## 保留复位时长的连续环方案

L27 的 `tools/p4_v211/slave211.inc` 曾在一段连续数据中保持 packed 环。其 ACK_AT=128，预留 128 个线字节，超过硬件预取上限 128 物理字节即 64 个线字节。每槽余 384 B。新路需要原答和缓存答各 512 B，无法直接沿用 L27 的单槽短回执。

`packed.py` 对无密钥双 ARM 实际产生的两份完整回复进行分片与重组。每片最多 352 B，另有 24 B 的代号、序号、片号等信息和 2 B CRC。每次以三片传回两份原始帧。测试拒绝缺片、换序、重复片、旧序列、坏 CRC、重算 CRC 后的缓存字节异常。模型额外计入一个决策槽，供主端回传下一次 ARM 和 FETCH 或结束连续段。段首和段末各计一个普通控制 PAIR，POLL 保留三对控制帧。仅连续的 ARM 归入同一段。

| 双 ARM 合成输入 | ARM 批数 | 连续段 | 校验回复帧 | 原切环次数 | 模型切环次数 | 名义复位等待 | 估算纯移位 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 全长写并在响应后 EOF | 834 | 3 | 1668 | 1668 | 6 | 12 tick | 6.090752 s |
| SDK 频繁短写 | 917 | 60 | 1834 | 1834 | 120 | 240 tick | 7.404544 s |

以上是装载容量和计数验证。运行中的双 ARM 使用 `dual` 协议，连续环只做旁路重组验证。切环次数和纯移位是按提议的控制流程推算。要在硬件运行，还须实现逐槽边界、下一批令牌发布、显式终止和异常恢复，确认无时钟时修改 TX 缓冲区不会覆盖预取数据，并核验跨槽 DMA 地址、守卫、超时和中断行为。当前未向实网或固件加入该方案。

## 本轮复核命令

```powershell
py -3.9 -B tools/p4_v219/reset.py .local/v219/a5/peer
py -3.9 -B tools/p4_v219/packed.py .local/v219/a6 --peer-root .local/v219/a5
py -3.9 -B tools/p4_v219/packed.py .local/v219/a6 --peer-root .local/v219/a5 --pressure
```

归档为 `artifacts/board_test/V2/P4_V2_0/V2.0.19/guarded_cmp/` 下的 `reset.log`、`packed_eof.log`、`packed_pressure.log` 和 `reset.sha256`。本轮读取的是已有原 R10 计时版和无密钥实验版 ELF，未执行任何板卡操作。
