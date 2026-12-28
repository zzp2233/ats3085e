# P4_V2_0 · V2.0.11 · L27 无屏供数与背压上板操作单

## 当前状态

- **现在做**　L27 已封存。两板各烧一次，第二段唯一一次 all，复核 PASS 20/20。
- **需要你做**　无板端操作。保留两段原件、回执和锁，禁止复刷、复位、重发或删除预留。
- **做完看**　[离线复核](review/L27_02/RESULT.md) 与 [验收结论](VERIFY.md)。实测已达 4 Mbps 层级，本笔结束。

## 板上已装包，仅供核对

- [P4_V2_0_V2.0.11_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw](P4_V2_0_V2.0.11_DIAG_ATS3085E_HEADLESS_SPI_KEEP_NOR.fw)，ATS3085E，KEEP_NOR。
- [P4_V2_0_V2.0.11_DIAG_UMA503_SPI_APP_ONLY.zip](P4_V2_0_V2.0.11_DIAG_UMA503_SPI_APP_ONLY.zip)，UMA503-V7，APP_ONLY。
- 核对 [SHA256SUMS.txt](SHA256SUMS.txt)、[版本和大小](BUILD.md) 和 [原件索引](recovery.sha256)。禁止再次烧录。

## 要复制到板端的文件

无。无需挂载、访问或改写用户文件。仅合成数据和本地受限消费。

## 逐笔

### P4_V2_0_V2.0.11 · L27 双板一次 all

**烧哪块板**　两板均不再烧录。ATS KEEP_NOR 已核对八组 CRC 和 0xBE0000 边界。V7 APP_ONLY 已核对唯一 app 写入。

**接线**　实测沿用 L26 原机 SPI2、READY、QUIET、调试与下载 USB。COM4 2000000，COM6 115200 只收，COM5 用于 V7 型号校验和普通复位。本次复核无需接线或冷启。

**完整命令**　仅供本机只读复核。历史采集入口已用完。

~~~powershell
Set-Location D:\ats3085e
py -3.9 -B -X utf8 .\tools\p4_v211\review.py
~~~

**等待**　现场已完成 V7 普通复位并确认掉线、ATS 普通重启、原位恢复稳定、原盘安全弹出、双 BOOT/READY 和空闲复核。离线只等 PASS 20、run 29306419 和 tail_ns 10000000000。缺证时停在离线核对。

**PASS 条件**　双端同 run、20/20、受限及超时命中后恢复、无未解释错误、两端 END 再 IDLE 且 fatal=stop=0。裸流及并行 TLS 各两次慢值至少 3.5、3 Mbps。正确性合格但底线不足为 PARTIAL。必须同时快于本轮串行与 7809477 µs 才报加速。详见 [验收](VERIFY.md)。

**回传**　保留 .local/bench-capture/FLASH_20261227_234611_400923/ 和 logs 下两段、安装锁、恢复锁及发令预留。查阅 [原判定](logs/L27_02/RESULT.md)、[逐项表](review/L27_02/cases.csv) 与 [独立核算](review/L27_02/audit.json)。pre 日志只留本机。无下一条指令。
