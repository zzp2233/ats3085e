# 从 STM32 DMA 实验到 ATS3085E 与 UMA503 的 SPI DMA

你已经学过两组 STM32 实验。第一组是配置起始地址、宽度和计数，把数据从一个地方搬到另一个地方。第二组是 ADC 多通道扫描，让外设不断提出请求，DMA 按顺序填数组并回到开头。

这份教程沿用你的笔记顺序。先画**数据从哪来、到哪去**，再看**由谁触发、计数怎么变、搬完怎么接下一轮**。最后拿项目里的命令做练习，把一个 SPI 数据块追到 503 的上传任务入口。 [DMA 直接存储器存取](</C:/Users/PC/Desktop/DMA直接存储器存取.pdf>) · [DMA 数据转运与 ADC 多通道](</C:/Users/PC/Desktop/DMA数据转运&DMA+AD多通道.pdf>) · [项目 SPI 调用图](../20261127_d104d3a_启动与DMA导读/3085E与UMA503_SPI调用图.md#跟着调用点逐步读代码)

## 1. 把 ADC 多通道实验换成 SPI 接收

你笔记里的 ADC 扫描实验可以这样画。ADC 每完成一次转换，硬件请求 DMA 从固定的 `ADC_DR` 取数据。DMA 的 RAM 目的地址递增，所以接收数组里的顺序跟着扫描顺序走。

换成 3085E 的 SPI 接收后，固定的数据口变成 `SPI2_RXDAT`。SPI 收到字节、接收 FIFO 满足请求条件时，RX DMA 把字节搬到 RAM。主机 TX 则走另一条 DMA 通道，从 RAM 读帧、向固定的 `SPI2_TXDAT` 写入。

```mermaid
graph TD
    A["STM32 ADC 完成转换"] --> B["DMA 读 ADC_DR"]
    B --> C["写入 ADC 数组<br/>目的地址递增"]
    D["3085E SPI2 收到字节"] --> E["RX DMA 读 RXDAT"]
    E --> F["写入 SPI 接收数组<br/>目的地址递增"]
    G["3085E RAM 里的发送帧"] --> H["TX DMA 写 TXDAT"]
    H --> I["SPI2 移位输出"]
```

| 你在 STM32 笔记里会问 | 对应到 3085E |
|---|---|
| 从哪个地址读、写到哪里 | RX 从 `RXDAT` 搬到 RAM。TX 从 RAM 搬到 `TXDAT` |
| 哪端地址递增 | RAM 端递增，SPI 数据口固定 |
| 一项多宽 | 本路径以 8 位为一个数据单元，1 字节是 8 位，半字是 16 位 |
| 谁触发 | 你笔记的内存转运示例由软件启动。此处在通道启动后，实际节拍由 SPI 外设的 DMA 请求驱动 |
| 一轮多少 | 3085E RX 一轮 1024 字节，主机 TX 每次交换单独配置 512 字节 |
| 搬完后怎么办 | RX 硬件自动重载，TX 等驱动下一笔重新配置 |

ADC 循环扫描与 DMA 循环搬运可以各自配置。对应到这个项目，**打开 RX DMA 环以后，仍需要一次新的 SPI 交换才会产生新的 RX 数据**。这跟先配置 ADC DMA、再等 ADC 开始转换是同一个阅读思路。 [3085E TX/RX 地址配置](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_dma.h:47) · [RX 环配置](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:212)

## 2. 看 3085E 怎样把配置写进硬件

1. **先找到本次会话的配置入口。**  
   `sfile_run_context()` 准备主机、Mode 3 和 8 位字宽，再打开 SPI 会话。用调用图的 B 段进入 `spi_acts_spi2_circular_open()`。 [打开会话](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:101)

2. **填写 RX 的地址、长度和重载选项。**  
   `block.source_address` 指向 `spi->rxdat`。  
   `block.dest_address` 指向 `spi2_dma_rx`，`block.block_size` 是整个 1024 B 环。  
   `dest_reload_en = 1` 要求硬件跑完整圈后回到起点。 [填写 RX DMA 配置](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:212)

3. **观察底层驱动怎样写 DMA 通道。**  
   `dma_config()` 经过底层驱动，把源地址写进 `SADDR0`、目标写进 `DADDR0`、长度写进 `BC`。  
   `CTL.RELOAD` 决定整块之后能否重载。`RC` 是运行时读到的剩余量，跟配置长度 `BC` 分开。 [写地址和长度](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/dma/pdma_acts.c:247) · [设置硬件重载](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/dma/pdma_acts.c:286)

4. **启动 RX 通道，开放 SPI 接收请求。**  
   驱动先启 FIFO，启动 RX 通道后再使能 `SPI_CTL_RX_DRQ_EN`。  
   你可以把它理解为已经把目的地架好。什么时候真正收一帧，要看后面哪次 `transfer()` 拉低片选并开始交换。 [开放 RX 请求](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:261)

## 3. 像看 ADC 数组一样看 3085E 的 A/B 环

在一次新开的驱动会话中，先假设从 A 起步。表里的序号是 **物理 SPI 交换序号**，包括 START、DATA、QUERY 等。应用层第一个 DATA 到来之前，控制帧可能已经占了几个槽。

| 物理交换 | 主机 RX 写入位置 | 该笔完成时的证据 |
|---|---|---|
| 第 1 笔 | A，数组偏移 0～511 | 半传输事件 HF，`RC=512` |
| 第 2 笔 | B，数组偏移 512～1023 | 整块完成事件 TC，重载稳定后 `RC=1024` |
| 第 3 笔 | A，从偏移 0 开始覆盖 | HF，`RC=512` |
| 第 4 笔 | B，从偏移 512 开始覆盖 | TC，重载稳定后 `RC=1024` |

**第 2 笔结束时出现 `1024`，是下一轮的接收预算。** B 存着刚收到的 512 字节。驱动先把 B 复制给应用，等下一笔真的产生新数据，RX DMA 才开始覆盖 A。

在 `spi_acts_spi2_circular_transfer()` 里找四处。依照成功块数选择 A/B → 配置本笔 TX → 轮询 RX 事件、计数与 SPI 状态 → 把完成的半区复制给调用者。只看 `RC=1024` 会把初始状态和刚重载的状态混在一起，要连同本轮 TC 一起看。 [单笔交换入口](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:286) · [完成条件](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:420) · [释放片选并交付 RX](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:447)

## 4. 跟一笔 SPI 时钟看两边怎样同时搬

1. **503 先准备接收槽和发送 FIFO。**  
   503 的 `lc_arm()` 启用 RX/TX 描述符与 SSP2。确认预填和边界后，翻转 READY。 [从机准备硬件](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:358)

2. **3085E 消费授权并拉低 CS。**  
   `sfile_exchange()` 在需要新授权的槽等待 READY。配对模式允许第二笔沿用首笔的授权。  
   驱动启动本笔 512 B 的 TX DMA，拉低 CS，打开全双工收发。 [READY 与交换入口](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h:177) · [开始物理交换](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:361)

3. **同一组 SCK 同时推动两条线上数据。**  
   MOSI 把 3085E 的帧送到 503，MISO 把 503 已预备的内容送回 3085E。  
   两边的 RX DMA 分别把各自收到的帧搬到本地 RAM。512 个 8 位数据单元对应 4096 个 SCK 周期。  
   本笔 TX DMA 已经搬完时，尾部仍可能在 SPI FIFO 或移位逻辑里等待。主机还会检查 SPI 忙位和 FIFO，再释放 CS。 [检测 SPI 空闲并释放片选](/D:/ats3085e/TAG_ZS3085E_241230/zephyr/drivers/spi/spi_acts_spi2_circular.h:420)

4. **把两种“完成”分别记下。**  
   `transfer()` 成功返回，表示本笔 512 B 已交换并交付。  
   某个控制请求收到匹配 ACK，表示该请求有了协议结果。刚写 MOSI 的同一笔里读到的 MISO 可以是先前准备的内容，所以还要检查回执身份。 [控制请求与后续查询](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h:361)

## 5. 换到 503 看同一笔 DMA

3085E 的 A/B 是一个接收数组的两半。503 的 A/B 是分别由两张描述符指定的槽。503 的 RX 和 TX 各有自己的描述符环。

```mermaid
graph LR
    A["CPU 预填描述符<br/>源 目的 长度 next"] --> B["写首地址 DDADR<br/>置 RUN"]
    B --> C["A 描述符<br/>RX 写 A 槽 512 B"]
    C --> D["B 描述符<br/>RX 写 B 槽 512 B"]
    D --> C
```

1. **先把描述符当成你熟悉的 DMA 初始化参数。**  
   RX 描述符的 `source` 是 SSP2 数据端口，`target` 是对应 RX 槽。TX 描述符的搬运方向反过来。  
   `command` 说明搬运长度、宽度和递增方式。`next` 指向下一张配置。 [填写两条描述符环](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:424)

2. **看 CPU 怎样把首张配置交给 DMA。**  
   代码写回描述符缓存，然后 `lc_load()` 把首地址写进 `DDADR`，设置 `RUN`。  
   硬件按链走，CPU 通过寄存器确认每一槽什么时候结束。 [装载 DDADR 和 RUN](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:222)

3. **练习判断 A 收完时寄存器属于谁。**  
   A 收完后，当前通道可能已经装载 B。此时 RX 目标位置是 B 的起点，下一张描述符 `DDADR` 却指向 A。  
   因为当前在 B，A 是 B 的后继。代码还检查 RX 剩余长度、TX 预填和 SSP FIFO 状态，单独看到后继地址不足以判完成。 [检查从机槽边界](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:135)

4. **在 CPU 读 RAM 前处理缓存。**  
   DMA 写进 RAM 后，503 CPU 可能还留着旧的缓存副本。接收路径确认窗口后做 invalidate，再让协议代码读完成槽。  
   TX 方向则在交给 DMA 前把 CPU 准备的内容 clean 到 DMA 可见的内存。 [单槽读前失效](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:1140) · [双槽读前失效](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_dma_circular.h:990)

## 6. 从 512 字节接收槽跟到上传任务

1. **把完整的 SPI 帧交给协议。**  
   503 在 `sl_file_receive()` 检查帧格式和 CRC16，再按 `cmd` 决定是 DATA 还是控制请求。  
   DATA 帧的有效文件字节最多 480 B。DMA 槽里仍有头、保留区和帧尾。 [验帧和分派](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:912)

2. **按块号把载荷写到当前组。**  
   `sl_file_data()` 用 `index - first` 得到组内块号，再乘 480 得到组内字节偏移。  
   比如首组的第 17 块总写到偏移 8160。重发时即使落进另一个 512 B DMA 槽，组内偏移也相同。 [计算偏移并复制正文](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:605)

3. **组尾确认后交接数据。**  
   503 处理 `GROUP_END`，缺块就回 `MISSING` 和位图。3085E 按位图补发，再重新检查本组。  
   组齐且需要上传时，`sl_file_submit_delivery()` 把 `group_buffer` 的地址和实际长度交给 worker。跟到 `sl_https_send_group()` 的入口就到了网络课的交界。 [检查组完整性](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:1027) · [交接地址和长度](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:726) · [上传任务入口](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:205)

4. **确认什么时候能覆盖。**  
   DATA 已经复制进组缓冲后，原 512 B 接收槽可以按 DMA 边界继续循环使用。  
   组缓冲交给 worker 后，要等 `done` 且本组成功才推进到下一组。3085E 收到匹配的组 `OK` 才发送下一组。 [取回 worker 结果](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/startup/app_release/demo/spi_link_file_slave.h:747) · [主机的组发送与补传](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h:702)

## 7. 像 STM32 实验一样动手验证

用**支持这些命令的配套测试固件**。先做 RAM 路径，把从收发到组确认的证据观察清楚，再用上传路径对照 worker 交界。实验中的状态是按源码预期写的。

| 实验 | 怎么做 | 过关标准 |
|---|---|---|
| 正常传四个数据块 | 3085E 串口输入 `app spi2ram 4` | 能解释为什么实际 SPI 事务多于四笔。对照 CS 或驱动源码，说明控制帧也占槽 |
| 观察一次补发 | 输入 `app spi2ram 4 1`，让合成数据的块 1 首发 CRC 损坏 | 能解释为什么硬件收发可以完成，而本组仍报告缺块。看 `bad_block=1` 对应的修复结果 |
| 在纸上推一轮接收 | 抄出 `HF + RC=512` 和 `TC + RC=1024`，分别标 A、B | 能解释重载后 B 的内容还在，以及什么时候 A 才开始被覆盖 |
| 顺代码跟整组交付 | 从 `sl_file_submit_delivery()` 查 `group_buffer` 和 `len`，再查 worker 的 `job/done` | 能说清哪一步复制了数据、哪一步只交地址、谁决定下一组可以开始 |

[RAM 命令注册](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/system_app_shell.c:2083) · [RAM 命令参数](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h:1305) · [首发坏块注入](/D:/ats3085e/TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h:675)

最后用你的 STM32 笔记习惯做一页小结。给 3085E RX、3085E TX 和 503 RX 各画一行，标出 **源地址、目的地址、触发源、计数、完成判据、何时回到原地址**。再从 [项目调用图](../20261127_d104d3a_启动与DMA导读/3085E与UMA503_SPI调用图.md) 选一笔 DATA，逐个对照这些信息由哪一行配置或检查。
