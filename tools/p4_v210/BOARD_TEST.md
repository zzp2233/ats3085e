# P4_V2_0 · V2.0.10 · L26 双板 SPI 实测记录

## 当前状态

- **现在做**　L26 已完成，唯一有效作业 run 4178503545，42/42 PASS。台架工作已结束。
- **需要你做**　仅离线审阅 [结果](VERIFY.md) 和 [原件复核](evidence/review.txt)。无需连接、重刷、复位或发令。
- **做完看**　原件复算一致，19 档裸流慢值 4.549239 Mbps，TLS 记录供数慢值 3.476787 Mbps。

## 本笔已安装的两个包

- ATS3085E 无屏 [P4_V2_0_V2.0.10_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw](P4_V2_0_V2.0.10_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw)。
- UMA503-V7 [P4_V2_0_V2.0.10_DIAG_UMA503_SPI_APP_ONLY.zip](P4_V2_0_V2.0.10_DIAG_UMA503_SPI_APP_ONLY.zip)。

## 要复制到板端的文件

无。使用本地合成数据，未读取录音或使用业务服务。

## 逐笔

### P4_V2_0_V2.0.10 · L26 原机单次实测

**烧哪块板**　两端各已烧一次，均沿用 [原清单](SHA256SUMS.txt) 对应包。配对 0d4d638b，ATS 5e63ac246c15，UMA 8a45179a484e。用户盘禁写，UMA 仅写 app。

**接线**　现场沿用原机 SPI、READY、QUIET 和调试 USB。COM4 为 2000000，COM6 为 115200 只收，COM5 用于 V7 型号确认和普通复位。现场先复位 V7，断枚举后普通重启 ATS，详见 [控制日志](logs/L26_01/fresh_03/control.log)。原 [bench.py](bench.py) 的准备顺序不同，未用于直接完成这笔实测。

**完整命令**　现场仅在双端就绪和状态空闲后向 COM4 发送过一次 `app p4spibench all`。当前只运行以下离线复核，使用控制台输出与临时目录，不改原件。

~~~powershell
Set-Location D:\ats3085e
py -3.9 -B -X utf8 tools/p4_v210/archive.py
~~~

**等待**　现场在发令后 25 秒内见双 BEGIN，ATS END 报 77394 ms，低于 1200 秒上限。双端 END 后 IDLE。收尾设置 10 秒，时间索引能直接证明最后非空块距较晚 IDLE 为 9.734 秒。无需下一条指令。

**PASS 条件**　42 项匹配，九项预期故障均命中并恢复，双方 fatal=stop=0。优化同档两次取慢值，裸流 5968446 ≤ 7757682 µs，TLS 7809477 ≤ 9050629 µs。仅限本地 SPI 和 TLS 记录供数。

**回传**　仅本机保存 [COM4](logs/L26_01/fresh_03/P4_V2_0_V2.0.10_L26_COM4.log)、[COM6](logs/L26_01/fresh_03/P4_V2_0_V2.0.10_L26_COM6.log)、[时间索引](logs/L26_01/fresh_03/timing.csv)、[逐项 CSV](logs/L26_01/fresh_03/cases.csv)、[现场结果](logs/L26_01/fresh_03/RESULT.md) 和 [总清单](DELIVERY.sha256)。两次未发令的准备异常另存，禁止拼入本笔。
