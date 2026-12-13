"""Meta Graph API: Facebook Page photo posts and Instagram content publishing."""
from __future__ import annotations

import logging
import re
import time

import requests

from . import http
from .config import IG_QUOTA_MARGIN

log = logging.getLogger(__name__)


class MetaError(Exception):
    pass


def _fingerprint(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()[:120]


class Meta:
    def __init__(self, token: str, page_id: str, ig_user_id: str, version: str = "v25.0",
                 session: requests.Session | None = None, poll_interval: float = 5, poll_timeout: float = 300):
        self.token = token
        self.page_id = page_id
        self.ig_user_id = ig_user_id
        self.base = f"https://graph.facebook.com/{version}/"
        self.session = session or requests.Session()
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.last_fb_id = ""  # ids of the last post, saved so results can be read back later
        self.last_ig_id = ""

    def _req(self, method: str, path: str, retry_post: bool = True, **params) -> dict:
        params["access_token"] = self.token
        kw = {"params": params} if method == "GET" else {"data": params}
        resp = http.request(self.session, method, self.base + path, retry_post=retry_post, **kw)
        try:
            body = resp.json()
        except ValueError:
            raise MetaError(f"{method} {path}: HTTP {resp.status_code}")
        if resp.status_code != 200 or "error" in body:
            err = body.get("error", {})
            msg = err.get("error_user_msg") or err.get("message") or f"HTTP {resp.status_code}"
            if err.get("code") == 190:
                msg += " (access token expired or invalid: create a new long-lived Page token)"
            raise MetaError(f"{path.split('/')[-1] or path}: {http.redact(msg)}")
        return body

    # ---- Facebook -----------------------------------------------------------
    def find_recent_fb(self, message: str) -> str | None:
        """Idempotency: return the permalink if this caption was already posted."""
        key = _fingerprint(message)
        try:
            data = self._req("GET", f"{self.page_id}/posts", fields="message,permalink_url", limit=10)
        except MetaError as exc:
            log.warning("Could not check recent Facebook posts: %s", exc)
            return None
        for post in data.get("data", []):
            if key and _fingerprint(post.get("message", "")) == key:
                return post.get("permalink_url") or f"https://www.facebook.com/{post.get('id')}"
        return None

    def post_facebook(self, image_url: str, message: str) -> str:
        existing = self.find_recent_fb(message)
        if existing:
            log.info("Facebook post already exists, not posting again")
            return existing
        body = self._req("POST", f"{self.page_id}/photos", retry_post=False,
                         url=image_url, message=message, published="true")
        post_id = body.get("post_id") or f"{self.page_id}_{body.get('id')}"
        self.last_fb_id = post_id
        try:
            return self._req("GET", post_id, fields="permalink_url").get("permalink_url") \
                or f"https://www.facebook.com/{post_id}"
        except MetaError:
            return f"https://www.facebook.com/{post_id}"

    # ---- Instagram ----------------------------------------------------------
    def ig_quota(self) -> tuple[int, int]:
        body = self._req("GET", f"{self.ig_user_id}/content_publishing_limit", fields="config,quota_usage")
        item = (body.get("data") or [{}])[0]
        usage = int(item.get("quota_usage", 0) or 0)
        total = int((item.get("config") or {}).get("quota_total", 50) or 50)
        return usage, total

    def ig_quota_ok(self) -> tuple[bool, str]:
        usage, total = self.ig_quota()
        if usage >= total - IG_QUOTA_MARGIN:
            return False, f"Instagram API publishing quota nearly used ({usage}/{total} in 24h)"
        return True, f"{usage}/{total}"

    def find_recent_ig(self, caption: str) -> str | None:
        key = _fingerprint(caption)
        try:
            data = self._req("GET", f"{self.ig_user_id}/media", fields="caption,permalink", limit=10)
        except MetaError as exc:
            log.warning("Could not check recent Instagram posts: %s", exc)
            return None
        for m in data.get("data", []):
            if key and _fingerprint(m.get("caption", "")) == key:
                return m.get("permalink")
        return None

    def post_instagram(self, image_url: str, caption: str) -> str:
        existing = self.find_recent_ig(caption)
        if existing:
            log.info("Instagram post already exists, not posting again")
            return existing
        container = self._req("POST", f"{self.ig_user_id}/media", image_url=image_url, caption=caption)["id"]
        deadline = time.monotonic() + self.poll_timeout
        while True:
            status = self._req("GET", container, fields="status_code,status").get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                raise MetaError(f"Instagram could not process the image (status {status})")
            if time.monotonic() > deadline:
                raise MetaError("Instagram media container not ready in time")
            http.sleep(self.poll_interval)
        media_id = self._req("POST", f"{self.ig_user_id}/media_publish", retry_post=False,
                             creation_id=container)["id"]
        self.last_ig_id = media_id
        try:
            return self._req("GET", media_id, fields="permalink").get("permalink") or \
                f"https://www.instagram.com/ (media id {media_id})"
        except MetaError:
            return f"https://www.instagram.com/ (media id {media_id})"

    # ---- results ------------------------------------------------------------
    # Metric names checked against Meta's docs on 13 Dec 2026: post_impressions* were replaced by
    # post_media_view (Nov 2025); Instagram "impressions" is gone for new media, "views" replaces it.
    FB_METRICS = "post_media_view,post_total_media_view_unique"
    IG_METRICS = "views,reach,saved,shares,total_interactions"

    @staticmethod
    def _insight_values(body: dict) -> dict[str, int]:
        out = {}
        for item in body.get("data", []):
            values = item.get("values") or [{}]
            v = values[-1].get("value", item.get("total_value", {}).get("value"))
            if isinstance(v, (int, float)):
                out[item.get("name", "")] = int(v)
        return out

    def fb_post_stats(self, post_id: str) -> dict[str, int]:
        """Views (needs read_insights), plus reactions, comments and shares (pages_read_engagement)."""
        out: dict[str, int] = {}
        body = self._req("GET", post_id, fields="reactions.summary(total_count).limit(0),"
                                                "comments.summary(total_count).limit(0),shares")
        out["reactions"] = int(((body.get("reactions") or {}).get("summary") or {}).get("total_count", 0))
        out["comments"] = int(((body.get("comments") or {}).get("summary") or {}).get("total_count", 0))
        out["shares"] = int((body.get("shares") or {}).get("count", 0))
        ins = self._insight_values(self._req("GET", f"{post_id}/insights", metric=self.FB_METRICS))
        out["views"] = ins.get("post_media_view", 0)
        out["viewers"] = ins.get("post_total_media_view_unique", 0)
        return out

    def ig_media_stats(self, media_id: str) -> dict[str, int]:
        """Needs instagram_manage_insights on the token."""
        ins = self._insight_values(self._req("GET", f"{media_id}/insights", metric=self.IG_METRICS))
        return {"views": ins.get("views", 0), "reach": ins.get("reach", 0), "saves": ins.get("saved", 0),
                "shares": ins.get("shares", 0), "interactions": ins.get("total_interactions", 0)}
