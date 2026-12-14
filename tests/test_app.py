"""App-level flow: drafts on command, your photo -> immediate post, failures, safety cap, dry run."""
from fakes import dt, make_app, msg, photo_msg

from app import scheduler as sch
from app.config import HARD_DAILY_CAP


def new_draft(app, name="Puttu"):
    r = app.store.add(name)
    app.create_draft(r)
    return r


def drafted_with_photo(app, name="Puttu"):
    """A draft whose photo has arrived (bypasses posting so tests can control it)."""
    r = new_draft(app, name)
    app.store.update(r, image_url=f"https://raw.githubusercontent.com/me/repo/main/images/{r.id}.jpg")
    return r


# ---- drafting ---------------------------------------------------------------
def test_draft_is_three_messages_prompt_alone_last():
    app, _ = make_app(dt(7, 10))
    r = new_draft(app)
    texts = [t for t, _ in app.tg.sent]
    assert len(texts) == 3 and not app.tg.photos
    assert texts[0].startswith("📝 #1 Puttu") and r.ig_caption in texts[0]
    assert "#1" in texts[1] and r.fb_caption in texts[1] and app.tg.sent[1][1]  # buttons
    prompt = texts[2]
    assert prompt.startswith("Create a realistic photo of Puttu on a banana leaf")
    assert "ChatGPT" not in prompt and "send" not in prompt.lower() and "#1" not in prompt
    assert r.status == "drafted" and not r.image_url and r.image_prompt


def test_buttons_are_new_caption_and_skip_only():
    app, _ = make_app(dt(7, 10))
    new_draft(app)
    labels = [b["callback_data"] for row in app.tg.sent[1][1] for b in row]
    assert labels == ["newcap:1", "skip:1"]


def test_empty_queue_asks_gemini_for_a_dish():
    app, _ = make_app(dt(7, 10))
    r = app.create_draft()
    assert r.recipe_name == "Gemini Dish 1" and app.gemini.suggestions == 1


def test_nothing_happens_on_its_own():
    app, _ = make_app(dt(7, 10))
    app.store.add("Puttu")
    drafted_with_photo(app, "Avial")
    app.tg.sent.clear()
    assert app.run() == 0
    assert app.gemini.drafts == 1 and not app.meta.ig_posts and not app.tg.sent


def test_gemini_limit_stops_before_drafting():
    app, _ = make_app(dt(7, 10))
    app.store.set_configs({"gemini_calls": 15, "gemini_day": "2026-12-06"})  # Pacific date
    app.store.add("Puttu")
    app.tg.updates = [msg(1, "/new")]
    app.handle_updates()
    assert app.gemini.drafts == 0 and "safe limit" in app.tg.texts


def test_gemini_counter_resets_on_new_pacific_day():
    app, clock = make_app(dt(7, 10))
    app.store.set_configs({"gemini_calls": 15, "gemini_day": "2026-12-06"})
    clock.now = dt(7, 14)  # 00:30 Pacific on the 7th
    new_draft(app)
    assert app.store.config("gemini_calls") == "1"


# ---- your photo -> post ---------------------------------------------------------
def test_reply_with_photo_posts_immediately():
    app, _ = make_app(dt(7, 10))
    r = new_draft(app)
    prompt_msg_id = len(app.tg.sent)  # FakeTG returns the message count as id
    app.tg.updates = [photo_msg(5, reply_to=prompt_msg_id)]
    app.handle_updates()
    assert r.status == "posted" and r.image_url and r.ig_post_url and r.fb_post_url
    assert app.meta.ig_posts == [r.image_url] and app.gemini.drafts == 1  # captions kept
    assert "🎉 Posted #1 Puttu" in app.tg.texts and app.tg.downloaded == "big"
    assert len(app.posted_times()) == 1


def test_one_platform_fails_other_still_posts_and_retry_fixes_only_missing():
    app, _ = make_app(dt(7, 10))
    r = drafted_with_photo(app)
    app.meta.fb_fail = "(#200) permissions error"
    app.router.handle(msg(1, "/post 1"))
    assert r.status == "posted" and r.ig_post_url and not r.fb_post_url
    assert "Facebook" in r.error and "permissions error" in app.tg.texts
    app.meta.fb_fail = None
    app.router.handle(msg(2, "/post 1"))
    assert r.fb_post_url and not r.error
    assert len(app.meta.ig_posts) == 1  # IG not posted twice
    assert len(app.posted_times()) == 1  # retry isn't a new post


def test_both_platforms_fail_marks_failed_and_new_photo_retries():
    app, _ = make_app(dt(7, 10))
    r = new_draft(app)
    app.meta.fb_fail = app.meta.ig_fail = "boom"
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "failed" and app.posted_times() == []
    app.meta.fb_fail = app.meta.ig_fail = None
    app.router.handle(photo_msg(6))  # the only draft waiting: no caption needed
    assert r.status == "posted"


def test_instagram_skipped_when_publishing_quota_near():
    app, _ = make_app(dt(7, 10))
    r = drafted_with_photo(app)
    app.meta.ig_quota = (46, 50)
    app.router.handle(msg(1, "/post 1"))
    assert r.fb_post_url and not r.ig_post_url and "quota" in r.error


def test_safety_cap_blocks_posting():
    app, clock = make_app(dt(7, 10))
    app.store.set_config("post_log", sch.format_post_log(
        [(dt(7, 9, i), True) for i in range(HARD_DAILY_CAP)], dt(7, 10)))
    r = new_draft(app)
    app.router.handle(photo_msg(5, "1"))
    assert not app.meta.ig_posts and "Safety cap" in app.tg.texts and r.image_url


def test_stuck_posting_is_flagged_not_retried():
    app, _ = make_app(dt(7, 10))
    r = drafted_with_photo(app)
    app.store.update(r, status="posting", updated_at="2026-12-07 09:00")
    app.run()
    assert r.status == "failed" and "interrupted" in app.tg.texts and app.meta.ig_posts == []


def test_dry_run_posts_nothing_but_writes_the_sheet():
    app, _ = make_app(dt(7, 10), dry_run=True)
    app.tg.updates = [msg(1, "/add Puttu")]
    app.run()
    r = app.store.get(1)
    assert r.status == "drafted" and r.ig_caption
    app.tg.updates = [photo_msg(2, "1")]
    app.run()
    assert app.meta.ig_posts == [] and app.meta.fb_posts == []
    assert "Would post #1" in app.tg.texts and r.image_url and r.status == "drafted"


# ---- telegram plumbing ----------------------------------------------------------
def test_ignores_strangers_but_advances_offset():
    app, _ = make_app(dt(7, 10))
    app.tg.updates = [msg(10, "/idea Avial", chat_id=999), msg(11, "/status")]
    app.handle_updates()
    assert not app.store.recipes()
    assert app.store.config("telegram_update_offset") == "12"
    assert len(app.tg.sent) == 1  # only the owner's /status got a reply
    app.handle_updates()  # offset stops re-processing
    assert len(app.tg.sent) == 1


def test_command_error_is_reported_and_run_continues():
    app, _ = make_app(dt(7, 10))

    def boom(recipe, **kw):
        app.gemini.on_call()
        raise RuntimeError("gemini down")
    app.gemini.draft = boom
    app.store.add("Puttu")
    app.tg.updates = [msg(1, "/new")]
    app.handle_updates()
    assert "gemini down" in app.tg.texts and "gemini down" in app.store.get(1).error


def test_test_mode_from_telegram_publishes_nothing_until_switched_off():
    app, _ = make_app(dt(7, 10))
    app.router.handle(msg(1, "/test on"))
    assert app.test_mode and "Test mode ON" in app.tg.texts
    app.apply_test_mode()  # what the next run does at start
    assert app.dry_run and app.tg.prefix == "[TEST] "
    r = new_draft(app)
    app.router.handle(photo_msg(5, "1"))
    assert not app.meta.ig_posts and "Would post #1" in app.tg.texts and "/test off" in app.tg.texts
    assert r.image_url and r.status == "drafted"
    app.router.handle(msg(6, "/test off"))
    assert not app.test_mode and "Test mode: off" in (app.router.cmd_status("") or "")


def test_model_without_thinking_off_is_remembered_in_the_sheet():
    app, _ = make_app(dt(7, 10))
    assert app.gemini.thinking_off is True
    app.gemini.on_thinking_unsupported()
    app2 = type(app)(app.s, app.store, app.tg, type(app.gemini)(), now_fn=app.now_fn)
    assert app2.gemini.thinking_off is False


# ---- Life OS link (optional, one way) --------------------------------------------
class FakeLifeOS:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def report(self, platform, post_id, url, title, fmt, at, image_origin=""):
        self.calls.append((platform, post_id, url, title, fmt, at.isoformat(), image_origin))
        if self.fail:
            raise RuntimeError("down")  # the real link never raises; this proves posting doesn't depend on it
        return True


def test_each_new_post_is_reported_to_life_os_once_per_platform():
    app, _ = make_app(dt(7, 10))
    app.lifeos = FakeLifeOS()
    r = drafted_with_photo(app)
    app.meta.fb_fail = "(#200) permissions error"
    app.router.handle(msg(1, "/post 1"))
    assert [c[0] for c in app.lifeos.calls] == ["instagram"]
    assert app.lifeos.calls[0][1] == "ig1" and app.lifeos.calls[0][3] == "Puttu"
    app.meta.fb_fail = None
    app.router.handle(msg(2, "/post 1"))
    assert [c[0] for c in app.lifeos.calls] == ["instagram", "facebook"]  # IG not reported twice
    assert app.lifeos.calls[1][1] == "111_1" and app.lifeos.calls[1][5].endswith("+05:30")
    assert r.status == "posted"


def test_dry_run_reports_nothing_to_life_os():
    app, _ = make_app(dt(7, 10), dry_run=True)
    app.lifeos = FakeLifeOS()
    drafted_with_photo(app)
    app.router.handle(msg(1, "/post 1"))
    assert app.lifeos.calls == []


def test_life_os_link_never_raises_and_maps_formats():
    from datetime import datetime
    from app.config import IST
    from app.lifeos import LifeOSLink

    sent = []

    class Resp:
        def __init__(self, code):
            self.status_code = code

    def ok(url, json, timeout, headers):
        sent.append((url, json, headers))
        return Resp(200)

    link = LifeOSLink("https://x.workers.dev/hook/publish", "s" * 40, "Kerala Recipes", "Dude With Fork", post=ok)
    at = datetime(2026, 12, 15, 11, 0, tzinfo=IST)
    assert link.report("facebook", "1_2", "https://facebook.com/p/1", "Puttu", "recipe_card", at, "ai")
    url, body, headers = sent[0]
    assert body == {"brand": "Kerala Recipes", "platform": "facebook", "post_id": "1_2", "title": "Puttu", "format": "photo",
                    "posted_at": "2026-12-15T11:00:00+05:30", "url": "https://facebook.com/p/1", "image_origin": "ai"}
    assert headers == {"Authorization": "Bearer " + "s" * 40}
    assert link.report("instagram", "ig1", "", "Puttu", "reel", at)
    assert sent[1][1]["brand"] == "Dude With Fork" and sent[1][1]["format"] == "reel" and "url" not in sent[1][1]

    def boom(*a, **k):
        raise ConnectionError("no route Bearer abc")
    assert LifeOSLink("https://x", "s" * 40, "A", "B", post=boom).report("facebook", "1", "", "P", "photo", at) is False
    assert LifeOSLink("https://x", "s" * 40, "A", "B", post=lambda *a, **k: Resp(401)).report("facebook", "1", "", "P", "photo", at) is False


def test_life_os_link_is_off_unless_configured():
    from app.lifeos import LifeOSLink
    from fakes import full_settings
    s = full_settings()
    assert LifeOSLink.from_settings(s) is None
    s.lifeos_hook_url, s.lifeos_hook_secret = "http://insecure", "x" * 40
    assert LifeOSLink.from_settings(s) is None
    s.lifeos_hook_url = "https://lifeos.example.workers.dev/hook/publish"
    assert LifeOSLink.from_settings(s) is not None
