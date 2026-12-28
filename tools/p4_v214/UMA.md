# P4_V2_0 · V2.0.14 · L30 · UMA 接口定稿

仅由 UMA 负责人在其当前工程同步前三个文件到 tools/p4_v214/，按字节复制。后两项沿用 UMA tools/p4_v212/ 原件。ATS 执行 py -3.9 -B tools/p4_v214/pair.py 核对。v214 plan=1 共 32 项，pair 923fa0b9，U c32dc7046614 是接口号，整包另按实际哈希绑定。

```
24a10c6d72e1f61dd3f85ab342fb6d8e88e652ac5d6c94864049daa68c610f36  wire.h
b357bc1a47c110716a150e4aff8b88ee621d957cfc0ffef3c47e1f8f9012fbb8  slave214.inc
1648fe5e489e1f421b9095d78ea9c411792b3e02c888a9e463b790aaed60bcb9  pair214.h
a13a6a91c30738a51e8963abb117b0323996b115dc6c6056aecaf8f37f8ef20f  stream212.c
248d12cb839122f8bb98da80e354ed0066f54e0d6499cb9c40ceec71e6f24290  stream212.h
```

1. 参照 L27 release.py bench、pack、daily，在 makefile.mk 独立增加 P4_V214=1，互斥所有旧诊断含 212 与业务，要求 EXTERNAL_BUILD_ROOT。沿用 L27 packed/BOOT、ss209、8192 栈和所有 DMA 保护。仅本档 app_main/Makefile 加编 tools/p4_v212/stream212.c，不开 P4_V212、不编 v7_stream212 或网络适配。
2. app_main.c、demo_spi.c、spi_link_dma_circular.h 扩展 L27 公用正负条件，四个 211 专属分支前插入 214，分别包含 pair214.h、slave214.inc、调用 bench214(ss209) 及故障清理 drop214()。禁坏块载荷打印。保持原 BOOT 回填与故障停稳。若共享件有问题请先反馈。
3. mode 10，ARM 最多 4200 B，十槽打满含零尾，V212 push、短收发泵、peek 每页 360 B，ACK 上页末端后才推进。FETCH 只重放。CLOSE 全部对账并释放。单项 210 s，项间无命令 20 s，流闲 15 s。内存回送，无 TCP。
4. 请交付 .local/t214/u1/ 下 app.elf、map、BIN、APP_ONLY zip（Group 0 白名单、仅 Group 7 app）及核验、配置、命令、源码哈希、nm、栈、回归日志，回报路径及 SHA-256。勿操作设备、进程检查或网络。仅台架人员在 ATS 完整验收后于 ATS 根目录用 py -3.9 -B tools/p4_v214/bench.py --offline 再 --install-run，COM4 由入口唯一发 app p4echobench all，COM6 只录。此文不放行。
