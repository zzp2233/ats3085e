# P4_V2_0 · V2.0.19 双槽回复与实板计数复核

2026-12-29。承接 [四组对照](RESULTS.md)。第五组 `dual` 的无密钥双 ARM 仿真已通过。**目前仍不能认定实机达到 3 Mbps。** 原 R10 计时版复编 BIN 和 ELF 与前轮一致。未给实验配置分配实网笔号。

## 实网两笔为什么只有 834 批

复算 V2.0.18 原版 B 路线同次启动内门禁记录和最后一条 SPI PAIR SLAVE。每个 PAIR 占两帧，ARM 另有十帧。用总块数增量扣除两倍 PAIR 增量，再除以 10，得到 FILE10 批数。

| 原版实网 | 门禁 PAIR / 块 | 结束 PAIR / 块 | FILE10 批 | 正文秒数 | 门禁后全部移位秒数 | 正文中移位以外至少用时 |
|---|---|---|---:|---:|---:|---:|
| L50 | 360 / 7793 | 3973 / 23359 | 834 | 49.805 | 11.669504 | 38.135496 s |
| L51 | 360 / 7793 | 3983 / 23379 | 834 | 49.494 | 11.689984 | 37.804016 s |

SDK 全长写时，模型中正文为 828 个 4125 B TLS 记录加最后一个 2527 B 记录。另有握手 4 批、请求头 1 批。完整响应之后，若对端仍开放，客户端再发 31 B 的 close_notify，共 835 批。模拟完整响应后立即 TCP EOF，`p4_tls/client.c` 的 `state == 2` 跳过 close_notify，保留桥接清空和释放。模型变为 834 批，只少 31 B 的发送。实板计数与 EOF 模型相符。计数无法单独证明 TCP EOF 或每次 SDK 写入的长度。没有发现额外分片的证据，单端小信用合并缺乏推广依据。

## 继续削减控制开销

两端继续按 Mode 3、控制 4 MHz、FILE10 8 MHz 运行。ATS 的 `spi217.inc` 在切频后调用 `sfile10_read_clock` 检查 HOSC 和实际频率。L44 旧路径逻辑分析仪实测 DATA 7.999922–8.000234 MHz，控制约 4 MHz。早期 R2 在 12.8 MHz 发生欠载，未把升频计入可行预算。

1. ATS 把完整的 60 B ARM 与同序、同代、同窗口的 60 B FETCH 放在一对重复控制帧内。CRC 覆盖 120 B。未启用实验的 UMA 会拒绝此请求。
2. UMA 在进入数据环前核验整个内嵌 FETCH。只执行一次 ARM 和一次独立的只读 FETCH。仅 FILE10 期间原 PAIR 通道已停止，才允许在重新装载 PAIR 之前发布两个回复。普通 POLL 保持上一轮的三对控制帧。
3. 从端在 `lc_slot` 写入 ARM 回复，下一槽写入 FETCH 回复。ATS 在一个 IDLE PAIR 内分别收取两槽。上层仍按原顺序验证帧、令牌、首部及全部 464 B 回复。真实 DMA 预取、第一槽可用性和 READY 波形仍须上板验证。

| 双 ARM 合成场景 | ARM | POLL | FETCH | 帧数 | 移位秒数 | 对应 3 Mbps 剩余时间 |
|---|---:|---:|---:|---:|---:|---:|
| SDK 全长写，正常关闭 | 835 | 12 | 847 | 11782 | 7.789568 | 1.261061 s |
| SDK 全长写，响应后 EOF | 834 | 13 | 847 | 11774 | 7.786496 | 1.264133 s |
| SDK 短写及暂不可写 | 917 | 92 | 1009 | 13410 | 9.036800 | 0.013829 s |

三组各解密 3,393,986 B，SHA-256 均为 `51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869`。单次 PUT、HTTP 201、单次完成、正常释放。短写组在途峰值 9600 B。上表使用整个模拟 PUT 的纯移位预算，3 Mbps 的目标用时为 9.050629 s，5 Mbps 为 5.430377 s。模型不计算 CPU、READY 等待、网络或调度耗时。

15 组回归通过。另测旧端拒绝、重复 ARM 不二次写入、内嵌 FETCH 的序号、窗口、操作码、代号、ACK 和长度错误，以及 FILE10 的 guard、READY、边界、超时、恢复或准备失败。第一次和第二次故障回放暴露模拟器把注入损坏后的回复、会话结束后的失败回复也要求相同。已分别验证 CRC 错误和两端显式失败，完整成功路径仍要求逐字节相同。

## 约束和后续验证

ATS `p4_v217_grant` 每次都检查 READY 电平，1500 ms 是超时上限。UMA `burst217` 等十槽尾标记和稳定边界，上限 300 tick，回复排空上限 400 tick。按 5 ms tick 分别为 1.5 / 2 s。空闲时 `ld_wake_wait` 最多回退一个 tick。不能把超时阈值当实际等待。L27 的 186.67 MHz 高性能档为显式 DVFS 设置，V217 的 SPI 包装本身只持 FULL_WAKE_LOCK。需分开量真实主频、AES 与 NOR、READY、SDK 和 SPI，排除重叠计时，才能判断实机瓶颈。

## 复现

在 ATS 根目录运行。输出目录应为新目录。只构建无设备密钥的实验配置。

```powershell
$out = '.local/v219/replay_dual'
foreach ($profile in 'dual','ref_peer','fused_peer','burst_peer') {
    py -3.9 -B tools/p4_v219/build.py $out $profile
    if ($LASTEXITCODE) { throw $profile }
}
py -3.9 -B tools/p4_v219/paired.py $out
py -3.9 -B tools/p4_v219/compare.py $out all --offline --profiles dual
py -3.9 -B tools/p4_v219/compare.py $out full --offline --full-writes --profiles dual
py -3.9 -B tools/p4_v219/compare.py $out full --offline --full-writes --reply-eof --profiles dual
py -3.9 -B tools/p4_v219/budget.py
```

最后一条命令复核已归档的 L50/L51 和双 ARM 日志。归档位于 `artifacts/board_test/V2/P4_V2_0/V2.0.19/guarded_cmp/`，本轮构建为 `.local/v219/a5`。有效证据见 `dual.sha256`。早期故障回放 `dual_pressure.log` 与 `dual_pressure2.log` 留作追溯，以修正后的 `dual_checked.log` 为准。
