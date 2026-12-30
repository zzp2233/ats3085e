# P4 自动化离线入口

在 ATS 工程根使用 Python 3.9。默认输出计划。计划模板以板测归档标签登记固件配对、录音身份、端点别名、采集、启动顺序、超时和失败策略。

~~~powershell
$tool = 'tools/p4_auto/cli.py'
$arc = 'artifacts/board_test/V2/P4_V2_0'
$tmp = "$arc/V2.0.24/L184/tmp"
py -3.9 -B $tool
py -3.9 -B $tool replay
py -3.9 -B $tool report
py -3.9 -B $tool status
py -3.9 -B $tool receipt --slot 1
py -3.9 -B $tool restore-accept --slot 5
py -3.9 -B -m unittest discover -s tools/p4_auto -p test_auto.py -v
~~~

回放、状态和报告读取存档 SHA-256 清单及实际证据。报告使用确定性 JSON，缺项保留为空或明确标记。restore-accept 返回 4 代表写入已有回执、启动待验。回放退出 0 代表证据可判定，样本成败见 JSON。证据不足返回 2。live、upload、query-live、flash、reboot 和 build 在本阶段返回 3。

~~~powershell
$state = "$tmp/review-workspace"
py -3.9 -B $tool claim --workspace $state --slot 1
py -3.9 -B $tool resume --workspace $state
py -3.9 -B $tool ack --workspace $state --slot 1 --a-review
py -3.9 -B $tool claim --workspace $state --slot 2
~~~

在 A 已查验该槽真实终态时使用 ack。领取和确认以 SQLite 事务存储，第二个写事务争用退出。resume 只查看已有状态。意图已落盘而结果缺失时状态为 review-only，保留原身份，按原号核查。意图和结果接口供后续授权执行器集成。更改计划需使用新的隔离工作区。

~~~powershell
$umaRoot = 'D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644'
$atsDir = "$arc/V2.0.23/L125"
$ats = "$atsDir/P4_V2_0_V2.0.23_L125_DIAG_ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw"
$uma = "$umaRoot/$arc/V2.0.24/L176/P4_V2_0_V2.0.24_L176_DIAG_UMA503_R10_APP_ONLY.zip"
$env:PYTHONPATH = (Resolve-Path "$arc/V2.0.23/L102/tmp/pydeps").Path
py -3.9 -B $tool verify-build --ats $ats --ats-metadata "$atsDir/build.json" --ats-sha 17106b2e6c3f2f377d19cf3105a6f54a5b3498a186598d5ff4163a3ca4ae1e7f --uma $uma --uma-root $umaRoot --uma-sha a9965d2ec3e78a41facb584949625d342a188b43fb6f0c3e2c7799d6f31148ca
~~~

验包在独立进程复用现有 ATS ATF 和 UMA APP_ONLY 校验器。ATS 保护声明与已知包摘要绑定，原生擦写计划复算及新编译仍待验。子进程返回值、UTC 启动时间、单调耗时、标准输出和错误输出随 JSON 返回。

## 本地验收与中断

在 ATS 根使用上面的 $tool、$arc，以下命令只读旧记录。验收成功看 decision，replay 返回 0 仅说明能分析。status 返回 3 表示记录尚未通过，2 表示证据不完整。遇到写入后启动待验，保留原锁，核对现场启动，禁止重复刷写。ack 会拒绝启动待验的记录。工作区使用 L184 或后续新笔的 tmp 下独立空目录。复用工作区先 resume，不删库重试。

~~~powershell
$pair = (Get-Content tools/p4_auto/plan.example.json -Raw | ConvertFrom-Json).candidate
py -3.9 -B $tool local plan
foreach ($pen in 'L175','L182') {
    py -3.9 -B $tool local replay --archive "$arc/V2.0.29/$pen" --ats-version 1.00_2612291336 --ats-sha $pair.ats.sha256 --uma-sha $pair.uma.sha256
    if ($LASTEXITCODE) { throw '检查证据清单' }
}
py -3.9 -B -m unittest discover -s tools/p4_auto -v
~~~

测试依赖本机原始档案和本轮临时目录。local simulate 仅模拟防重复，local live 在本版本拒绝执行。未经现场验收不能把旧记录当成当前启动证明。

## 本地实板证据复算

在 ATS 根执行，统一入口 board 只允许读档。verify-source 核对写入前后证据，replay 核对同一笔传输。现场有运行锁，禁止重放写入和启动操作。现场步骤参见本机 L186/BOARD_TEST.md。

~~~powershell
$phase = 'artifacts/board_test/V2/P4_V2_0/V2.0.29'
py -3.9 -B tools/p4_auto/cli.py board verify-source --source "$phase/L182"
py -3.9 -B tools/p4_auto/cli.py board replay --output "$phase/L186/tmp/continuation"
~~~
