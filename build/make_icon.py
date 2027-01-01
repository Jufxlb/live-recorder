"""生成「玉璧·流云·涣卦」图标（透明底圆形）。

涣卦（上巽下坎）自上而下：阳、阳、阴、阴、阳、阴
画布透明，圆外不留方块底，桌面/任务栏上只看到玉璧本身。
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "shots" / "icon_v2"
ICO = ROOT / "bin" / "recorder.ico"

LINES = [True, True, False, False, True, False]   # 涣卦：自上而下

GOLD = (196, 158, 92)
GOLD_HI = (238, 212, 152)
JADE_HI = (108, 246, 182)
JADE_MID = (52, 205, 140)
JADE_LO = (22, 140, 92)
GOLD_BAR_HI = (230, 205, 156)
GOLD_BAR_MID = (206, 170, 106)
GOLD_BAR_LO = (160, 124, 66)


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _vgrad(size, top, bottom):
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        c = _lerp(top, bottom, y / max(1, size - 1))
        for x in range(size):
            px[x, y] = c
    return img


def _disc(size, cx, cy, r, top, bottom):
    base = _vgrad(size, top, bottom).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(max(0.6, size * 0.0012)))
    base.putalpha(mask)
    return base


def _bar(d, cx, cy, w, h, yang, color, gap_ratio=0.22, radius_ratio=0.22):
    r = h * radius_ratio
    if yang:
        d.rounded_rectangle([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], r, fill=color)
    else:
        seg = (w - w * gap_ratio) / 2
        d.rounded_rectangle([cx - w / 2, cy - h / 2, cx - w / 2 + seg, cy + h / 2], r, fill=color)
        d.rounded_rectangle([cx + w / 2 - seg, cy - h / 2, cx + w / 2, cy + h / 2], r, fill=color)


def _spiral(d, cx, cy, r, color, width, turns=1.15, phase=0.0):
    pts = []
    n = 56
    for i in range(n + 1):
        t = i / n
        ang = phase + t * turns * 2 * math.pi
        rad = r * (0.18 + 0.82 * t)
        pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
    d.line(pts, fill=color, width=max(1, int(round(width))), joint="curve")


def _jade_noise(size, cx, cy, r, mask):
    rnd = random.Random(20261203)
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for _ in range(int(size * 1.1)):
        ang = rnd.uniform(0, 2 * math.pi)
        rad = r * math.sqrt(rnd.random()) * 0.97
        x, y = cx + math.cos(ang) * rad, cy + math.sin(ang) * rad
        rr = rnd.uniform(size * 0.004, size * 0.018)
        a = rnd.randint(7, 18)
        col = (170, 255, 220, a) if rnd.random() < 0.6 else (0, 30, 22, a + 10)
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=col)
    layer = layer.filter(ImageFilter.GaussianBlur(size * 0.012))
    layer.putalpha(Image.composite(layer.split()[3], Image.new("L", (size, size), 0), mask))
    return layer


def _render_tiny(size: int) -> Image.Image:
    """48 以下：整数像素排布，透明底，只留圆盘本身。"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([0.5, 0.5, size - 0.5, size - 0.5], fill=(18, 46, 37, 255))
    d.ellipse([0.5, 0.5, size - 0.5, size - 0.5], outline=GOLD + (255,), width=max(1, size // 26))

    bh = max(1, round(size * 0.058))
    gap = max(1, round(size * 0.048))
    total = bh * 6 + gap * 5
    top = round((size - total) / 2)
    w = round(size * 0.54)
    x0 = round((size - w) / 2)
    yin_gap = max(1, round(w * 0.26))

    for i, yang in enumerate(LINES):
        y = top + i * (bh + gap)
        if yang:
            d.rectangle([x0, y, x0 + w - 1, y + bh - 1], fill=GOLD_BAR_HI + (255,))
        else:
            seg = (w - yin_gap) // 2
            d.rectangle([x0, y, x0 + seg - 1, y + bh - 1], fill=GOLD_BAR_HI + (255,))
            d.rectangle([x0 + w - seg, y, x0 + w - 1, y + bh - 1], fill=GOLD_BAR_HI + (255,))
    return img


def render(size: int) -> Image.Image:
    if size <= 48:
        return _render_tiny(size)

    ss = 4 if size <= 256 else 2
    S = size * ss
    cx = cy = S / 2

    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    ring_w = S * 0.012
    ring_r = S * 0.468 - ring_w / 2
    disc_r = S * 0.452

    img.alpha_composite(_disc(S, cx, cy, disc_r, (30, 62, 51), (10, 26, 21)))

    disc_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(disc_mask).ellipse([cx - disc_r, cy - disc_r, cx + disc_r, cy + disc_r], fill=255)

    if size >= 128:
        img.alpha_composite(_jade_noise(S, cx, cy, disc_r, disc_mask))

    sheen = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse(
        [cx - disc_r * 1.02, cy - disc_r * 1.10, cx + disc_r * 0.55, cy + disc_r * 0.28],
        fill=(130, 226, 186, 22))
    sheen.putalpha(Image.composite(sheen.split()[3], Image.new("L", (S, S), 0), disc_mask))
    img.alpha_composite(sheen.filter(ImageFilter.GaussianBlur(S * 0.02)))

    # 云头环：外沿与内沿两道起伏线夹成云带，凹口各补一枚小卷
    ring = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring, "RGBA")
    lobes = 8
    rc, amp = S * 0.412, S * 0.018
    lw = max(2, int(round(S * 0.0062)))

    def _wave(off, amp_k, steps=720):
        pts = []
        for i in range(steps + 1):
            th = 2 * math.pi * i / steps
            k = 0.5 + 0.5 * math.cos(lobes * th)
            r = rc + off + amp * amp_k * (k ** 0.5)
            pts.append((cx + math.cos(th) * r, cy + math.sin(th) * r))
        return pts

    rd.line(_wave(S * 0.011, 1.0), fill=GOLD + (255,), width=lw, joint="curve")
    rd.line(_wave(-S * 0.011, 0.45), fill=GOLD + (215,), width=max(1, int(round(lw * 0.8))), joint="curve")

    for j in range(lobes):
        th = (2 * j + 1) * math.pi / lobes
        px = cx + math.cos(th) * (rc + S * 0.004)
        py = cy + math.sin(th) * (rc + S * 0.004)
        _spiral(rd, px, py, amp * 1.85, GOLD + (225,), max(1, int(round(lw * 0.85))),
                1.35, th + math.pi * 0.5 * (1 if j % 2 == 0 else -1))
    img.alpha_composite(ring)

    bar_w, bar_h, step = S * 0.352, S * 0.045, S * 0.095
    top = cy - step * 2.5

    bars = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bars)
    for i, yang in enumerate(LINES):
        _bar(bd, cx, top + i * step, bar_w, bar_h, yang, (255, 255, 255, 255))
    col = Image.new("RGB", (1, S))
    for y in range(S):
        t = y / max(1, S - 1)
        c = _lerp(GOLD_BAR_HI, GOLD_BAR_MID, min(1.0, t * 1.6)) if t < 0.62 else _lerp(GOLD_BAR_MID, GOLD_BAR_LO, (t - 0.62) / 0.38)
        col.putpixel((0, y), c)
    body = col.resize((S, S)).convert("RGBA")
    body.putalpha(bars.split()[3])
    img.alpha_composite(body)

    if size >= 96:
        hl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        hd = ImageDraw.Draw(hl)
        for i, yang in enumerate(LINES):
            _bar(hd, cx, top + i * step - bar_h * 0.28, bar_w * 0.93, bar_h * 0.22, yang,
                 (255, 255, 255, 20))
        img.alpha_composite(hl)

    if ss > 1:
        img = img.resize((size, size), Image.LANCZOS)
    return img


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = {s: render(s) for s in sizes}

    render(1024).save(OUT / "final_1024.png")
    for s in (256, 64, 32):
        imgs[s].save(OUT / f"final_{s}.png")

    # 深色底 / 浅色底 / 蓝色桌面各放一遍，确认透明圆盘在哪儿都立得住
    bgs = [(11, 15, 20, 255), (243, 244, 246, 255), (86, 130, 170, 255)]
    cell = 150
    sheet = Image.new("RGBA", (cell * len(bgs), cell + 60), (255, 255, 255, 255))
    for bi, bg in enumerate(bgs):
        canvas = Image.new("RGBA", (cell, cell), bg)
        canvas.alpha_composite(imgs[128], ((cell - 128) // 2, (cell - 128) // 2))
        sheet.alpha_composite(canvas, (bi * cell, 0))
        small = Image.new("RGBA", (cell, 60), bg)
        x = 10
        for s in (48, 32, 24, 16):
            small.alpha_composite(imgs[s], (x, (60 - s) // 2))
            x += s + 12
        sheet.alpha_composite(small, (bi * cell, cell))
    sheet.save(OUT / "preview_strip.png")

    strip = Image.new("RGBA", (700, 300), (8, 16, 14, 255))
    x = 20
    for s in sizes:
        strip.alpha_composite(imgs[s], (x, 20))
        x += s + 14
    strip.save(OUT / "sizes_dark.png")

    imgs[256].save(ICO, format="ICO", sizes=[(s, s) for s in sizes])
    print("ico ->", ICO, ICO.stat().st_size, "bytes")


if __name__ == "__main__":
    main()





