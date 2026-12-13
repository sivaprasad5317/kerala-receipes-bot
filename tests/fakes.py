"""Test doubles for App-level tests. Client-level tests mock HTTP with `responses`."""
from __future__ import annotations

import io
from datetime import datetime

from PIL import Image

from app.config import IST, Settings
from app.main import App
from app.models import DraftContent, NewDishDraft
from app.sheets import SheetStore
from app.telegram_bot import Telegram

IG_CAPTION = ("Nalla choodulla puttum kadalayum, ithilum valiya sneham undo? 🥥\n"
              "Steamed in a bamboo kutti, just like ammede kai.\nSave this for Sunday breakfast!\n\n"
              + " ".join(f"#keralafood{i}" for i in range(18)))
FB_CAPTION = ("Sunday mornings in our tharavad always smelled of puttu and kadala curry.\n"
              "Ingredients:\n- 2 cups puttu podi\n- 1 cup coconut\n- salt\n"
              "1. Wet the flour\n2. Layer with coconut\n3. Steam 8 minutes\n4. Serve hot\n"
              "Who else loves this? #keralafood")


def dt(day: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def png_bytes(size=(1024, 1024), color=(200, 120, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def full_settings(**kw) -> Settings:
    base = dict(telegram_bot_token="1:x", telegram_chat_id="42", gemini_api_key="g", cf_account_id="acc",
                cf_api_token="cf", google_service_account_json="{}", sheet_id="sheet", meta_page_token="tok",
                page_id="111", ig_user_id="222", github_token="gh", github_repository="me/repo",
                page_name="Test Page", ig_handle="@testpage")
    base.update(kw)
    return Settings(**base)


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class FakeTG:
    enabled = True

    def __init__(self, chat_id="42"):
        self.chat_id = chat_id
        self.sent: list[tuple[str, object]] = []
        self.photos: list[tuple[object, str]] = []
        self.updates: list[dict] = []
        self.removed: list[int] = []
        self._real = Telegram("1:x", chat_id)

    def send(self, text, buttons=None, plain=False):
        self.sent.append((text, buttons))
        return len(self.sent)

    def send_photo(self, photo, caption="", buttons=None):
        self.photos.append((photo, caption))
        return 1

    def get_updates(self, offset):
        return [u for u in self.updates if u["update_id"] >= offset]

    def is_from_owner(self, u):
        return self._real.is_from_owner(u)

    def download_file(self, file_id):
        self.downloaded = file_id
        return png_bytes((900, 1200), (180, 140, 90))

    def answer_callback(self, cid, text=""):
        pass

    def remove_buttons(self, mid):
        self.removed.append(mid)

    @property
    def texts(self) -> str:
        return "\n---\n".join(t for t, _ in self.sent)


class FakeGemini:
    def __init__(self):
        self.on_call = lambda: None
        self.drafts = 0
        self.suggestions = 0

    def draft(self, recipe, fmt="photo", avoid=None):
        self.last_fmt, self.last_avoid = fmt, avoid
        self.on_call()
        self.drafts += 1
        return DraftContent(instagram_caption=IG_CAPTION, facebook_caption=FB_CAPTION,
                            image_prompt=f"{recipe.recipe_name} on a banana leaf, overhead shot")

    def draft_new(self, existing, fmt="photo", pillar="", avoid=None):
        self.last_fmt, self.last_pillar, self.last_avoid = fmt, pillar, avoid
        self.on_call()
        self.suggestions += 1
        name = f"Gemini Dish {self.suggestions}"
        return NewDishDraft(recipe_name=name, malayalam_name="ടെസ്റ്റ്", instagram_caption=IG_CAPTION,
                            facebook_caption=FB_CAPTION, image_prompt=f"{name} on a banana leaf, overhead shot")


class FakeStorage:
    def __init__(self):
        self.uploads: list[str] = []

    def upload(self, path, data, message):
        self.uploads.append(path)
        return f"https://raw.githubusercontent.com/me/repo/main/{path}"


class FakeMeta:
    def __init__(self):
        self.fb_fail = None
        self.ig_fail = None
        self.ig_quota = (0, 50)
        self.fb_posts: list[str] = []
        self.ig_posts: list[str] = []
        self.last_fb_id = self.last_ig_id = ""
        self.fb_stats: dict[str, dict] = {}
        self.ig_stats: dict[str, dict] = {}
        self.stats_fail = None

    def post_facebook(self, url, msg):
        if self.fb_fail:
            raise RuntimeError(self.fb_fail)
        self.fb_posts.append(url)
        self.last_fb_id = f"111_{len(self.fb_posts)}"
        return f"https://facebook.com/p/{len(self.fb_posts)}"

    def ig_quota_ok(self):
        usage, total = self.ig_quota
        ok = usage < total - 5
        return ok, (f"{usage}/{total}" if ok else f"Instagram API publishing quota nearly used ({usage}/{total} in 24h)")

    def post_instagram(self, url, caption):
        if self.ig_fail:
            raise RuntimeError(self.ig_fail)
        self.ig_posts.append(url)
        self.last_ig_id = f"ig{len(self.ig_posts)}"
        return f"https://instagram.com/p/{len(self.ig_posts)}"

    def post_facebook_reel(self, video, description):
        if self.fb_fail:
            raise RuntimeError(self.fb_fail)
        self.fb_posts.append(f"reel:{len(video)}")
        self.last_fb_id = f"vid{len(self.fb_posts)}"
        return f"https://facebook.com/reel/{len(self.fb_posts)}"

    def post_instagram_reel(self, video, caption):
        self.ig_posts.append(f"reel:{len(video)}")
        self.last_ig_id = f"ig{len(self.ig_posts)}"
        return f"https://instagram.com/reel/{len(self.ig_posts)}"

    def fb_reel_stats(self, video_id):
        return {"views": 0, "reactions": 0, "comments": 0, "shares": 0, "avg_watch_ms": 0, "follows": 0,
                **self.fb_stats.get(video_id, {})}

    def fb_post_stats(self, post_id):
        if self.stats_fail:
            raise RuntimeError(self.stats_fail)
        return {"views": 0, "viewers": 0, "reactions": 0, "comments": 0, "shares": 0, **self.fb_stats.get(post_id, {})}

    def ig_media_stats(self, media_id):
        return {"views": 0, "reach": 0, "saves": 0, "shares": 0, "interactions": 0, **self.ig_stats.get(media_id, {})}


def make_app(now: datetime, settings: Settings | None = None, dry_run=False):
    clock = Clock(now)
    store = SheetStore.in_memory()
    app = App(settings or full_settings(), store, FakeTG(), FakeGemini(), FakeStorage(), FakeMeta(),
              now_fn=clock, dry_run=dry_run)
    return app, clock


def photo_msg(update_id, caption=None, as_document=False, reply_to=None):
    m = {"message_id": update_id, "chat": {"id": 42}}
    if as_document:
        m["document"] = {"file_id": "doc1", "mime_type": "image/jpeg"}
    else:
        m["photo"] = [{"file_id": "small"}, {"file_id": "big"}]
    if caption is not None:
        m["caption"] = caption
    if reply_to is not None:
        m["reply_to_message"] = reply_to if isinstance(reply_to, dict) else {"message_id": reply_to}
    return {"update_id": update_id, "message": m}


def msg(update_id: int, text: str, chat_id: int = 42) -> dict:
    return {"update_id": update_id, "message": {"message_id": update_id, "chat": {"id": chat_id}, "text": text}}


def button(update_id: int, data: str, chat_id: int = 42) -> dict:
    return {"update_id": update_id, "callback_query": {"id": f"cb{update_id}", "data": data,
            "from": {"id": chat_id}, "message": {"message_id": 99, "chat": {"id": chat_id}}}}


def video_msg(update_id, caption=None, duration=25, size=8_000_000, width=720, height=1280, reply_to=None):
    m = {"message_id": update_id, "chat": {"id": 42},
         "video": {"file_id": f"vid{update_id}", "duration": duration, "file_size": size,
                   "width": width, "height": height}}
    if caption is not None:
        m["caption"] = caption
    if reply_to is not None:
        m["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": update_id, "message": m}
