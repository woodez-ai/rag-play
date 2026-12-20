#!/usr/bin/env python3
"""Draw the credit-card .icns icon used by the Desktop launcher.

RAG Play is a credit-card statement analyst, so the icon is a credit card. The
launcher is a single app, so the default icon ("ragplay") is the plain card; the
badged variants are kept for a per-action icon if that is ever wanted again.

    .venv/bin/python scripts/make_card_icons.py [OUT_DIR] [NAME ...]

Writes <name>.icns (plus the .png master) for each name to OUT_DIR, default
.run/icons/ and all names. Needs Pillow and macOS `iconutil`.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

SS = 2            # supersampling factor: draw big, shrink down for smooth edges
SIZE = 1024       # final icon edge, in points
# macOS iconset sizes (iconutil wants exactly these names)
ICONSET = [
    (16, "icon_16x16.png"), (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"), (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"), (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"), (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"), (1024, "icon_512x512@2x.png"),
]

CARD_TOP = (62, 74, 168)       # indigo
CARD_BOTTOM = (120, 56, 150)   # violet
CHIP_LIGHT = (240, 206, 122)
CHIP_DARK = (196, 152, 62)

# The "Wood" app family: Wood Capital's icon is a navy rounded tile inset from
# the canvas, a glyph on top, a bold white monogram below. Measured from
# Wood Capital.app/Contents/Resources/applet.icns so the two sit side by side.
TILE_BG = (11, 31, 58)
TILE_INSET = 0.0947           # margin on each side, as a fraction of the canvas
TILE_RADIUS = 0.19            # corner radius, as a fraction of the tile
MONOGRAM = "WE"               # Wood Expenses, next to Wood Capital's WC
MONOGRAM_FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]

BADGES = {
    "woodexpenses": (None, None),       # the Desktop launcher: card on the navy tile
    "ragplay": (None, None),            # plain card, no tile
    "start":   ((38, 166, 94), "play"),
    "stop":    ((202, 56, 56), "square"),
    "restart": ((224, 152, 32), "refresh"),
}


def vertical_gradient(w: int, h: int, top, bottom) -> Image.Image:
    grad = Image.new("RGB", (1, h))
    px = grad.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        px[0, y] = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return grad.resize((w, h), Image.BILINEAR)


def rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    return mask


def draw_card(canvas: Image.Image, width_frac: float = 0.80) -> tuple[int, int, int, int]:
    """Draw the card onto canvas; return its (left, top, right, bottom) box."""
    s = canvas.size[0]
    cw = int(s * width_frac)
    ch = int(cw * 0.644)            # roughly ISO/IEC 7810 ID-1 proportions
    left, top = (s - cw) // 2, (s - ch) // 2
    radius = int(cw * 0.085)

    # Soft drop shadow
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (left, top + int(s * 0.022), left + cw, top + ch + int(s * 0.022)),
        radius=radius, fill=(20, 16, 40, 90))
    from PIL import ImageFilter
    shadow = shadow.filter(ImageFilter.GaussianBlur(int(s * 0.016)))
    canvas.alpha_composite(shadow)

    # Card body
    body = vertical_gradient(cw, ch, CARD_TOP, CARD_BOTTOM).convert("RGBA")
    body.putalpha(rounded_mask(cw, ch, radius))
    canvas.alpha_composite(body, (left, top))

    card = ImageDraw.Draw(canvas)

    # Diagonal sheen across the upper half
    sheen = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).polygon(
        [(0, int(ch * 0.62)), (cw, int(ch * 0.12)), (cw, 0), (0, 0)],
        fill=(255, 255, 255, 26))
    sheen.putalpha(Image.composite(sheen.getchannel("A"),
                                   Image.new("L", (cw, ch), 0),
                                   rounded_mask(cw, ch, radius)))
    canvas.alpha_composite(sheen, (left, top))

    # Magnetic stripe
    stripe_h = int(ch * 0.155)
    stripe_y = top + int(ch * 0.105)
    stripe = Image.new("RGBA", (cw, stripe_h), (18, 14, 34, 235))
    clip = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(clip).rounded_rectangle((0, 0, cw - 1, ch - 1), radius=radius, fill=255)
    stripe.putalpha(Image.composite(stripe.getchannel("A"),
                                    Image.new("L", (cw, stripe_h), 0),
                                    clip.crop((0, stripe_y - top, cw, stripe_y - top + stripe_h))))
    canvas.alpha_composite(stripe, (left, stripe_y))

    # Chip
    chip_w, chip_h = int(cw * 0.165), int(ch * 0.205)
    chip_x, chip_y = left + int(cw * 0.085), top + int(ch * 0.375)
    chip = vertical_gradient(chip_w, chip_h, CHIP_LIGHT, CHIP_DARK).convert("RGBA")
    chip.putalpha(rounded_mask(chip_w, chip_h, int(chip_h * 0.22)))
    canvas.alpha_composite(chip, (chip_x, chip_y))
    cd = ImageDraw.Draw(canvas)
    line = max(2, int(s * 0.0035))
    cd.line([(chip_x, chip_y + chip_h // 2), (chip_x + chip_w, chip_y + chip_h // 2)],
            fill=(150, 112, 40, 220), width=line)
    for fx in (0.33, 0.66):
        x = chip_x + int(chip_w * fx)
        cd.line([(x, chip_y), (x, chip_y + chip_h)], fill=(150, 112, 40, 220), width=line)

    # Embossed card number: four groups of four blocks, kept clear of the badge
    dot = max(3, int(cw * 0.019))
    gap = int(dot * 0.55)
    group_gap = int(dot * 1.6)
    num_y = top + int(ch * 0.655)
    x = left + int(cw * 0.085)
    for _ in range(4):
        for _ in range(4):
            cd.rounded_rectangle((x, num_y, x + dot, num_y + dot),
                                 radius=int(dot * 0.3), fill=(255, 255, 255, 215))
            x += dot + gap
        x += group_gap

    # Name / expiry bars
    bar_h = max(4, int(ch * 0.038))
    cd.rounded_rectangle((left + int(cw * 0.085), top + int(ch * 0.805),
                          left + int(cw * 0.34), top + int(ch * 0.805) + bar_h),
                         radius=bar_h // 2, fill=(255, 255, 255, 170))
    cd.rounded_rectangle((left + int(cw * 0.42), top + int(ch * 0.805),
                          left + int(cw * 0.54), top + int(ch * 0.805) + bar_h),
                         radius=bar_h // 2, fill=(255, 255, 255, 120))
    return left, top, left + cw, top + ch


def draw_badge(canvas: Image.Image, color, glyph: str) -> None:
    s = canvas.size[0]
    d = int(s * 0.33)                       # badge diameter
    x0 = s - d - int(s * 0.045)
    y0 = s - d - int(s * 0.045)
    draw = ImageDraw.Draw(canvas)
    # White ring so the badge reads against the card
    ring = int(s * 0.022)
    draw.ellipse((x0 - ring, y0 - ring, x0 + d + ring, y0 + d + ring),
                 fill=(255, 255, 255, 240))
    draw.ellipse((x0, y0, x0 + d, y0 + d), fill=(*color, 255))

    cx, cy = x0 + d / 2, y0 + d / 2
    if glyph == "play":
        r = d * 0.26
        pts = [(cx - r * 0.75, cy - r), (cx - r * 0.75, cy + r), (cx + r * 0.95, cy)]
        draw.polygon(pts, fill=(255, 255, 255, 255))
    elif glyph == "square":
        r = d * 0.21
        draw.rounded_rectangle((cx - r, cy - r, cx + r, cy + r),
                               radius=r * 0.22, fill=(255, 255, 255, 255))
    elif glyph == "refresh":
        r = d * 0.27
        w = max(4, int(d * 0.115))
        # Open circular arc, then an arrowhead at its end
        a0 = -55          # free end of the arc, where the arrowhead goes
        draw.arc((cx - r, cy - r, cx + r, cy + r), start=a0, end=215,
                 fill=(255, 255, 255, 255), width=w)
        a = math.radians(a0)
        px, py = cx + r * math.cos(a), cy + r * math.sin(a)
        # Tangent pointing away from the arc (decreasing angle), and its normal
        tx, ty = math.sin(a), -math.cos(a)
        nx, ny = -ty, tx
        h = d * 0.16
        draw.polygon([(px + tx * h, py + ty * h),
                      (px - nx * h * 0.62, py - ny * h * 0.62),
                      (px + nx * h * 0.62, py + ny * h * 0.62)],
                     fill=(255, 255, 255, 255))


def monogram_font(size: int):
    from PIL import ImageFont
    for path in MONOGRAM_FONTS:
        try:
            if path.endswith(".ttc"):
                return ImageFont.truetype(path, size, index=1)   # Helvetica Bold
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return None


def render_tile(inset_frac: float = TILE_INSET) -> Image.Image:
    """The Desktop icon: the card on the Wood-family navy tile, over 'WE'.

    inset_frac is the transparent margin around the tile. The Desktop icon keeps it,
    matching Wood Capital; the web logo sets it to 0 so the tile fills its box.
    """
    big = SIZE * SS
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))

    inset = int(big * inset_frac)
    tile_w = big - 2 * inset
    tile = Image.new("RGBA", (tile_w, tile_w), (*TILE_BG, 255))
    tile.putalpha(rounded_mask(tile_w, tile_w, int(tile_w * TILE_RADIUS)))
    canvas.alpha_composite(tile, (inset, inset))

    # The card, drawn centred on its own layer then lifted into the upper half.
    layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw_card(layer, width_frac=0.50)
    canvas.alpha_composite(layer, (0, 0), (0, int(big * 0.12), big, big))

    # Monogram, centred under the card.
    font = monogram_font(int(big * 0.225))
    draw = ImageDraw.Draw(canvas)
    if font is not None:
        box = draw.textbbox((0, 0), MONOGRAM, font=font)
        draw.text((big / 2 - (box[2] + box[0]) / 2, int(big * 0.70) - (box[3] + box[1]) / 2),
                  MONOGRAM, font=font, fill=(255, 255, 255, 255))
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def render(action: str) -> Image.Image:
    if action == "woodexpenses":
        return render_tile()
    big = SIZE * SS
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    color, glyph = BADGES[action]
    # The plain card has no badge to make room for, so it can sit larger.
    draw_card(canvas, width_frac=0.88 if color is None else 0.80)
    if color is not None:
        draw_badge(canvas, color, glyph)
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def write_icns(img: Image.Image, out_dir: Path, name: str) -> Path:
    iconset = out_dir / f"{name}.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)
    for px, fname in ICONSET:
        img.resize((px, px), Image.LANCZOS).save(iconset / fname)
    icns = out_dir / f"{name}.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)], check=True)
    shutil.rmtree(iconset)
    return icns


WEB_SIZES = (64, 128)   # 1x and 2x for the web sidebar; the favicon uses the 64


def write_web_logo(out_dir: Path) -> list[Path]:
    """The same mark as the Desktop icon, as PNGs for the web UI, tile filling the square."""
    img = render_tile(inset_frac=0.0)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for px in WEB_SIZES:
        path = out_dir / f"logo-{px}.png"
        img.resize((px, px), Image.LANCZOS).save(path)
        written.append(path)
    return written


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    if "--web" in sys.argv:
        i = sys.argv.index("--web")
        target = Path(sys.argv[i + 1]).expanduser() if len(sys.argv) > i + 1 else \
            repo / "src/ragplay_web/static/ragplay_web"
        for path in write_web_logo(target):
            print(f"wrote {path}")
        return 0
    out_dir = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else repo / ".run" / "icons"
    names = sys.argv[2:] or list(BADGES)
    unknown = [n for n in names if n not in BADGES]
    if unknown:
        print(f"unknown icon(s): {', '.join(unknown)}; known: {', '.join(BADGES)}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    for action in names:
        img = render(action)
        img.save(out_dir / f"{action}.png")
        icns = write_icns(img, out_dir, action)
        print(f"wrote {icns}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
