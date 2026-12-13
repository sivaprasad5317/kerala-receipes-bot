"""Results read-back: ids saved at posting, numbers pulled from Meta, /stats against the plan's targets."""
import responses

from app.meta import Meta
from fakes import button, dt, make_app, msg, photo_msg

G = "https://graph.facebook.com/v25.0/"


def post_on(app, clock, day, name, source=None):
    clock.now = dt(day, 11)
    r = app.store.add(name)
    app.create_draft(r)
    app.router.handle(photo_msg(day * 10, str(r.id)))
    assert r.status == "posted", app.tg.texts
    if source:
        app.router.handle(button(day * 10 + 1, f"src_{source}:{r.id}"))
    return r


def test_post_ids_are_saved_for_read_back():
    app, clock = make_app(dt(14, 11))
    r = post_on(app, clock, 14, "Puttu")
    assert r.fb_post_id == "111_1" and r.ig_media_id == "ig1"


def test_stats_against_targets_and_ai_vs_own():
    app, clock = make_app(dt(14, 11))
    a = post_on(app, clock, 14, "Puttu", "ai")
    post_on(app, clock, 15, "Avial", "own")
    c = post_on(app, clock, 22, "Pazham Pori", "own")
    app.meta.fb_stats = {"111_1": {"views": 100, "reactions": 2}, "111_2": {"views": 300, "reactions": 3, "shares": 1},
                         "111_3": {"views": 250, "reactions": 3}}
    app.meta.ig_stats = {"ig3": {"views": 90, "saves": 2, "shares": 1}}
    clock.now = dt(23, 9)
    app.router.handle(msg(1, "/stats"))
    out = app.tg.sent[-1][0]
    assert "This week (21 Dec): 1 posts\n   Facebook: avg 250 views per post (target 200+) ✅" in out
    assert "1.20 interactions per 100 views (target 1.0+) ✅" in out
    assert "Instagram: avg 90 views, 3 saves + shares" in out
    assert "Last week (14 Dec): 2 posts\n   Facebook: avg 200 views per post (target 150+) ✅" in out
    assert "🤖 AI images: 1 posts, avg 100 views · 📷 Own photos: 2 posts, avg 275 views" in out
    assert a.fb_views == 100 and c.stats_at


def test_hand_made_posts_are_counted_but_not_measured():
    app, clock = make_app(dt(14, 20))
    app.router.handle(msg(1, "/did reel Mutta Roast"))
    app.router.handle(msg(2, "/stats"))
    assert "This week (14 Dec): 1 posts (1 by hand, not measured). No results read yet." in app.tg.texts


def test_runs_refresh_at_most_twice_a_day_and_permission_problems_are_explained():
    app, clock = make_app(dt(14, 11))
    post_on(app, clock, 14, "Puttu")
    app.meta.stats_fail = "(#10) Requires read_insights permission"
    clock.now = dt(14, 13)
    app.run()
    assert "read_insights and instagram_manage_insights" in app.tg.texts
    app.tg.sent.clear()
    clock.now = dt(14, 20)
    app.run()
    assert not app.tg.sent  # within 12 h: no new read, no new alert


@responses.activate
def test_meta_stats_use_current_metric_names():
    responses.get(G + "111_9", json={"reactions": {"data": [], "summary": {"total_count": 7}},
                                     "comments": {"data": [], "summary": {"total_count": 2}},
                                     "shares": {"count": 1}})
    responses.get(G + "111_9/insights", json={"data": [
        {"name": "post_media_view", "values": [{"value": 412}]},
        {"name": "post_total_media_view_unique", "values": [{"value": 380}]}]})
    responses.get(G + "ig9/insights", json={"data": [
        {"name": "views", "values": [{"value": 150}]}, {"name": "reach", "values": [{"value": 120}]},
        {"name": "saved", "values": [{"value": 4}]}, {"name": "shares", "values": [{"value": 3}]},
        {"name": "total_interactions", "values": [{"value": 20}]}]})
    m = Meta("tok", "111", "222")
    assert m.fb_post_stats("111_9") == {"reactions": 7, "comments": 2, "shares": 1, "views": 412, "viewers": 380}
    assert "metric=post_media_view%2Cpost_total_media_view_unique" in responses.calls[1].request.url
    assert m.ig_media_stats("ig9") == {"views": 150, "reach": 120, "saves": 4, "shares": 3, "interactions": 20}
    assert "post_impressions" not in responses.calls[1].request.url
