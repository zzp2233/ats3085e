# ATS3085E 和 UMA503-V7 自动烧录

**现在做**　双板同版本复刷示例。仅用于验证下载和重启，按需重跑。  
**需要你做**　保持接线，释放 COM4、COM5、COM6，双击 [flash_boards.cmd](flash_boards.cmd) 选择并核对两个包。  
**做完看**　终端显示 `FLASH PASS`，按开头的 Logs 路径查阅记录。

## 入口和适用范围

- 双击依次选择 3085 的 KEEP_NOR 固件和 503 的 APP_ONLY 压缩包，确认后执行。取消任一文件选择会退出。命令行可直接传一个或两个包，顺序不限，传参后没有确认框。拖入单个文件仅刷该板。
- 在命令行加 `--offline` 仅校验包，加 `--check` 还会向空闲的串口发探测命令。两者都不弹盘、不重启、不写 Flash。不要在业务测试中探测，COM4 探测会先发 Ctrl+C。
- 默认从每个包同目录的 SHA256SUMS.txt 读取同名条目。可用 `--ats-sha256`、`--uma-sha256` 传入交付清单的预期值。仅使用确认过写入范围的正式归档。脚本核对 3085 的外层 ATF 结构和 CRC，不能仅靠文件名判断内部下载动作。回执中的地址检查发生在写入之后。
- 自动从匹配的构建目录或单包归档记录获取 3085 版本。存在歧义时按交付记录填写 `--version`。脚本核对单板版本和启动回执，双板业务协议是否匹配要按对应操作单选择。
- 使用本机 Python 3.8 以上、pyserial 和 tkinter，复用 [3085 脚本](ats3085e_bench.py) 及 [503 脚本](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/flash503.py)。换电脑后可指定 `--uma-root`、`--actions-cli` 和 `--adownload`。Actions 命令行工具需要位于可写目录，默认用本仓库的 .local/actions-config-tool/1.32.01。
- 本机 3085 已验证的位置是 `PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(5)`。运行态有存储盘时仅对已确认的位置请求 Windows 安全弹出，换接口可用 `--usb-location` 指定实际位置。如果运行时看不到 Actions USB，先做 3085，等待 COM4 命令后唯一新出现的 ADFU 设备，不自动弹出任何盘。运行态 USB 可见时先做 503。两端均不自动重试，前一块成功后不会因后一块失败自动回滚。

### P4_V2_0 · V2.0.8 与 P4_V2_0_R16 · V2.0.5 同版本复刷验证

**烧哪块板**　3085 用 [P4_V2_0_V2.0.8_DIAG_ATS3085E_HEADLESS_AES_TLS_KEEP_NOR.fw](../artifacts/board_test/V2/P4_V2_0/V2.0.8/P4_V2_0_V2.0.8_DIAG_ATS3085E_HEADLESS_AES_TLS_KEEP_NOR.fw)，503 用 [P4_V2_0_R16_V2.0.5_DIAG_UMA503_A_FULL_APP_ONLY.zip](/D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/artifacts/board_test/V2/P4_V2_0_R16/V2.0.5/P4_V2_0_R16_V2.0.5_DIAG_UMA503_A_FULL_APP_ONLY.zip)。无需复制板端文件。

**接线怎么改**　保持两板供电、各自调试和下载 USB 连接。不用冷启。结束文件传输，关闭占用串口的助手和 AbootDownload，保持 Actions 工具空闲。COM4 为 3085 Shell，COM5 为 503 AT，COM6 为 503 日志。

**完整命令**　在 PowerShell 中运行。仅预检时在最后一行的脚本名后加入 `--check`。

~~~powershell
Set-Location D:\ats3085e
$fw = '.\artifacts\board_test\V2\P4_V2_0\V2.0.8\P4_V2_0_V2.0.8_DIAG_ATS3085E_HEADLESS_AES_TLS_KEEP_NOR.fw'
$zip = 'D:\UMA503\UMA503-V7_OPENCPU_OC_2025.03.14_1644\artifacts\board_test\V2\P4_V2_0_R16\V2.0.5\P4_V2_0_R16_V2.0.5_DIAG_UMA503_A_FULL_APP_ONLY.zip'
.\tools\flash_boards.cmd $fw $zip
~~~

**等什么标志**　503 最多等 25 秒枚举，下载完成后检查 USB、AT 和 COM6。3085 等新 ADFU，下载和启动最多等 180 秒，收到版本后再录 10 秒。出现 STOP 就核对日志。若烧录进程还在运行，保持供电和连接，等它退出后再检查回执。

**PASS 条件**　503 显示 SUCCEEDED、COM6 有 P4R16 BOOT log=FULL、SPI DMA READY 和 SPI BOOT SYNC V2 ready。3085 出现 finshed:a=1，版本为 1.00_2612271817，8 组回读 CRC 一致，记录的擦写范围在 0xbe0000 之前。以最后的 FLASH PASS 为整次结束标志。

**回传什么**　保留 .local/bench-capture/FLASH_时间戳 下的 session.log、ATS3085E 和 UMA503 子目录。它们含两端哈希、串口原始日志和下载工具回执。
