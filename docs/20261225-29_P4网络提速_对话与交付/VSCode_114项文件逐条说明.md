# VS Code 114 项文件逐条说明

统计以整理前截面为准。截图中间有滚动省略，所以下表覆盖实际 Git 看到的全部 114 个路径。VS Code 的 M 表示已跟踪文件改动，U 表示未跟踪。整理文档后，Git 行数会变化。

建议先审查 A 和 A* 的生产路径，选取 B 中此次需要随源码交付的可复现工具。C 与 D 是两个独立后续范围。标为“保留”的文件先保留在工作区。“本机产物”不进入提交。

## A · 3085 提速源码／构建

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_tls/client.c>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_tls/client.c | ATS TLS 正文分段、提前加密、密文暂存及异常收尾 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_tls/tls_config.h>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_tls/tls_config.h | L87/L89 实测档的 TLS 出站分段及其缓存上限 |
| M | [文件](<../../tools/p4_v216/port.c>) tools/p4_v216/port.c | ATS 透明传输、信用窗口及环形适配的主端代码 |
| M | [文件](<../../tools/p4_v216/wire.h>) tools/p4_v216/wire.h | 两端共享的线协议字段、常量和能力号；配套端必须一致 |
| M | [文件](<../../tools/p4_v217/adapter.h>) tools/p4_v217/adapter.h | ATS TLS 与传输适配接口，含预加密与提前发送所需声明 |
| M | [文件](<../../tools/p4_v217/build.py>) tools/p4_v217/build.py | 仅 tools/p4_v217 下的同名文件。增加 L89 构建参数及明确选档 |
| M | [文件](<../../tools/p4_v217/frame.c>) tools/p4_v217/frame.c | 主端构帧、协商与在批次边界准备下一条 TLS 密文 |
| M | [文件](<../../tools/p4_v217/spi217.inc>) tools/p4_v217/spi217.inc | W52 SPI/DMA 接入、能力门槛及数据窗口交接 |
| U | [文件](<../../tools/p4_v219/live_ring_build.py>) tools/p4_v219/live_ring_build.py | L89 连续环、精简应答及提前加密的构建与制品核对入口 |
| U | [文件](<../../tools/p4_v219/mother.py>) tools/p4_v219/mother.py | ATS 候选母包检查与厂商打包输入绑定，被 L89 构建入口引用 |
| U | [文件](<../../tools/p4_v219/ring.h>) tools/p4_v219/ring.h | L89 构建输入，定义协商后启用的连续环接口和结构 |
| U | [文件](<../../tools/p4_v222/shell_stack.conf>) tools/p4_v222/shell_stack.conf | L89 构建输入，固定实测 Shell 栈档位 |

## A* · 混合差异，按块审核

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/CMakeLists.txt>) TAG_ZS3085E_241230/application/bt_watch_no_psram/CMakeLists.txt | W52 构建开关、恢复保护、环形传输、精简应答、预加密和发布隔离等多项配置共用；按差异分提交 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_upload.c>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_upload.c | 上传业务状态机、回执注入、已完成记录的有限重询；按功能拆分差异 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_upload.h>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_upload.h | 业务上下文和保护／诊断字段；和 p4_upload.c 的对应差异一起评审 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_file_host.h | 主端 SPI 组装、READY 等待、控制与传输收尾；伴随网络提速和恢复保护两类差异 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_p4.h>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/spi_link_p4.h | W52 上传路由、签名 POST 与板端选项；检查持久保护和计时相关差异 |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/system_app_shell.c>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/system_app_shell.c | 应用 Shell 的上传与诊断注册；发布模式隔离部分另行评审 |

## B · 提速构建和验证配套

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../tools/p4_v217/handoff.py>) tools/p4_v217/handoff.py | 双端 ARM 离线联调、交接和验证边界的测试基础 |
| U | [文件](<../../tools/p4_v219/DUAL.md>) tools/p4_v219/DUAL.md | 双 ARM 模型及实机批次等待对照说明 |
| U | [文件](<../../tools/p4_v219/DVFS.md>) tools/p4_v219/DVFS.md | 主板升频、退档与异常回归记录 |
| U | [文件](<../../tools/p4_v219/RESET.md>) tools/p4_v219/RESET.md | 连续环、复位和旧会话边界的试验记录 |
| U | [文件](<../../tools/p4_v219/RESULTS.md>) tools/p4_v219/RESULTS.md | V2.0.19 早期方案性能与限制汇总 |
| U | [文件](<../../tools/p4_v219/budget.py>) tools/p4_v219/budget.py | 复算窗口、帧数和纯移位时长预算 |
| U | [文件](<../../tools/p4_v219/build.py>) tools/p4_v219/build.py | V2.0.19 早期基线与候选的独立模型构建，和 L89 的 live_ring_build.py 分开。 |
| U | [文件](<../../tools/p4_v219/compact_frames.py>) tools/p4_v219/compact_frames.py | 检验短应答的压缩、还原和异常输入 |
| U | [文件](<../../tools/p4_v219/compare.py>) tools/p4_v219/compare.py | 比较基线和候选路径的计数与效果 |
| U | [文件](<../../tools/p4_v219/dvfs_test.py>) tools/p4_v219/dvfs_test.py | 验证性能档的切换、失败边界及回收 |
| U | [文件](<../../tools/p4_v219/fixture219.h>) tools/p4_v219/fixture219.h | V2.0.19 ARM 回放／合成测试的共享夹具 |
| U | [文件](<../../tools/p4_v219/memory_package.py>) tools/p4_v219/memory_package.py | 固定数据 MEMORY 诊断档的构建和制品范围核对 |
| U | [文件](<../../tools/p4_v219/memory_test.py>) tools/p4_v219/memory_test.py | 固定数据和 DMA 接收环的离线测试 |
| U | [文件](<../../tools/p4_v219/overlap_faults.py>) tools/p4_v219/overlap_faults.py | 预加密期间读取、加密、DMA 等错误的回归 |
| U | [文件](<../../tools/p4_v219/overlap_guards.py>) tools/p4_v219/overlap_guards.py | 验证提前加密的额度、尾记录、输出和计时保护 |
| U | [文件](<../../tools/p4_v219/packed.py>) tools/p4_v219/packed.py | 批量打包链路的离线模型和边界核对 |
| U | [文件](<../../tools/p4_v219/paired.py>) tools/p4_v219/paired.py | 基线与候选的双 ARM 配对试验 |
| U | [文件](<../../tools/p4_v219/reset.py>) tools/p4_v219/reset.py | 复位与恢复边界的可复现模型 |
| U | [文件](<../../tools/p4_v219/ring.py>) tools/p4_v219/ring.py | 连续环的离线行为、计数及正确性验证 |
| U | [文件](<../../tools/p4_v219/ring_compact_review.py>) tools/p4_v219/ring_compact_review.py | 双应答压缩和恶意／异常帧拒绝的离线复核 |
| U | [文件](<../../tools/p4_v219/ring_live_review.py>) tools/p4_v219/ring_live_review.py | 真实制品对应的无凭据双 ARM 联调工具 |
| U | [文件](<../../tools/p4_v219/ring_overlap_review.py>) tools/p4_v219/ring_overlap_review.py | L89 预加密及异常终止的无公网复核 |
| U | [文件](<../../tools/p4_v219/ring_schedule_review.py>) tools/p4_v219/ring_schedule_review.py | L89/L90 配对下 503 延后发送的 19 类调度边界复核 |
| U | [文件](<../../tools/p4_v219/ring_shared_review.py>) tools/p4_v219/ring_shared_review.py | 双端连续环通用分支和交接测试 |
| U | [文件](<../../tools/p4_v220/protected_build.py>) tools/p4_v220/protected_build.py | 受保护 W52 提速包封装、APP 和用户存储范围检查 |
| U | [文件](<../../tools/p4_v220/ring_audit.py>) tools/p4_v220/ring_audit.py | 连续环实测样本和服务端证据复算 |
| U | [文件](<../../tools/p4_v220/ring_review.py>) tools/p4_v220/ring_review.py | 连续环本地和实测结果评审工具 |

## C · 测速、SPI 诊断、恢复工具另交

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../tests/test_lifeiot_direct.py>) tests/test_lifeiot_direct.py | 服务器只读查询的分类、代理和超时回归 |
| M | [文件](<../../tools/lifeiot_direct.py>) tools/lifeiot_direct.py | 历史服务器账态只读查询和超时处理；主机取证工具 |
| M | [文件](<../../tools/p4_v218/bench.py>) tools/p4_v218/bench.py | V2.0.18 同钟串口采集及路线对照工具 |
| M | [文件](<../../tools/p4_v218/review.py>) tools/p4_v218/review.py | V2.0.18 样本筛选、配对和速度结论复算 |
| M | [文件](<../../tools/p4_v220/board_state.py>) tools/p4_v220/board_state.py | 板端 FAT 日志和 NVRAM 项只读取证；主机端日志长度兼容 |
| U | [文件](<../../tools/p4_v220/CONTROL_DEADLINES.md>) tools/p4_v220/CONTROL_DEADLINES.md | 首次 INIT 不同等待预算和 -216 挂起的证据说明 |
| U | [文件](<../../tools/p4_v220/body_scope.py>) tools/p4_v220/body_scope.py | 从逻辑仪检查正文窗口、READY 和批间延迟 |
| U | [文件](<../../tools/p4_v220/clock_board.py>) tools/p4_v220/clock_board.py | 高性能档台架时钟与恢复取证工具 |
| U | [文件](<../../tools/p4_v220/control_deadlines.py>) tools/p4_v220/control_deadlines.py | 离线回放控制组和 FINISH 的等待截止规则 |
| U | [文件](<../../tools/p4_v220/init_retry.py>) tools/p4_v220/init_retry.py | 检查已完成 ID 对账重询的保护边界 |
| U | [文件](<../../tools/p4_v220/l45_spi_review.py>) tools/p4_v220/l45_spi_review.py | 用 L45–L47 波形和正式 ELF 离线核对首错 |
| U | [文件](<../../tools/p4_v220/local_start.py>) tools/p4_v220/local_start.py | 实网后接续本地试验的首帧数据解析 |
| U | [文件](<../../tools/p4_v220/loss_audit.py>) tools/p4_v220/loss_audit.py | 独立复算回执丢失及断网笔次的防重证据 |
| U | [文件](<../../tools/p4_v220/loss_board.py>) tools/p4_v220/loss_board.py | 针对隔离测试身份的回执丢失／断网板测编排 |
| U | [文件](<../../tools/p4_v220/loss_build.py>) tools/p4_v220/loss_build.py | 回执丢失、对账恢复诊断档的受控构建 |
| U | [文件](<../../tools/p4_v220/loss_verify.py>) tools/p4_v220/loss_verify.py | 回执丢失及相关恢复边界的离线验证 |
| U | [文件](<../../tools/p4_v220/quiet_scope.py>) tools/p4_v220/quiet_scope.py | 静默结束后首对帧和槽样本比对 |
| U | [文件](<../../tools/p4_v220/ready_board.py>) tools/p4_v220/ready_board.py | READY 瓶颈的板测辅助 |
| U | [文件](<../../tools/p4_v220/ready_scope.py>) tools/p4_v220/ready_scope.py | 解析 READY、CS#、SCLK 时间分段 |
| U | [文件](<../../tools/p4_v220/resync_transport.py>) tools/p4_v220/resync_transport.py | 重同步后传输层可重询边界测试 |
| U | [文件](<../../tools/p4_v220/resync_verify.py>) tools/p4_v220/resync_verify.py | 重同步后业务层是否允许再查一次的测试 |
| U | [文件](<../../tools/p4_v220/resync_wire.py>) tools/p4_v220/resync_wire.py | 重同步握手及 ACK 条件验证 |
| U | [文件](<../../tools/p4_v220/ring_board.py>) tools/p4_v220/ring_board.py | 连续环板测流程及取证 |
| U | [文件](<../../tools/p4_v220/ring_live.py>) tools/p4_v220/ring_live.py | 真实环境连续环板测入口和一次性事务记录 |
| U | [文件](<../../tools/p4_v220/ring_scope.py>) tools/p4_v220/ring_scope.py | 连续环逻辑仪捕获和帧窗解析 |
| U | [文件](<../../tools/p4_v220/ring_series.py>) tools/p4_v220/ring_series.py | L78–L85、L91–L98 多笔对照登记、采集和复算 |
| U | [文件](<../../tools/p4_v220/sclk_board.py>) tools/p4_v220/sclk_board.py | SCLK 驱动档的受控板测取证 |
| U | [文件](<../../tools/p4_v220/sclk_verify.py>) tools/p4_v220/sclk_verify.py | 离线核对改档、恢复和失败边界 |
| U | [文件](<../../tools/p4_v220/spi_scope.py>) tools/p4_v220/spi_scope.py | SPI 首错时序的逻辑仪读取和窗口提取 |
| U | [文件](<../../tools/p4_v220/test_journal_limit.py>) tools/p4_v220/test_journal_limit.py | 主机侧恢复账本读取上限回归 |
| U | [文件](<../../tools/p4_v220/test_local_start.py>) tools/p4_v220/test_local_start.py | 本地接续首帧解码回归 |
| U | [文件](<../../tools/p4_v220/test_quiet_scope.py>) tools/p4_v220/test_quiet_scope.py | 静默后配对波形分析的回归 |
| U | [文件](<../../tools/p4_v220/test_ring_scope.py>) tools/p4_v220/test_ring_scope.py | 连续环逻辑波形边界回归 |
| U | [文件](<../../tools/p4_v220/test_spi_scope.py>) tools/p4_v220/test_spi_scope.py | 首错定位、时钟计数与波形解析回归 |
| U | [文件](<../../tools/p4_v220/timed_series.py>) tools/p4_v220/timed_series.py | V2.0.18 独立对照笔次的登记与汇总 |

## D · 整机长稳或发布另交

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/epd_se0390nqz02_shell.c>) TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/epd_se0390nqz02_shell.c | 阅读器与面板 Shell 的产品命令隔离；屏侧功能和新屏实测另行验收 |
| M | [文件](<../../TAG_ZS3085E_241230/framework/bluetooth/Kconfig>) TAG_ZS3085E_241230/framework/bluetooth/Kconfig | 框架蓝牙选项，用于发布档关闭 AMS 调试入口 |
| M | [文件](<../../TAG_ZS3085E_241230/framework/bluetooth/bt_manager/ancs_ams/ams_service.c>) TAG_ZS3085E_241230/framework/bluetooth/bt_manager/ancs_ams/ams_service.c | 保留蓝牙服务，受配置控制注册 amp 调试命令 |
| U | [文件](<../../tools/p4_v221/README.md>) tools/p4_v221/README.md | 长稳、资源及功耗的阶段入口和验证范围 |
| U | [文件](<../../tools/p4_v221/board_review.py>) tools/p4_v221/board_review.py | V2.0.21 实机耐久记录复算 |
| U | [文件](<../../tools/p4_v221/board_series.py>) tools/p4_v221/board_series.py | V2.0.21 连续多轮板测编排 |
| U | [文件](<../../tools/p4_v221/endurance.py>) tools/p4_v221/endurance.py | V2.0.21 双 ARM 长循环测试 |
| U | [文件](<../../tools/p4_v221/live_resources.py>) tools/p4_v221/live_resources.py | 实网任务前后两端资源快照汇总 |
| U | [文件](<../../tools/p4_v221/physical.py>) tools/p4_v221/physical.py | 实板稳定性证据与配对门槛 |
| U | [文件](<../../tools/p4_v221/power.py>) tools/p4_v221/power.py | 双路电能数据对齐和积分工具 |
| U | [文件](<../../tools/p4_v221/stack.py>) tools/p4_v221/stack.py | 线程栈水位核对与摘要 |
| U | [文件](<../../tools/p4_v221/test_power.py>) tools/p4_v221/test_power.py | 双路功耗积分模型回归 |
| U | [文件](<../../tools/p4_v222/README.md>) tools/p4_v222/README.md | 发布隔离、维护恢复边界和构建使用说明 |
| U | [文件](<../../tools/p4_v222/ams.conf>) tools/p4_v222/ams.conf | 关闭蓝牙 AMP 调试入口的独立配置 |
| U | [文件](<../../tools/p4_v222/ams.py>) tools/p4_v222/ams.py | 审计 AMP 隔离时保留的蓝牙功能 |
| U | [文件](<../../tools/p4_v222/audit.py>) tools/p4_v222/audit.py | 产品命令表、链接和回退路径核对 |
| U | [文件](<../../tools/p4_v222/configure.py>) tools/p4_v222/configure.py | V2.0.22 隔离档配置生成与检查 |
| U | [文件](<../../tools/p4_v222/product.conf>) tools/p4_v222/product.conf | 受限产品构建档，不代表当前默认值 |

## 保留 · 原有改动／逐块另审

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| M | [文件](<../../tools/ats3085e_bench.py>) tools/ats3085e_bench.py | 已有 ATS 串口、固件烧录及逻辑仪辅助改动；独立核对后决定是否另交 |
| M | [文件](<../../tools/p4_v217/real.py>) tools/p4_v217/real.py | 已有 LIVE 制品及真实业务入口辅助改动；不整文件混入本轮 |
| M | [文件](<../../tools/p4_v220/vendor_package.py>) tools/p4_v220/vendor_package.py | 已有 ATS 厂商烧录包审计和保护区检查改动 |
| U | [文件](<../../tools/p4_v220/INIT_SPI_REVIEW.md>) tools/p4_v220/INIT_SPI_REVIEW.md | 既有 SPI 首错排查稿，独立评审；保留原修改 |
| U | [文件](<../../tools/p4_v220/init_spi_replay.py>) tools/p4_v220/init_spi_replay.py | 既有 SPI 首错离线回放；独立评审，保留原文件 |
| U | [文件](<../../tools/p4_v220/l42_audit.py>) tools/p4_v220/l42_audit.py | L42 诊断包及可读范围的历史审核工具 |
| U | [文件](<../../tools/p4_v220/l42_board.py>) tools/p4_v220/l42_board.py | L42/L88 诊断板测与操作回执辅助；现有改动另核 |
| U | [文件](<../../tools/p4_v220/l42_capture.py>) tools/p4_v220/l42_capture.py | L42/L88 原始串口和诊断波形采集；现有改动另核 |
| U | [文件](<../../tools/p4_v220/l42_preflight.py>) tools/p4_v220/l42_preflight.py | L42 候选与历史合成用例的只读预检 |
| U | [文件](<../../tools/p4_v220/l42_trace.py>) tools/p4_v220/l42_trace.py | L42 双槽诊断和串口白名单提取 |
| U | [文件](<../../tools/p4_v220/uma_pairtrace_timeout.patch>) tools/p4_v220/uma_pairtrace_timeout.patch | 503 双槽超时取证补丁快照；不作为 3085 生产源码提交 |
| U | [文件](<../../tools/p4_v220/verify_pairtrace_patch.py>) tools/p4_v220/verify_pairtrace_patch.py | 只验证 503 取证补丁是否可构建；随对应诊断单独评审 |

## 不提交 · 本机产物

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| U | [文件](<../../.la/1798513501/data.bin>) .la/1798513501/data.bin | 逻辑分析仪本机采集缓存／中间二进制，保留原路径 |

## 文档 · 单独交文档

| 状态 | 截面路径 | 用途与处理 |
| --- | --- | --- |
| U | [文件](<阶段报告/P4_V2_0_实测与变更索引.md>) docs/P4_V2_0_实测与变更索引.md | 两仓文件级改动与板测证据索引，已迁入阶段报告目录 |
| U | [文件](<阶段报告/P4_V2_0_网络提速逐笔总账.md>) docs/P4_V2_0_网络提速逐笔总账.md | 22 阶段、159 条编号的原始总账，已迁入阶段报告目录 |
| U | [文件](<阶段报告/P4网络提速全阶段逐笔改动与效果.md>) docs/P4网络提速全阶段逐笔改动与效果.md | 长版复盘和 SPI、恢复、发布的剩余验收计划，已迁入阶段报告目录 |

A* 中存在共用文件。可以先阅读完整差异，但提交时应把 L89 真实构建需要的差异与独立发布、回执注错、SPI 诊断等功能区分。若暂不做按块拆分，说明稿保留为候选范围即可。

截图复刻保存在本机附件目录，原始逻辑分析缓存及现有辅助工具均留在原处。 Git 逐仓说明见 [提交范围](Git提交范围与版本核对.md)。
