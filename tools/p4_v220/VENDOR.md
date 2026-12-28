# V2.0.20 L40 W52 保留用户配置包

L40 实烧的 W52 文件 SHA-256 为 `b5043ecf7651fba99c934d9912d6316c84c4ab3138729382ac9fab669237003b`，启动版本为 `1.00_2612282347`。以下命令在仓库根目录的 Windows PowerShell 运行，全程离线。脚本使用本机 Actions Config Tool 1.32.01 的工具与 32 位 Python 运行库、当前 SDK 的 maker.exe 与 build_atf_image.py，以及 `.local/v220/final/w52/_firmware` 的原始制包输出。

## 核验实烧归档

```powershell
$l40 = 'artifacts/board_test/V2/P4_V2_0/V2.0.20/L40'
$name = 'P4_V2_0_V2.0.20_L40_DIAG_ATS3085E_W52_KEEP_NOR_KEEP_NVRAM.fw'
python -B tools/p4_v220/vendor_package.py --verify --archived "$l40/$name"
```

`--archived` 强制检查实际交付 SHA。随后校验母包 SHA、ATF 目录和 CRC，用厂商 `Production.Preprocess` 离线展开母包与候选包的 `PRODUCT_CONFIG`。这个检查使用内存端口，只解析生产脚本。板端安装回执另由 `board_vendor.py` 内的 `installation` 核对。

## 离线复包

```powershell
$rebuilt = '.local/v220/W52_L40_rebuilt.fw'
python -B tools/p4_v220/vendor_package.py $rebuilt
python -B tools/p4_v220/vendor_package.py --verify $rebuilt
```

输出文件名须空闲。工具校验母包 SHA-256 `b175a1a723467dcd1b1ab9ff9e11b661c053487445e238014b39d10531ddf6fc`、配套 firmware.xml、118 个 bin_orig 文件的合集摘要，以及两个制包程序的 SHA。它复制归档输入，在临时目录按 config_factory.xml 定位 `Factory_Settings`，将期望值从 `00 01 00` 改为 `01 01 00`。厂商 MakeUsrCfg-v20.exe 以原始 defcfg.bin 与期望值生成 21 字节的 usrcfg.bin，仅覆盖 `(cfg_id=3, offset=0)=1`。原始 defcfg.bin 作为制包输入保留。maker.exe 以 `fw_maker.cfg -mf` 生成内层 upgrade.fw，SDK 按原母包成员顺序重建外层 ATF。

## 验收范围

母包的八个外层同级成员逐字节一致。厂商展开的擦写计划移除了用户区 `0x1ee000+0x2000` 的擦除操作。九个实际写入载荷的 SHA 与 L40 实装基线一致，含位于 `0x24000` 的完整 APP、位于 `0x1db000` 的完整 SDFS 和取自外层 ATF 的字体。SDFS 共九项资源，仅 usrcfg.bin 有差异。检查还核对工厂保留开关、整盘擦除开关和完整生产命令顺序。

使用相同归档输入独立复包两次，整个 ATF 的 SHA 有差异；两次的生产命令与载荷核验均通过。厂商封装中的可变字节未归一化。复包得到的实际 SHA 随输出打印；复核历史烧录文件时使用上面的 `--archived` 命令。
