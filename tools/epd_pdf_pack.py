"""Render a PDF page followed by detail clips into one FPC-down bitmap book."""
import argparse
import json
import math
import platform
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf
from PIL import Image, __version__ as pillow_version

from epd_reader_pack import HEIGHT, WIDTH, monochrome, pack_fpc_down, sha

VERSION = "1.0"
FRAME_BYTES = WIDTH * HEIGHT // 8


def render(page, rect, threshold):
    # Coordinates are in the displayed page, including PDF /Rotate. Move the
    # clip origin onto the pixel grid to avoid a spurious extra edge pixel.
    scale = min(WIDTH / rect.width, HEIGHT / rect.height)
    z = 2 * scale
    transform = pymupdf.Matrix(z, 0, 0, z, -rect.x0 * z, -rect.y0 * z)
    pix = page.get_pixmap(matrix=transform, clip=rect, colorspace=pymupdf.csGRAY,
                          alpha=False, annots=True)
    gray = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    w = max(1, round(rect.width * scale))
    h = max(1, round(rect.height * scale))
    x, y = (WIDTH - w) // 2, (HEIGHT - h) // 2
    canvas = Image.new("L", (WIDTH, HEIGHT), 255)
    canvas.paste(gray.resize((w, h), Image.Resampling.LANCZOS), (x, y))
    return monochrome(canvas, threshold), [x, y, x + w, y + h]


def generate(args, dest):
    source = args.pdf.read_bytes()
    try:
        doc = pymupdf.open(stream=source, filetype="pdf")
    except (ValueError, RuntimeError) as exc:
        raise ValueError(f"Invalid PDF: {exc}") from exc
    with doc:
        if not doc.is_pdf or doc.is_repaired or doc.needs_pass or doc.metadata.get("encryption"):
            raise ValueError("Invalid, repaired or encrypted PDF")
        if not 1 <= args.page <= len(doc):
            raise ValueError(f"PDF page {args.page} out of range (1..{len(doc)})")
        page = doc[args.page - 1]
        regions = [page.rect]
        for values in args.clip:
            rect = pymupdf.Rect(values)
            if (not all(map(math.isfinite, values)) or rect.is_empty or
                    rect.is_infinite or not page.rect.contains(rect)):
                raise ValueError(f"Invalid clip {values}: require x0 < x1, y0 < y1 inside {page.rect}")
            regions.append(rect)

        records = []
        binary = dest / (args.name + ".BIN")
        with binary.open("wb") as stream:
            for index, rect in enumerate(regions, 1):
                threshold = args.threshold if index > 1 else args.overview_threshold
                preview, box = render(page, rect, threshold)
                png = dest / f"frame-{index:02d}.png"
                preview.save(png)
                data = pack_fpc_down(preview)
                if len(data) != FRAME_BYTES:
                    raise ValueError("Incorrect packed frame length")
                records.append(dict(frame=index, offset=stream.tell(), pdf_page=args.page,
                                    kind="overview" if index == 1 else "detail",
                                    clip_pt=list(rect), content_box_px=box, threshold=threshold,
                                    sha256=sha(data), png=png.name, png_sha256=sha(png.read_bytes())))
                stream.write(data)
        manifest = dict(
            tool="epd_pdf_pack " + VERSION, python=platform.python_version(),
            pymupdf=pymupdf.VersionBind, mupdf=pymupdf.VersionFitz, pillow=pillow_version,
            source=args.pdf.resolve().as_posix(), source_sha256=sha(source),
            page_rect_pt=list(page.rect), rotation_deg=page.rotation,
            coordinates="displayed page after rotation, top left, right/down, [x0,y0,x1,y1]",
            conversion="gray 2x, annotations on, Lanczos fit, centered white, gray >= threshold is white",
            width=WIDTH, height=HEIGHT, packing="FPC down, x then 799-y, MSB first, black=0",
            frame_bytes=FRAME_BYTES, frames=records, bin=binary.name,
            bytes=binary.stat().st_size, sha256=sha(binary.read_bytes()))
        (dest / "map.json").write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
        return manifest


def publish(args):
    # Stage the whole book on the same filesystem. An existing release is
    # immutable: identical reruns succeed, revisions use a fresh directory.
    output = args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "book"
        stage.mkdir()
        result = generate(args, stage)
        if output.exists():
            if not output.is_dir() or any(
                    not (output / p.name).is_file() or (output / p.name).read_bytes() != p.read_bytes()
                    for p in stage.iterdir()):
                raise ValueError(f"Output exists with different contents, choose a new directory: {output}")
        else:
            stage.rename(output)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path, help="new book directory")
    parser.add_argument("--name", required=True, help="1-8 uppercase letters or digits, without .BIN")
    parser.add_argument("--page", required=True, type=int, help="1-based PDF page")
    parser.add_argument("--clip", required=True, action="append", nargs=4, type=float,
                        metavar=("X0", "Y0", "X1", "Y1"),
                        help="displayed points from top left, repeat in reading order")
    parser.add_argument("--threshold", type=int, default=160)
    parser.add_argument("--overview-threshold", type=int, help="defaults to --threshold")
    args = parser.parse_args()
    if args.overview_threshold is None:
        args.overview_threshold = args.threshold
    if not 1 <= args.threshold <= 255 or not 1 <= args.overview_threshold <= 255:
        parser.error("Threshold must be in 1..255")
    if not re.fullmatch("[A-Z0-9]{1,8}", args.name) or Path(args.name).is_reserved():
        parser.error("Invalid short BIN name")
    try:
        result = publish(args)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        parser.error(str(exc))
    print(f"{result['bin']} {len(result['frames'])} frames, {result['bytes']} bytes, SHA-256 {result['sha256']}")


if __name__ == "__main__":
    main()
