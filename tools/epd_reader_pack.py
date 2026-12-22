"""Pack UTF-8 prose into 540 x 800, FPC-down pages for the SE0390NQZ02."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, __version__ as pillow_version


# 版面坐标以 FPC 朝下的预览为准。BODY_TOP/BOTTOM 只限制正文，页眉和页码另放。
WIDTH, HEIGHT = 540, 800
MARGIN, LINE_HEIGHT = 30, 34
BODY_TOP, BODY_BOTTOM = 125, 735
# 行首避开闭合标点，行尾避开起始标点；SECTION 用卷内保留的节标题分段。
NO_START = "，。！？；：、）》】」』”’…％,.!?;:)]"
NO_END = "（《【「『“‘(["
SECTION = re.compile(r"^第[0-9０-９一二三四五六七八九十百千零〇]+节")
DEFAULT_FONT = Path("C:/Windows/Fonts/NotoSerifSC-VF.ttf")


# 按像素字号打开字体；可变字体有 Regular 时使用该预设，静态字体沿用其默认字形。
def font_at(path, size):
    font = ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
    try:
        variants = font.get_variation_names()
    except OSError:  # 静态字体没有命名变体。
        variants = []
    if b"Regular" in variants:
        font.set_variation_by_name("Regular")
    return font


# 按字体实测宽度截取最长前缀，再回退处理标点。每次至少消耗一个字符。
def wrap(text, font):
    """Prefer a break that keeps closing punctuation with its preceding glyph."""
    while text:
        end = 1
        while end < len(text) and font.getlength(text[:end + 1]) <= WIDTH - 2 * MARGIN:
            end += 1
        if end < len(text):
            fit = end
            while end > 1 and (text[end] in NO_START or text[end - 1] in NO_END):
                end -= 1
            if end == 1 and text[end] in NO_START:
                end = fit  # 连续标点难以满足禁则时退回宽度边界，保证推进。
        yield text[:end]
        text = text[end:]


# 独立保留章节标题，正文逐段换行后按能容纳的行数分页。后续页沿用同一章节标题。
def paginate(text, title, body):
    source = [line.strip() for line in text.splitlines() if line.strip()]
    if source and source[0] == title:
        source.pop(0)
    sections = []
    heading, paragraphs = "", []
    for line in source:
        if SECTION.match(line):
            if heading or paragraphs:
                sections.append((heading, paragraphs))
            heading, paragraphs = line, []
        else:
            paragraphs.append(line)
    if heading or paragraphs:
        sections.append((heading, paragraphs))
    if not sections:
        raise ValueError("The book has no content")

# 每一节从新页开始。只有标题的节也保留一页。
    pages = []
    limit = (BODY_BOTTOM - BODY_TOP) // LINE_HEIGHT
    for heading, paragraphs in sections:
        lines = []
        for paragraph in paragraphs:
            lines.extend(wrap("　　" + paragraph, body))
        for start in range(0, max(1, len(lines)), limit):
            pages.append((heading, lines[start:start + limit]))
    return pages


# 只有末行恰好为“（完）”时才从正文取出，在最后一页独立排版。
def split_ending(text):
    lines = text.rstrip().splitlines()
    if lines and lines[-1].strip() == "（完）":
        return "\n".join(lines[:-1]), "（完）"
    return text, ""


# 逐像素缩小居中文字直到放进左右边距，仍放不下时终止生成。
def centered(draw, text, y, font_path, size):
    font = font_at(font_path, size)
    while font.getlength(text) > WIDTH - 2 * MARGIN and size > 8:
        size -= 1
        font = font_at(font_path, size)
    if font.getlength(text) > WIDTH - 2 * MARGIN:
        raise ValueError("Heading too wide: " + text)
    draw.text((WIDTH // 2, y), text, font=font, fill=0, anchor="mt")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def monochrome(page, threshold=160):
    """Convert grayscale to black (0) and white (1), without dithering."""
    return page.point(lambda value: 255 if value >= threshold else 0, mode="1")


def pack_fpc_down(page):
    """Source x, then Gate 799-y, most significant bit first, without a header."""
    if page.mode != "1" or page.size != (WIDTH, HEIGHT):
        raise ValueError("Expected a 540 x 800 1-bit preview")
    return page.transpose(Image.Transpose.FLIP_TOP_BOTTOM).transpose(Image.Transpose.TRANSPOSE).tobytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("txt", type=Path)
    parser.add_argument("output", type=Path, help="output directory")
    parser.add_argument("--title", help="defaults to the TXT filename without extension")
    parser.add_argument("--font", type=Path, default=DEFAULT_FONT)
    args = parser.parse_args()
    title = args.title or args.txt.stem
    body = font_at(args.font, 24)
    text, ending = split_ending(args.txt.read_text(encoding="utf-8-sig"))
    pages = paginate(text, title, body)
    dest = args.output
    previews = dest / "preview"
    previews.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    records = []
# 点阵先写临时文件。每页单独保存预览和散列，待所有页面成功后再替换最终文件。
    with (dest / "reader.bin.tmp").open("wb") as stream:
        for num, (heading, lines) in enumerate(pages, 1):
            page = Image.new("L", (WIDTH, HEIGHT), 255)
            draw = ImageDraw.Draw(page)
            centered(draw, title, 28, args.font, 22)
            draw.line((MARGIN, 66, WIDTH - MARGIN - 1, 66), fill=0)
            centered(draw, heading, 82, args.font, 27)
            for row, line in enumerate(lines):
                draw.text((MARGIN, BODY_TOP + row * LINE_HEIGHT), line, font=body,
                          fill=0, anchor="la")
            if ending and num == len(pages):
                draw.text((WIDTH - MARGIN, 751), ending, font=body, fill=0, anchor="rt")
            centered(draw, f"{num} / {len(pages)}", 751, args.font, 19)
            # 灰阶阈值 160 转成单色，黑为 0，白为 1。预览保留观看方向。
            page = monochrome(page)
            image_name = f"page-{num:03d}.png"
            page.save(previews / image_name)
            # 先翻转预览纵轴再转置，使文件外层为 Source 列，内层按 Gate 顺序每八点一字节。
            # FPC 朝下映射为 (Source, 799−Gate)，每页 540×100 B，无页头。
            packed = pack_fpc_down(page)
            stream.write(packed)
            digest.update(packed)
            records.append(dict(page=num, section=heading, png="preview/" + image_name,
                                sha256=sha(packed)))
    # 完整发布连续页后，只清理上一次留下的多余编号预览，别名文件不在清理范围。
    (dest / "reader.bin.tmp").replace(dest / "reader.bin")
    for extra in previews.glob("page-*.png"):
        if re.fullmatch(r"page-\d+\.png", extra.name) and int(extra.stem[5:]) > len(pages):
            extra.unlink()
    # 清单记录生成环境与输入/输出散列，供电脑端对账；板端按 reader.bin 长度计算页数。
    manifest = dict(title=title, pages=len(pages), bytes=len(pages) * 54000,
                    sha256=digest.hexdigest(), txt_sha256=sha(args.txt.read_bytes()),
                    font=args.font.name, font_sha256=sha(args.font.read_bytes()),
                    pillow=pillow_version, freetype=ImageFont.core.freetype2_version, contents=records)
    (dest / "book.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    print(f"{len(pages)} pages, {manifest['bytes']} bytes, SHA-256 {digest.hexdigest()}")


if __name__ == "__main__":
    main()
