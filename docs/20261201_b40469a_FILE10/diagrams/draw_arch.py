# -*- coding: utf-8 -*-
"""生成电子书整机架构图与流控时序图（PNG）。用法：py draw_arch.py"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib.font_manager import FontProperties
import os

FP_PATH = r"C:\Windows\Fonts\msyh.ttc"
FP = FontProperties(fname=FP_PATH)
FPB = FontProperties(fname=FP_PATH, weight="bold")

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "arch_20261130")
os.makedirs(OUT_DIR, exist_ok=True)

C_MCU = "#e9f1fb"; C_MCU_IN = "#d3e3f8"; C_PERI = "#f4f5f7"; C_MOD = "#fdf1e4"
C_MOD_IN = "#ffe8cf"; C_CLOUD = "#eef7ee"; C_APP = "#f8eff6"; C_BUF = "#fff7d1"


def canvas(w=16, h=10, dpi=170, ylim=(0.6, 9.95)):
    fig, ax = plt.subplots(figsize=(w, h), dpi=dpi)
    ax.set_xlim(0, 16); ax.set_ylim(*ylim); ax.axis("off")
    return fig, ax


def box(ax, x, y, w, h, text, fc="#ffffff", ec="#5a6270", fs=9.5, bold=False, lw=1.1, ls="solid", zorder=2):
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0.02,rounding_size=0.09",
                                fc=fc, ec=ec, lw=lw, ls=ls, zorder=zorder))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", zorder=zorder + 1,
            fontproperties=(FPB if bold else FP), fontsize=fs, color="#141a20", linespacing=1.45)


def zone(ax, x, y, w, h, title, fc, ec):
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0.02,rounding_size=0.13",
                                fc=fc, ec=ec, lw=1.6, zorder=1))
    ax.text(x + w / 2, y + h - 0.28, title, ha="center", va="center",
            fontproperties=FPB, fontsize=11, color="#22303c", zorder=3)


def arrow(ax, p1, p2, text="", color="#22303c", ls="-", lw=1.4, rad=0.0, fs=8.4, tx=0, ty=0, style="-|>"):
    ax.add_patch(FancyArrowPatch(p1, p2, arrowstyle=style, mutation_scale=13,
                                 connectionstyle=f"arc3,rad={rad}",
                                 color=color, lw=lw, ls=ls, zorder=4))
    if text:
        ax.text((p1[0] + p2[0]) / 2 + tx, (p1[1] + p2[1]) / 2 + ty, text,
                ha="center", va="center", fontproperties=FP, fontsize=fs, color=color,
                bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.95), zorder=5)


# ==================== 图 1：整机架构 ====================
fig, ax = canvas()
ax.text(8, 9.65, "电子书整机架构（ATS3085E 主控 + UMA503 4G 模块）", ha="center", va="center",
        fontproperties=FPB, fontsize=17, color="#1f2d3d")

# ---- 外设列 ----
zone(ax, 0.15, 2.35, 2.80, 6.20, "外设层", C_PERI, "#98a2b0")
per = [("水墨屏\n三线 SPI", 7.45), ("存储\nTF / SPI Nand / EMMC", 6.59),
       ("音频采集\n2 模拟麦 + 1 震动低音麦", 5.73),
       ("交互\n按键 / 手势 Sensor / 充电", 4.87),
       ("NFC · 被动标签\n后期升级主动芯片", 4.01),
       ("DAC + 喇叭\nTTS 与音频播放", 3.15)]
for t, y in per:
    box(ax, 0.38, y, 2.34, 0.72, t, fc="white", fs=8.6)

# ---- 主控 ----
zone(ax, 3.20, 2.35, 3.95, 6.20, "ATS3085E 主控 · SPI 主机", C_MCU, "#4f83cc")
box(ax, 3.38, 7.45, 3.55, 0.65, "应用层\n阅读 · 语音交互 · AI 找书 · TTS", fc=C_MCU_IN, fs=8.8)
box(ax, 3.38, 6.55, 3.55, 0.65, "服务层\n文件系统 · 音频管线 · 电源 · 事件", fc=C_MCU_IN, fs=8.8)
box(ax, 3.38, 5.65, 3.55, 0.65, "驱动层\nSPI + DMA · EINK · MMC · I2S", fc=C_MCU_IN, fs=8.8)
arrow(ax, (5.15, 7.45), (5.15, 7.21), lw=1.0)
arrow(ax, (5.15, 6.55), (5.15, 6.31), lw=1.0)
box(ax, 3.38, 4.55, 1.67, 0.80, "上行 Buffer\n组 TLV · 记断点", fc=C_BUF, fs=8.3)
box(ax, 5.26, 4.55, 1.67, 0.80, "下行 Buffer\n解 TLV · 落卡", fc=C_BUF, fs=8.3)
arrow(ax, (4.21, 5.65), (4.21, 5.38), lw=1.0)
arrow(ax, (6.09, 5.38), (6.09, 5.65), lw=1.0)
ax.text(5.15, 4.30, "断点记录 · CRC 宏开关 · PSRAM 与 TTS 共用", ha="center", va="center",
        fontproperties=FP, fontsize=8.0, color="#5f6b78")
box(ax, 3.38, 3.15, 1.67, 0.66, "BT / BLE 射频", fc="#f0eaf6", fs=8.6, ec="#8e77a8")

# ---- 503 ----
zone(ax, 8.50, 4.35, 3.05, 4.20, "UMA503 4G 模块 · SPI 从机", C_MOD, "#c98a4b")
box(ax, 8.68, 4.55, 2.69, 0.75, "收发 Buffer\n约 2MB，必须流控兜底", fc=C_MOD_IN, fs=8.3)
box(ax, 8.68, 5.52, 2.69, 0.68, "协议栈\nHTTP / MQTT / WebSocket", fc=C_MOD_IN, fs=8.3)
box(ax, 8.68, 6.44, 2.69, 0.68, "网络管理\n信号强度 · 重连 · 断网续传", fc=C_MOD_IN, fs=8.3)
box(ax, 8.68, 7.36, 2.69, 0.70, "CAT1 空口\n上行 3~5 · 下行 6~12 Mbps", fc=C_MOD_IN, fs=8.3)
arrow(ax, (10.02, 5.52), (10.02, 5.30), lw=1.0)
arrow(ax, (10.02, 6.44), (10.02, 6.22), lw=1.0)
arrow(ax, (10.02, 7.36), (10.02, 7.14), lw=1.0)

# ---- 云与手机 ----
box(ax, 12.25, 7.30, 3.20, 1.05, "云端平台 / 大模型\n找书 · 问答 · TTS 下发", fc=C_CLOUD, fs=9.5, ec="#6a9e6a", lw=1.4)
box(ax, 12.25, 3.05, 3.20, 0.75, "手机 APP\n重庆团队维护 · BLE 连设备", fc=C_APP, fs=8.8, ec="#a06b95")

# ---- 跨域连线 ----
for y in (7.81, 6.95, 6.09, 5.23, 4.37, 3.51):
    ax.add_patch(FancyArrowPatch((2.88, y), (3.20, y), arrowstyle="-|>", mutation_scale=9,
                                 color="#7b8794", lw=1.0, zorder=3))
ax.text(1.55, 2.65, "全部外设挂在 3085E 一侧", ha="center", va="center",
        fontproperties=FP, fontsize=8.2, color="#5f6b78")

arrow(ax, (7.15, 5.20), (8.50, 5.20), "SPI 4 线 + 2 READY 上行", fs=8.2, ty=0.22)
arrow(ax, (8.50, 4.93), (7.15, 4.93), "TLV 下行载荷", fs=8.2, ty=-0.25, color="#8a4b2a")
arrow(ax, (8.50, 5.88), (7.15, 5.88), "RX_READY 收满叫停", fs=7.8, ty=0.21, color="#b03a3a", lw=1.2)
arrow(ax, (7.15, 6.20), (8.50, 6.20), "TX_READY 收满叫停", fs=7.8, ty=0.24, color="#3a5fb0", lw=1.2)

arrow(ax, (11.55, 7.65), (12.25, 7.65), "CAT1", fs=8.2, ty=0.22)
ax.add_patch(FancyArrowPatch((5.05, 3.48), (12.25, 3.40), arrowstyle="-|>", mutation_scale=12,
                             connectionstyle="arc3,rad=-0.03", color="#8e77a8", lw=1.2, ls=(0, (5, 3)), zorder=4))
ax.text(8.65, 3.68, "BT / BLE 直连手机 APP（旁路，不经 503）", ha="center", va="bottom",
        fontproperties=FP, fontsize=8.3, color="#6d558a")

ax.text(8, 1.55, "3085E 与 503 之间共 6 根线：SCK/MOSI/MISO/CS + 2 根 READY；电平约定「低=可发，高=暂停」，上电默认不可发。",
        ha="center", va="center", fontproperties=FP, fontsize=9.0, color="#4a5560")
ax.text(8, 1.20, "3085E 只收发 16 进制纯载荷；网络协议全部由 503 封装与剥离，换云平台只改 503 固件。",
        ha="center", va="center", fontproperties=FP, fontsize=9.0, color="#4a5560")

plt.subplots_adjust(left=0.01, right=0.99, top=0.99, bottom=0.01)
fig.savefig(os.path.join(OUT_DIR, "整机架构.png"), dpi=170, facecolor="white")
plt.close(fig)

# ==================== 图 2：流控时序 ====================
fig, ax = canvas(w=14.5, h=9.8, dpi=170, ylim=(0.4, 9.75))
ax.text(7.25, 9.35, "SPI 六线双向流控与时序（上行 + 下行）", ha="center", va="center",
        fontproperties=FPB, fontsize=17, color="#1f2d3d")

X = {"M": 2.45, "S": 7.10, "C": 11.90}
NAME = {"M": "ATS3085E 主控\nSPI 主机", "S": "UMA503 模块\nSPI 从机", "C": "云端\nHTTP / MQTT"}
for k, x in X.items():
    ax.add_patch(FancyBboxPatch((x - 1.10, 8.45), 2.20, 0.66,
                                boxstyle="round,pad=0.02,rounding_size=0.09",
                                fc="#dce8f7" if k != "C" else "#e3f2e3",
                                ec="#5b7fa6" if k != "C" else "#6a9e6a", lw=1.2, zorder=2))
    ax.text(x, 8.78, NAME[k], ha="center", va="center", fontproperties=FPB, fontsize=9.8, zorder=3)
    ax.plot([x, x], [0.85, 8.45], color="#bcc7d3", lw=1.0, ls=(0, (4, 3)), zorder=1)


def msg(fr, to, y, text, color="#22303c", ls="-", rad=0.0, fs=8.6):
    x1, x2 = X[fr], X[to]
    ax.add_patch(FancyArrowPatch((x1, y), (x2, y), arrowstyle="-|>", mutation_scale=13,
                                 connectionstyle=f"arc3,rad={rad}", color=color, lw=1.5, ls=ls, zorder=4))
    ax.text(min(x1, x2) + 0.06, y + 0.12, text, ha="left", va="bottom",
            fontproperties=FP, fontsize=fs, color=color, zorder=5,
            bbox=dict(boxstyle="round,pad=0.14", fc="white", ec="none", alpha=0.95))


def note(x, y, text, w=2.7, fc="#fff8e1", ec="#d9b56b", fs=8.2):
    ax.add_patch(FancyBboxPatch((x - w / 2, y - 0.26), w, 0.52,
                                boxstyle="round,pad=0.02,rounding_size=0.07", fc=fc, ec=ec, lw=1.0, zorder=3))
    ax.text(x, y, text, ha="center", va="center", fontproperties=FP, fontsize=fs, zorder=4, linespacing=1.4)


def band(y1, y2, text):
    ax.add_patch(FancyBboxPatch((0.35, y1), 13.35, y2 - y1,
                                boxstyle="round,pad=0.02,rounding_size=0.09",
                                fc="#f7f9fc", ec="#dbe3ec", lw=1.0, zorder=0))
    ax.text(0.55, y2 - 0.20, text, ha="left", va="center", fontproperties=FPB, fontsize=9.6, color="#43617f")


band(4.55, 8.20, "上行：设备 → 云端")
msg("M", "S", 7.60, "① SPI 连续送 TLV 帧（DMA 搬运）")
msg("S", "M", 6.95, "② RX_READY 拉高：接收 Buffer 到水位", color="#b03a3a")
note(4.55, 6.50, "3085E 暂停 DMA，记录断点", w=2.9)
msg("S", "M", 5.90, "③ 503 封协议发云，Buffer 腾空后 READY 拉低", color="#b03a3a")
msg("M", "S", 5.20, "④ 从断点继续送帧")
msg("S", "C", 7.60, "HTTP PUT 分片，100 帧一组", ls=":", fs=8.2)
msg("S", "C", 7.25, "count 查询是否传完", ls=":", fs=8.2)
note(11.90, 6.35, "断网重连：重跑 init\n问已传位置，从断点续传", w=2.9)

band(0.95, 4.35, "下行：云端 → 设备")
msg("C", "S", 3.95, "⑤ 业务载荷：文本 / 音频 / 属性应答", ls=":", fs=8.2)
msg("S", "M", 3.35, "⑥ 剥掉协议头，只透传 TLV")
msg("M", "S", 2.75, "⑦ TX_READY 拉高：MCU 接收 Buffer 满", color="#3a5fb0")
note(4.55, 2.30, "503 暂存，不下发", w=2.4)
msg("M", "S", 1.80, "⑧ TX_READY 拉低，Buffer 腾空")
msg("S", "M", 1.20, "⑨ 继续下发")

ax.text(7.25, 0.60, "两类下发：实时问答 RAM → TTS → DAC；听书先落卡，待 RAM 空闲再转音频",
        ha="center", va="center", fontproperties=FP, fontsize=8.8, color="#4a5560")

plt.subplots_adjust(left=0.01, right=0.99, top=0.99, bottom=0.01)
fig.savefig(os.path.join(OUT_DIR, "流控时序.png"), dpi=170, facecolor="white")
plt.close(fig)

print("done")


