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
