# SPI BATCH 首个坏 ACK 取证

3085E 的 `SPI_LINK_BATCH_PROBE` 构建增加首个坏 ACK 快照；503 协议和固件不需要配套修改。
仍使用原来的 `app spi2batch 500` 命令、12.8 MHz 请求频率和 ACK 校验规则。

## 故障时的行为

ACK 校验失败后，立即复制上层收到的完整 512 字节，并从驱动复制最后成功交付的 DMA 接收槽。
随后停止当前轮次、关闭 DMA、清理 READY，再打印诊断。没有重试，不继续发送剩余批内帧。
正常帧不增加快照复制、CRC 计算或串口输出。

首个快照复用本轮已分配的 5120 字节 TX 堆缓冲区，故障后保留该缓冲区直到重启；成功轮次照常释放。
不增加约 1 KB 静态 RAM，不占用 shell 的大块栈空间，也不在故障时申请堆内存。
后续命令不会覆盖首个快照。诊断保留原始 `-EBADMSG`，另行报告 DMA 快照和关闭操作的结果。

## 日志字段

- `FIRST_BAD`：`round` 从 1 开始；`index` 从 0 开始；`frame=index+1`；`batch_slot` 为批内槽号 0～9；`close_ret` 为关闭返回值。
- `ACK_CHECK ... FAIL`：逐项报告不匹配字段的实际值和期望值，数值为十六进制。
- `ACK_CRC16`：收到与复算的帧 CRC16。长度超出载荷上限时显示 `calculated=unavailable`，不按坏长度读取缓冲区。
- `ACK_BEGIN` / `ACK_END`：上层 ACK 的完整 512 字节，包含未被协议 CRC 覆盖的填充区。
- `DMA_SNAPSHOT`：快照返回值和本轮驱动已成功交付的帧数。快照失败时仍输出上层 ACK，不输出无效 DMA 数据。
- `DMA_COMPARE`：DMA 槽号 0=A、1=B；两份快照不同的字节数和首个差异偏移。`first_offset=512` 表示无差异。
- `DMA_BEGIN` / `DMA_END`：DMA 原始槽的完整 512 字节。

若复现第 448 轮第 6545 帧故障，预期位置为 `round=448 index=6544 frame=6545 batch_slot=4`，
DMA 成功交付数为 6545，槽号为 0。

DMA 快照是故障时 CPU 读到的 DMA 内存。两份一致不等于证明线上正确，仍可能涉及从机发送、线路或主机接收；
两份不同则提供了接收槽到上层缓冲区之间异常的证据。此次未配置故障 GPIO，需确定可用引脚和分析仪接法后再添加。

## 验证

2026-12-01：8 项批量主机 ARM 模型测试、17 项实际 DMA 驱动 ARM 模型测试全部通过。
覆盖各字段损坏、CRC 损坏、越界长度、跨轮故障、快照保持、DMA/上层数据不一致、快照失败和关闭失败。
模型使用的 `EBADMSG` 数值为 74，目标固件使用 SDK 的 `EBADMSG` 定义；生产代码未硬编码错误码。

使用原 V1.5 构建配置和实际 SDK，以 `-Werror` 编译了 `system_app_shell.c` 和 `spi_acts.c`，均通过。
编译命令及结果位于 `artifacts/spi_bad_ack_20261201/sdk_compile.json`。

随后按要求完成 V1.6 完整编译和 SDK 打包，输出为
`artifacts/spi_batch10_ack_v1.6_20261201/ATS3085E_V1.6.fw`。
完整链接发现静态快照导致 SRAM 溢出，已改为故障时复用并保留 TX 堆缓冲区，并禁止再次压测覆盖现场。
此调整后的完整编译和打包均成功；按用户要求未追加测试或包核对。未烧录，也未进行硬件 500 轮验收。

测试命令（依赖放在本次 artifacts 下，不修改 SDK 的 Python 环境）：

```powershell
$env:PYTHONPATH='D:\ats3085e\artifacts\spi_bad_ack_20261201\python_deps'
py -3.9 tests/test_spi_circular_host_v11.py --build-dir artifacts/spi_bad_ack_20261201/host --batch BatchTests
py -3.9 tests/test_spi_circular_dma_v11.py --build-dir artifacts/spi_bad_ack_20261201/dma
py -3.9 artifacts/spi_bad_ack_20261201/check_sdk.py
```
