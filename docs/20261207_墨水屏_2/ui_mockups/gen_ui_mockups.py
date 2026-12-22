# -*- coding: utf-8 -*-
"""
生成 ATS3085E 墨水屏阅读器 UI 视觉稿（540x800, 1bpp）
输出：与本脚本同目录的 PNG，文件名 ui-XX-*.png
说明：所有尺寸即真实屏像素，可直接作为固件绘制参考；只用纯黑纯白，灰块用 25% 网点抖动模拟。
"""
import os
from PIL import Image, ImageDraw, ImageFont

W, H = 540, 800
BLACK, WHITE = 0, 255
OUT = os.path.dirname(os.path.abspath(__file__))

FONT_BOLD = "C:/Windows/Fonts/simhei.ttf"
FONT_REG = "C:/Windows/Fonts/msyh.ttc"

_FC = {}


def F(size, bold=True):
    key = (size, bold)
    if key not in _FC:
        _FC[key] = ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size)
    return _FC[key]


def canvas():
    img = Image.new("L", (W, H), WHITE)
    return img, ImageDraw.Draw(img)


def save(img, name):
    """先二值化再存，避免抗锯齿边缘被抖动成毛边"""
    p = os.path.join(OUT, name)
    img.point(lambda v: 0 if v < 150 else 255).convert("1", dither=Image.NONE).save(p)
    print("saved", p)


def hline(d, y, x0=0, x1=W - 1, w=1, c=BLACK):
    d.rectangle([x0, y, x1, y + w - 1], fill=c)


def vline(d, x, y0, y1, w=1, c=BLACK):
    d.rectangle([x, y0, x + w - 1, y1], fill=c)


def box(d, x0, y0, x1, y1, w=1, c=BLACK):
    for i in range(w):
        d.rectangle([x0 + i, y0 + i, x1 - i, y1 - i], outline=c)


def dither(d, x0, y0, x1, y1, step=2, mode=0):
    """25% / 12.5% / 50% 网点填充。mode 0=25%, 1=12.5%, 2=50%"""
    for y in range(y0, y1):
        for x in range(x0, x1):
            if mode == 0:
                on = (x % 2 == 0 and y % 2 == 0)
            elif mode == 1:
                on = (x % 2 == 0 and y % 4 == 0)
            else:
                on = ((x + y) % 2 == 0)
            if on:
                d.point((x, y), fill=BLACK)


def txt(d, xy, s, size=18, bold=False, anchor="la", fill=BLACK):
    d.text(xy, s, font=F(size, bold), fill=fill, anchor=anchor)


def tw(s, size=18, bold=False):
    return F(size, bold).getlength(s)


FORBID_HEAD = "，。、；：？！）〕〉》」』】’”·…,.;:?!)]}"
FORBID_TAIL = "（〔〈《「『【‘“([{"


def layout_para(s, size, maxw, indent=0):
    """CJK 段落排版：逐字折行 + 行首/行尾禁则，返回行列表"""
    f = F(size, False)
    safe = maxw - size  # 留一个字宽给禁则回推
    lines, cur, first = [], "", True
    for ch in s:
        avail = safe - (indent if first else 0)
        if f.getlength(cur + ch) <= avail:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
            first = False
    if cur:
        lines.append(cur)
    for i in range(1, len(lines)):
        g = 0
        while lines[i] and lines[i][0] in FORBID_HEAD and len(lines[i - 1]) > 2 and g < 3:
            lines[i] = lines[i - 1][-1] + lines[i]
            lines[i - 1] = lines[i - 1][:-1]
            g += 1
    for i in range(len(lines) - 1):
        g = 0
        while lines[i] and lines[i][-1] in FORBID_TAIL and len(lines[i]) > 2 and g < 3:
            lines[i + 1] = lines[i][-1] + lines[i + 1]
            lines[i] = lines[i][:-1]
            g += 1
    return lines


def wrap(s, size, maxw, bold=False):
    return layout_para(s, size, maxw)


def battery(d, x, y, pct=0.8, w=30, h=14):
    box(d, x, y, x + w, y + h)
    d.rectangle([x + w + 1, y + h // 3, x + w + 3, y + h - h // 3], fill=BLACK)
    fillw = int((w - 4) * pct)
    if fillw > 0:
        d.rectangle([x + 2, y + 2, x + 1 + fillw, y + h - 2], fill=BLACK)


def statusbar(d, title, time_s="12:27", pct=0.84, y=0, h=40):
    """顶栏：左标题，右电量+时间"""
    txt(d, (22, y + h // 2), title, 18, False, "lm")
    txt(d, (W - 22, y + h // 2), time_s, 15, False, "rm")
    battery(d, W - 22 - tw(time_s, 15) - 40, y + h // 2 - 7, pct)
    hline(d, y + h - 1)


def hint(d, s, y=None):
    """底栏键位提示（单键设备必须显式告知）"""
    y = H - 34 if y is None else y
    hline(d, y)
    txt(d, (W // 2, y + 17), s, 15, False, "mm")


def bottom_meta(d, left, mid, right, y=H - 58):
    hline(d, y)
    txt(d, (22, y + 20), left, 15, False, "lm")
    txt(d, (W // 2, y + 20), mid, 15, False, "mm")
    txt(d, (W - 22, y + 20), right, 15, False, "rm")


# ---------------- 通用阅读页 ----------------
NOVEL = [
    ("镇上最后一家图书馆开在旧渡口，借书柜下面就是海。每逢涨潮，馆员林照都要把一楼的书搬到楼梯上，等水退了再一本本摆回去。", True),
    ("那天下午，雨比潮水先到了。一位穿灰雨衣的客人推门进来，把一本没有书名的薄册放在柜台上。", True),
    ("“还书吗？”林照问。", True),
    ("“明天才借。”客人把湿透的袖口拧了拧，“今天先送过来，免得你明天找不到。”", True),
    ("林照抬头想认清他的脸，门铃已经响了第二遍。柜台上只剩薄册和一道细细的水痕，水痕朝门外延伸，像一条画错方向的河。", True),
    ("薄册的封皮是靛蓝色的，摸起来像晒过的帆布。林照翻到第一页，纸上没有一个字。她把纸斜向窗户，雨光照出了几道压痕，是一行字留下的背影。", True),
]


def draw_reader(d, chapter="第01节　雨里送来的书", paras=None, page=12, total=214, pct="6%",
                size=24, dim=False):
    paras = paras or NOVEL
    statusbar(d, chapter, pct=0.84)
    body_top, body_bot = 58, 730
    lh = int(size * 1.5)
    margin = 28
    maxw = W - margin * 2
    f = F(size, False)
    y = body_top
    for p, indent in paras:
        ind = size * 2 if indent else 0
        for i, line in enumerate(layout_para(p, size, maxw, ind)):
            if y + lh > body_bot:
                break
            x = margin + (ind if i == 0 else 0)
            d.text((x, y), line, font=f, fill=BLACK)
            y += lh
        y += 6
        if y + lh > body_bot:
            break
    bottom_meta(d, "12/214", chapter.split("　")[0], pct, y=body_bot + 6)
    if dim:
        dither(d, 0, 40, W, H - 34, mode=1)


# ---------------- UI-01 启动 ----------------
def ui01_boot():
    img, d = canvas()
    # 波浪 logo
    cy = 300
    for k in range(3):
        bx = 170 + k * 0
        d.arc([190, cy - 26 + k * 18, 350, cy + 26 + k * 18], 200, 340, fill=BLACK, width=4)
    txt(d, (W // 2, 420), "潮汐阅读器", 34, True, "mm")
    txt(d, (W // 2, 458), "TIDE  E-INK  READER", 14, False, "mm")
    box(d, 90, 560, W - 90, 572)
    d.rectangle([92, 562, 92 + 120, 570], fill=BLACK)
    txt(d, (W // 2, 596), "正在挂载存储…", 16, False, "mm")
    txt(d, (W // 2, H - 46), "ATS3085E · V1.0", 13, False, "mm")
    save(img, "ui-01-boot.png")


# ---------------- UI-02 书架 ----------------
def ui02_shelf():
    img, d = canvas()
    statusbar(d, "书架", pct=0.84)
    # 顶部一行：继续阅读
    y0 = 56
    txt(d, (22, y0), "继续阅读", 16, True, "la")
    hline(d, y0 + 26)
    y1 = y0 + 34
    box(d, 22, y1, W - 22, y1 + 96)
    dither(d, 24, y1 + 2, 108, y1 + 94, mode=0)
    txt(d, (122, y1 + 18), "潮汐图书馆", 22, True, "la")
    txt(d, (122, y1 + 52), "第12页 / 共214页 · 6%", 15, False, "la")
    txt(d, (W - 34, y1 + 48), "继续 ›", 16, False, "rm")

    # 书库网格
    gy = y1 + 118
    txt(d, (22, gy), "我的书库（3）", 16, True, "la")
    txt(d, (W - 22, gy), "按最近阅读", 14, False, "ra")
    hline(d, gy + 26)

    books = [("潮汐图书馆", "TXT · 214页", "6%"), ("海雾纪年", "TXT · 88页", "0%"), ("夜航船", "EPUB · 214页", "100%")]
    cw, ch, gap = 158, 208, 20
    gx0, gy0 = 22, gy + 40
    for i, (name, meta, prog) in enumerate(books):
        x = gx0 + i * (cw + gap)
        box(d, x, gy0, x + cw - 1, gy0 + ch - 1, w=2)
        # 书脊网点（1bpp 下唯一能表达的"花色"）
        dither(d, x + 4, gy0 + 4, x + 16, gy0 + ch - 5, mode=0)
        # 封面内容：细边框 + 书名（文字封面，替代彩色原图）
        box(d, x + 26, gy0 + 54, x + cw - 12, gy0 + ch - 40, w=1)
        lines = layout_para(name, 19, cw - 56)
        ty = gy0 + 84
        for ln in lines[:4]:
            txt(d, (x + 26 + (cw - 38) // 2, ty), ln, 19, True, "ma")
            ty += 26
        # 右上进度角标
        txt(d, (x + cw - 8, gy0 + 6), prog, 13, True, "ra")
        # 书名 + 元信息
        txt(d, (x + 2, gy0 + ch + 10), name, 17, True, "la")
        txt(d, (x + 2, gy0 + ch + 34), meta, 13, False, "la")
    bottom_meta(d, "1/2", "3 本 · 剩余 984 KB", "12:27", y=H - 92)
    hint(d, "短按 移动   长按 打开/操作")
    save(img, "ui-02-shelf.png")


# ---------------- UI-03 书卡操作 ----------------
def ui03_book_action():
    img, d = canvas()
    ui02_shelf_body = None
    statusbar(d, "书架 · 海雾纪年")
    dither(d, 0, 40, W, H - 34, mode=1)
    d.rectangle([60, 240, W - 60, 600], fill=WHITE)
    box(d, 60, 240, W - 60, 600, w=2)
    hline(d, 292)
    txt(d, (W // 2, 268), "海雾纪年", 22, True, "mm")
    items = ["打开阅读", "设为置顶", "查看属性", "删除本书"]
    y = 312
    for i, it in enumerate(items):
        if i == 0:
            d.rectangle([62, y - 4, W - 63, y + 44], fill=BLACK)
            txt(d, (W // 2, y + 20), it, 20, True, "mm", WHITE)
        else:
            txt(d, (W // 2, y + 20), it, 20, False, "mm")
        y += 60
    hline(d, 552, 70, W - 71)
    txt(d, (W // 2, 574), "删除需长按 3 秒确认，不可恢复", 13, False, "mm")
    hint(d, "短按 移动   长按 执行   返回键 取消")
    save(img, "ui-03-book-action.png")


# ---------------- UI-04 空书架 ----------------
def ui04_empty():
    img, d = canvas()
    statusbar(d, "书架")
    box(d, 190, 250, 350, 360, w=2)
    hline(d, 300, 200, 340, 2)
    txt(d, (W // 2, 420), "书架还是空的", 26, True, "mm")
    txt(d, (W // 2, 466), "用 USB 连接电脑，把 .txt / .epub", 16, False, "mm")
    txt(d, (W // 2, 492), "拷到 UDISK 分区即可", 16, False, "mm")
    box(d, 150, 540, W - 150, 588)
    txt(d, (W // 2, 564), "查看导入说明", 18, False, "mm")
    hint(d, "短按 刷新书架   长按 进入设置")
    save(img, "ui-04-empty.png")


# ---------------- UI-05 正文 ----------------
def ui05_read():
    img, d = canvas()
    draw_reader(d)
    hint(d, "短按 下一页   长按 打开菜单")
    save(img, "ui-05-read.png")


# ---------------- UI-06 阅读菜单 ----------------
def ui06_menu():
    img, d = canvas()
    draw_reader(d, dim=True)
    py0 = 424
    d.rectangle([0, py0, W - 1, H - 34], fill=WHITE)
    box(d, 0, py0, W - 1, H - 34, w=2)
    txt(d, (22, py0 + 20), "阅读菜单", 18, True, "lm")
    txt(d, (W - 22, py0 + 20), "第 1/2 屏", 14, False, "rm")
    hline(d, py0 + 42)
    items = [("上一页", "‹"), ("目录", "12 章"), ("字号", "24px"), ("书签", "3 条"),
             ("跳转", ""), ("关于本书", ""), ("返回书架", "")]
    y = py0 + 54
    for i, (name, meta) in enumerate(items):
        if i == 1:
            d.rectangle([4, y - 2, W - 5, y + 38], fill=BLACK)
            txt(d, (28, y + 18), name, 20, True, "lm", WHITE)
            txt(d, (W - 28, y + 18), meta, 15, False, "rm", WHITE)
        else:
            txt(d, (28, y + 18), name, 20, False, "lm")
            txt(d, (W - 28, y + 18), meta, 15, False, "rm")
        y += 40
    hint(d, "短按 移动   长按 执行")
    save(img, "ui-06-menu.png")


# ---------------- UI-07 目录 ----------------
def ui07_toc():
    img, d = canvas()
    statusbar(d, "目录")
    txt(d, (22, 54), "潮汐图书馆 · 共 12 章", 15, False, "la")
    hline(d, 78)
    chapters = ["第01节　雨里送来的书", "第02节　空白的一页", "第03节　会走路的猫",
                "第04节　潮水退去的钟", "第05节　借书人的名字", "第06节　第二本薄册",
                "第07节　灯塔下的座位", "第08节　停摆的四点"]
    y = 92
    for i, c in enumerate(chapters):
        if i == 1:
            d.rectangle([8, y - 4, W - 9, y + 40], fill=BLACK)
            txt(d, (26, y + 18), c, 18, True, "lm", WHITE)
            txt(d, (W - 26, y + 18), "p.22", 14, False, "rm", WHITE)
        else:
            txt(d, (26, y + 18), c, 18, False, "lm")
            txt(d, (W - 26, y + 18), "p.%d" % (12 + i * 18), 14, False, "rm")
        y += 48
        if i < len(chapters) - 1:
            hline(d, y - 6, 26, W - 27, 1)
    bottom_meta(d, "2/12 · 第2章", "共 12 章", "6%", y=H - 62)
    hint(d, "短按 移动章节   长按 跳转")
    save(img, "ui-07-toc.png")


# ---------------- UI-08 页码宫格 ----------------
def ui08_pagegrid():
    img, d = canvas()
    statusbar(d, "跳页 · 页码宫格")
    txt(d, (22, 52), "第 1/24 组 · 每格 1 页", 14, False, "la")
    hline(d, 76)
    tw_, th_, gx, rowgap = 112, 166, 78, 34
    for r in range(3):
        for c in range(3):
            n = r * 3 + c + 1
            x = gx + c * (tw_ + 24)
            y = 100 + r * (th_ + rowgap)
            if n == 5:
                d.rectangle([x - 3, y - 3, x + tw_ + 2, y + th_ + 2], fill=BLACK)
            d.rectangle([x, y, x + tw_, y + th_], fill=WHITE)
            box(d, x, y, x + tw_, y + th_)
            # 页内缩略线条
            for k in range(9):
                ly = y + 12 + k * 16
                if ly > y + th_ - 14:
                    break
                w_ = tw_ - 20 - (8 if k in (0, 8) else 0)
                d.rectangle([x + 10 + (8 if k in (0, 8) else 0), ly, x + 10 + w_ - 1, ly + 4], fill=BLACK)
            txt(d, (x + tw_ // 2, y + th_ + 12), "p.%d" % (10 + n), 13, n == 5, "ma")
    bottom_meta(d, "‹ 上一组", "长按 跳到该页", "下一组 ›", y=H - 62)
    hint(d, "短按 移动   长按 跳到选中页")
    save(img, "ui-08-pagegrid.png")


# ---------------- UI-09 书签 ----------------
def ui09_bookmarks():
    img, d = canvas()
    statusbar(d, "书签")
    txt(d, (22, 52), "潮汐图书馆 · 3 条", 15, False, "la")
    hline(d, 76)
    marks = [("第02节　空白的一页", "p.22 · “别让钟停下。”", "12-10 09:41"),
             ("第04节　潮水退去的钟", "p.78 · “钟摆停在了半空。”", "12-09 22:16"),
             ("第07节　灯塔下的座位", "p.146 · “海面像一张纸。”", "12-08 21:05")]
    y = 92
    for i, (ch, ctx, tm) in enumerate(marks):
        if i == 0:
            d.rectangle([8, y - 4, W - 9, y + 84], outline=BLACK, width=2)
        txt(d, (26, y + 8), ch, 18, True, "la")
        txt(d, (26, y + 36), ctx, 15, False, "la")
        txt(d, (26, y + 62), tm, 13, False, "la")
        txt(d, (W - 26, y + 40), "›", 20, False, "rm")
        y += 96
        hline(d, y - 8, 26, W - 27)
    txt(d, (22, y + 16), "无选中时：长按 = 在当前页添加书签", 14, False, "la")
    bottom_meta(d, "3 条", "长按 跳转 / 再长按 删除", "", y=H - 62)
    hint(d, "短按 移动   长按 跳转")
    save(img, "ui-09-bookmarks.png")


# ---------------- UI-10 搜索 ----------------
def ui10_search():
    img, d = canvas()
    statusbar(d, "全文搜索")
    box(d, 22, 54, W - 22, 98, w=2)
    txt(d, (38, 76), "林照", 20, True, "lm")
    d.rectangle([92, 60, 94, 92], fill=BLACK)
    txt(d, (W - 38, 76), "12/433 字", 13, False, "rm")
    txt(d, (22, 112), "共 7 处匹配 · 已搜 100%", 14, False, "la")
    hline(d, 136)
    results = [("第01节", "…馆员林照都要把一楼的书搬到楼梯上…", "p.12"),
               ("第01节", "“还书吗？”林照问。", "p.13"),
               ("第02节", "林照翻到第一页，纸上没有一个字。", "p.20")]
    y = 148
    for i, (ch, ctx, pg) in enumerate(results):
        if i == 0:
            d.rectangle([8, y - 4, W - 9, y + 82], fill=BLACK)
            txt(d, (26, y + 12), ch, 16, True, "la", WHITE)
            txt(d, (W - 26, y + 12), pg, 14, False, "ra", WHITE)
            txt(d, (26, y + 44), ctx, 16, False, "la", WHITE)
        else:
            txt(d, (26, y + 12), ch, 16, True, "la")
            txt(d, (W - 26, y + 12), pg, 14, False, "ra")
            txt(d, (26, y + 44), ctx, 16, False, "la")
        y += 94
        hline(d, y - 10, 26, W - 27)
    bottom_meta(d, "1/7", "长按 跳到该处并高亮", "", y=H - 62)
    hint(d, "短按 下一个   长按 跳转   返回 退出")
    save(img, "ui-10-search.png")


# ---------------- UI-11 设置 ----------------
ICON = {
    "device": lambda d, x, y: (box(d, x + 6, y + 2, x + 24, y + 28, 2), hline(d, y + 24, x + 9, x + 21, 2)),
    "screen": lambda d, x, y: (box(d, x + 2, y + 4, x + 28, y + 24, 2), hline(d, y + 14, x + 4, x + 26, 1)),
    "book": lambda d, x, y: (box(d, x + 3, y + 4, x + 27, y + 26, 2), vline(d, x + 15, y + 5, y + 25)),
    "clock": lambda d, x, y: (d.ellipse([x + 2, y + 2, x + 28, y + 28], outline=BLACK, width=2),
                              vline(d, x + 15, y + 8, y + 16, 2), hline(d, y + 15, x + 15, x + 22, 2)),
    "power": lambda d, x, y: (d.arc([x + 3, y + 3, x + 27, y + 27], 300, 240, fill=BLACK, width=2),
                              vline(d, x + 14, y + 1, y + 13, 2)),
    "key": lambda d, x, y: (box(d, x + 2, y + 6, x + 28, y + 24, 2), hline(d, y + 15, x + 6, x + 24, 1)),
    "store": lambda d, x, y: (box(d, x + 3, y + 6, x + 27, y + 26, 2), hline(d, y + 6, x + 3, x + 27, 2)),
    "info": lambda d, x, y: (d.ellipse([x + 3, y + 3, x + 27, y + 27], outline=BLACK, width=2),
                             d.rectangle([x + 13, y + 12, x + 16, y + 21], fill=BLACK),
                             d.rectangle([x + 13, y + 7, x + 16, y + 9], fill=BLACK)),
    "bug": lambda d, x, y: (box(d, x + 4, y + 8, x + 26, y + 26, 2),
                            vline(d, x + 15, y + 4, y + 8, 2), hline(d, y + 17, x + 1, x + 5, 1),
                            hline(d, y + 17, x + 25, x + 29, 1)),
}


def setting_rows(d, rows, start_y=54, row_h=92, cursor=0):
    y = start_y
    for i, (ic, title, sub) in enumerate(rows):
        cx = 26
        if i == cursor:
            d.rectangle([6, y - 4, W - 7, y + row_h - 14], outline=BLACK, width=2)
        ICON[ic](d, cx, y + 16)
        txt(d, (78, y + 16), title, 20, True, "la")
        if sub:
            txt(d, (78, y + 46), sub, 14, False, "la")
        txt(d, (W - 26, y + 30), "›", 22, False, "rm")
        y += row_h
        hline(d, y - 12, 26, W - 27)
    return y


def ui11_settings():
    img, d = canvas()
    statusbar(d, "设置")
    rows = [("device", "设备信息", "版本 / 电量 / 存储 / 屏幕"),
            ("screen", "显示与刷新", "字号 · 行距 · 全刷周期 · 残影清理"),
            ("book", "阅读设置", "默认续读 · 页眉页脚 · 反色"),
            ("clock", "时间与日期", "RTC · 时区 · 状态栏时间"),
            ("power", "电源与休眠", "自动休眠 · 低电关机 · 屏保"),
            ("key", "按键设置", "短按语义 · 长按阈值"),
            ("store", "存储管理", "书籍 · 字库 · 剩余 · 格式化")]
    setting_rows(d, rows)
    bottom_meta(d, "1/2", "共 9 项", "", y=H - 62)
    hint(d, "短按 移动   长按 进入   返回 退出")
    save(img, "ui-11-settings.png")


# ---------------- UI-12 关于本书 ----------------
def ui12_about():
    img, d = canvas()
    draw_reader(d, page=12, dim=True)
    x0, y0, x1, y1 = 40, 120, W - 40, 640
    d.rectangle([x0, y0, x1, y1], fill=WHITE)
    box(d, x0, y0, x1, y1, w=2)
    d.rectangle([x0 + 2, y0 + 2, x1 - 2, y0 + 56], fill=BLACK)
    txt(d, (x0 + 20, y0 + 30), "关于本书", 20, True, "lm", WHITE)
    txt(d, (x1 - 20, y0 + 30), "长按关闭", 14, False, "rm", WHITE)
    # 小封面
    box(d, x0 + 20, y0 + 76, x0 + 110, y0 + 196)
    dither(d, x0 + 23, y0 + 79, x0 + 107, y0 + 193, mode=1)
    txt(d, (x0 + 130, y0 + 92), "潮汐图书馆", 24, True, "la")
    txt(d, (x0 + 130, y0 + 128), "佚名 · TXT · UTF-8", 15, False, "la")
    txt(d, (x0 + 130, y0 + 156), "12 章 · 214 页 · 54 KB", 15, False, "la")
    hline(d, y0 + 216, x0 + 20, x1 - 21)
    kv = [("阅读进度", "第 12 页 · 6%"), ("阅读时长", "2 小时 35 分钟"),
          ("书签", "3 条"), ("最近阅读", "12-10 09:41"), ("文件", "TIDE01.TXT")]
    y = y0 + 232
    for k, v in kv:
        txt(d, (x0 + 20, y), k, 17, False, "la")
        txt(d, (x1 - 20, y), v, 17, False, "ra")
        y += 34
        hline(d, y - 10, x0 + 20, x1 - 21, 1)
    txt(d, (x0 + 20, y + 6), "封面由书名首屏文字生成（1bpp），无彩色原图", 13, False, "la")
    hint(d, "短按 移动   长按 关闭")
    save(img, "ui-12-about.png")


# ---------------- UI-13 睡眠 ----------------
def ui13_sleep():
    img, d = canvas()
    txt(d, (W // 2, 90), "12:27", 44, True, "mm")
    txt(d, (W // 2, 132), "12月10日 星期四", 15, False, "mm")
    hline(d, 168, 90, W - 90)
    box(d, 130, 200, W - 130, 470, w=2)
    dither(d, 133, 203, W - 133, 250, mode=0)
    txt(d, (W // 2, 300), "已休眠", 36, True, "mm")
    txt(d, (W // 2, 356), "潮汐图书馆 · 第12页", 17, False, "mm")
    txt(d, (W // 2, 396), "长按 唤醒", 15, False, "mm")
    hline(d, 420, 160, W - 160)
    txt(d, (W // 2, 440), "进度已保存 · 屏控制器深睡", 13, False, "mm")
    txt(d, (W // 2, H - 120), "翻身或按键即唤醒，进度已保存", 14, False, "mm")
    txt(d, (W // 2, H - 70), "电量 84%  ·  休眠功耗 < 50µA", 13, False, "mm")
    save(img, "ui-13-sleep.png")


# ---------------- UI-14 错误页 ----------------
def ui14_error():
    img, d = canvas()
    statusbar(d, "出错了")
    box(d, 50, 240, W - 50, 540, w=3)
    d.rectangle([53, 243, W - 53, 300], fill=BLACK)
    txt(d, (W // 2, 272), "无法打开这本书", 22, True, "mm", WHITE)
    txt(d, (72, 326), "错误码  ERR-EPUB-03", 16, True, "la")
    lines = ["原因：EPUB 包内缺少 OPF 清单文件，", "或该文件已损坏。",
             "当前页面和阅读进度已保留，未做任何改动。"]
    y = 362
    for ln in lines:
        txt(d, (72, y), ln, 16, False, "la")
        y += 28
    box(d, 72, 456, W - 72, 508)
    txt(d, (W // 2, 482), "查看详细日志", 17, False, "mm")
    hint(d, "短按 返回原页   长按 回书架")
    save(img, "ui-14-error.png")


# ---------------- UI-15 设备信息 ----------------
def ui15_device():
    img, d = canvas()
    statusbar(d, "设备信息")
    kv = [("型号", "ZS3085E-EPD"), ("固件", "V1.0 (EPD10_V1_4)"),
          ("屏幕", "SE0390NQZ02 540×800 1bpp"), ("主控", "ATS3085E 192MHz · 无 PSRAM"),
          ("内存", "SRAM 911KB（余 912B）"), ("存储", "NOR 4.13MB（余 984KB）"),
          ("书籍", "3 本 · 302 页"), ("字库", "2 档 · 1.29MB"),
          ("电量", "84% · 3.92V"), ("累计刷新", "18,420 次 · 估算寿命 87%"),
          ("开机", "15.0s（目标 5s）"), ("序列号", "3085E-A7F3-0042")]
    y = 62
    for k, v in kv:
        txt(d, (26, y), k, 16, False, "la")
        txt(d, (W - 26, y), v, 16, True, "ra")
        y += 40
        hline(d, y - 12, 26, W - 27)
    txt(d, (26, y + 8), "长按：导出诊断日志到 UDISK", 14, False, "la")
    hint(d, "长按 导出日志   返回 上一级")
    save(img, "ui-15-device.png")


# ---------------- UI-16 阅读统计 ----------------
def ui16_stats():
    img, d = canvas()
    statusbar(d, "阅读统计")
    txt(d, (26, 60), "本周", 18, True, "la")
    txt(d, (W - 26, 60), "12-04 ~ 12-10", 14, False, "ra")
    # 柱状图（7 天）
    base, top = 300, 110
    hline(d, base, 40, W - 40, 2)
    vals = [40, 75, 20, 100, 55, 90, 66]
    bw = 44
    for i, v in enumerate(vals):
        x = 52 + i * (bw + 22)
        h = int((base - top) * v / 100)
        d.rectangle([x, base - h, x + bw, base - 1], fill=BLACK)
        txt(d, (x + bw // 2, base + 14), ["一", "二", "三", "四", "五", "六", "日"][i], 14, False, "ma")
        txt(d, (x + bw // 2, base - h - 20), str(v), 12, False, "ma")
    kv = [("今日阅读", "1 小时 12 分"), ("本周累计", "6 小时 46 分"),
          ("翻页数", "312 页"), ("连续阅读", "5 天"), ("平均每页", "1.3 秒")]
    y = 350
    for k, v in kv:
        txt(d, (26, y), k, 18, False, "la")
        txt(d, (W - 26, y), v, 18, True, "ra")
        y += 42
        hline(d, y - 12, 26, W - 27)
    txt(d, (26, y + 10), "统计只记在本机 NOR，不上传", 14, False, "la")
    hint(d, "短按 切换周/月/年   长按 清空")
    save(img, "ui-16-stats.png")


# ---------------- UI-26 文件夹目录浏览（对照 X3 文件夹视图） ----------------
def ui26_folder():
    img, d = canvas()
    statusbar(d, "文件夹 · 书籍", pct=0.54)
    txt(d, (26, 56), "/", 16, False, "la")
    hline(d, 80)
    rows = [("store", "Pushed Images", "图片目录"),
            ("store", "Pushed Books", "推送书籍"),
            ("store", "自带外部字体", ".bin 字体"),
            ("store", "自带预览书籍", ""),
            ("book", "三国演义", "EPUB · 5605 页"),
            ("book", "三体.txt", "TXT · UTF-8")]
    y = 96
    for i, (ic, name, sub) in enumerate(rows):
        if i == 1:
            d.rectangle([6, y - 4, W - 7, y + 66], outline=BLACK, width=2)
        ICON[ic](d, 28, y + 14)
        txt(d, (82, y + 12), name, 19, True, "la")
        if sub:
            txt(d, (82, y + 38), sub, 13, False, "la")
        y += 76
        hline(d, y - 8, 26, W - 27)
    bottom_meta(d, "1 / 1", "", "54%", y=H - 62)
    hint(d, "返回   选择   向左   向右")
    save(img, "ui-26-folder.png")


# ---------------- UI-27 X3 风格主页六宫格（复刻对照稿） ----------------
def ui27_x3home():
    img, d = canvas()
    statusbar(d, "2026-12-17 10:02", pct=0.54)
    # 继续阅读卡
    y1 = 56
    box(d, 22, y1, W - 22, y1 + 104)
    box(d, 40, y1 + 16, 110, y1 + 88)
    dither(d, 43, y1 + 19, 107, y1 + 85, mode=1)
    txt(d, (130, y1 + 22), "通感一体化系统的", 18, True, "la")
    txt(d, (130, y1 + 48), "波束成形策略研究", 18, True, "la")
    d.rectangle([130, y1 + 72, W - 40, y1 + 76], fill=BLACK)
    d.rectangle([130, y1 + 72, 130 + int((W - 170) * 0.68), y1 + 76], fill=BLACK)
    txt(d, (130, y1 + 86), "68% · 0:13", 13, False, "la")
    # 2×3 宫格
    tiles = [("book", "返回阅读"), ("store", "文件夹"), ("screen", "视界"),
             ("clock", "云同步"), ("power", "升级/APP"), ("key", "设置")]
    cw, ch, gap = 228, 150, 18
    gx0, gy0 = 22, y1 + 128
    for i, (ic, name) in enumerate(tiles):
        r, c = divmod(i, 2)
        x = gx0 + c * (cw + gap)
        y = gy0 + r * (ch + 18)
        ix, iy = x + cw // 2 - 15, y + ch // 2 - 30
        if i == 0:
            d.rectangle([x - 3, y - 3, x + cw + 2, y + ch + 2], fill=BLACK)
            d.rectangle([x, y, x + cw - 1, y + ch - 1], fill=WHITE)
            box(d, x, y, x + cw - 1, y + ch - 1, w=2)
            ICON[ic](d, ix, iy)
            txt(d, (x + cw // 2, y + ch // 2 + 22), name, 17, True, "mm")
        else:
            box(d, x, y, x + cw - 1, y + ch - 1)
            ICON[ic](d, ix, iy)
            txt(d, (x + cw // 2, y + ch // 2 + 22), name, 17, False, "mm")
    hint(d, "返回   选择   向左   向右")
    save(img, "ui-27-x3home.png")


# ---------------- UI-06B 阅读菜单 · 第 2 屏（排版） ----------------
def ui06b_menu_p2():
    img, d = canvas()
    draw_reader(d, dim=True)
    py0 = 424
    d.rectangle([0, py0, W - 1, H - 34], fill=WHITE)
    box(d, 0, py0, W - 1, H - 34, w=2)
    txt(d, (22, py0 + 20), "阅读菜单", 18, True, "lm")
    txt(d, (W - 22, py0 + 20), "第 2/3 屏", 14, False, "rm")
    hline(d, py0 + 42)
    items = [("字体设置", "24px"), ("行距段距", "1.5"), ("阅读方向", "竖屏"), ("深色", "关")]
    y = py0 + 54
    for i, (name, meta) in enumerate(items):
        if i == 1:
            d.rectangle([4, y - 2, W - 5, y + 38], fill=BLACK)
            txt(d, (28, y + 18), name, 20, True, "lm", WHITE)
            txt(d, (W - 28, y + 18), meta, 15, False, "rm", WHITE)
        else:
            txt(d, (28, y + 18), name, 20, False, "lm")
            txt(d, (W - 28, y + 18), meta, 15, False, "rm")
        y += 44
    hint(d, "返回   选择   向左   向右")
    save(img, "ui-06b-menu-p2.png")


# ---------------- UI-06C 阅读菜单 · 第 3 屏（系统） ----------------
def ui06c_menu_p3():
    img, d = canvas()
    draw_reader(d, dim=True)
    py0 = 424
    d.rectangle([0, py0, W - 1, H - 34], fill=WHITE)
    box(d, 0, py0, W - 1, H - 34, w=2)
    txt(d, (22, py0 + 20), "阅读菜单", 18, True, "lm")
    txt(d, (W - 22, py0 + 20), "第 3/3 屏", 14, False, "rm")
    hline(d, py0 + 42)
    items = [("重建索引", "—"), ("自动翻页", "关"), ("关于本书", "—"),
             ("全文搜索", "—"), ("极简模式", "关"), ("返回书架", "")]
    y = py0 + 54
    for i, (name, meta) in enumerate(items):
        if i == 5:
            d.rectangle([4, y - 2, W - 5, y + 38], fill=BLACK)
            txt(d, (28, y + 18), name, 20, True, "lm", WHITE)
            txt(d, (W - 28, y + 18), meta, 15, False, "rm", WHITE)
        else:
            txt(d, (28, y + 18), name, 20, False, "lm")
            txt(d, (W - 28, y + 18), meta, 15, False, "rm")
        y += 40
    hint(d, "返回   选择   向左   向右")
    save(img, "ui-06c-menu-p3.png")


if __name__ == "__main__":
    ui01_boot()
    ui02_shelf()
    ui03_book_action()
    ui04_empty()
    ui05_read()
    ui06_menu()
    ui06b_menu_p2()
    ui06c_menu_p3()
    ui07_toc()
    ui08_pagegrid()
    ui09_bookmarks()
    ui10_search()
    ui11_settings()
    ui12_about()
    ui13_sleep()
    ui14_error()
    ui15_device()
    ui16_stats()
    ui26_folder()
    ui27_x3home()
