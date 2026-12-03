"""Draws AppIcon.icns from the iPhone app's 1024 px icon, in the macOS icon shape."""
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

S, BODY = 1024, 824


def squircle(size: int) -> Image.Image:
    big = size * 4
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 0.2245, fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def icon(art: Path) -> Image.Image:
    body = Image.open(art).convert("RGBA").resize((BODY, BODY), Image.LANCZOS)
    mask = squircle(BODY)
    off = (S - BODY) // 2
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 90), (off, off + 10), mask)
    out = shadow.filter(ImageFilter.GaussianBlur(14))
    out.paste(body, (off, off), mask)
    return out


art, out = Path(sys.argv[1]), Path(sys.argv[2])
iconset = out.with_suffix(".iconset")
iconset.mkdir(parents=True, exist_ok=True)
big = icon(art)
for size in (16, 32, 128, 256, 512):
    big.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
    big.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True)
big.save(out.with_suffix(".png"))
