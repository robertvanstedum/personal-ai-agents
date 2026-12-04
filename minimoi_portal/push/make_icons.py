"""Make the Home Screen icons for phone notifications (#787): an orange "mm" in Playfair Display on the portal's deep green.

Run from the repo root: python3 -m minimoi_portal.push.make_icons (needs Pillow; not run in the image). Writes minimoi_portal/push/static/icons/. The mark sits
inside the middle 80 %, so the same art serves as a maskable icon. The badge is white on transparent (Android shows it
in the status bar)."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]          # minimoi_portal/push/ -> repo root
OUT = ROOT / "minimoi_portal/push/static/icons"
FONT = ROOT / "core/founders_ui/static/fonts/playfair-display-600.ttf"
GREEN, ORANGE, CREAM = (11, 44, 36, 255), (199, 103, 54, 255), (247, 240, 228, 255)


def mark(size, *, background, ink, ring):
    scale = 4                                   # draw large, then shrink: smooth edges
    big = size * scale
    img = Image.new("RGBA", (big, big), background)
    draw = ImageDraw.Draw(img)
    if ring:
        r = big * 0.36
        c = big / 2
        draw.ellipse((c - r, c - r, c + r, c + r), outline=ring, width=max(2, int(big * 0.018)))
    font = ImageFont.truetype(str(FONT), int(big * 0.34))
    words = "mm"
    box = draw.textbbox((0, 0), words, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    draw.text(((big - w) / 2 - box[0], (big - h) / 2 - box[1]), words, font=font, fill=ink)
    return img.resize((size, size), Image.LANCZOS)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for size, name in ((192, "icon-192.png"), (512, "icon-512.png"), (180, "apple-touch-icon.png")):
        mark(size, background=GREEN, ink=CREAM, ring=ORANGE).convert("RGB").save(OUT / name, optimize=True)
    mark(96, background=(0, 0, 0, 0), ink=(255, 255, 255, 255), ring=None).save(OUT / "badge-96.png", optimize=True)


if __name__ == "__main__":
    main()
