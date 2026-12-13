"""Matching the photo you send to the right draft."""
from fakes import button, dt, make_app, msg, photo_msg


def drafts(app, *names):
    out = []
    for n in names:
        r = app.store.add(n)
        app.create_draft(r)
        out.append(r)
    return out


def test_photo_with_number_posts_that_draft():
    app, _ = make_app(dt(7, 10))
    a, b = drafts(app, "Puttu", "Avial")
    app.router.handle(photo_msg(5, "2", as_document=True))
    assert b.status == "posted" and a.status == "drafted" and app.tg.downloaded == "doc1"


def test_reply_to_any_of_the_three_messages_works():
    app, clock = make_app(dt(7, 10))
    a, b = drafts(app, "Puttu", "Avial")  # messages 1-3 are Puttu, 4-6 Avial
    app.router.handle(photo_msg(7, reply_to=1))
    assert a.status == "posted" and b.status == "drafted"
    clock.now = dt(8, 11)  # one post a day by default
    app.router.handle(photo_msg(8, reply_to=6))
    assert b.status == "posted"


def test_reply_to_unknown_message_falls_back_to_number_in_text():
    app, _ = make_app(dt(7, 10))
    a, b = drafts(app, "Puttu", "Avial")
    app.router.handle(photo_msg(7, reply_to={"message_id": 555, "text": "📘 Facebook #1:\n\n..."}))
    assert a.status == "posted"


def test_reprinted_prompt_can_be_replied_to():
    app, _ = make_app(dt(7, 10))
    a, b = drafts(app, "Puttu", "Avial")
    app.router.handle(msg(9, "/prompt 1"))
    assert app.tg.sent[-1][0].startswith("Create a realistic photo of Puttu")
    app.router.handle(photo_msg(10, reply_to=len(app.tg.sent)))
    assert a.status == "posted"


def test_photo_without_caption_asks_which_draft_when_several_wait():
    app, _ = make_app(dt(7, 10))
    drafts(app, "Puttu", "Avial")
    app.router.handle(photo_msg(5))
    assert "Which draft" in app.tg.texts and "#1 Puttu" in app.tg.texts and not app.meta.ig_posts


def test_photo_with_nothing_waiting_explains():
    app, _ = make_app(dt(7, 10))
    app.router.handle(photo_msg(5))
    assert "No draft is waiting" in app.tg.texts


def test_photo_with_dish_name_writes_captions_then_waits_for_post_button():
    app, _ = make_app(dt(7, 10))
    app.router.handle(photo_msg(5, "Pazham pori | evening snack"))
    r = app.store.get(1)
    assert r.recipe_name == "Pazham pori" and r.notes == "evening snack"
    assert r.ig_caption and r.image_url and r.status == "drafted" and not app.meta.ig_posts
    labels = [b["callback_data"] for row in app.tg.sent[-1][1] for b in row]
    assert labels[0] == "post:1"
    app.router.handle(button(6, "post:1"))
    assert r.status == "posted"


def test_photo_for_posted_recipe_is_refused():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.store.update(r, status="posted", ig_post_url="x", fb_post_url="y")
    app.router.handle(photo_msg(5, "1"))
    assert "already posted" in app.tg.texts


def test_old_drafts_still_take_a_photo():
    app, _ = make_app(dt(7, 10))
    (r,) = drafts(app, "Puttu")
    app.store.update(r, status="approved", image_url="https://old/ai.jpg")  # from the old version
    app.router.handle(photo_msg(5, "1"))
    assert r.status == "posted" and r.image_url != "https://old/ai.jpg"
