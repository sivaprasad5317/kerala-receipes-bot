"""App-level flow: drafting, approval, slot posting, rollover, limits, idempotency."""
from fakes import button, dt, make_app, msg

from app import scheduler as sch


def queue(app, *names):
    return [app.store.add(n) for n in names]


def draft_and_approve(app, n):
    for r in queue(app, *[f"Dish {i}" for i in range(n)]):
        app.create_draft(r)
        app.store.update(r, status="approved")
    app.sync_schedule()


# ---- drafting ---------------------------------------------------------------
def test_only_drafts_enough_for_upcoming_slots():
    app, _ = make_app(dt(7, 10))
    queue(app, "Puttu", "Appam", "Avial", "Sambar")
    app.run()
    assert len(app.store.by_status("drafted")) == 1 and app.imagegen.calls == 1  # one image per run
    app.run()
    assert len(app.store.by_status("drafted")) == 2   # 13:00 + 19:30 today
    assert app.gemini.drafts == 2 and app.imagegen.calls == 2
    app.run()  # still waiting for approval: nothing new, nothing wasted
    assert app.gemini.drafts == 2


def test_draft_is_sent_with_buttons_and_saved():
    app, _ = make_app(dt(7, 10))
    r = queue(app, "Puttu")[0]
    app.create_draft(r)
    assert r.status == "drafted" and r.image_url.endswith("/images/2026/12/1.jpg")
    assert r.ig_caption and r.fb_caption and r.image_prompt
    assert app.tg.photos and "Puttu" in app.tg.photos[0][1]
    buttons = app.tg.sent[-1][1]
    labels = [b["text"] for row in buttons for b in row]
    assert labels == ["✅ Approve", "🖼 New image", "✍️ New caption", "⏭ Skip"]


def test_empty_queue_asks_gemini_for_a_dish():
    app, _ = make_app(dt(7, 10))
    r = app.create_draft()
    assert r.recipe_name == "Gemini Dish 1"
    assert app.store.config("gemini_calls") == "2"  # suggestion + draft


def test_paused_makes_no_drafts_or_posts():
    app, _ = make_app(dt(7, 10))
    queue(app, "Puttu")
    app.store.set_config("paused", "true")
    app.run()
    assert app.gemini.drafts == 0


def test_image_quota_stops_before_any_gemini_call_and_alerts():
    app, _ = make_app(dt(7, 10))
    app.store.set_configs({"images": 20, "images_day": "2026-12-07"})  # UTC day
    queue(app, "Puttu")
    app.run()
    assert app.gemini.drafts == 0 and app.imagegen.calls == 0
    assert "safe limit" in app.tg.texts
    app.run()  # alert is not repeated every 15 minutes
    assert app.tg.texts.count("safe limit") == 1


def test_gemini_counter_resets_on_new_pacific_day():
    app, clock = make_app(dt(7, 10))  # 7 Dec 10:00 IST = 6 Dec Pacific
    app.store.set_configs({"gemini_calls": 15, "gemini_day": "2026-12-06"})
    assert not app.usage.has("gemini")
    clock.now = dt(7, 14)  # 7 Dec 00:30 Pacific
    assert app.usage.has("gemini") and app.usage.used("gemini") == 0


def test_auto_approve_schedules_immediately():
    app, _ = make_app(dt(7, 10))
    app.store.set_config("auto_approve", "true")
    r = queue(app, "Puttu")[0]
    app.create_draft(r)
    assert r.status == "approved" and r.post_date == "2026-12-07 13:00"


# ---- approval & posting -------------------------------------------------------
def test_approve_button_then_post_at_slot():
    app, clock = make_app(dt(7, 10))
    r = queue(app, "Puttu")[0]
    app.create_draft(r)
    app.tg.updates = [button(1, f"approve:{r.id}")]
    app.run()
    assert r.status == "approved" and r.post_date == "2026-12-07 13:00"
    assert "today 13:00 IST" in app.tg.texts
    assert app.meta.fb_posts == []  # not yet

    clock.now = dt(7, 13, 7)  # cron runs a bit late
    app.run()
    assert r.status == "posted"
    assert r.ig_post_url == "https://instagram.com/p/1" and r.fb_post_url == "https://facebook.com/p/1"
    assert r.post_date == "2026-12-07 13:00"
    assert "🎉 Posted" in app.tg.texts and "instagram.com/p/1" in app.tg.texts
    assert sch.parse_post_log(app.store.config("post_log")) == [dt(7, 13)]

    app.run()  # idempotent: never double-posts
    assert len(app.meta.fb_posts) == 1 and len(app.meta.ig_posts) == 1


def test_extra_approved_posts_roll_over_and_post_next_day():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 3)
    dates = sorted(r.post_date for r in app.store.by_status("approved"))
    assert dates == ["2026-12-07 13:00", "2026-12-07 19:30", "2026-12-08 13:00"]

    for now in (dt(7, 13, 5), dt(7, 19, 35), dt(7, 22)):
        clock.now = now
        app.run()
    assert len(app.meta.ig_posts) == 2  # daily limit respected
    clock.now = dt(8, 13, 4)
    app.run()
    assert len(app.meta.ig_posts) == 3


def test_limit_one_spreads_posts_one_per_day():
    app, clock = make_app(dt(7, 10))
    app.store.set_config("max_posts_per_day", 1)
    draft_and_approve(app, 2)
    assert sorted(r.post_date for r in app.store.by_status("approved")) == \
        ["2026-12-07 13:00", "2026-12-08 13:00"]


def test_one_platform_fails_other_still_posts_and_retry_fixes_only_missing():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 1)
    app.meta.fb_fail = "(#200) permissions error"
    clock.now = dt(7, 13, 2)
    app.run()
    r = app.store.get(1)
    assert r.status == "posted" and r.ig_post_url and not r.fb_post_url
    assert "Facebook" in r.error and "permissions error" in app.tg.texts

    app.meta.fb_fail = None
    app.tg.updates = [msg(5, "/post 1 now")]
    app.run()
    assert r.fb_post_url and not r.error
    assert len(app.meta.ig_posts) == 1  # IG not posted twice
    assert len(app.posted_times()) == 1  # retry isn't a new post


def test_both_platforms_fail_marks_failed():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 1)
    app.meta.fb_fail = app.meta.ig_fail = "boom"
    clock.now = dt(7, 13, 2)
    app.run()
    assert app.store.get(1).status == "failed"
    assert app.posted_times() == []


def test_instagram_skipped_when_publishing_quota_near():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 1)
    app.meta.ig_quota = (46, 50)
    clock.now = dt(7, 13, 2)
    app.run()
    r = app.store.get(1)
    assert r.fb_post_url and not r.ig_post_url
    assert "quota" in r.error


def test_post_now_goes_out_even_when_daily_slots_are_full():
    app, clock = make_app(dt(7, 20))
    app.store.set_config("post_log", "2026-12-07 13:00,2026-12-07 19:30")  # 2/2 scheduled done
    draft_and_approve(app, 1)
    app.tg.updates = [msg(1, "/post 1 now")]
    app.handle_updates()
    assert len(app.meta.ig_posts) == 1 and "🎉 Posted" in app.tg.texts
    assert app.store.config("post_log").endswith("2026-12-07 20:00 manual")


def test_post_now_stops_at_hard_cap():
    app, clock = make_app(dt(7, 23))
    times = [f"2026-12-07 {6 + i // 2:02d}:{30 * (i % 2):02d} manual" for i in range(25)]  # 06:00..18:00
    app.store.set_config("post_log", ",".join(times))
    assert len(app.posted_times()) == 25
    draft_and_approve(app, 1)
    app.tg.updates = [msg(1, "/post 1 now")]
    app.handle_updates()
    assert "Safety cap reached" in app.tg.texts and app.meta.ig_posts == []


def test_manual_posts_do_not_take_daily_slots():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 3)
    app.tg.updates = [msg(1, "/post 3 now")]
    app.handle_updates()
    assert len(app.meta.ig_posts) == 1
    plan = {r.id: d for r, d in app.sync_schedule()}
    assert plan[1] == dt(7, 13) and plan[2] == dt(7, 19, 30)  # both slots still free today
    assert "manual extras: 1" in (app.router.cmd_status("") or "")


def test_default_four_slots_a_day():
    app, clock = make_app(dt(7, 7), slots=None, limit=None)
    assert app.max_posts == 4
    draft_and_approve(app, 6)
    dates = sorted(r.post_date for r in app.store.by_status("approved"))
    assert dates == ["2026-12-07 09:00", "2026-12-07 13:00", "2026-12-07 16:00", "2026-12-07 21:00",
                     "2026-12-08 09:00", "2026-12-08 13:00"]


def test_default_drafts_fill_upcoming_slots_one_per_run():
    app, clock = make_app(dt(7, 7), slots=None, limit=None)
    queue(app, *[f"Dish {i}" for i in range(8)])
    runs = [dt(7, 7, 0), dt(7, 7, 15), dt(7, 7, 30), dt(7, 7, 45), dt(7, 8, 0), dt(7, 8, 15)]
    for i, when in enumerate(runs):
        clock.now = when
        app.run()
        assert app.imagegen.calls == min(i + 1, 4)  # one image per run, stops at 4 (one per slot)


def test_stuck_posting_is_flagged_not_retried():
    app, clock = make_app(dt(7, 10))
    draft_and_approve(app, 1)
    r = app.store.get(1)
    app.store.update(r, status="posting", updated_at="2026-12-07 09:00")
    app.run()
    assert r.status == "failed" and "interrupted" in app.tg.texts
    assert app.meta.ig_posts == []


def test_dry_run_posts_nothing():
    app, clock = make_app(dt(7, 10), dry_run=True)
    draft_and_approve(app, 1)
    clock.now = dt(7, 13, 2)
    app.run()
    assert app.meta.ig_posts == [] and app.meta.fb_posts == []
    assert "Would post #1" in app.tg.texts
    assert app.store.get(1).status == "approved"  # still waiting for a real run


def test_dry_run_still_writes_drafts_to_the_sheet_and_reads_commands():
    app, clock = make_app(dt(7, 10), dry_run=True)
    app.tg.updates = [msg(1, "/add Puttu")]
    app.run()
    r = app.store.get(1)
    assert r.status == "drafted" and r.image_url and r.ig_caption
    assert app.tg.sent[-1][1]  # buttons included, so you can approve it


# ---- telegram plumbing ----------------------------------------------------------
def test_ignores_strangers_but_advances_offset():
    app, _ = make_app(dt(7, 10))
    app.tg.updates = [msg(10, "/pause", chat_id=999), msg(11, "/status")]
    app.handle_updates()
    assert app.store.config("paused") == "false"
    assert app.store.config("telegram_update_offset") == "12"
    assert len(app.tg.sent) == 1  # only the owner's /status got a reply
    app.handle_updates()  # offset stops re-processing
    assert len(app.tg.sent) == 1


def test_command_error_is_reported_and_run_continues():
    app, _ = make_app(dt(7, 10))
    app.imagegen.generate = lambda p: (_ for _ in ()).throw(RuntimeError("cloudflare down"))
    queue(app, "Puttu")
    app.tg.updates = [msg(1, "/next")]
    app.handle_updates()
    assert "cloudflare down" in app.tg.texts
    assert "cloudflare down" in app.store.get(1).error
