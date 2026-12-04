"""Test doubles for App-level tests. Client-level tests mock HTTP with `responses`."""
from __future__ import annotations

import io
from datetime import datetime

from PIL import Image

from app.config import IST, Settings
from app.main import App
from app.models import DishSuggestion, DraftContent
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

    def send(self, text, buttons=None):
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

    def draft(self, recipe):
        self.on_call()
        self.drafts += 1
        return DraftContent(instagram_caption=IG_CAPTION, facebook_caption=FB_CAPTION,
                            image_prompt=f"{recipe.recipe_name} on a banana leaf, overhead shot")

    def suggest_dish(self, existing):
        self.on_call()
        self.suggestions += 1
        return DishSuggestion(recipe_name=f"Gemini Dish {self.suggestions}", malayalam_name="ടെസ്റ്റ്")


class FakeImageGen:
    def __init__(self):
        self.on_call = lambda: None
        self.calls = 0

    def generate(self, prompt):
        self.on_call()
        self.calls += 1
        return png_bytes()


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

    def post_facebook(self, url, msg):
        if self.fb_fail:
            raise RuntimeError(self.fb_fail)
        self.fb_posts.append(url)
        return f"https://facebook.com/p/{len(self.fb_posts)}"

    def ig_quota_ok(self):
        usage, total = self.ig_quota
        ok = usage < total - 5
        return ok, (f"{usage}/{total}" if ok else f"Instagram API publishing quota nearly used ({usage}/{total} in 24h)")

    def post_instagram(self, url, caption):
        if self.ig_fail:
            raise RuntimeError(self.ig_fail)
        self.ig_posts.append(url)
        return f"https://instagram.com/p/{len(self.ig_posts)}"


def make_app(now: datetime, settings: Settings | None = None, dry_run=False,
             slots: str | None = "13:00,19:30", limit: int | None = 2):
    """Logic tests pin a simple 2-slot day; pass slots=None, limit=None for the real defaults."""
    clock = Clock(now)
    store = SheetStore.in_memory()
    if slots is not None:
        store.set_config("post_slots", slots)
    if limit is not None:
        store.set_config("max_posts_per_day", limit)
    app = App(settings or full_settings(), store, FakeTG(), FakeGemini(), FakeImageGen(), FakeStorage(),
              FakeMeta(), now_fn=clock, dry_run=dry_run)
    return app, clock


def msg(update_id: int, text: str, chat_id: int = 42) -> dict:
    return {"update_id": update_id, "message": {"message_id": update_id, "chat": {"id": chat_id}, "text": text}}


def button(update_id: int, data: str, chat_id: int = 42) -> dict:
    return {"update_id": update_id, "callback_query": {"id": f"cb{update_id}", "data": data,
            "from": {"id": chat_id}, "message": {"message_id": 99, "chat": {"id": chat_id}}}}
