"""Instant-reply inbox (Workers KV, filled by worker/worker.js) and schedule control commands."""
import json
import re

import pytest
import responses

from app.inbox import InboxError, KVInbox
from fakes import dt, full_settings, make_app, msg

BASE = "https://api.cloudflare.com/client/v4/accounts/acc/storage/kv/namespaces/ns1"


@responses.activate
def test_inbox_reads_in_order_and_deletes():
    responses.get(BASE + "/keys", json={"success": True, "result": [{"name": "upd:000000000012"},
                                                                     {"name": "upd:000000000003"}]})
    responses.get(BASE + "/values/upd%3A000000000003", body=json.dumps({"update_id": 3}))
    responses.get(BASE + "/values/upd%3A000000000012", body=json.dumps({"update_id": 12}))
    responses.delete(BASE + "/values/upd%3A000000000003", json={"success": True})
    box = KVInbox("acc", "ns1", "kv-token")
    got = box.fetch()
    assert [u["update_id"] for _, u in got] == [3, 12]
    assert responses.calls[0].request.headers["Authorization"] == "Bearer kv-token"
    assert "prefix=upd%3A" in responses.calls[0].request.url
    box.delete(got[0][0])


@responses.activate
def test_inbox_waits_for_new_entry_when_started_from_telegram():
    responses.get(BASE + "/keys", json={"success": True, "result": []})
    responses.get(BASE + "/keys", json={"success": True, "result": [{"name": "upd:000000000001"}]})
    responses.get(BASE + "/values/upd%3A000000000001", body=json.dumps({"update_id": 1}))
    assert len(KVInbox("acc", "ns1", "t").fetch(wait=True)) == 1
    responses.calls.reset()


@responses.activate
def test_inbox_error_is_explained():
    responses.get(BASE + "/keys", json={"success": False, "errors": [{"message": "Authentication error"}]},
                  status=403)
    with pytest.raises(InboxError, match="Workers KV Storage: Edit"):
        KVInbox("acc", "ns1", "t").fetch()


class FakeInbox:
    def __init__(self, updates):
        self.items = [(f"upd:{u['update_id']:012d}", u) for u in updates]
        self.deleted = []
        self.waited = None

    def fetch(self, wait=False):
        self.waited = wait
        return list(self.items)

    def delete(self, key):
        self.deleted.append(key)


def test_app_uses_inbox_instead_of_get_updates():
    app, _ = make_app(dt(7, 10), settings=full_settings(trigger_source="telegram"))
    app.inbox = FakeInbox([msg(1, "/add Puttu"), msg(2, "/pause", chat_id=999)])
    app.tg.get_updates = lambda offset: pytest.fail("getUpdates must not be used with the Worker")
    assert app.handle_updates() == 1
    assert app.inbox.waited is True and app.inbox.deleted == ["upd:000000000001", "upd:000000000002"]
    assert app.store.get(1).recipe_name == "Puttu" and app.store.config("paused") == "false"


# ---- post now / cancel / delete --------------------------------------------------
def drafted(app, name="Puttu"):
    r = app.store.add(name)
    app.create_draft(r)
    return r


def test_plain_post_now_publishes_immediately():
    app, _ = make_app(dt(7, 10))
    r = drafted(app)
    app.router.handle(msg(1, "post 1 now"))
    assert r.status == "posted" and len(app.meta.ig_posts) == 1


def test_cancel_takes_post_off_schedule_but_keeps_draft():
    app, _ = make_app(dt(7, 10))
    r = drafted(app)
    app.router.handle(msg(1, "/approve 1"))
    assert r.post_date == "2026-12-07 13:00"
    app.router.handle(msg(2, "cancel 1"))
    assert r.status == "drafted" and r.post_date == "" and r.ig_caption
    assert "off the schedule" in app.tg.texts
    app.router.handle(msg(3, "/cancel 1"))
    assert "isn't scheduled" in app.tg.texts


def test_delete_removes_scheduled_post_and_frees_slot():
    app, _ = make_app(dt(7, 10))
    a, b = drafted(app, "A"), drafted(app, "B")
    for i in (1, 2):
        app.router.handle(msg(i, f"/approve {i}"))
    assert b.post_date == "2026-12-07 19:30"
    app.router.handle(msg(3, "delete 1"))
    assert a.status == "skipped" and "removed" in app.tg.texts
    assert b.post_date == "2026-12-07 13:00"  # moves up into the freed slot


def test_delete_published_post_explains():
    app, _ = make_app(dt(7, 10))
    r = drafted(app)
    app.router.handle(msg(1, "/post 1 now"))
    app.router.handle(msg(2, "/delete 1"))
    assert "already published" in app.tg.texts and r.status == "posted"
