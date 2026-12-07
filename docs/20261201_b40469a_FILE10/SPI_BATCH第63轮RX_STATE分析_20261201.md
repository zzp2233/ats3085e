# 第 63 轮 RX_STATE 故障分析

输入：COM4_2026_12_01.14.23.26.356.txt、COM6_2026_12_01.14.23.29.764.txt、1427.atkdl。
3085E 为 V1.6，503 日志为 V3.5。此次仅分析，未修改或重新打包固件。

## 结果

本次请求 200 轮，62 轮完整通过，第 63 轮停止。通过轮次共传有效载荷 297600000 字节，
耗时 3488～3514 ms，中位数 3489 ms。主机汇总 below10=0、at11=45。

故障发生在 3085E 驱动层，返回 -EIO（-5），没有进入上层 ACK 校验，因此未触发 V1.6 的 FIRST_BAD 快照。
它与此前第 448 轮的 -EBADMSG（-77）不是同一个错误分支，不能据此断言两次根因相同。

## 串口证据

COM4 第 2354～2359 行：

```text
14:27:26.562 SPI11 DMA fail rev=11a-wrap stage=RX_STATE ret=-5 block=8937 slot=1
SPI11 DMA sample sta=0000100d pending=00000000 expect=00000010 rxrem=40 txrem=0 rxrun=0
SPI11 DMA halted ctrl=b0000038 sta=0000005c rxrun=1 txrun=0 rxrc=1024 txrc=0
SPI11 DMA close blocks=8937 stop=0/0 rx_starts=1
SPI BATCH10 V1.6 blocks=8937 ... ret=-5 FAIL
SPI BATCH10 AUTO requested=200 passed=62 ... ret=-5 STOP
```

第 8938 帧（index=8937，RX 槽 B）在线上完成，但驱动没有交付给上层。
sample 的 SPI 状态 0x100d 没有 FIFO 错误位，pending 也没有非预期事件；本次 RX_STATE 走的是 rxrun=0 分支。
故障处理稍后的读数已经变为 rxrun=1、rxrc=1024，即 RX 恢复运行且余量重装。

COM6 第 305 行：14:27:28.547，blocks=8938、crc32=c7eddffc、ret=-216、run=63。
独立复算 8938 份固定 480 字节载荷，CRC32 为 c7eddffc，与从机一致。
从机约晚 1.985 秒报超时，与主机停止时钟后等待剩余帧的顺序一致；时间为两份串口接收日志时间。

## 波形证据

文件配置：50 MHz 采样，Mode 3、MSB first、低有效 CS，SCK=CH1、CS=CH2、MOSI=CH4、MISO=CH0、READY=CH5。
有效采样跨度约 20.390551 秒，末尾 SPI 帧结束后仍有约 10.855755 秒捕获区间。

按既有解码方法合并 724 个单采样点（20 ns）的 CS 高脉冲，并排除捕获开头的不完整帧后，
得到 27029 帧完整传输：上一轮 index=1909～9999、下一轮 0～9999、最后一轮 0～8937。
全部序号连续、每帧 4096 个时钟，双向 CRC 与预期 DATA/ACK 字段均通过。
分别取 SCK 上升沿对应采样点和后移一个采样点解码，双向 CRC 通过数均为 27029。
这些单点脉冲的物理来源没有定论，不能用数字解码证明模拟信号质量。

最后一帧位于文件相对时间 9.53447392～9.53479608 秒：

- MOSI：512 字节，index=8937，CRC16=0xbc9a，复算一致。
- MISO：512 字节，合法批量 ACK，CRC16=0x1c4e，复算一致，载荷 CRC32 字段为 0xf2eba405。
- 4096 个采样时钟，首末采样沿间隔 319.92 微秒，符合 12.8 MHz。
- 最后采样沿到 CS 释放约 1.68 微秒；此后未见下一帧或 READY 边沿。

这份波形支持最后一帧完整发出、分析仪采样位置的线上 ACK 正确。它没有记录主机 DMA 内存内容。

## 代码对应与下一步

spi_acts_spi2_circular.h 的轮询依次读取 pending、RX remaining、TX remaining、SPI status、RX START，
这些读数不是原子快照。当前 B 槽重载宽限入口要求 TX 余量为零，且 RX remaining<=8，
或 pending 为预期完成事件且 remaining=1024。

本次 remaining=40、pending=0 不满足入口，即使后读到的 START=0 实际处于环尾重载，也会直接返回 -EIO。
这不是日志已经证明的“超过 20 微秒宽限”；该组读数本身无法进入宽限。
结合稍后 START=1、remaining=1024 及完整线端帧，最值得优先验证的是跨重载边界混合采样造成误判。
日志仍不足以确定中断是否参与、准确硬件瞬态时长或主机内存内容。

建议下一版针对 RX START=0 时重新采样状态，并使用有界的重载确认过程；保留预期 HF/TC、槽位置、
TX 完成、SPI 空闲和 FIFO 空的最终交付条件，不应仅放宽 remaining 阈值或忽略 START=0。
需要用“先读到 remaining=40、后读到 START=0、随后重载恢复”的模型复现，并同时覆盖真正停机不能被放行。

可复算结果：artifacts/spi_failure_1427_20261201/summary.json。
解码脚本：同目录 analyze.py；末 10 帧双向原始数据：tail_<index>_mosi.bin、tail_<index>_miso.bin。
