# 8 MHz 无业务双板测量

使用已在 L75 实板验证的固定内存流量。ATS 从内存生成固定字节，UMA 独立校验每帧和每个字节。用短档确认时钟与接线，用全长档检查传输和释放。这个档位使用原有四段回复，适合验证 DMA、READY、片选和解包的板端行为。将来比较 L90 的两次短应答和 Socket 背压，需要另做同帧型的无业务接收端。

## A 分配台架后

1. 核对现场空闲、双端当前固件、L134 保护回退包及原链尾。按 L73 ATS KEEP_NOR_KEEP_NVRAM 与 L75 UMA APP_ONLY 的既有验包记录安装内存专用配对。两端历史包使用原标签与摘要。等 UMA 表自检、SPI DMA READY 和 SPI BOOT SYNC 到齐。
2. 保持 D2 为 CS、D3 为 SCK、D5 为 READY。25 MS/s、CS 下降沿触发、10% 预触发，先采 1 秒。只有合成流量时可补接 D1 MOSI、D4 MISO，并确认探头及公共地。记录分析仪实际通道、采样率、触发和自然结束状态。每档用单独输出目录。
3. 已武装后，在 ATS Shell 发 `p4219ring 16`。先核对短档，随后另开一次全长观察，确认长度、CRC、双端相同 run、终态与释放。若整笔抓波超出分析仪缓存，用独立中段波形与完整串口回执分别验收。
4. 结束后由 A 按已核验的 L134 配对恢复。核对存储、链尾、应用启动及 SPI 就绪。若烧录终态、配对或存储检查异常，保留现场并停在该步。

短档 ATS Shell 命令

```
p4219ring 16
```

全长 ATS Shell 命令

```
p4219ring full
```

两端应分别回报 76,800 B / CRC32 `67746a87` 和 3,393,986 B / CRC32 `4d12f801`，ATS 终态为 `V219R END ... rc=0 PASS`。16 档历史参考含 234 个完整 CS 窗、224 个 8 MHz 窗和 10 个 4 MHz 窗，85 个授权。全部窗各 4096 个 SCK 上升及下降沿。全长历史为 3545 个授权、9922 帧，单次 8.055 s。出现短包、DMA 首错、CRC 不符、收发计数不符或释放异常时留存原始抓波与两端日志。

## 只读复验

在 ATS 仓运行下列命令，输出到新的文件。既有抓波的结论可与 L75 操作记录核对。

```powershell
py -3.9 -B tools/p4_v220/ring_scope.py .local/spi_scope/L75/16 --mode 16 --boot no
```

实板历史文件

- ATS [L73 保护包](/D:/ats3085e/artifacts/board_test/V2/P4_V2_0/V2.0.19/L73/P4_V2_0_V2.0.19_L73_DIAG_ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw)，SHA-256 `fd2e0436ae20510dd6164f364a7000d2dc87d2ba1fbfd30c57aad0ca3eecad38`。
- UMA [L75 APP_ONLY](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/artifacts/board_test/V2/P4_V2_0/V2.0.19/L75/P4_V2_0_V2.0.19_L75_DIAG_UMA503_R10_MEMORY_APP_ONLY.zip)，SHA-256 `f9930b39c97886fcc22b5e8af5cbc83e8dacb10ac12da1a8ced5d7ea858f0b27`。
- 合成字节由固件生成，板端没有输入文件。历史 [L73–L75 结果](/D:/ats3085e/artifacts/board_test/V2/P4_V2_0/V2.0.19/RESULTS-L73-L75.md) 和 [L137 只读重算](/D:/ats3085e/artifacts/board_test/V2/P4_V2_0/V2.0.25/L137/synthetic-L75-reference.json)。
