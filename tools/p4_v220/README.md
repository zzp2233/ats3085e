# P4_V2_0 · V2.0.20 离线验收

ATS 基线 `main@957f909`，UMA 基线 `main@058c225`，均包含派工时已有的 V218 工作区。V220 只需改 ATS。发布构建启用 `P4_V220_RECOVERY`，该开关默认关闭，与 V218 测量互斥。日常上传仍由 `app p4uploadfile` 默认选旧路，显式 `--ats-tls` 只切换 PUT。已注册的只对账入口是 `app p4reconcile`。

## 状态与证据

| 场景 | 权威依据和处理 |
|---|---|
| 正文前断网 | 常规网络类错误沿用同 ID INIT、180 秒窗口与 128 个业务请求总预算。新增可恢复类限定为 CAP 正常、OPEN 持续返回合法 pending 直至本端 12 秒期限、正文未开始、同代释放成功且总线已交回。在同一次调用中重新 INIT，原缺口起点和长度仍获确认才能再尝试。普通连接错误、证书、时钟及 SPI 错误保留失败分类。 |
| 已起正文、回执未知 | 发往任一路前先持久记录整片意图。当前调用与冷启动均查同 ID、设备及会话。连续进度尚未覆盖原片终点即停；本地发送字节、HTTP、SPI ACK 或 CLOSE 都不能单独解锁。连接释放不明按原实现隔离到重启，重启仍受持久门控。 |
| 服务器已收、PUT 回执丢失 | INIT 确认累计与连续均达全量、缺片为空，在完成前复验源，只提交一次 COMPLETE。若已有完成状态，直接走末次验源。 |
| 部分入账 | 仅继续前缀无洞、所有待传区间合计与缺失量一致、首个待传片从连续边界开始的计划。前次已发片必须获完整覆盖。原片只获 1 字节确认或距片尾差 1 字节时均停。已确认完整前片且单独剩余 1 字节时只发送该字节。只对账命令始终零 PUT。 |
| COMPLETE 回执丢失 | 发送前持久记录 COMPLETE 意图。INIT 确认已完成才验源返回；仍在处理中则停在 COMPLETE_UNCONFIRMED。重新运行两个入口均不能重复 COMPLETE。 |
| 重启、同 ID 换源、服务端身份变化 | 源全文通过当前清单校验后核对持久的 ID、长度和全文摘要绑定。同 ID 自洽换源在网络前拒绝。设备、session 或在场的 multipart 上传号不一致均拒绝继续。 |
| 旧清单、历史进度 | 原 14 位 ID 和清单格式照用。初见 ID 时，若 INIT 已有非零进度或已完成而本机没有相应交付记录，保留 INIT 进度并返回待核对，零 PUT、零 COMPLETE。旧历史 ID 的内容归属或先前 COMPLETE 无法从字节数追认。 |

`/NOR:/P4RECOV.LOG` 逐条追加绑定及操作意图，NVRAM 的 `P4_RECOVERY_HEAD` 保存条数及链尾 SHA-256。每笔先同步并关闭文件、重开回读，再写入并回读独立链尾，随后才允许网络副作用。读取全链时检查长度、前驱摘要及链尾。这样，文件目录项丢失不能被单独视为新设备。通用 NOR 驱动的 CTRL_SYNC 可能吞掉底层刷新错误，故不以 FAT 缓存回读单独证明持久性。

文件满、短写、追加后未提交链尾、任一侧缺失或不一致会阻断整个日志的后续上传。保留原文件及 NVRAM 供诊断。每次进入顺序校验整份日志，空间随交付记录数增长，本版未做回收。首次启用依赖两侧均空；同时擦除或一致回滚两侧后的防重能力未建立。设备掉电时 FAT、NVRAM 驱动的实际行为仍需板验。

## 复跑

从 ATS 根目录执行。新建的输出目录供本次复跑独占。需要本机既有 Python 3.9、Zephyr/UMA SDK、离线测试库和双仓 V217/V218 输入。模型与回归无须设备或业务凭据。仅本地 LIVE 包构建使用项目已有授权配置。

```powershell
$out = ".local/v220/replay01"
py -3.9 -B tools/p4_v220/candidate.py $out peer
py -3.9 -B tools/p4_v220/candidate.py $out v217
py -3.9 -B tools/p4_v220/candidate.py $out v218
py -3.9 -B tools/p4_v220/candidate.py $out model
py -3.9 -B tools/p4_v220/verify.py "$out/v217/zephyr/zephyr.elf" "$out/peer/image/app.elf" --baseline
py -3.9 -B tools/p4_v220/verify.py "$out/model/zephyr/zephyr.elf" "$out/peer/image/app.elf"
py -3.9 -B tools/p4_v220/verify.py "$out/model/zephyr/zephyr.elf" "$out/peer/image/app.elf" --full
py -3.9 -B tools/p4_v220/regression.py $out business
py -3.9 -B tools/p4_v220/regression.py $out handoff
py -3.9 -B tools/p4_v220/regression.py $out timing
python -B tools/p4_v218/test_capture.py
py -3.9 -B tools/p4_v218/test_review.py
py -3.9 -B D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/p4_v217/test_live217.py
py -3.9 -B D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644/tools/p4_v218/test_put.py
py -3.9 -B tools/p4_v220/candidate.py $out live
py -3.9 -B tools/p4_v220/candidate.py $out package
```

`--baseline` 的 PASS 条件是确实观察到重复行为。基准冷启动换旧路多发一次 8193 B 正文，COMPLETE 持续处理中共提交 21 次。修复后两例分别为零次重发和一次 COMPLETE。模型执行无凭据 W52 和 R10 的 ARM 代码；TLS 对端用 MemoryBIO，签名业务账本、SDK、VFS 与 NVRAM 边界受控。冷启动用新的模拟器读取上一笔保存的字节。旧路回调通过 ARM 的 part_read 读取并比对 payload，原有 handoff 矩阵另验实际 READ/ABORT 交接。输出元组依次为返回值、ATS TLS 尝试数、旧路 PUT 数、INIT 数、COMPLETE 数，payload 行给出偏移、接收字节和 SHA-256。

本轮归档在 `artifacts/board_test/V2/P4_V2_0/V2.0.20/offline/`。LIVE 固件仅在本地受控归档。复跑不应提交本地配置、含凭据的构建路径内容或固件。
