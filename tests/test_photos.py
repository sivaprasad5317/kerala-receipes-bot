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
