# P4_V2_0 · V2.0.6 离线复现

只做链接、资源归因和合成输入测试。不可烧录这些 ELF 或 BIN。应用日常入口不会加载这里的文件。执行前请保留 [本次归档](../../artifacts/board_test/V2/P4_V2_0/V2.0.6/BUILD.md) 和清单。build.py 每次建立时间戳目录，后续采集和复算会刷新同名派生表，重算历史清单前先核对原件。

## 依赖

沿用 Windows Actions Zephyr SDK 1.10 环境，west 1.2.0、Arm GCC 9.3.1、CMake 3.21.3、Ninja 1.10.2、ccache。构建脚本内部设置 ZEPHYR_BASE 和 GNUARMEMB_TOOLCHAIN_PATH。Python 3.9、pyelftools 0.32、Unicorn 2.1.4 和 SDK Git 的 openssl.exe 用于独立验证。需要两个工程保持派工单指定路径，历史报告、R10 的本机归档和 .d 用于交叉核验。仅 build.py 需要构建环境，交叉核验和历史复算不影响独立链接。

## 先核验原交付

~~~powershell
Set-Location D:/ats3085e
$env:PYTHONPATH='D:/ats3085e/.local/epd_testlib'
$env:PYTHONUTF8='1'
py -3.9 -B tools/p4_v206/verify.py
~~~

## 重建

~~~powershell
Set-Location D:/ats3085e/tools/p4_v206
$env:PYTHONPATH='D:/ats3085e/.local/epd_testlib'
$env:PYTHONUTF8='1'
py -3.9 -B build.py M0 E0 M1 E1 M2 E2 M3 E3 M4 E4 E5
py -3.9 -B build.py M5
~~~

M5 预期溢出并返回 1。单独复查 SDK 缺目录问题可执行 `py -3.9 -B build.py M2native`，预期 1。没有执行日常打包入口。每档精确 west 命令见 [attempts.csv](../../artifacts/board_test/V2/P4_V2_0/V2.0.6/evidence/attempts.csv)。当前脚本显式重定向 USER_CACHE_DIR，避免 SDK 将工具链检测写入源码树。原始尝试使用的探针在本轮逐档增加条件分支，最终版本可按参数分别复建，行号和构建时间不保证逐字相同。

- M 为 R15，E 为 W52，0 是各自基准。1 是软件 TLS。2 是仅通过源码局部 DMA 宏接入原厂 SE AES 和 ALT 的探针。3 在 1 上保留业务引擎和三份 UMA 公开根。4 在 3 上只把出站记录限制为 4096 B。5 在 4 上加硬件路径和 reserve.c 的并行容量占位，E5 另开 P4_READER，始终关闭 R14/R15。P206_HW 取档号，仅 2、5 是硬件档。
- probe.c 的 SYS_INIT 只检查默认零的私有标记，无 Shell 设置器，无网络。仿真从 p206_run 进入，使用合成 DER、测试 UTC、主机熵、短 I/O 和 MemoryBIO。仅在软件档执行。测试证书和临时私钥随临时目录销毁。hw.c 没有独立的协议实现，严格依赖 2.26.0 的小端加密上下文。不得直接用于产品。
- aes.conf 仅复现原 SDK 失败。se.conf、probe.cmake 和 tls206.h 定义最终独立选项。没有编译开关修改应用或 SDK。
- 离线验证仅连接 127.0.0.1 的临时端口，其他 TLS 对端全在进程内。queue_test.py 是内存中的参考模型，无真实帧或驱动实现。

~~~powershell
$ev='D:/ats3085e/artifacts/board_test/V2/P4_V2_0/V2.0.6'
py -3.9 -B collect.py
py -3.9 -B verify.py cross
py -3.9 -B emulate.py M3 M4 E3 E4 | Out-File "$ev/arm.log" -Encoding utf8
py -3.9 -B queue_test.py | Out-File "$ev/queue.log" -Encoding utf8
py -3.9 -B budget.py
~~~

逐条核对退出码，普通步骤均为 0。collect.py 调用 ninja -t commands、同一编译器 -E -dM、objdump 和 ELF 解析，保留各档最后成功链接及所有失败尝试。emulate.py 仅读取最近同档最终 ELF。重复测试会因合成证书、会话和临时文件名而改变摘要及水位。核对新的报告与原始输出后，才可用 `py -3.9 -B verify.py seal` 生成新清单。默认 verify.py 仅读取并核验。清单路径相对 ATS 仓根。