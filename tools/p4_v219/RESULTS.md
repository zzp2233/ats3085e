# P4_V2_0 · V2.0.19 带恢复保护的传输对照

2026-12-29，双 ARM 离线验证通过。归档位于 `artifacts/board_test/V2/P4_V2_0/V2.0.19/guarded_cmp/`。本报告没有实网笔号，也不计入实板成功数。

**结论**　低信用合并只在 SDK 经常短写时节省帧数。SDK 每次接收全部数据时，单改 ATS 的帧数与基线完全相同。即使两端同时合并 FETCH，按当前 4 KiB 分块，本次全长 PUT 仅 SPI 移位就需 9.499648 s，对应正文速率上限 2.8582 Mbps。3 Mbps 要求在 9.050629 s 内完成，仍需降低控制开销或提升有效装载率。不能用模型通过代替实网提速结论。

## 四组配置

- `base` 开启 V218 计时和 V220 恢复保护。原有组合必须显式指定 V219_COMPARE。
- `opt` 在 base 上开启 V219_COALESCE。仅当剩余信用大于零、小于 2048 B 且不足本次发送长度时，先做一次 POLL，再使用现有 L25 发送。尾包可一次放下时直接发送。保留所有 FETCH 和 ACK 检查。
- `fused` 在 opt 上同时开启两端的 V219_DRAIN_FETCH。ARM 或 POLL 的首个回复与同序 FETCH 共用一个 PAIR，下一次 IDLE 收取第二个回复。仍比对完整 464 B。仅支持无设备密钥的离线配置。
- `burst` 在 fused 上仅改变 UMA 的 V219_TX_BURST。每轮最多调用 8 次非阻塞发送，短写按实际字节推进，遇暂不可写立即停止并给接收机会。仅支持上述离线配对。

默认固件均不启用以上优化。UMA 原 R10 计时版复编的 BIN 和 ELF SHA-256 分别为 `055b87a192cb9b1dc32affa4f92e746990bdaa09a67bc48013009c3e8e1dd58a`、`e8c9b9047b37450a4864be6dd27573437adffa3538ae87568ff4c84015e035c3`，与原版一致。

## 完整 PUT

合成正文 3,393,986 B，解密 SHA-256 为 `51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869`。每组 TLS 上行 3,418,507 B，HTTP 201，单次 PUT、单次 complete，套接字和缓冲区回收。每次发包前校验 offset 和信用，双窗未确认数据不超过 9,600 B。

| SDK 模型 | 方案 | ARM | POLL | FETCH | 512 B 帧 | 休眠调用 | 纯移位秒数 |
|---|---|---:|---:|---:|---:|---:|---:|
| 按调用序号短写 | base | 4,000 | 439 | 4,439 | 75,532 | 431 | 56.864768 |
| 同上 | opt | 2,394 | 2,045 | 4,439 | 59,472 | 238 | 48.642048 |
| 同上 | fused | 2,394 | 2,045 | 4,439 | 50,594 | 238 | 39.550976 |
| 同上 | burst | 917 | 92 | 1,009 | 15,244 | 41 | 10.914816 |
| 全长写 | base 和 opt 各一次 | 835 | 12 | 847 | 15,146 | 4 | 11.234304 |
| 全长写 | fused 和 burst 各一次 | 835 | 12 | 847 | 13,452 | 4 | 9.499648 |
| 原 R10 计时版，按序列号短写 | base | 3,998 | 433 | 4,431 | 75,452 | 426 | 56.793088 |
| 同上 | opt | 2,385 | 2,046 | 4,431 | 59,322 | 239 | 48.534528 |

短写组按 SDK 发送、接收各自调用序号重置随机种子，第 18 至 43 次发送暂停。全长写只改变发送侧。原 R10 计时版按请求序列号施加压力，单独比较。真实 4G 的短写分布未知。无密钥短写组中，opt 少 21.26% 的帧，fused 比 opt 再省 4,439 个 PAIR，burst 比 base 少 80.81% 的纯移位预算。其 SDK 发送调用数从 4,429 增加到 4,673。CPU 时间、READY 等待、切频、调度、存储、加密及网络均未计入移位预算。

令 Q 为控制 PAIR 数、A 为 ARM 数。授权数为 Q+A，帧数为 2Q+10A，移位时间为 2048Q+5120A 微秒。控制按 4 MHz、数据按 8 MHz，全双工计一次。理想每次装满 4,800 B、不额外 POLL 时，原协议 4 个控制 PAIR 加 10 个数据帧，理论上限 2.8846 Mbps，合并 FETCH 后 3 个控制 PAIR 对应 3.4091 Mbps。全长 PUT 的实际分块和控制交换会进一步降低上限。

## 故障和边界

四个无密钥配置及两个 R10 计时配置分别通过 15 组回归。覆盖新旧路径单次上传与 DONE 回读、改动缓存尾字节并重算 CRC、破坏缓存 CRC、多段与偏移、已上传或完成、连接错误、坏帧与坏令牌、PUT 回应丢失、complete 回应丢失、正文中断、持久化撕裂。对结果不明、正文中断及撕裂场景，重启后试图走旧路径时禁止再次提交。

`paired.py` 另测旧从端拒绝合并，实验从端兼容普通 IDLE，合并读取缓存时不重复调用 SDK。旧序号、未来序号、错代、错 ID、错操作码、双槽不一致、坏 CRC、重复 FETCH 均拒绝并释放。窗口、长度、偏移或 ACK 不合法时，返回明确错误且不推进 SDK。

## 复现与证据

在 ATS 工程根目录执行，输出目录须为空或不存在。工具使用当前工程和相邻 UMA 工程。下列命令仅构建并仿真，不接触板卡或业务服务。

```powershell
$out = '.local/v219/replay'
foreach ($profile in 'base','opt','fused','model','peer','ref_peer','fused_peer','burst_peer') {
    py -3.9 -B tools/p4_v219/build.py $out $profile
    if ($LASTEXITCODE) { throw $profile }
}
py -3.9 -B tools/p4_v219/paired.py $out
py -3.9 -B tools/p4_v219/compare.py $out all --offline --profiles base opt fused burst
py -3.9 -B tools/p4_v219/compare.py $out full --offline --full-writes --profiles base opt fused burst
py -3.9 -B tools/p4_v219/compare.py $out all --profiles base opt
py -3.9 -B tools/p4_v220/verify.py "$out/model/zephyr/zephyr.elf" "$out/peer/image/app.elf"
```

本轮 ATS 比较构建位于 `.local/v219/a3`，UMA 位于 `.local/v219/a4`，以日志中的 ELF 哈希识别。见 `a4_*.log`、`pressure.log`、`full_writes.log`、`check_*.log`、`timing_*.log`、`paired.log`。早先独立的无计时 opt 恢复矩阵见 `recovery.log`，采用 a2/model 和 a1/peer。早期试编的 `new_*.log`、`mother_base.log`、`full.log` 仅留历史追溯，本表未使用。
