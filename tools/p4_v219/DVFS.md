# P4_V2_0 · V2.0.19 新路 CPU 频率对照

2026-12-29。仅在显式开启 `P4_V219_DVFS` 的 V219 基线比较构建中，V217 打开新路 SPI 总线时申请 `DVFS_LEVEL_HIGH_PERFORMANCE`。总线关闭或打开失败时释放申请。已有的唤醒锁、READY 电平检查、SPI 读回、4 / 8 MHz、ACK、独立 FETCH 和 V220 恢复保护保留。旧路和默认构建不启用此开关。

## 本地检查

- `py -3.9 -B tools/p4_v219/dvfs_test.py` 将工作区的 `spi217.inc` 和模拟回调交叉编译到无密钥 ARM 测试程序。12 个场景均通过，覆盖正常路径以及设备绑定、唤醒锁、DVFS、READY 初始化、启动检查、总线打开、授权等待、数据块、总线关闭、READY 结束、DVFS 释放失败。模型检验回收动作次数、错误传递、授权统计与 SPI 累计。硬件释放是否实际生效需看主频读回。
- 三种错误配置均被 CMake 拒绝，分别为缺失受保护的比较配置、未启用 LIVE、同时启用低信用合并。监控栈阈值为 4096 B，要求初始化栈、栈哨兵、线程栈信息和 DVFS 均启用。
- 本次母包用 `tools/p4_v219/build.py .local/v219/dvfs4k base --live --dvfs` 构建，`tools/p4_v219/mother.py .local/v219/dvfs4k base --dvfs` 校验。母包 SHA-256 为 `cd62ac79dd2f58cbfd332bab263a18d16d8367caf6f199aa84103d371bbc9559`，仅作为生成受保护包的输入。上板物料及笔次以独立归档为准。

## UART 字段

仅在释放高性能申请时汇总，热路径不打印。

```text
V219 CPU before=%u enter=%u exit=%u after=%u rc=%d
V219 READY grants=%u sum=%u peak=%u pre=%u post=%u spi=%u blocks=%u
```

`before/enter/exit/after` 是申请前、申请后、释放前、释放后主频读回，单位 Hz。驱动在 DVFS 锁定时可能返回成功且未改频，必须核对读回。四次采样不能证明区间内每一刻的频率。`rc` 是总线与释放结果。

`grants` 为授权等待调用次数。`sum/peak` 是 READY 全部等待累计与单次峰值，单位微秒。`pre/post` 是已有诊断中单一匹配边沿的中断前、后各自峰值，二者可能来自不同授权，不能相加。`spi` 是调用传输函数的累计微秒数，包含控制器、DMA 和软件开销。`blocks` 是传输调用次数。故障场景计入已发起且失败的调用。

上述计数从总线打开覆盖到关闭，含 TLS 握手与收尾。比较正文耗时须使用 V218 BODY0 和 BODY1。不能从正文耗时直接减去包含握手的全部统计来声称某项精确耗时。
