"""Generate MinerU-Popo Desktop application icons (deterministic, no font dependency).

Usage:
    .venv/bin/python desktop/tools/make_icons.py

Outputs into desktop/src-tauri/icons/:
    32x32.png, 128x128.png, 128x128@2x.png, 512.png, icon.ico, icon.icns
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

TOP_COLOR = (16, 122, 110)      # teal-600
BOTTOM_COLOR = (30, 41, 59)     # slate-800
STROKE_COLOR = (255, 255, 255)
LINE_COLOR = (153, 224, 214)    # teal-300


# macOS app icons must leave ~10% transparent padding around the artwork
# (Apple HIG "safe area"). Without it the Dock's squircle mask covers the
# full canvas and the icon renders visibly larger than other Dock icons.
PAD = 0.10


def make_base(size: int) -> Image.Image:
    """Render the icon at `size` pixels (power-of-two canvas).

    The artwork is drawn into a centered sub-rectangle that leaves `PAD`
    (fraction of the canvas) of transparent margin on every side.
    """
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Artwork bounds (centered, padded).
    m = int(size * PAD)
    x0, y0, x1, y1 = m, m, size - m, size - m
    a = x1 - x0  # artwork width == height

    # Vertical gradient background.
    for y in range(y0, y1):
        t = (y - y0) / max(a - 1, 1)
        color = tuple(int(TOP_COLOR[i] + (BOTTOM_COLOR[i] - TOP_COLOR[i]) * t) for i in range(3))
        draw.line([(x0, y), (x1, y)], fill=color + (255,))

    # Rounded-corner mask.
    radius = int(a * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([x0, y0, x1 - 1, y1 - 1], radius=radius, fill=255)
    img.putalpha(mask)

    # Letter "P" (stem + bowl).
    w = max(int(a * 0.09), 2)
    left = x0 + int(a * 0.32)
    top = y0 + int(a * 0.26)
    bottom = y0 + int(a * 0.76)
    draw.line([(left, top), (left, bottom)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    bowl_bottom = y0 + int(a * 0.56)
    bowl_right = x0 + int(a * 0.70)
    center_x = (left + bowl_right) // 2
    draw.line([(left, top), (center_x, top)], fill=STROKE_COLOR + (255,), width=w)
    draw.arc([left, top, bowl_right, bowl_bottom], -90, 90, fill=STROKE_COLOR + (255,), width=w)
    draw.line([(center_x, bowl_bottom), (left, bowl_bottom)], fill=STROKE_COLOR + (255,), width=w)

    # Document text lines.
    line_h = max(int(a * 0.035), 2)
    line_w = int(a * 0.44)
    lx0 = x0 + (a - line_w) // 2
    for i, y in enumerate((y0 + int(a * 0.66), y0 + int(a * 0.74), y0 + int(a * 0.82))):
        width = line_w if i < 2 else int(line_w * 0.6)
        draw.rounded_rectangle([lx0, y, lx0 + width, y + line_h], radius=line_h // 2, fill=LINE_COLOR + (255,))
    return img


# ICNS type codes: (signature, pixel size). PNG-based entries cover both
# standard and @2x (retina) slots; macOS picks the closest match.
ICNS_TYPES = [
    (b"ic04", 16),
    (b"ic05", 32),
    (b"ic06", 64),
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic0A", 1024),
    (b"ic0B", 16),
    (b"ic0C", 32),
    (b"ic0D", 64),
    (b"ic0E", 128),
    (b"ic0F", 256),
    (b"ic10", 512),
    (b"ic11", 1024),
]

ICNS_HEADERSIZE = 8


def make_icns(base: Image.Image) -> bytes:
    """Build a multi-size .icns from a 1024px master image.

    We can't rely on Pillow's ICNS writer: Pillow 12's _save() writes the
    *length* of each entry into the TOC instead of its file offset, which
    produces a table of contents macOS cannot use.
    """
    streams: list[tuple[bytes, int, bytes]] = []
    for sig, size in ICNS_TYPES:
        img = base if size == base.width else base.resize((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        streams.append((sig, ICNS_HEADERSIZE + len(buf.getvalue()), buf.getvalue()))

    toc_size = ICNS_HEADERSIZE + len(streams) * ICNS_HEADERSIZE
    file_length = ICNS_HEADERSIZE + toc_size + sum(length for _, length, _ in streams)

    out = io.BytesIO()
    out.write(b"icns")
    out.write(struct.pack(">I", file_length))
    out.write(b"TOC ")
    out.write(struct.pack(">I", toc_size))
    for sig, length, _ in streams:
        out.write(sig)
        out.write(struct.pack(">I", length))
    for sig, length, data in streams:
        out.write(sig)
        out.write(struct.pack(">I", length))
        out.write(data)
    return out.getvalue()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    sizes = {
        "32x32.png": 32,
        "128x128.png": 128,
        "128x128@2x.png": 256,
        "512.png": 512,
    }
    for name, size in sizes.items():
        make_base(size).save(OUT_DIR / name)
        print(f"wrote {name}")

    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    make_base(256).save(OUT_DIR / "icon.ico", format="ICO", sizes=[(s, s) for s in ico_sizes])
    print("wrote icon.ico")

    (OUT_DIR / "icon.icns").write_bytes(make_icns(make_base(1024)))
    print("wrote icon.icns")


if __name__ == "__main__":
    main()
