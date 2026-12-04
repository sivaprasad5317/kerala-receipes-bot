from fakes import button, dt, make_app, msg


def run_cmd(app, text):
    app.tg.sent.clear()
    app.router.handle(msg(1, text))
    return app.tg.texts


def test_help_lists_commands():
    app, _ = make_app(dt(7, 10))
    out = run_cmd(app, "/help")
    for c in ("/add", "/queue", "/next", "/post", "/editig", "/editfb", "/skip", "/limit", "/slots",
              "/pause", "/resume", "/autoapprove", "/status"):
        assert c in out


def test_add_with_notes_and_duplicate():
    app, _ = make_app(dt(7, 10))
    assert "Queued #1 Kappa biriyani" in run_cmd(app, "/add Kappa biriyani | Kottayam style")
    assert app.store.get(1).notes == "Kottayam style"
    assert "already" in run_cmd(app, "/add kappa BIRIYANI")


def test_limit_show_set_and_validate():
    app, _ = make_app(dt(7, 10))
    assert "2 scheduled posts/day" in run_cmd(app, "/limit")
    assert "Limit set to 3" in run_cmd(app, "/limit 3")
    assert "add times with /slots" in app.tg.texts
    assert app.store.config("max_posts_per_day") == "3"
    assert "1 to 25" in run_cmd(app, "/limit 26")
    assert "1 to 25" in run_cmd(app, "/limit 0")
    assert "1 to 25" in run_cmd(app, "/limit lots")
    assert app.store.config("max_posts_per_day") == "3"


def test_slots_set_and_validate():
    app, _ = make_app(dt(7, 10))
    assert "13:00,19:30" in run_cmd(app, "/slots")
    assert "Slots set to 08:30,12:00,18:45" in run_cmd(app, "/slots 18:45, 08:30,12:00")
    assert "not a valid time" in run_cmd(app, "/slots 7pm")
    assert "outside 06:00-23:00" in run_cmd(app, "/slots 02:00")
    assert app.store.config("post_slots") == "08:30,12:00,18:45"


def test_pause_resume_autoapprove():
    app, _ = make_app(dt(7, 10))
    run_cmd(app, "/pause")
    assert app.paused
    run_cmd(app, "/resume")
    assert not app.paused
    run_cmd(app, "/autoapprove on")
    assert app.auto_approve
    assert "Use /autoapprove on or off" in run_cmd(app, "/autoapprove maybe")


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


def test_post_schedules_at_next_free_slot():
    app, clock = make_app(dt(7, 14, 30))
    r = app.store.add("Puttu")
    app.create_draft(r)
    assert "today 19:30 IST" in run_cmd(app, "/post 1")
    clock.now = dt(7, 19, 40)  # slot just passed, cron is late: say so plainly
    assert "next run" in run_cmd(app, "/queue")
    assert r.status == "approved"
    assert "No recipe #9" in run_cmd(app, "/post 9")


def test_skip_and_queue_and_status():
    app, _ = make_app(dt(7, 10))
    for name in ("A", "B", "C", "D"):
        app.create_draft(app.store.add(name))
    for i in (1, 2, 3):
        run_cmd(app, f"/post {i}")
    run_cmd(app, "/skip 4")
    assert app.store.get(4).status == "skipped"
    q = run_cmd(app, "/queue")
    assert "posting today" in q and "Rolled over" in q and "#3 C: tomorrow 13:00" in q
    s = run_cmd(app, "/status")
    assert "Scheduled posts in last 24h: 0/2 · manual extras: 0" in s and "Rolled over to later days: 1" in s
    assert "Gemini calls 4/15" in s and "Images 4/20" in s and "Paused: no" in s


def test_buttons_new_image_new_caption_skip():
    app, _ = make_app(dt(7, 10))
    r = app.store.add("Puttu")
    app.create_draft(r)
    first_url = r.image_url
    app.router.handle(button(2, "newimg:1"))
    assert r.image_url != first_url and r.image_url.endswith(".jpg")  # fresh name, no stale cache
    app.router.handle(button(3, "newcap:1"))
    assert app.gemini.drafts == 2
    app.router.handle(button(4, "skip:1"))
    assert r.status == "skipped"
    app.router.handle(button(5, "approve:1"))
    assert "already skipped" in app.tg.texts
    assert 99 in app.tg.removed


def test_unknown_command():
    app, _ = make_app(dt(7, 10))
    assert "Unknown command" in run_cmd(app, "/dance")
    assert "/help" in run_cmd(app, "hello")
