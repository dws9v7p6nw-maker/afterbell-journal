"""Draws the app icons (plain Pillow): python scripts/icons.py"""
from PIL import Image, ImageDraw

def icon(size, name):
    k = 8
    im = Image.new("RGB", (size * k, size * k), "#000000")
    d = ImageDraw.Draw(im)
    pts = [(x * size * k, y * size * k) for x, y in ((.24, .66), (.42, .48), (.55, .58), (.76, .34))]
    w = int(size * k * .065)
    d.line(pts, fill="#dbdbdb", width=w, joint="curve")
    for x, y in pts:
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill="#dbdbdb")
    im.resize((size, size), Image.LANCZOS).save(f"public/{name}.png", optimize=True)

for size, name in ((192, "icon-192"), (512, "icon-512"), (180, "apple-touch-icon")):
    icon(size, name)
