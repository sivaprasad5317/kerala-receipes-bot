"""Using your own photo from Telegram instead of an AI image."""
from fakes import dt, make_app


def photo_msg(update_id, caption=None, as_document=False):
    m = {"message_id": update_id, "chat": {"id": 42}}
    if as_document:
        m["document"] = {"file_id": "doc1", "mime_type": "image/jpeg"}
    else:
        m["photo"] = [{"file_id": "small"}, {"file_id": "big"}]
    if caption is not None:
        m["caption"] = caption
    return {"update_id": update_id, "message": m}


def test_photo_with_number_replaces_draft_image_without_ai():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    ai_url, calls = r.image_url, app.imagegen.calls
    app.router.handle(photo_msg(5, "1"))
    assert app.tg.downloaded == "big"  # largest size
    assert r.image_url != ai_url and app.imagegen.calls == calls
    assert app.gemini.drafts == 1  # captions kept
    assert r.status == "drafted" and app.tg.sent[-1][1]  # sent back with buttons


def test_photo_with_dish_name_creates_post_with_captions():
    app, _ = make_app(dt(7, 10))
    app.router.handle(photo_msg(5, "Pazham pori | evening snack", as_document=True))
    r = app.store.get(1)
    assert r.recipe_name == "Pazham pori" and r.notes == "evening snack"
    assert r.status == "drafted" and r.ig_caption and r.image_url
    assert app.imagegen.calls == 0 and app.tg.downloaded == "doc1"


def test_photo_for_queued_recipe_by_name_reuses_row():
    app, _ = make_app(dt(7, 10))
    app.store.add("Avial")
    app.router.handle(photo_msg(5, "avial"))
    assert len(app.store.recipes()) == 1 and app.store.get(1).status == "drafted"


def test_photo_without_caption_asks_for_one():
    app, _ = make_app(dt(7, 10))
    app.router.handle(photo_msg(5))
    assert "caption" in app.tg.texts and not app.store.recipes()


def test_photo_for_posted_recipe_is_refused():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.store.update(r, status="posted", ig_post_url="x", fb_post_url="y")
    app.tg.updates = [photo_msg(5, "1")]
    app.handle_updates()
    assert "already posted" in app.tg.texts


# ---- approve by text, own-image mode, ChatGPT prompt -----------------------------
from fakes import button, msg  # noqa: E402


def test_typing_approve_approves_latest_draft():
    app, _ = make_app(dt(7, 10))
    a, b = app.store.add("Puttu"), app.store.add("Avial")
    app.create_draft(a)
    app.create_draft(b)
    app.tg.updates = [msg(1, "Approve")]
    app.handle_updates()
    assert b.status == "approved" and a.status == "drafted"
    assert "Approved #2 Avial" in app.tg.texts
    app.tg.updates = [msg(2, "approve 1")]
    app.handle_updates()
    assert a.status == "approved"


def test_approve_button_reply():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    app.router.handle(button(3, "approve:1"))
    assert r.status == "approved" and "today 13:00 IST" in app.tg.texts


def test_draft_includes_chatgpt_prompt():
    app, _ = make_app(dt(7, 10))
    app.create_draft(app.store.add("Puttu"))
    caption = app.tg.photos[-1][1]
    assert "ChatGPT" in caption and "caption 1" in caption and "banana leaf" in caption


def test_own_images_mode_waits_for_your_photo():
    app, _ = make_app(dt(7, 10))
    app.tg.updates = [msg(1, "/images own")]
    app.handle_updates()
    assert app.own_images
    r = app.store.add("Puttu")
    app.run()
    assert app.imagegen.calls == 0 and r.status == "drafted" and not r.image_url
    assert "No image yet" in app.tg.texts and "ChatGPT" in app.tg.texts
    app.run()
    assert app.gemini.drafts == 2  # one per run, for the two slots, then it waits
    app.router.handle(button(5, "approve:1"))
    assert r.status == "drafted" and "has no image yet" in app.tg.texts
    app.router.handle(photo_msg(6, "1"))
    assert r.image_url and r.status == "drafted"
    app.router.handle(msg(7, "/approve 1"))
    assert r.status == "approved"


def test_own_images_with_auto_approve_schedules_once_photo_arrives():
    app, _ = make_app(dt(7, 10))
    app.store.set_configs({"image_source": "own", "auto_approve": "true"})
    r = app.store.add("Puttu")
    app.create_draft(r)
    assert r.status == "drafted"
    app.router.handle(photo_msg(6, "1"))
    assert r.status == "approved" and r.post_date == "2026-12-07 13:00"
