"""Weekly plan: drafts for the next open day in its format, /week, /did, caption variety and English."""
import json

import responses

from app import plan as pl
from app.gemini import Gemini
from app.models import Recipe
from fakes import FB_CAPTION, IG_CAPTION, dt, make_app, msg, photo_msg

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/test-model:generateContent"


def reply(ig, fb):
    data = {"instagram_caption": ig, "facebook_caption": fb, "image_prompt": "Puttu on a banana leaf, overhead"}
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}]}


# ---- plan parsing -------------------------------------------------------------
def test_default_plan_has_four_reels_and_seven_days():
    plan, problems = pl.parse_plan(pl.DEFAULT_PLAN)
    assert not problems and list(plan) == pl.DAYS
    assert sum(p.fmt == "reel" for p in plan.values()) == 4
    assert plan["Tue"].fmt == "photo" and plan["Tue"].pillar == "Food culture"


def test_bad_plan_parts_are_reported_and_good_ones_kept():
    plan, problems = pl.parse_plan("Monday=reel/Breakfast, Xyz=photo/A, Tue=video/B")
    assert list(plan) == ["Mon"] and len(problems) == 2


# ---- drafts follow the plan -------------------------------------------------------
def test_new_drafts_fill_the_next_open_non_reel_days():
    app, _ = make_app(dt(14, 10))  # Monday 14 Dec 2026 (a Reel day)
    for _ in range(4):
        app.router.handle(msg(1, "/new"))
    rs = app.store.recipes()
    assert [(r.planned_for, r.format) for r in rs] == [
        ("2026-12-15", "photo"), ("2026-12-17", "recipe_card"), ("2026-12-19", "text"), ("2026-12-22", "photo")]
    assert rs[0].pillar == "Food culture" and app.gemini.last_pillar == "Food culture"
    assert "🗓 For Tue 15 Dec: Photo + question · Food culture" in app.tg.texts


def test_draft_passes_recent_openings_to_gemini():
    app, clock = make_app(dt(14, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    app.router.handle(photo_msg(5, "1"))
    clock.now = dt(15, 10)
    app.create_draft(app.store.add("Avial"))
    assert IG_CAPTION.splitlines()[0] in app.gemini.last_avoid


# ---- /did and /week ---------------------------------------------------------------
def test_did_logs_a_hand_made_reel_and_week_shows_it():
    app, clock = make_app(dt(14, 20))
    app.router.handle(msg(1, "/did reel Mutta Roast"))
    r = app.store.recipes()[0]
    assert r.status == "posted" and r.format == "reel" and r.pillar == "Breakfast" and r.media_source == "own"
    assert app.posted_times() == []  # by hand: doesn't use the bot's daily limit
    clock.now = dt(16, 9)
    app.router.handle(msg(2, "/week"))
    week = app.tg.sent[-1][0]
    assert "Mon 14: Reel · Breakfast\n   ✅ Mutta Roast (Reel, by hand)" in week
    assert "Tue 15: Photo + question · Food culture\n   ❌ nothing posted" in week
    assert "Wed 16: Reel · Kerala food abroad\n   ⬜ send me the video, or /did reel <dish> if you posted it yourself" in week
    assert "Thu 17: Recipe card · Festival special\n   ⬜ open" in week and "Days with a post: 1 of 7" in week


def test_hand_made_post_counts_for_the_repeat_check():
    app, clock = make_app(dt(14, 20))
    app.router.handle(msg(1, "/did reel Mutta Roast"))
    clock.now = dt(20, 10)
    app.router.handle(msg(2, "/add Kerala Mutta Roast"))
    assert len(app.store.recipes()) == 1 and "no dish twice" in app.tg.texts


def test_did_needs_a_known_format():
    app, _ = make_app(dt(14, 20))
    app.router.handle(msg(1, "/did video Puttu"))
    assert "Usage: /did reel" in app.tg.texts and not app.store.recipes()


def test_week_shows_scheduled_and_waiting_drafts():
    app, _ = make_app(dt(14, 2))
    app.router.handle(msg(1, "/new"))  # for Tue 15
    app.router.handle(msg(2, "/add Avial"))  # for Thu 17
    app.router.handle(photo_msg(3, "2"))  # 02:00: scheduled for 11:00 today
    app.router.handle(msg(4, "/week"))
    week = app.tg.sent[-1][0]
    assert "🗓 #2 Avial at 11:00" in week and "📝 #1 Gemini Dish 1: draft waiting for a photo" in week


# ---- caption rules ----------------------------------------------------------------
def test_caption_problems():
    assert "stock phrase" in pl.caption_problem("There is something very comforting about puttu", [], "fb")
    assert "not mostly English" in pl.caption_problem("പുട്ടും കടലയും, ഒരു നല്ല പ്രഭാതം", [], "fb")
    assert "starts like a recent post" in pl.caption_problem(
        "Pazham pori, the 4 PM snack!\nMore", [pl.opening("Pazham Pori, the 4 PM snack every home knows")], "ig")
    assert pl.caption_problem("Unniyappam (ഉണ്ണിയപ്പം), the temple sweet every Malayali knows.", [], "ig") is None


@responses.activate
def test_gemini_rewrites_a_repeated_opening():
    used = "Some mornings just smell like home."
    responses.post(GEMINI_URL, json=reply(IG_CAPTION, used + "\n" + FB_CAPTION))
    responses.post(GEMINI_URL, json=reply(IG_CAPTION, FB_CAPTION))
    out = Gemini("k", "test-model").draft(Recipe(id=1, recipe_name="Puttu"), fmt="recipe_card", avoid=[used])
    assert out.facebook_caption == FB_CAPTION and len(responses.calls) == 2
    first = json.loads(responses.calls[0].request.body)["contents"][0]["parts"][0]["text"]
    second = json.loads(responses.calls[1].request.body)["contents"][0]["parts"][0]["text"]
    assert "post format: recipe_card" in first and '"Some mornings just smell like home."' in first
    assert "starts like a recent post" in second


def test_direct_blocks_a_malayalam_caption_unless_forced():
    app, _ = make_app(dt(14, 10))
    app.router.handle(photo_msg(1, "/direct പുട്ടും കടലയും, ഒരു നല്ല പ്രഭാതം"))
    assert not app.store.recipes() and "English captions only" in app.tg.texts
    app.router.handle(photo_msg(2, "/direct! പുട്ടും കടലയും, ഒരു നല്ല പ്രഭാതം"))
    assert app.store.recipes()[0].status == "posted"
