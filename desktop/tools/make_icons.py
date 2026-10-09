"""Generate MinerU-Popo Desktop application icons (deterministic, no font dependency).

Usage:
    .venv/bin/python desktop/tools/make_icons.py

Outputs into desktop/src-tauri/icons/:
    32x32.png, 128x128.png, 128x128@2x.png, 512.png, icon.ico, icon.icns
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

TOP_COLOR = (16, 122, 110)      # teal-600
BOTTOM_COLOR = (30, 41, 59)     # slate-800
STROKE_COLOR = (255, 255, 255)
LINE_COLOR = (153, 224, 214)    # teal-300


def make_base(size: int) -> Image.Image:
    """Render the icon at `size` pixels (power-of-two canvas)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Vertical gradient background.
    for y in range(size):
        t = y / max(size - 1, 1)
        color = tuple(int(TOP_COLOR[i] + (BOTTOM_COLOR[i] - TOP_COLOR[i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color + (255,))

    # Rounded-corner mask.
    radius = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    img.putalpha(mask)

    # Letter "P" (stem + bowl).
    w = max(int(size * 0.09), 2)
    left = int(size * 0.32)
    top = int(size * 0.26)
    bottom = int(size * 0.76)
    draw.line([(left, top), (left, bottom)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    bowl_bottom = int(size * 0.56)
    bowl_right = int(size * 0.70)
    center_x = (left + bowl_right) // 2
    draw.line([(left, top), (center_x, top)], fill=STROKE_COLOR + (255,), width=w)
    draw.arc([left, top, bowl_right, bowl_bottom], -90, 90, fill=STROKE_COLOR + (255,), width=w)
    draw.line([(center_x, bowl_bottom), (left, bowl_bottom)], fill=STROKE_COLOR + (255,), width=w)

    # Document text lines.
    line_h = max(int(size * 0.035), 2)
    line_w = int(size * 0.44)
    x0 = (size - line_w) // 2
    for i, y in enumerate((int(size * 0.66), int(size * 0.74), int(size * 0.82))):
        width = line_w if i < 2 else int(line_w * 0.6)
        draw.rounded_rectangle([x0, y, x0 + width, y + line_h], radius=line_h // 2, fill=LINE_COLOR + (255,))
    return img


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

    make_base(1024).save(OUT_DIR / "icon.icns", format="ICNS")
    print("wrote icon.icns")


if __name__ == "__main__":
    main()
