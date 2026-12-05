from fakes import button, dt, make_app, msg


def run_cmd(app, text):
    app.tg.sent.clear()
    app.router.handle(msg(1, text))
    return app.tg.texts


def test_help_lists_commands():
    app, _ = make_app(dt(7, 10))
    out = run_cmd(app, "/help")
    for c in ("/new", "/add", "/idea", "/queue", "/prompt", "/post", "/editig", "/editfb", "/delete", "/status"):
        assert c in out
    for gone in ("/slots", "/limit", "/approve", "/pause"):
        assert gone not in out


def test_new_drafts_next_idea_or_several():
    app, _ = make_app(dt(7, 10))
    app.store.add("Avial")
    run_cmd(app, "new")
    assert app.store.get(1).status == "drafted"
    run_cmd(app, "/new 2")
    assert app.gemini.suggestions == 2 and len(app.waiting_for_photo()) == 3
    assert "1 to 5" in run_cmd(app, "/new 9")


def test_add_drafts_now_and_idea_saves_for_later():
    app, _ = make_app(dt(7, 10))
    run_cmd(app, "/add Kappa biriyani | Kottayam style")
    r = app.store.get(1)
    assert r.status == "drafted" and r.notes == "Kottayam style" and r.ig_caption
    out = run_cmd(app, "/add kappa BIRIYANI")  # already drafted: resend it
    assert app.gemini.drafts == 1 and r.ig_caption in out
    assert "Saved #2 Avial" in run_cmd(app, "/idea Avial")
    assert app.store.get(2).status == "queued"
    assert "already" in run_cmd(app, "/idea avial")


def test_retired_commands_explain():
    app, _ = make_app(dt(7, 10))
    assert "No approval step" in run_cmd(app, "/approve 1")
    assert "no schedule" in run_cmd(app, "/slots 09:00")


def test_edit_captions_keep_newlines_and_validate():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    run_cmd(app, "/editfb 1 Line one\nLine two")
    assert r.fb_caption == "Line one\nLine two"
    assert "Too long" in run_cmd(app, "/editig 1 " + "a" * 2300)
    assert "Too many hashtags" in run_cmd(app, "/editig 1 hi " + " ".join(f"#t{i}" for i in range(31)))
    assert "updated" in run_cmd(app, "/editig 1 New caption #kerala")
    assert r.ig_caption == "New caption #kerala"


def test_queue_and_status():
    app, _ = make_app(dt(7, 10))
    app.create_draft(app.store.add("Puttu"))
    app.store.add("Avial")
    out = run_cmd(app, "queue")
    assert "waiting for your photo" in out and "#1 Puttu" in out and "#2 Avial" in out
    out = run_cmd(app, "/status")
    assert "Drafts waiting for your photo: 1" in out and "Saved ideas: 1" in out and "Gemini" in out


def test_buttons_new_caption_skip_and_old_buttons():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    app.router.handle(button(2, "newcap:1"))
    assert app.gemini.drafts == 2 and app.tg.removed == [99]
    app.router.handle(button(3, "approve:1"))
    assert "old version" in app.tg.texts
    app.router.handle(button(4, "skip:1"))
    assert r.status == "skipped"


def test_unknown_command():
    app, _ = make_app(dt(7, 10))
    assert "Unknown command" in run_cmd(app, "/foo")
    assert "/help" in run_cmd(app, "hello there")
