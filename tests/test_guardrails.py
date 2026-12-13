"""Content-plan guardrails: daily cap, spacing, posting hours, scheduled posts, dish repeats, AI/own tags."""
from datetime import datetime

from fakes import button, dt, make_app, msg, photo_msg

from app import guardrails as gr
from app.config import IST


def drafted(app, name="Puttu"):
    r = app.store.add(name)
    app.create_draft(r)
    return r


def with_photo(app, name="Puttu"):
    r = drafted(app, name)
    app.store.update(r, image_url=f"https://raw.githubusercontent.com/me/repo/main/images/{r.id}.jpg")
    return r


class FakeInbox:
    def __init__(self):
        self.next_due = "unset"

    def set_next_due(self, value):
        self.next_due = value


# ---- daily cap and posting hours ------------------------------------------------
def test_first_photo_in_posting_hours_posts_right_away():
    app, _ = make_app(dt(14, 10))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "posted" and len(app.meta.fb_posts) == 1


def test_second_post_same_day_is_scheduled_for_next_posting_time():
    app, _ = make_app(dt(14, 10))
    a, b = drafted(app, "Puttu"), drafted(app, "Avial")
    app.router.handle(photo_msg(5, "1"))
    app.router.handle(photo_msg(6, "2"))
    assert a.status == "posted" and b.status == "scheduled"
    assert b.scheduled_at == "2026-12-15 11:00" and len(app.meta.fb_posts) == 1
    assert "today's limit of 1 post is used" in app.tg.texts and "/unschedule 2" in app.tg.texts


def test_photo_at_night_waits_for_the_morning_slot():
    app, _ = make_app(dt(14, 2))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "scheduled" and r.scheduled_at == "2026-12-14 11:00"
    assert "outside posting hours" in app.tg.texts


def test_scheduled_post_goes_out_when_due():
    app, clock = make_app(dt(14, 2))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(14, 10, 59)
    app.publish_due()
    assert r.status == "scheduled"
    clock.now = dt(14, 11, 7)
    app.run()
    assert r.status == "posted" and r.scheduled_at == "" and len(app.meta.ig_posts) == 1


def test_very_late_scheduled_post_moves_to_next_time_instead_of_posting():
    app, clock = make_app(dt(14, 2))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(14, 15)  # 4 h after 11:00
    app.publish_due()
    assert r.status == "scheduled" and r.scheduled_at == "2026-12-14 19:30"
    assert "missed its time" in app.tg.texts and not app.meta.fb_posts


def test_post_command_ignores_hours_but_not_the_daily_cap():
    app, _ = make_app(dt(14, 23))
    a, b = with_photo(app, "Puttu"), with_photo(app, "Avial")
    app.router.handle(msg(5, "/post 1"))
    assert a.status == "posted"  # you asked: posting hours don't apply
    app.router.handle(msg(6, "/post 2"))
    assert b.status == "scheduled" and b.scheduled_at == "2026-12-15 11:00"


def test_two_a_day_needs_the_gap():
    app, _ = make_app(dt(14, 10))
    app.store.set_config("daily_post_limit", "2")
    a, b = drafted(app, "Puttu"), drafted(app, "Avial")
    app.router.handle(photo_msg(5, "1"))
    app.router.handle(photo_msg(6, "2"))
    assert a.status == "posted" and b.status == "scheduled" and b.scheduled_at == "2026-12-14 19:30"
    assert "less than 4 h ago" in app.tg.texts


def test_plan_ceiling_is_two_a_day_and_bad_config_is_reported():
    app, _ = make_app(dt(14, 10))
    app.store.set_configs({"daily_post_limit": "5", "post_times": "25:00"})
    lim = app.limits()
    assert lim.per_day == 2 and [t.hour for t in lim.times] == [11, 19]
    app.router.handle(msg(5, "/status"))
    assert "⚠️ Config tab" in app.tg.texts and "daily_post_limit" in app.tg.texts


def test_unschedule_and_delete_clear_the_schedule():
    app, _ = make_app(dt(14, 2))
    inbox = FakeInbox()
    app.inbox = inbox
    a, b = drafted(app, "Puttu"), drafted(app, "Avial")
    app.router.handle(photo_msg(5, "1"))
    app.router.handle(photo_msg(6, "2"))
    assert a.scheduled_at == "2026-12-14 11:00" and b.scheduled_at == "2026-12-15 11:00"
    assert inbox.next_due == "2026-12-14T05:30:00Z"  # UTC, for the Worker's cron
    app.router.handle(msg(7, "/unschedule 1"))
    assert a.status == "drafted" and inbox.next_due == "2026-12-15T05:30:00Z"
    app.router.handle(msg(8, "/delete 2"))
    assert b.status == "skipped" and inbox.next_due is None


def test_new_photo_for_a_scheduled_post_keeps_its_time():
    app, _ = make_app(dt(14, 2))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    app.router.handle(photo_msg(6, "1"))
    assert r.status == "scheduled" and "still goes out today 11:00" in app.tg.texts


def test_queue_lists_scheduled_posts():
    app, _ = make_app(dt(14, 2))
    drafted(app)
    app.router.handle(photo_msg(5, "1"))
    app.router.handle(msg(6, "/queue"))
    assert "🗓 Scheduled:" in app.tg.texts and "#1 Puttu: today 11:00 IST" in app.tg.texts


# ---- dish repeats ---------------------------------------------------------------
def test_same_dish_matches_spelling_variants():
    assert gr.same_dish("Thalassery Chicken Biriyani", "Thalassery chicken biryani")
    assert gr.same_dish("Pazham Pori", "pazham pori recipe")
    assert gr.same_dish("Kerala Mutta Roast", "mutta roast")
    assert not gr.same_dish("Pazham Pori", "Pazham Nirachathu")
    assert not gr.same_dish("Puttu", "Puttu and kadala")


def test_add_blocks_a_dish_posted_in_the_last_30_days():
    app, clock = make_app(dt(1, 10))
    r = drafted(app, "Thalassery Biryani")
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "posted"
    clock.now = dt(20, 10)
    app.router.handle(msg(6, "/add Thalassery Biriyani"))
    assert "no dish twice within 30 days" in app.tg.texts and len(app.store.recipes()) == 1
    app.router.handle(msg(7, "/add! Thalassery Biriyani"))
    assert len(app.store.recipes()) == 2 and app.store.get(2).status == "drafted"


def test_dish_is_allowed_again_after_30_days():
    app, clock = make_app(dt(1, 10))
    drafted(app, "Avial")
    app.router.handle(photo_msg(5, "1"))
    clock.now = datetime(2027, 1, 5, 10, tzinfo=IST)  # 35 days later
    app.router.handle(msg(6, "/add Avial"))
    assert app.store.get(2) and app.store.get(2).status == "drafted"


def test_post_of_a_repeat_draft_is_blocked_unless_forced():
    app, clock = make_app(dt(1, 10))
    drafted(app, "Avial")
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(5, 10)
    r = app.store.add("Avial", notes="old idea")
    app.create_draft(r)
    app.router.handle(photo_msg(6, str(r.id)))
    assert r.status == "drafted" and "/post! 2" in app.tg.texts
    app.router.handle(msg(7, "/post! 2"))
    assert r.status == "posted"


def test_photo_with_dish_caption_checks_repeats():
    app, clock = make_app(dt(1, 10))
    drafted(app, "Pazham Pori")
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(3, 10)
    app.router.handle(photo_msg(6, "Pazham pori"))
    assert len(app.store.recipes()) == 1 and "!Pazham pori" in app.tg.texts
    app.router.handle(photo_msg(7, "!Pazham pori"))
    assert len(app.store.recipes()) == 2


def test_direct_checks_the_first_line_for_a_recent_dish():
    app, clock = make_app(dt(1, 10))
    drafted(app, "Mutta Roast")
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(3, 10)
    app.router.handle(photo_msg(6, "/direct Sunday mutta roast for everyone\nRecipe below"))
    assert len(app.store.recipes()) == 1 and "/direct!" in app.tg.texts
    app.router.handle(photo_msg(7, "/direct! Sunday mutta roast for everyone\nRecipe below"))
    assert len(app.store.recipes()) == 2 and app.store.get(2).status == "posted"


# ---- AI image or your own photo -----------------------------------------------
def test_after_a_post_you_can_tag_ai_or_own_photo():
    app, _ = make_app(dt(14, 10))
    r = drafted(app)
    app.router.handle(photo_msg(5, "1"))
    posted_msg = next(b for t, b in app.tg.sent if t.startswith("🎉 Posted"))
    assert [x["callback_data"] for x in posted_msg[0]] == ["src_ai:1", "src_own:1"]
    app.router.handle(button(6, "src_own:1"))
    assert r.media_source == "own" and "your own photo" in app.tg.texts
    app.router.handle(button(7, "src_ai:1"))
    assert r.media_source == "ai"
