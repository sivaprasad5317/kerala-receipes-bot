"""/direct: your photo + your caption, posted as is."""
from fakes import dt, make_app, msg, photo_msg


def direct_photo(update_id, caption, **kw):
    return photo_msg(update_id, caption, **kw)


def test_photo_with_direct_caption_posts_as_is_without_gemini():
    app, _ = make_app(dt(7, 10))
    app.router.handle(direct_photo(1, "/direct Sunday puttu 🥥\nMade by amma.\n\n#keralafood #puttu"))
    r = app.store.get(1)
    assert r.status == "posted" and r.notes == "direct post" and r.recipe_name == "Sunday puttu 🥥"
    assert r.ig_caption == r.fb_caption == "Sunday puttu 🥥\nMade by amma.\n\n#keralafood #puttu"
    assert app.meta.ig_posts and app.meta.fb_posts and app.gemini.drafts == 0
    assert "🎉 Posted" in app.tg.texts and len(app.posted_times()) == 1


def test_direct_as_reply_to_a_photo_allows_long_captions():
    app, _ = make_app(dt(7, 10))
    long = "Line " * 300  # longer than Telegram's 1,024-character photo caption
    reply = {"message_id": 5, "photo": [{"file_id": "p5"}]}
    app.router.handle({"update_id": 7, "message": {"message_id": 7, "chat": {"id": 42},
                                                   "text": f"/direct {long}", "reply_to_message": reply}})
    assert app.tg.downloaded == "p5" and app.store.get(1).status == "posted"


def test_direct_needs_photo_and_caption_and_checks_instagram_rules():
    app, _ = make_app(dt(7, 10))
    app.router.handle(msg(1, "/direct hello"))
    assert "needs a photo" in app.tg.texts
    app.router.handle(direct_photo(2, "/direct"))
    assert "Add the caption" in app.tg.texts
    app.router.handle(direct_photo(3, "/direct hi " + " ".join(f"#t{i}" for i in range(6))))
    assert "Not posted" in app.tg.texts and not app.store.recipes() and not app.meta.ig_posts


def test_direct_respects_test_mode_and_stays_out_of_the_draft_flow():
    app, _ = make_app(dt(7, 10))
    app.store.set_config("test_mode", "true")
    app.apply_test_mode()
    app.router.handle(direct_photo(1, "/direct Test post #kerala"))
    r = app.store.get(1)
    assert not app.meta.ig_posts and "Would post" in app.tg.texts and r.status == "drafted"
    assert app.waiting_for_photo() == []  # a later photo won't be matched to it
    seen, real = [], app.gemini.draft_new
    app.gemini.draft_new = lambda existing, **kw: seen.append(list(existing)) or real(existing, **kw)
    app.create_draft()
    assert seen == [[]]  # direct posts aren't sent to Gemini as dish names


def test_normal_photo_flow_unchanged():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "posted" and r.ig_caption != "1"


# ---- different Instagram and Facebook captions ---------------------------------------
from app.commands import split_direct_caption  # noqa: E402


def test_split_caption_rules():
    assert split_direct_caption("Same for both #kerala") == ("Same for both #kerala", "Same for both #kerala", "")
    ig, fb, err = split_direct_caption("IG: Short and sweet #puttu\nFB: Longer story\nwith two lines")
    assert (ig, fb, err) == ("Short and sweet #puttu", "Longer story\nwith two lines", "")
    ig, fb, err = split_direct_caption("facebook: FB first\n\ninstagram: then IG")
    assert (ig, fb) == ("then IG", "FB first") and not err
    assert "Give both" in split_direct_caption("IG: only instagram")[2]
    assert "Start the caption" in split_direct_caption("hello\nIG: a\nFB: b")[2]
    assert "twice" in split_direct_caption("IG: a\nIG: b\nFB: c")[2]
    assert split_direct_caption("Recipe: rice, coconut")[2] == ""  # other "word:" lines are just text


def test_direct_with_different_captions_posts_each_platform_its_own():
    app, _ = make_app(dt(7, 10))
    app.router.handle(direct_photo(1, "/direct\nIG: Sunday puttu 🥥 #keralafood #puttu\n"
                                      "FB: Sunday mornings at home meant puttu and kadala.\nWho else grew up on this?"))
    r = app.store.get(1)
    assert r.status == "posted" and r.recipe_name.startswith("Sunday puttu")
    assert r.ig_caption == "Sunday puttu 🥥 #keralafood #puttu"
    assert r.fb_caption == "Sunday mornings at home meant puttu and kadala.\nWho else grew up on this?"


def test_direct_split_checks_instagram_rules_on_the_instagram_part_only():
    app, _ = make_app(dt(7, 10))
    many = " ".join(f"#t{i}" for i in range(8))
    app.router.handle(direct_photo(1, f"/direct\nIG: hi {many}\nFB: fine"))
    assert "Instagram caption:" in app.tg.texts and not app.store.recipes()
    app.router.handle(direct_photo(2, f"/direct\nIG: Lovely appam #appam\nFB: Story time {many}"))
    assert app.store.get(1).status == "posted"  # Facebook has no 5-hashtag rule


# ---- /ig and /fb: one platform only ------------------------------------------------
def test_ig_posts_to_instagram_only():
    app, _ = make_app(dt(7, 10))
    app.router.handle(direct_photo(1, "/ig Quick appam reel #appam"))
    r = app.store.get(1)
    assert r.platforms == "ig" and r.status == "posted"
    assert app.meta.ig_posts and not app.meta.fb_posts
    assert r.ig_post_url and not r.fb_post_url and "Facebook" not in app.tg.sent[-1][0]
    app.router.handle(msg(2, "/post 1"))
    assert "already posted" in app.tg.texts and len(app.meta.ig_posts) == 1


def test_fb_posts_to_facebook_only_without_instagram_rules():
    app, _ = make_app(dt(7, 10))
    tags = " ".join(f"#t{i}" for i in range(8))  # fine on Facebook
    app.router.handle(direct_photo(1, f"/fb Sunday lunch at home {tags}"))
    r = app.store.get(1)
    assert r.platforms == "fb" and r.status == "posted"
    assert app.meta.fb_posts and not app.meta.ig_posts and r.fb_caption.startswith("Sunday lunch")


def test_ig_failure_retries_instagram_only():
    app, _ = make_app(dt(7, 10))
    app.meta.ig_fail = "boom"
    app.router.handle(direct_photo(1, "/ig Puttu time #puttu"))
    r = app.store.get(1)
    assert r.status == "failed" and not app.meta.fb_posts
    app.meta.ig_fail = None
    app.router.handle(msg(2, "/post 1"))
    assert r.status == "posted" and len(app.meta.ig_posts) == 1 and not app.meta.fb_posts


def test_ig_needs_photo_and_caption_and_test_mode_says_where():
    app, _ = make_app(dt(7, 10))
    app.router.handle(msg(1, "/ig hello"))
    assert "/ig needs a photo" in app.tg.texts
    app.router.handle(direct_photo(2, "/fb"))
    assert "Add the caption after /fb" in app.tg.texts
    app.store.set_config("test_mode", "true")
    app.apply_test_mode()
    app.router.handle(direct_photo(3, "/ig Test #kerala"))
    assert "Would post" in app.tg.texts and "to Instagram now" in app.tg.texts and not app.meta.ig_posts


def test_direct_still_posts_to_both():
    app, _ = make_app(dt(7, 10))
    app.router.handle(direct_photo(1, "/direct Both please #kerala"))
    r = app.store.get(1)
    assert r.platforms == "" and app.meta.ig_posts and app.meta.fb_posts


# ---- /direct, /ig, /fb skip the plan's daily limit -----------------------------------
def test_direct_posts_skip_daily_limit_and_gap_but_not_safety_cap():
    from app import scheduler as sch
    from app.config import HARD_DAILY_CAP
    app, _ = make_app(dt(7, 23))  # outside posting hours too
    app.store.set_config("post_log", sch.format_post_log([(dt(7, 22, 30), True)], dt(7, 23)))  # today's 1 post, 30 min ago
    for i, cmd in enumerate(("/direct Both #kerala", "/ig Insta #kerala", "/fb Face #kerala"), start=1):
        app.router.handle(direct_photo(i, cmd))
        assert app.store.get(i).status == "posted", app.tg.texts
    assert "scheduled" not in app.tg.texts
    app.store.set_config("post_log", sch.format_post_log(
        [(dt(7, 20, i), True) for i in range(HARD_DAILY_CAP)], dt(7, 23)))
    app.router.handle(direct_photo(9, "/ig Over the cap #kerala"))
    assert "Safety cap" in app.tg.texts and app.store.get(4).status != "posted"


def test_scheduled_direct_post_goes_out_with_post_command():
    app, _ = make_app(dt(7, 12))
    r = app.store.add("Old direct", notes="direct post")
    app.store.update(r, ig_caption="Hi #kerala", fb_caption="Hi", status="scheduled",
                     scheduled_at="2026-12-09 11:00", image_url="https://x/y.jpg", platforms="ig")
    app.store.set_config("post_log", "2026-12-07 11:30 manual")
    app.router.handle(msg(1, "/post 1"))
    assert r.status == "posted" and app.meta.ig_posts and not app.meta.fb_posts
