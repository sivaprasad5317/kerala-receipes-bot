"""Reels: your video -> Reel captions -> 📤 Post now -> Facebook + Instagram Reels, within the plan's limits."""
import json

import responses

from app.meta import Meta
from fakes import button, dt, make_app, msg, video_msg

G = "https://graph.facebook.com/v25.0/"


def test_video_with_dish_name_gets_reel_captions_then_posts_as_reel():
    app, _ = make_app(dt(14, 10))
    app.router.handle(video_msg(1, "Mutta Roast"))
    r = app.store.recipes()[0]
    assert r.media_type == "reel" and r.format == "reel" and r.video_file_id == "vid1"
    assert app.gemini.last_fmt == "reel" and r.status == "drafted" and not app.meta.fb_posts
    assert "Tap 📤 Post now" in app.tg.texts
    app.router.handle(button(2, f"post:{r.id}"))
    assert r.status == "posted" and app.meta.fb_posts[0].startswith("reel:")
    assert app.meta.ig_posts[0].startswith("reel:") and r.fb_post_id == "vid1" and r.ig_media_id == "ig1"
    assert "🎉 Posted #1 Mutta Roast (Reel)" in app.tg.texts and r.media_source == "own"


def test_video_as_reply_to_a_draft_rewrites_captions_as_reel():
    app, _ = make_app(dt(14, 10))
    r = app.store.add("Pazham Pori")
    app.create_draft(r)
    assert r.format == "photo"
    app.router.handle(video_msg(9, reply_to=1))
    assert r.format == "reel" and r.media_type == "reel" and app.gemini.last_fmt == "reel"


def test_too_big_or_too_long_videos_are_refused_with_the_fix():
    app, _ = make_app(dt(14, 10))
    app.router.handle(video_msg(1, "Avial", size=35 * 1024 * 1024))
    assert "only lets bots download up to 20 MB" in app.tg.texts and not app.store.recipes()
    app.router.handle(video_msg(2, "Avial", duration=120))
    assert "must be 3-90 s" in app.tg.texts and not app.store.recipes()


def test_long_or_horizontal_video_is_allowed_with_a_heads_up():
    app, _ = make_app(dt(14, 10))
    app.router.handle(video_msg(1, "Avial", duration=60, width=1920, height=1080))
    assert "it's 60 s" in app.tg.texts and "isn't vertical" in app.tg.texts
    assert app.store.recipes()[0].media_type == "reel"


def test_reel_counts_for_the_daily_limit_and_goes_out_when_scheduled():
    app, clock = make_app(dt(14, 10))
    app.router.handle(video_msg(1, "Mutta Roast"))
    app.router.handle(button(2, "post:1"))
    app.router.handle(video_msg(3, "Kozhukatta"))
    app.router.handle(button(4, "post:2"))
    second = app.store.get(2)
    assert second.status == "scheduled" and second.scheduled_at == "2026-12-15 11:00"
    clock.now = dt(15, 11, 5)
    app.run()
    assert second.status == "posted" and len(app.meta.fb_posts) == 2


def test_direct_with_a_video_posts_your_caption_as_a_reel():
    app, _ = make_app(dt(14, 10))
    app.router.handle(video_msg(1, "/direct Thalassery biryani, the Sunday way\nRecipe in the comments"))
    r = app.store.recipes()[0]
    assert r.status == "posted" and r.media_type == "reel" and app.gemini.drafts == 0


def test_reel_watch_time_shows_in_stats():
    app, clock = make_app(dt(21, 10))
    app.router.handle(video_msg(1, "Mutta Roast"))
    app.router.handle(button(2, "post:1"))
    app.meta.fb_stats = {"vid1": {"views": 400, "reactions": 5, "shares": 2, "avg_watch_ms": 6400, "follows": 3}}
    clock.now = dt(22, 10)
    app.router.handle(msg(3, "/stats"))
    out = app.tg.sent[-1][0]
    assert "Reels (1): avg 6.4 s watched (target 6+ s) ✅ · 7.5 follows per 1,000 plays (goal 5+)" in out


# ---- Meta Reel clients against mocked HTTP --------------------------------------
@responses.activate
def test_facebook_reel_upload_flow():
    responses.post(G + "111/video_reels", json={"video_id": "v9", "upload_url": "https://rupload.facebook.com/video-upload/v25.0/v9"})
    responses.post("https://rupload.facebook.com/video-upload/v25.0/v9", json={"success": True})
    responses.post(G + "111/video_reels", json={"success": True})
    responses.get(G + "v9", json={"status": {"video_status": "processing"}})
    responses.get(G + "v9", json={"status": {"video_status": "ready"}})
    responses.get(G + "v9", json={"permalink_url": "/reel/123"})
    m = Meta("tok", "111", "222", poll_interval=0)
    assert m.post_facebook_reel(b"x" * 10, "Mutta roast") == "https://www.facebook.com/reel/123"
    start, up, finish = responses.calls[0].request, responses.calls[1].request, responses.calls[2].request
    assert "upload_phase=start" in start.body
    assert up.headers["Authorization"] == "OAuth tok" and up.headers["file_size"] == "10" and up.body == b"x" * 10
    assert "upload_phase=finish" in finish.body and "video_state=PUBLISHED" in finish.body
    assert m.last_fb_id == "v9"


@responses.activate
def test_instagram_reel_resumable_upload_flow():
    responses.get(G + "222/media", json={"data": []})
    responses.post(G + "222/media", json={"id": "c1", "uri": "https://rupload.facebook.com/ig-api-upload/v25.0/c1"})
    responses.post("https://rupload.facebook.com/ig-api-upload/v25.0/c1", json={"success": True})
    responses.get(G + "c1", json={"status_code": "IN_PROGRESS"})
    responses.get(G + "c1", json={"status_code": "FINISHED"})
    responses.post(G + "222/media_publish", json={"id": "m1"})
    responses.get(G + "m1", json={"permalink": "https://www.instagram.com/reel/abc/"})
    m = Meta("tok", "111", "222", poll_interval=0)
    assert m.post_instagram_reel(b"v" * 5, "Cap") == "https://www.instagram.com/reel/abc/"
    create = next(c.request for c in responses.calls if c.request.method == "POST" and c.request.url.endswith("222/media"))
    assert "media_type=REELS" in create.body and "upload_type=resumable" in create.body
    assert "share_to_feed=true" in create.body and m.last_ig_id == "m1"


@responses.activate
def test_facebook_reel_insights_metric_names():
    responses.get(G + "v9/video_insights", json={"data": [
        {"name": "blue_reels_play_count", "values": [{"value": 500}]},
        {"name": "post_video_avg_time_watched", "values": [{"value": 7200}]},
        {"name": "post_video_followers", "values": [{"value": 4}]},
        {"name": "post_video_social_actions", "values": [{"value": 6}]},
        {"name": "post_video_likes_by_reaction_type", "values": [{"value": {"REACTION_LIKE": 9, "REACTION_LOVE": 3}}]}]})
    st = Meta("tok", "111", "222").fb_reel_stats("v9")
    assert st == {"views": 500, "reactions": 12, "comments": 0, "shares": 6, "avg_watch_ms": 7200, "follows": 4}
    assert json.dumps(st)
