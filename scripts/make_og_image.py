#!/usr/bin/env python3
"""生成 KAKA流量卡 社交分享图（1200x630 PNG）。

无网络、无外部服务；字体与配色在本文件内固定，输出确定可复现。
用法：python scripts/make_og_image.py [--output static/og-image.png]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "static" / "og-image.png"

BG = "#2563eb"
BG_DARK = "#1d4ed8"
PANEL = "#eff6ff"
INK = "#111827"
WHITE = "#ffffff"

FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
FONT_CANDIDATES_REGULAR = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES_REGULAR
    for path in candidates:
        if not Path(path).exists():
            continue
        for index in (2, 0):
            try:
                return ImageFont.truetype(path, size=size, index=index)
            except (OSError, ValueError):
                continue
    return ImageFont.load_default(size=size)


def draw_round_line(draw: ImageDraw.ImageDraw, points, width: int, fill: str) -> None:
    """画带圆端点的折线，几何 K 的四角因此保持圆润。"""
    draw.line(points, fill=fill, width=width, joint="curve")
    for x, y in points:
        r = width / 2
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def draw_mark(draw: ImageDraw.ImageDraw, x: int, y: int, size: int = 180) -> None:
    """在 (x, y) 处画 SIM 卡轮廓 + 几何 K，与 static/kaka-mark.svg 同构。"""
    s = size / 64

    def box(a, b, c, d):
        return (x + a * s, y + b * s, x + c * s, y + d * s)

    draw.rounded_rectangle(box(0, 0, 64, 64), radius=14 * s, fill=BG)
    draw.rounded_rectangle(box(14, 13, 49, 53), radius=3 * s, fill=PANEL)
    # SIM 卡右上缺角：用背景色覆盖浅蓝卡面的右上角。
    draw.polygon(
        [box(37.5, 13, 0, 0)[:2], box(49, 13, 0, 0)[:2], box(49, 24.5, 0, 0)[:2]],
        fill=BG,
    )
    draw.line([box(37.5, 13.5, 0, 0)[:2], box(37.5, 23.5, 0, 0)[:2], box(47.5, 23.5, 0, 0)[:2]], fill=BG, width=max(1, round(2 * s)))

    stroke = max(3, round(5 * s))
    draw_round_line(draw, [box(24, 23, 0, 0)[:2], box(24, 41, 0, 0)[:2]], stroke, INK)
    draw_round_line(draw, [box(24, 32, 0, 0)[:2], box(37, 23, 0, 0)[:2]], stroke, INK)
    draw_round_line(draw, [box(24, 32, 0, 0)[:2], box(37, 41, 0, 0)[:2]], stroke, INK)


def make_image() -> Image.Image:
    width, height = 1200, 630
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)

    # 右侧装饰：两枚半透明同心圆，不干扰文字可读性。
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.ellipse((870, -170, 1370, 330), fill=(255, 255, 255, 18))
    od.ellipse((960, 330, 1340, 710), outline=(255, 255, 255, 34), width=3)
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)

    draw_mark(draw, 88, 214, 196)

    title_font = load_font(78, bold=True)
    sub_font = load_font(30)
    note_font = load_font(24)

    draw.text((338, 214), "KAKA流量卡", font=title_font, fill=WHITE)
    draw.text((342, 330), "资费 · 办理入口 · 适用限制，逐项核对", font=sub_font, fill=PANEL)
    draw.text((342, 392), "kaka.yxtcfw.cn", font=note_font, fill=PANEL)

    draw.rounded_rectangle((338, 470, 470, 476), radius=3, fill=PANEL)
    return image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="输出 PNG 路径")
    args = parser.parse_args()
    image = make_image()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    image.save(args.output, format="PNG", optimize=True)
    print(f"written {args.output} ({image.width}x{image.height})")


if __name__ == "__main__":
    main()
