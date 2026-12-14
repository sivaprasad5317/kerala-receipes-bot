"""Optional link to Life OS (Siva's planner): after each successful post, tell Life OS what went out.

One way, data only. Life OS never calls this bot, and this bot never reads anything back. A failure here is
logged and ignored: it can never stop, delay or undo a post. Off unless LIFEOS_HOOK_URL and LIFEOS_HOOK_SECRET
are both set.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

import requests

from .http import redact

log = logging.getLogger(__name__)

# The bot's formats -> Life OS formats (Life OS knows reel, photo, carousel, video, story).
FORMAT_MAP = {"reel": "reel", "photo": "photo", "recipe_card": "photo", "text": "photo"}


class LifeOSLink:
    def __init__(self, url: str, secret: str, fb_brand: str, ig_brand: str,
                 post: Callable[..., requests.Response] | None = None):
        self.url = url.rstrip("/")
        self.secret = secret
        self.brands = {"facebook": fb_brand, "instagram": ig_brand}
        self._post = post or requests.post

    @classmethod
    def from_settings(cls, s) -> "LifeOSLink | None":
        if not (s.lifeos_hook_url and s.lifeos_hook_secret):
            return None
        if not s.lifeos_hook_url.startswith("https://"):
            log.warning("LIFEOS_HOOK_URL must start with https://; Life OS link is off")
            return None
        return cls(s.lifeos_hook_url, s.lifeos_hook_secret, s.lifeos_fb_brand, s.lifeos_ig_brand)

    def report(self, platform: str, post_id: str, url: str, title: str, fmt: str, at: datetime,
               image_origin: str = "") -> bool:
        """Returns True if Life OS took it. Never raises."""
        brand = self.brands.get(platform, "")
        if not brand or not post_id or not title:
            return False
        body = {"brand": brand, "platform": platform, "post_id": str(post_id), "title": title[:200],
                "format": FORMAT_MAP.get(fmt or "photo", "photo"), "posted_at": at.isoformat()}
        if url and url.startswith("https://"):
            body["url"] = url
        if image_origin in ("ai", "own"):
            body["image_origin"] = image_origin
        try:
            r = self._post(self.url, json=body, timeout=10,
                           headers={"Authorization": f"Bearer {self.secret}"})
            if r.status_code == 200:
                return True
            log.warning("Life OS didn't take the %s post (HTTP %s)", platform, r.status_code)
        except Exception as exc:  # noqa: BLE001 - never let this affect posting
            log.warning("Life OS link failed for the %s post: %s", platform, redact(exc))
        return False
