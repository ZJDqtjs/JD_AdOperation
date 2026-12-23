#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 PWA 图标（品牌尖刺符号 + 奶油画布）。

放在仓库里是为了可复现：改品牌色或尺寸后重跑一次即可，不用找人重新出图。

    docker exec jd-roi python /app/jd_roi/../mobile/icons/make_icons.py <输出目录>

图标规格：
    icon-192.png / icon-512.png   —— 圆角方形，浅底珊瑚尖刺
    icon-maskable-512.png         —— 全出血深底，内容缩到安全区（Android 自适应图标）
    apple-touch-icon.png          —— 180×180，iOS 不做圆角（系统自己切）
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

CREAM = (250, 249, 245, 255)
CORAL = (204, 120, 92, 255)
DARK = (24, 23, 21, 255)
CREAM_S = (250, 249, 245, 255)

SS = 4  # 超采样倍数：先画大图再缩小，边缘才不毛糙


def _spike(draw: ImageDraw.ImageDraw, cx: float, cy: float, size: float,
           color) -> None:
    """画品牌尖刺（与 webapp 顶栏的 SPIKE_SVG 同形：8 条放射线）。

    SVG 里的线是从圆心画到画布边缘；这里按半径画到 size/2 的一半再截断，
    视觉比重和 SVG 一致（SVG 的 stroke-width 2.5 / viewBox 24）。
    """
    r = size / 2.0
    w = max(1, int(size * 0.104))  # 2.5/24
    for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0),
                   (-0.7071, -0.7071), (0.7071, -0.7071),
                   (-0.7071, 0.7071), (0.7071, 0.7071)):
        x2 = cx + dx * r
        y2 = cy + dy * r
        draw.line([(cx, cy), (x2, y2)], fill=color, width=w)
        # 圆头端点（SVG stroke-linecap="round"）
        rr = w / 2.0
        draw.ellipse([x2 - rr, y2 - rr, x2 + rr, y2 + rr], fill=color)
        rr = w / 2.0
        draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=color)


def _rounded(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.size[0] - 1, img.size[1] - 1],
                                           radius=radius, fill=255)
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def make_any(path: Path, size: int) -> None:
    big = size * SS
    img = Image.new("RGBA", (big, big), CREAM)
    _spike(ImageDraw.Draw(img), big / 2, big / 2, big * 0.62, CORAL)
    img = _rounded(img, int(big * 0.22)).resize((size, size), Image.LANCZOS)
    img.save(path, "PNG", optimize=True)


def make_maskable(path: Path, size: int) -> None:
    """Android 自适应图标：整块满色，内容必须缩在中心 ~80% 的安全圆里。"""
    big = size * SS
    img = Image.new("RGBA", (big, big), DARK)
    _spike(ImageDraw.Draw(img), big / 2, big / 2, big * 0.40, CREAM_S)
    img = img.resize((size, size), Image.LANCZOS)
    img.save(path, "PNG", optimize=True)


def make_apple(path: Path, size: int = 180) -> None:
    """iOS 的 apple-touch-icon 会被系统套圆角，自己不要再切（否则角上发黑）。"""
    big = size * SS
    img = Image.new("RGBA", (big, big), CREAM)
    _spike(ImageDraw.Draw(img), big / 2, big / 2, big * 0.60, CORAL)
    img = img.resize((size, size), Image.LANCZOS)
    img.save(path, "PNG", optimize=True)


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    out.mkdir(parents=True, exist_ok=True)
    make_any(out / "icon-192.png", 192)
    make_any(out / "icon-512.png", 512)
    make_maskable(out / "icon-maskable-512.png", 512)
    make_apple(out / "apple-touch-icon.png", 180)
    for p in sorted(out.glob("*.png")):
        print(f"{p.name}  {p.stat().st_size / 1024:.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
