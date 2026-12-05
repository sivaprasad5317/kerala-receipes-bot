"""Turns the photo you send on Telegram into a 1080x1350 JPEG for Instagram/Facebook (Pillow)."""
from __future__ import annotations

import io
import logging

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .config import IMAGE_SIZE, JPEG_QUALITY

log = logging.getLogger(__name__)


class ImageError(Exception):
    pass


def smart_fit(img: Image.Image, size: tuple[int, int] = IMAGE_SIZE, max_crop: float = 0.12) -> Image.Image:
    """Fit to `size` by cropping a little (at most `max_crop` of a side) and filling
    any remaining gap with a blurred, slightly darkened copy of the image."""
    W, H = size
    img = img.convert("RGB")
    w, h = img.size
    contain = min(W / w, H / h)
    cover = max(W / w, H / h)
    scale = min(cover, contain / (1 - max_crop))
    fg = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    # centre-crop the foreground to the canvas
    fw, fh = fg.size
    left, top = max(0, (fw - W) // 2), max(0, (fh - H) // 2)
    fg = fg.crop((left, top, left + min(fw, W), top + min(fh, H)))
    if fg.size == (W, H):
        return fg
    bg = img.resize((round(w * cover), round(h * cover)), Image.LANCZOS)
    bw, bh = bg.size
    bg = bg.crop(((bw - W) // 2, (bh - H) // 2, (bw - W) // 2 + W, (bh - H) // 2 + H))
    bg = ImageEnhance.Brightness(bg.filter(ImageFilter.GaussianBlur(40))).enhance(0.85)
    bg.paste(fg, ((W - fg.size[0]) // 2, (H - fg.size[1]) // 2))
    return bg


def add_watermark(img: Image.Image, text: str) -> Image.Image:
    if not text:
        return img
    img = img.convert("RGBA")
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    size = max(18, img.size[0] // 40)
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        font = ImageFont.load_default()
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
    margin = size
    pos = (img.size[0] - (x1 - x0) - margin, img.size[1] - (y1 - y0) - margin)
    draw.text((pos[0] + 1, pos[1] + 1), text, font=font, fill=(0, 0, 0, 70))
    draw.text(pos, text, font=font, fill=(255, 255, 255, 120))
    return Image.alpha_composite(img, layer).convert("RGB")


def to_post_jpeg(raw: bytes, watermark: str = "") -> bytes:
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
        img = ImageOps.exif_transpose(img)  # phone photos: honour the camera's rotation
    except Exception as exc:
        raise ImageError(f"Not a readable image: {exc}")
    img = add_watermark(smart_fit(img), watermark)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    return out.getvalue()
