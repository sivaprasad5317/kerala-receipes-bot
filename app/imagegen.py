"""Cloudflare Workers AI (FLUX.1 schnell) image generation + Pillow post-processing."""
from __future__ import annotations

import base64
import io
import logging
from typing import Callable

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from . import http
from .config import IMAGE_SIZE, JPEG_QUALITY, STYLE_SUFFIX

log = logging.getLogger(__name__)

MODEL = "@cf/black-forest-labs/flux-1-schnell"
API_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/" + MODEL
MAX_PROMPT = 2048  # model limit


class ImageGenError(Exception):
    pass


def build_prompt(prompt: str) -> str:
    base = prompt.strip().rstrip(".")
    full = f"{base}. {STYLE_SUFFIX}"
    if len(full) > MAX_PROMPT:
        base = base[: MAX_PROMPT - len(STYLE_SUFFIX) - 2].rstrip()
        full = f"{base}. {STYLE_SUFFIX}"
    return full


class ImageGen:
    def __init__(self, account_id: str, api_token: str, steps: int = 6,
                 session: requests.Session | None = None, on_call: Callable[[], None] | None = None):
        self.account_id = account_id
        self.api_token = api_token
        self.steps = max(1, min(8, steps))
        self.session = session or requests.Session()
        self.on_call = on_call or (lambda: None)

    def generate(self, prompt: str) -> bytes:
        """Return raw image bytes (as delivered by the model)."""
        self.on_call()
        resp = http.request(
            self.session, "POST", API_URL.format(account=self.account_id),
            headers={"Authorization": f"Bearer {self.api_token}"},
            json={"prompt": build_prompt(prompt), "steps": self.steps},
            retries=2, timeout=120,
        )
        ctype = resp.headers.get("Content-Type", "")
        if resp.status_code == 200 and ctype.startswith("image/"):
            return resp.content
        try:
            data = resp.json()
        except ValueError:
            raise ImageGenError(f"Workers AI HTTP {resp.status_code}: unexpected response")
        if resp.status_code != 200 or not data.get("success", True):
            errs = "; ".join(str(e.get("message", e)) for e in data.get("errors", [])) or resp.text[:200]
            raise ImageGenError(f"Workers AI HTTP {resp.status_code}: {http.redact(errs)}")
        b64 = (data.get("result") or {}).get("image")
        if not b64:
            raise ImageGenError("Workers AI returned no image")
        try:
            return base64.b64decode(b64)
        except ValueError as exc:
            raise ImageGenError(f"Could not decode image: {exc}")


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
        raise ImageGenError(f"Not a readable image: {exc}")
    img = add_watermark(smart_fit(img), watermark)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    return out.getvalue()
