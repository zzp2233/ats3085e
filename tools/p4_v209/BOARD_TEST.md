# P4_V2_0 · V2.0.9 · L25

## 当前状态
- **现在做**　L25 已由台架执行，两端沿用本笔固件，原 P4 接线保持不变。
- **需要你做**　查看 [实板记录](VERIFY.md) 和 [分析结果](logs/L25_05/RESULT.md)，无需重刷。
- **做完看**　两端 run 一致且 END、IDLE 齐全，保留 [L25 日志包](logs/L25_05/P4_V2_0_V2.0.9_L25_LOGS.zip)。

## 逐笔

### P4_V2_0 · V2.0.9 · L25 双向 TCP 与背压一键验证

**烧哪块板**　已刷好。仅恢复台架时先备份并核对 [SHA-256](SHA256SUMS.txt)。UMA 使用 [P4_V2_0_V2.0.9_DIAG_UMA503_TCP_APP_ONLY.zip](P4_V2_0_V2.0.9_DIAG_UMA503_TCP_APP_ONLY.zip)，V7 关闭 Production，只写 app。ATS 使用 [P4_V2_0_V2.0.9_DIAG_ATS3085E_HEADLESS_TCP_KEEP_NOR.fw](P4_V2_0_V2.0.9_DIAG_ATS3085E_HEADLESS_TCP_KEEP_NOR.fw)，仅原机 ADFU0 分区升级。禁止全擦、格式化和写用户区，额外动作立即停止。

**接线怎么改**　维持原供电和共地，ATS GPIO57/58/59/60 依次为 CS/CLK/MISO/MOSI，UMA GPIO50（pad66）接 ATS GPIO61 READY，冷启时保持连接。无屏无触摸，无板端文件。独立复现先安全弹出 USB 存储，断开下载线，保留调试串口，关闭串口助手。

**完整命令**　仅需复现时，在 PowerShell 执行一次，提示正在记录后双板冷启一次，不再手敲。
~~~powershell
& 'D:\ats3085e\artifacts\board_test\V2\P4_V2_0\V2.0.9\L25.cmd'
~~~

**等什么标志**　COM4 2000000、COM6 115200，8N1 无流控，后者只收。180 s 内双端 P4V209 BOOT、READY，pair=6177876c，自动发一次 all，随后 BEGIN、CASE、长项 TICK、RESULT、END、IDLE。当前回环受限约 2 分钟，全套硬限 20 分钟。窗口按 S 查状态、Q 停止，5 s 无响应保留原件。重启、致命错误或掉线即停，不自动重刷。

**PASS 条件**　同一 run、59 项逐一对账、真实回环和背压命中、字节与资源守恒。仅降级项可按条件跳过。缺能力记 PARTIAL，功能错误记 FAIL，证据缺失记 INCOMPLETE。实网默认 NOT_RUN，速度单列，不能用单端输出替代验收。

**回传什么**　两端 IDLE 后再录 10 s，脚本自动封装 logs 下本次新目录的 P4_V2_0_V2.0.9_L25_LOGS.zip，只需这一份。若工具异常，原件留在本机。出现敏感标记时禁止回传。
