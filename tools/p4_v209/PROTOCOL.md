# P4_V2_0 · V2.0.9 · L25 双向诊断协议

## 范围与身份

仅在 L25 诊断开关下编译。固定小端，无指针上路。以两仓相同的 wire.h、生成的 pair209.h、manifest.json 和 golden.txt 为准。旧 FILE 命令及 BOOT 保留，新命令占用 96～107。旧端返回的 BOOT 不含本轮扩展时，主机在发 DATA 前退出。新从端完成 BOOT 后不进入 sl_file_receive。两端身份在启动采集时还要核对 build、plan 和 v。

Mode 3，主机 ATS，READY 为令牌，每次消费后等下一次授权。BOOT 三个单槽，前两次检查扩展（24 处 pair、28 处 209、32 处前八字节的 CRC16），第三次校验 ACK。CAP 要求 pair、版本、480、10 和 0x02090007 全部匹配，返回 9600 信用。run 取 ATS TRNG 非零奇数，g=(run XOR (0x9e3779b9 × case_id)) OR 0x80000000，按 32 位截断。用例限定 1～65，单连接独占，按表递增。启动 generation 是 UMA 启动 tick 标记，重复冷启可能相同，必须结合 run 使用。

## 字段

| 物理帧偏移 | 含义 |
|---|---|
| 0～3 | 0xac 主或 0xca 从、SFILE 1、命令、0 |
| 4、8、12、14 | g u32、请求序号或数据绝对字节偏移 u32、用例号 u16、有效长度 u16 ≤480 |
| 16～495 | 有效载荷，未使用尾部不计入长度、摘要或交付 |
| 496～509 | DATA 的 FILE10 cookie、批起点+1、10、槽 0～9、前 10 B 的 CRC16、两个 0。PAIR 使用 504 处见证字 0xa35ce719 |
| 510～511 | CRC16 CCITT 初值 0xffff，覆盖从 0 开始的 16+len 字节 |

Request 60 B，以下顺序每项 u32。pair/version/run/gen/id/seq/op/ack/off/len/win/remote/ip/port/code。ack 是已交付下行前缀。win 取 1 或 2，remote 为 0 时地址端口均为 0。远端只接受一次性 IPv4 数值和 1024～65535 端口，地址数值和端口在调用 Socket 时转为网络序。禁用域名解析，无 DNS 回调。code 用于能力、跳过、放行、结束状态。

Answer 464 B，依次是 pair/version/run/gen/id/seq/op/taken/sent/verified/credit/rx/rxn/ready/done/bits/crc/upmax/downmax/hits/stalls/reverse/stamp/remote/available 各 u32，error i32，再跟 360 B 下行页。rxn 为有效字节数。taken 是接管，sent 是消费者或 Socket 接受，verified 是收到完整校验回执并确认 EOF 后的进度。下行在 ack 前留在 4096 B 环。offset 不回绕，先核对剩余长度再推进，单例最大 3418027 B。时间差按本端无符号减法，ATS 32 MHz 单例上限 120 s 小于一次回绕，UMA 5 ms，累计按字段用 64 位或在单例范围内用 32 位。

| 命令 | 操作 |
|---|---|
| 96 CAP，97 OPEN，98 POLL | 配对、分配连接、查询或放行，带 RX_ACK |
| 99 ARM，100 CANCEL，101 CLOSE | 预约上行并送批、撤销、等待双任务关闭后释放 |
| 102 END，103 IDLE | 结束对账，103 保留，IDLE 通过串口发布 |
| 104 FETCH，105 DATA，106 REPLY，107 TOKEN | 读最近应答、480 B 数据、状态、核对 PAIR_ID XOR seq XOR g |

## 时序与所有权

~~~text
ATS                     UMA SSP2              client              peer
BOOT → CAP → OPEN   →   独占并分配      →     nonblock connect →  127.0.0.1
POLL + GO           →   发布工作        →     双向泵             校验头
ARM ×2 @4 MHz       →   布置十槽环
10 DATA @8 MHz      →   guard/CRC/位图        (可再来一批)
FETCH ×2 @4 MHz     ←   发布 taken      →     send 正数推进   →  核验并回执
POLL + RX_ACK       ↔   读下行页        ←     recv/EOF        ←  独立下行
CLOSE → END         ↔   释放并汇总            两任务回待命
~~~

~~~text
坏 CRC → -31 → 原缓冲补传，至多三轮，不延长期限
丢应答 → FETCH 重读缓存，不重做 ARM
重复数据 → 核对最近的 off/len/CRC32 → 相同仅回 ACK，冲突 -32
旧 g → -33，信用不足或越界 → 拒绝，硬件不明 → 停机隔离
暂停读 → send 受阻 → 环满 → 信用 0 → POLL → 恢复或 CANCEL → CLOSE
下行满 → 停 recv → 远端受阻 → ATS 放行后按偏移恢复
~~~

每次 PAIR 两槽相同，FETCH 只读第二槽。整组 10 或 20 槽均核验才发布，失败批次不公开。最近控制应答可重放，原 ARM 相同序号拒绝，改用 FETCH。重发正文沿用原密文。生产者与消费者以单调计数和 dmb 交接。控制服务点最迟在一次窗口之后，传输错误立即退出，进度 15 s、READY 1.5 s、连接约 12 s、全套 1200 s。停读第一档 1.5 s，未命中延至 3 s，下行 1.8 或 3.2 s。板端每 5 ms 按目标 Mbps ×625 B 增补令牌，最多两 tick，按实际 recv 扣减。PC 使用累计到期时间，单次最多 16 KiB。active 为服务窗口墙钟 tick，包含抢占，不能当纯 CPU 周期。

## TCP 对照与受控入口

V2.0.3 全长不限速沿用 12 B 头 (0x543450,g,3393986)，回执 (0x413450,g,3393986)。每 48000 B 从 0 重新递增取低八位，最后 33986 B。独立组在 UMA 生成并循环使用 48000 B，ATS 仅控制。转发组在 ATS 生成同一内容。接收端逐字节及 SHA-256 校验，摘要 51f6946aa0e3fbee3ccc02956395732ec439a42b989d7775039d3eb270bd9869。旧回执不传摘要和时间，必须另取接收端记录。其他用例头为 (0x393250,g,up,down,id,pair,rate,fault)，回执为 (0x413450,g,up,CRC32,接收耗时tick,pair)。下行在回执前，分片和短写只按实际字节推进。TLS 仅在 ATS 内受信握手后输出记录，接收侧比 CRC32，不做跨板解密。

默认只跑本地。未来经批准后，在授权接收端用 python receiver.py --approved-listener --bind <授权接口IPv4> --port <端口> --out <新文件.jsonl>，限制防火墙和来源。台架用 L25.cmd --approved-ipv4 <已批准的可达IPv4> --port <端口> --approve-bytes 10669126。单次追加探针、独立、转发、6 Mbps、反向、暂停，正文上行 10602822 B，下行 66304 B，另有头、回执、TCP/IP 与可能的重传流量。无自动重连。两端时钟不相减。使用 python compare.py <本次日志目录> <接收端.jsonl> 对账生成 comparison/remote.csv。未批准不启动监听或该模式。
