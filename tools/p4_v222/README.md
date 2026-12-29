# P4_V2_0 · V2.0.22　整机整合与发布核对

2026-12-29，**暂不发布**。本轮使用当前工程的 W52 构建测试命令隔离、资源和恢复控制流，未生成烧录包，未切换默认上传路径。[证据目录](../../artifacts/board_test/V2/P4_V2_0/V2.0.22/RESULTS.md)

## 四个构建

| 目录 | 用途 | app 子命令数 | Shell 栈 B | SRAM 余 B | 串口 ADFU |
|---|---|---:|---:|---:|---|
| r/default | 带恢复保护的原命令表，无密钥 | 31 | 2,048 | 81,639 | SDK 原路径，仅验证到重启函数入口 |
| r/model | 业务入口受限，无密钥 | 1 | 4,096 | 83,175 | 同上 |
| r/live | 业务入口受限，本地 LIVE 链接核对 | 2 | 4,096 | 83,175 | 同上 |
| t/model | 进一步关闭 SDK 调试，无密钥，仅限离线 | 1 | 4,096 | 84,711 | **无此路径，禁止用于台架** |

全部为链接器静态余量，SHARE_RAM 都仅余 43 B。V2.0.21 模型与 r/default 的 `zephyr.bin` 摘要均为 `e1fc7b9199bea16164bcac89c139a91152b3305fbed28b0e17cea553968db9a7`。两次生成物一致，不能据此推断未经测试的其他构建。

- `P4_V222_RESTRICT_SHELL` 默认关闭。开启后强制恢复保护，开启栈监测并扩大 Shell 栈，拒绝关闭恢复保护、QUIET 和测速对照等组合。保留 `app p4uploadfile`。LIVE 同时保留 `app p4reconcile`。屏幕保留阅读、书架和 PDF 等入口，移除故障注入和测试图等命令。
- `audit.py` 核对输入摘要、编译命令、实际 ELF 的命令表、处理器地址、栈和主要功能符号。LIVE 选择器 6/6、目的限制 7/7，未调用签名或上传。LIVE 生成物留在本机，勿分发。
- r 组仍注册 19 项 SDK 与应用根命令。检查 `dbg -h` 所需帮助字符串，并在 ARM 模拟器中调用已登记的 `dbg reboot adfu` 处理器，核对其请求 `sys_pm_reboot(0x100)`。在重启函数入口停止，未验证真实重启、USB 枚举、写入和恢复结果。
- `--product model` 追加 `product.conf`，仅接受无密钥构建。实际剩余 `amp/app/clear/epd/help/resize/shell` 七项。蓝牙 AMS 服务在 `framework/bluetooth/bt_manager/ancs_ams/ams_service.c` 直接注册 `amp`。仍需独立隔离。保留了蓝牙服务功能，未给产品新增任何进入烧录模式的命令。
- 冷启矩阵对实际程序执行 READY 翻转，逐槽断言每对翻转一次。模型模拟设备时钟、文件、远端及硬件交互。整件 3,393,986 B 验证使用 r/model，核对 PUT、释放、重查和 COMPLETE，未产生实网流量。
- 面板脚本 2 项通过。历史 W52 计时记录核对 71 动作、55 CRC。当前屏配置为 SE0368NQW52，528×792，SPI3 4 MHz，四列。历史触摸探测仍有[无应答记录](../../artifacts/board_test/V1/EPD16_V1_10_R2/V1.10.1/RESULTS.md)。本次没有新屏整机或触摸实测。

发布前仍需核对真实上传和恢复、正常旧路回退、正式硬件和新屏、蓝牙音频存储并发、长稳、双路功耗、诊断入口完全隔离和可用的维护恢复途径。当前不满足发布条件。

## 离线复跑

使用工程根目录、Python 3.9 和已有编译环境。先运行 [V2.0.21](../p4_v221/README.md) 的 peer 构建，按实际路径设置 `$peer`。每次使用新目录。无需访问串口或设备。

```powershell
$p = 'artifacts/board_test/V2/P4_V2_0'
$d = "$p/V2.0.22/rerun"
$peer = "$p/V2.0.21/b/peer/image/app.elf"
py -3.9 -B tools/p4_v222/configure.py --out "$d/r" conflicts model default
py -3.9 -B tools/p4_v222/audit.py --out "$d/r" model default
py -3.9 -B tools/p4_v222/configure.py --out "$d/t" --product model
py -3.9 -B tools/p4_v222/audit.py --out "$d/t" --product model
foreach ($profile in @('r/default','r/model','t/model')) {
    py -3.9 -B tools/p4_v220/verify.py "$d/$profile/zephyr/zephyr.elf" "$peer"
}
py -3.9 -B tools/p4_v220/verify.py "$d/r/model/zephyr/zephyr.elf" "$peer" --full
py -3.9 -B tests/test_epd_panel.py
py -3.9 -B tools/epd_v193_bench.py
$w = 'artifacts/board_test/V1/EPD15_V1_9_R3/V1.9.3'
py -3.9 -B tools/epd_v193_bench.py --timing "$w/10/20261223_162836/timing.csv" "$w/17/20261223_170056/timing.csv"
```

具备本机既有 LIVE 构建输入时，可在相同 `$d/r` 路径额外分别执行 `configure.py --out "$d/r" live` 和 `audit.py --out "$d/r" live`。上述测试均不对 LIVE 构建运行整件上传。
