# P4_V2_0 · V2.0.20 断网恢复与防重复上传

2026-12-29，W52 与 R10 在原 4G 台架使用两个全新录音 ID。L40 和 L41 均完成了同一份 3,393,986 B 录音的完整上传，每个 ID 在板端各观察到一次正文 PUT 和一次 COMPLETE。两笔成功正文都走正式默认路径 LEGACY。L40 显式选择 ATS_TLS 的那次在初始 INIT 失败，正文未开始。上一阶段的新旧路径测速与改动单独归档。[V2.0.18 实测](../p4_v218/RESULTS.md) · [V2.0.18 两仓文件索引](../../artifacts/board_test/V2/P4_V2_0/V2.0.18/ACCEPTANCE.md)

### 为什么需记住上传进度

旧版双 ARM 回归复现了两种情况。设备送出正文、服务端进度尚未确认时，冷启动改用旧路会再发一次正文。服务端已经收到 COMPLETE，但仍报处理中时，客户端共发了 21 次 COMPLETE。V220 在可能发送正文或完成请求之前，将意图写入板端 FAT 日志并回读，再把条数和链尾摘要写入独立 NVRAM。重启后校验两者，核对原录音 ID、长度、摘要和服务端会话，只有权威连续进度完整覆盖上一片才继续。正文结果不明时禁止自动跨路重送；COMPLETE 结果不明时只查询。修复后这两例的额外正文分别为 0 次、累计 COMPLETE 为 1 次。[旧版复现](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/offline/red.log) · [新版本状态与复跑命令](README.md)

### L40 · 首次申请失败后用原 ID 完成，再冷启重入

| 步骤 | 板端与服务器观测 |
|---|---|
| 首次申请与核对 | 显式 ATS_TLS 命令在 INIT 返回 −1002；正式只对账入口也停在 INIT。两次均零 PUT、零 COMPLETE。板端仅有一条绑定记录 BOUND。独立宿主 GET 返回 SYNCING，累计及连续均为 0 B。 |
| 恢复 | 操作员在确认上述状态后，使用同 ID、同录音从正式默认入口恢复。INIT 确认一片待传；一次 PUT 200；再次 INIT 确认全量连续、待传 0 片；一次 COMPLETE 200、SYNC_SUCCESS。 |
| 冷启后 | ATS 重启后，四条记录共 640 B 与独立 36 B 链尾均与完成时逐字节相同。恢复 R10 并通过离线门后，普通上传入口及只对账入口各发一次，均在 INIT 返回 −1002。二者均未重送正文或 COMPLETE。宿主独立 GET 返回 SYNC_SUCCESS，累计与连续均为 3,393,986 B。L40 的板端成功读回 DONE 仍未通过。 |

上述实际命令均已消费各自的锁，保留了失败和成功的原证据。服务端状态来自正式业务接口；后台物理对象副本数没有独立计数。[L40 板端事件](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/client-events.tsv) · [首次失败后账本](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/ledger-after-first.json) · [完成后账本](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/ledger-after-complete.json)

### L41 · 单设备射频断开、恢复和链路重同步

| 步骤 | 板端与服务器观测 |
|---|---|
| 受控断网 | 实物确认 CFUN=4、CGATT=0。默认入口 INIT 报 −1001，19 次退避后以 NETWORK_LIMIT −1006 结束；零 PUT、零 COMPLETE，持久日志仅追加 BOUND。恢复 CFUN=1，重新注册并附着。 |
| 恢复后的第一次请求 | 使用同 ID、同一默认入口，初始 INIT 返回 −1002，零 PUT、零 COMPLETE。R10 在长静默后的第一对帧发现第二槽固定标记右移两位，拒收后双端 RESYNC PASS。独立 GET 返回 HTTP 200、业务消息“同步会话不存在”；服务没有给出累计字节、连续字节或待传数，这些字段均保留为空。 |
| 重同步后 | 再次执行获准的同 ID 恢复。新 INIT 确认 0 B、待传 1 片；单 PUT 200，再 INIT 确认 3,393,986 B 全量连续且待传 0 片；单 COMPLETE 200、SYNC_SUCCESS。三次调用各自的独占锁均已消费。 |
| 完成后服务端核对 | 宿主在 01:38 只发一次同 ID GET，返回 HTTP 200、业务码 00000、SYNC_SUCCESS，累计和连续均为 3,393,986 B。服务没有返回待传片数。[独立服务端回执](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/ledger-after-complete.json) |
| 已完成录音冷启后重入 | 额外的重入锁已消费一次。R10 静默结束后重新装载 SPI 成功，随后因半帧停机（−216）。ATS 在 INIT 返回 −1002 并报 FAIL，重复 PUT 0 次、重复 COMPLETE 0 次。设备未读到 `done=1`。两笔实板都验证了故障停止后没有重复发送；两笔的板端成功回查均未通过。[板端重入终态](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/done-reentry.tsv) |
| 最终交还台架 | 重启双端后核实录音、35 项 FAT 清单、8 条持久记录及独立链尾。双端全长离线通过，CRC32 为 6abe20cd、零重传；现场模块恢复 CFUN=1、已注册并附着，COM4/5/6 全部释放。[最终交接回执](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/released.pass) |

合计两个 ID 的持久记录共 8 条、1,280 B。收尾复核中，板上 35 项文件清单、完整日志和独立链尾通过，单设备已恢复正常射频、注册与附着。L41 故障属于正文之前的断网和 SPI 控制帧异常；真实公网的中段断流、回执丢失和物理断电没有在这两笔内注入。[离网终态](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/disconnected.tsv) · [首次恢复失败](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/recovered.tsv) · [查询原始业务语义](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/ledger-after-link-failure.json) · [重同步后上传](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/after-resync.tsv) · [持久记录及网络状态](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L41/closed.pass)

### 安装及离线验证

W52 的文件 OTA 在原固件的 launcher 接管前台后退出，未升级。实际安装使用厂商保留用户区变体，APP 与最终 V220 母包逐字节一致，SDFS 九项只有保留用户区开关改变。成功烧录后 8 组 CRC 通过；实物 APP 1,140,864 B 和 SDFS 25,280 B 全量回读，原 FAT 32 项、两项有效用户值和工厂 RO/RW 数据均经核对。R10 沿用 V217 正式 APP_ONLY，一次有效写入后同 USB 位置自动启动。两笔共用这组板和固件。[W52 写入和回读](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/VENDOR_RESULT.md) · [R10 安装证据及配对](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/L40/RESULTS.md) · [厂商包复现](VENDOR.md)

无凭据双 ARM 与受控账本已覆盖两路完整上传、正文传至 4096 B 后中断、部分入账、PUT 或 COMPLETE 回执丢失、资源释放失败、换源及日志损坏。上一片只差一字节仍未全量确认时停止；前片完整确认且剩余一片长度为一字节时只发这一字节。文件或链尾单侧损坏时停止。V217 业务 38 项、交接 6 项、V218 双 ARM 13 项、采集 5 项、审核 10 项通过。上述断流、存储损坏与回执丢失来自离线测试。[离线矩阵和计数](../../artifacts/board_test/V2/P4_V2_0/V2.0.20/offline/BOARD_TEST.md)

### 两仓变更

ATS 表中应用目录为 `TAG_ZS3085E_241230/application/bt_watch_no_psram/`；“本阶段工具”均在 `tools/p4_v220/`。

| 范围 | 文件 | 用途 |
|---|---|---|
| ATS 应用修改 | `CMakeLists.txt`、`src/main/p4_upload.c`、`src/main/p4_upload.h` | V220 恢复开关、上传前的持久意图、权威进度和完成状态检查。普通构建默认关闭该开关。 |
| ATS 应用新增 | `src/main/p4_checkpoint.c`、`src/main/p4_checkpoint.h` | 管理录音与会话绑定、FAT 追加日志和独立 NVRAM 链尾。 |
| ATS 既有工具修改 | `tools/p4_v216/port.c`、`port.h`；`tools/p4_v217/adapter.c`、`build.py` | 识别受控 OPEN 到期，核实尚未送正文且连接已安全释放；为既有构建提供 V220 参数。 |
| 本阶段工具新增 | `candidate.py`、`verify.py`、`regression.py`、`README.md` | 隔离构建、离线双 ARM 恢复测试、既有矩阵回归与说明。 |
| 本阶段工具新增 | `board_prepare.py`、`board_ota.py`、`board_install.py`、`board_peer.py`、`board_stage.py`、`board_activate.py`、`board_host.py` | 输入与包检查、FAT 清单、独占锁、R10 安装、W52 文件 OTA 投递及官方宿主入口。 |
| 本阶段工具新增 | `board_state.py`、`board_vendor.py`、`vendor_package.py`、`VENDOR.md` | 板上存储回读、厂商实烧变体核对、重封包和独立核验说明。 |
| 本阶段工具新增 | `board_accept.py`、`board_init_recovery.py`、`board_network_recovery.py`、`board_evidence.py`、`board_report.py`、`board_test.py`、`board_serial_test.py`、`RESULTS.md` | L40/41 正常与故障执行、日志和回执审核、串口及主机回归、板测结论。 |

UMA 在 V2.0.20 沿用已核验固件，本阶段源码文件新增和修改均为零。ATS 入场已有的 `tools/ats3085e_bench.py`、`tools/p4_v217/real.py` 和屏幕跳转全景图 HTML 留在原工作区。V2.0.18 的计时修改已在各仓先行提交，以上为其后的 V2.0.20 增量。
