"""End-to-end rehearsal with EVERY external API mocked (no keys, no network, no cost).

Uses the real clients (Gemini, GitHub, Telegram, Meta) with HTTP intercepted
by `responses`, an in-memory Sheet and a fake clock:

  10:00  you send /add Puttu and kadala: you get the 2 captions and the image prompt
  10:20  you reply to the prompt with your ChatGPT image: it's posted to Facebook + Instagram
  10:30  /new with --dry-run: Gemini picks a dish, your photo arrives, nothing is published

    python scripts/dry_run_mocked.py
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import sys
from collections import Counter
from datetime import datetime
from urllib.parse import parse_qs

import responses
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import http  # noqa: E402
from app.config import IST, Settings  # noqa: E402
from app.gemini import Gemini  # noqa: E402
from app.main import App  # noqa: E402
from app.meta import Meta  # noqa: E402
from app.sheets import SheetStore  # noqa: E402
from app.storage import GitHubStorage, LocalStorage  # noqa: E402
from app.telegram_bot import Telegram  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dry_run_output")
TAGS = " ".join(f"#{t}" for t in (
    "keralafood", "malayali", "puttu", "kadalacurry", "keralabreakfast", "godsowncountry", "nadanfood",
    "southindianfood", "gulfmalayali", "dubaimalayali", "homecooking", "ammaspecial", "keralarecipes",
    "indianfood", "foodstagram", "breakfastideas", "vegetarian"))


def fake_photo() -> bytes:
    img = Image.new("RGB", (1024, 1024), (46, 90, 40))
    d = ImageDraw.Draw(img)
    d.ellipse((212, 212, 812, 812), fill=(235, 228, 210))
    d.ellipse((330, 330, 694, 694), fill=(150, 75, 30))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class World:
    """Holds scripted Telegram updates and records every outgoing message."""

    def __init__(self):
        self.updates: list[dict] = []
        self.telegram_out: list[str] = []
        self.sent_ids: list[int] = []
        self.next_msg_id = 100

    def install(self, rsps: responses.RequestsMock) -> None:
        def gemini(req):
            prompt = json.loads(req.body)["contents"][0]["parts"][0]["text"]
            if "Pick ONE" in prompt:
                ideas = [("Kappa and Meen Curry", "കപ്പയും മീൻ കറിയും"), ("Avial", "അവിയൽ"),
                         ("Pazham Pori", "പഴം പൊരി"), ("Palada Payasam", "പാലട പായസം"),
                         ("Appam and Stew", "അപ്പവും സ്റ്റൂവും"), ("Erissery", "എരിശ്ശേരി"),
                         ("Unniyappam", "ഉണ്ണിയപ്പം"), ("Karimeen Pollichathu", "കരിമീൻ പൊള്ളിച്ചത്")]
                taken = prompt.split("must NOT be any of these (already on the page):")[1].split("\n")[0]
                name, ml = next(i for i in ideas if i[0] not in taken)
                extra = {"recipe_name": name, "malayalam_name": ml, "notes": "a Kerala favourite"}
                dish = name
            else:
                extra = {}
                dish = re.search(r"Dish: (.+)", prompt).group(1)
            data = {**extra,
                "instagram_caption": f"One plate of {dish} and you're back in your amma's kitchen. 🤍\n"
                                     "Soft, steaming and full of fresh coconut.\n"
                                     "The breakfast every Malayali abroad misses most.\n"
                                     "Save this and share it with someone who's far from home.\n\n" + TAGS,
                "facebook_caption": f"{dish}: some mornings just smell like home. On a banana leaf, "
                                    "the whole family around the table...\n\nIngredients:\n- 2 cups rice flour"
                                    "\n- 1 cup grated coconut\n- Salt\n\n1. Wet the flour\n2. Layer with "
                                    "coconut\n3. Steam 8 minutes\n4. Serve hot\n\nWhat's your favourite "
                                    "combo? #keralafood #malayali",
                "image_prompt": f"{dish} served on a fresh banana leaf with a steel tumbler of chaya, "
                                "overhead shot, morning window light",
            }
            return 200, {}, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}],
                                        "usageMetadata": {"totalTokenCount": 1300}})

        def telegram(req):
            method = req.url.rsplit("/", 1)[-1]
            if method == "getUpdates":
                offset = int(parse_qs(req.body)["offset"][0])
                return 200, {}, json.dumps({"ok": True, "result": [u for u in self.updates
                                                                   if u["update_id"] >= offset]})
            if method in ("sendMessage", "sendPhoto"):
                body = req.body if isinstance(req.body, str) else req.body.decode("utf-8", "replace")
                if method == "sendMessage":
                    text = parse_qs(body)["text"][0]
                else:
                    m = re.search(r'name="caption"\r\n\r\n(.*?)\r\n--', body, re.S)
                    text = "[photo] " + (m.group(1) if m else "")
                self.telegram_out.append(text)
                self.next_msg_id += 1
                self.sent_ids.append(self.next_msg_id)
                return 200, {}, json.dumps({"ok": True, "result": {"message_id": self.next_msg_id}})
            if method == "getFile":
                return 200, {}, json.dumps({"ok": True, "result": {"file_path": "photos/file_1.jpg"}})
            return 200, {}, json.dumps({"ok": True, "result": True})

        rsps.add_callback("POST", re.compile(r"https://generativelanguage\.googleapis\.com/.*"), callback=gemini)
        rsps.add("GET", re.compile(r"https://api\.telegram\.org/file/.*"), body=fake_photo())
        rsps.add_callback("POST", re.compile(r"https://api\.telegram\.org/.*"), callback=telegram)
        # GitHub: file doesn't exist yet -> commit -> raw URL serves it
        rsps.add("GET", re.compile(r"https://api\.github\.com/repos/.*/contents/.*"), status=404)
        rsps.add("PUT", re.compile(r"https://api\.github\.com/repos/.*/contents/.*"), json={}, status=201)
        rsps.add("GET", re.compile(r"https://raw\.githubusercontent\.com/.*"), body=b"jpeg", status=200)
        # Meta Graph API
        g = r"https://graph\.facebook\.com/v[\d.]+/"
        rsps.add("GET", re.compile(g + r"111/posts.*"), json={"data": []})
        rsps.add("POST", re.compile(g + r"111/photos"), json={"id": "9001", "post_id": "111_9001"})
        rsps.add("GET", re.compile(g + r"111_9001.*"), json={"permalink_url": "https://www.facebook.com/111/posts/9001"})
        rsps.add("GET", re.compile(g + r"222/content_publishing_limit.*"),
                 json={"data": [{"quota_usage": 1, "config": {"quota_total": 50, "quota_duration": 86400}}]})
        rsps.add("GET", re.compile(g + r"222/media\?.*"), json={"data": []})
        rsps.add("POST", re.compile(g + r"222/media$"), json={"id": "container1"})
        rsps.add("GET", re.compile(g + r"container1.*"), json={"status_code": "FINISHED"})
        rsps.add("POST", re.compile(g + r"222/media_publish"), json={"id": "media1"})
        rsps.add("GET", re.compile(g + r"media1.*"), json={"permalink": "https://www.instagram.com/p/DEMO123/"})


def settings() -> Settings:
    return Settings(telegram_bot_token="123:FAKE", telegram_chat_id="42", gemini_api_key="fake",
                    gemini_model="gemini-flash-lite-latest",
                    google_service_account_json="{}", sheet_id="sheet", meta_page_token="fake",
                    page_id="111", ig_user_id="222", github_token="fake", github_repository="you/kerala-recipes-bot",
                    page_name="[PAGE NAME]", ig_handle="@handle")


def build(store, clock, dry_run=False) -> App:
    s = settings()
    return App(s, store, Telegram(s.telegram_bot_token, s.telegram_chat_id, prefix="[DRY RUN] " if dry_run else ""),
               Gemini(s.gemini_api_key, s.gemini_model, page_name=s.page_name, handle=s.ig_handle),
               _RecordingStorage(s),
               Meta(s.meta_page_token, s.page_id, s.ig_user_id, s.graph_api_version, poll_interval=0),
               now_fn=clock, dry_run=dry_run)


class _RecordingStorage(GitHubStorage):
    """Real GitHub client (mocked HTTP) that also keeps a local copy so you can look at the image."""

    def __init__(self, s: Settings):
        super().__init__(s.github_token, s.github_repository, s.github_branch)

    def upload(self, path, data, message):
        LocalStorage(OUT).upload(path, data, message)
        return super().upload(path, data, message)


def simulate(verbose: bool = True) -> dict:
    http.sleep = lambda s: None
    world = World()
    store = SheetStore.in_memory()
    now = {"t": datetime(2026, 12, 7, 10, 0, tzinfo=IST)}
    clock = lambda: now["t"]  # noqa: E731

    def say(step: str) -> None:
        if verbose:
            print(f"\n===== {step} =====")

    def show_new(start: int) -> int:
        if verbose:
            for t in world.telegram_out[start:]:
                print("  🤖 " + t.replace("\n", "\n     ")[:600])
        return len(world.telegram_out)

    seen = 0
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        world.install(rsps)

        say("10:00 IST  you: /add Puttu and kadala | Sunday breakfast, then /status")
        world.updates = [
            {"update_id": 1, "message": {"chat": {"id": 42}, "text": "/add Puttu and kadala | Sunday breakfast"}},
            {"update_id": 2, "message": {"chat": {"id": 42}, "text": "/status"}},
            {"update_id": 3, "message": {"chat": {"id": 666}, "text": "/idea Spam"}},  # stranger: ignored
        ]
        rc1 = build(store, clock).run()
        prompt_msg = world.sent_ids[2]  # third message of the draft: the bare image prompt
        seen = show_new(seen)

        say("10:20 IST  you reply to the prompt with your ChatGPT image")
        now["t"] = datetime(2026, 12, 7, 10, 20, tzinfo=IST)
        world.updates.append({"update_id": 4, "message": {
            "message_id": 50, "chat": {"id": 42}, "photo": [{"file_id": "small"}, {"file_id": "big"}],
            "reply_to_message": {"message_id": prompt_msg}}})
        rc2 = build(store, clock).run()
        seen = show_new(seen)

        say("Next day 11:00 IST  /new and then a photo for #2, but this run uses --dry-run")
        now["t"] = datetime(2026, 12, 8, 11, 0, tzinfo=IST)  # one post a day: the 7th is already used
        world.updates += [
            {"update_id": 5, "message": {"chat": {"id": 42}, "text": "/new"}},
            {"update_id": 6, "message": {"message_id": 60, "chat": {"id": 42}, "caption": "2",
                                         "photo": [{"file_id": "p2"}]}},
        ]
        before = Counter(c.request.method + " " + c.request.url.split("?")[0] for c in rsps.calls
                         if "graph.facebook.com" in c.request.url and c.request.method == "POST")
        build(store, clock, dry_run=True).run()  # writes the Sheet, publishes nothing
        after = Counter(c.request.method + " " + c.request.url.split("?")[0] for c in rsps.calls
                        if "graph.facebook.com" in c.request.url and c.request.method == "POST")
        seen = show_new(seen)

        hosts = Counter(re.sub(r"https://([^/]+)/.*", r"\1", c.request.url) for c in rsps.calls)

    final = SheetStore(store.recipes_ws, store.config_ws)
    rows = [(r.id, r.recipe_name, r.status, r.post_date, r.ig_post_url, r.fb_post_url) for r in final.recipes()]
    result = {"exit_codes": (rc1, rc2), "rows": rows, "post_log": final.config("post_log"),
              "graph_posts_during_dry_run": sum((after - before).values()), "hosts": dict(hosts),
              "gemini_calls": final.config("gemini_calls"), "telegram_out": world.telegram_out}
    if verbose:
        say("Sheet afterwards")
        for row in rows:
            print("  ", row)
        print(f"   post_log={result['post_log']!r}  gemini_calls={result['gemini_calls']}")
        say("Mocked HTTP calls by host")
        for h, n in sorted(hosts.items()):
            print(f"   {n:3d}  {h}")
        print(f"\n   Graph API POSTs during the --dry-run step: {result['graph_posts_during_dry_run']}")
        print(f"   Photos written to {OUT}/ so you can look at the 1080x1350 output.")
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    simulate()
