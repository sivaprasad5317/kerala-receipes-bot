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
        self.version = version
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

    # ---- Reels (your video bytes are uploaded directly; nothing is hosted publicly) ----
    # Flow per Meta's docs (checked 13 Dec 2026): Facebook /video_reels start -> rupload -> finish;
    # Instagram /media REELS upload_type=resumable -> rupload -> poll -> /media_publish.
    REEL_POLL_TIMEOUT = 600

    def _rupload(self, url: str, video: bytes) -> None:
        resp = http.request(self.session, "POST", url, retry_post=False, timeout=300, data=video,
                            headers={"Authorization": f"OAuth {self.token}", "offset": "0",
                                     "file_size": str(len(video)), "Content-Type": "application/octet-stream"})
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or not body.get("success", True) or "error" in body:
            msg = (body.get("error") or {}).get("message") or body.get("debug_info", {}).get("message") \
                or f"HTTP {resp.status_code}"
            raise MetaError(f"video upload failed: {http.redact(str(msg))}")

    def post_facebook_reel(self, video: bytes, description: str) -> str:
        start = self._req("POST", f"{self.page_id}/video_reels", retry_post=False, upload_phase="start")
        video_id = start["video_id"]
        self._rupload(start.get("upload_url") or
                      f"https://rupload.facebook.com/video-upload/{self.version}/{video_id}", video)
        self._req("POST", f"{self.page_id}/video_reels", retry_post=False, upload_phase="finish",
                  video_id=video_id, video_state="PUBLISHED", description=description)
        self.last_fb_id = video_id
        deadline = time.monotonic() + self.REEL_POLL_TIMEOUT
        while True:
            status = (self._req("GET", video_id, fields="status").get("status") or {})
            state = status.get("video_status")
            if state in ("ready", "published"):
                break
            if state in ("error", "upload_failed", "expired"):
                raise MetaError(f"Facebook could not process the Reel (status {state})")
            if time.monotonic() > deadline:
                return f"https://www.facebook.com/reel/{video_id} (still processing)"
            http.sleep(self.poll_interval)
        try:
            link = self._req("GET", video_id, fields="permalink_url").get("permalink_url", "")
        except MetaError:
            link = ""
        if link.startswith("/"):
            link = "https://www.facebook.com" + link
        return link or f"https://www.facebook.com/reel/{video_id}"

    def post_instagram_reel(self, video: bytes, caption: str) -> str:
        existing = self.find_recent_ig(caption)
        if existing:
            log.info("Instagram Reel already exists, not posting again")
            return existing
        body = self._req("POST", f"{self.ig_user_id}/media", retry_post=False, media_type="REELS",
                         upload_type="resumable", caption=caption, share_to_feed="true")
        container = body["id"]
        self._rupload(body.get("uri") or
                      f"https://rupload.facebook.com/ig-api-upload/{self.version}/{container}", video)
        deadline = time.monotonic() + self.REEL_POLL_TIMEOUT
        while True:
            status = self._req("GET", container, fields="status_code,status").get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                raise MetaError(f"Instagram could not process the Reel (status {status})")
            if time.monotonic() > deadline:
                raise MetaError("Instagram Reel not ready in time")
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
            if isinstance(v, dict):  # e.g. likes by reaction type
                v = sum(x for x in v.values() if isinstance(x, (int, float)))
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

    REEL_METRICS = ("blue_reels_play_count,post_video_avg_time_watched,post_video_followers,"
                    "post_video_social_actions,post_video_likes_by_reaction_type")

    def fb_reel_stats(self, video_id: str) -> dict[str, int]:
        """Facebook Reels report plays and watch time through video_insights (needs read_insights)."""
        ins = self._insight_values(self._req("GET", f"{video_id}/video_insights", metric=self.REEL_METRICS))
        return {"views": ins.get("blue_reels_play_count", 0), "reactions": ins.get("post_video_likes_by_reaction_type", 0),
                "comments": 0, "shares": ins.get("post_video_social_actions", 0),  # comments + shares together
                "avg_watch_ms": ins.get("post_video_avg_time_watched", 0), "follows": ins.get("post_video_followers", 0)}

    def ig_media_stats(self, media_id: str) -> dict[str, int]:
        """Needs instagram_manage_insights on the token."""
        ins = self._insight_values(self._req("GET", f"{media_id}/insights", metric=self.IG_METRICS))
        return {"views": ins.get("views", 0), "reach": ins.get("reach", 0), "saves": ins.get("saved", 0),
                "shares": ins.get("shares", 0), "interactions": ins.get("total_interactions", 0)}
