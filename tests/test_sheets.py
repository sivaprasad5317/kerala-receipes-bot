"""Sheet storage: logic on the in-memory worksheet, plus the real gspread client over mocked HTTP."""
import json
import re

import responses

from app.models import RECIPE_HEADERS
from app.sheets import FakeWorksheet, SheetStore


def test_creates_headers_and_default_config():
    store = SheetStore(FakeWorksheet(), FakeWorksheet())
    assert store.recipes_ws.rows[0] == RECIPE_HEADERS
    assert store.config("max_posts_per_day") == "4" and store.config("post_slots") == "09:00,13:00,16:00,21:00"
    keys = [r[0] for r in store.config_ws.rows[1:]]
    assert "telegram_update_offset" in keys and "paused" in keys and "auto_approve" in keys


def test_rows_added_on_phone_get_ids_and_status():
    ws = FakeWorksheet([RECIPE_HEADERS, ["", "Pazham pori", "", "evening snack"], ["7", "Avial", "", "", "", "QUEUED"]])
    store = SheetStore(ws, FakeWorksheet())
    store.normalize()
    names = {r.recipe_name: r for r in store.recipes()}
    assert names["Avial"].status == "queued" and names["Avial"].id == 7
    assert names["Pazham pori"].id == 8 and names["Pazham pori"].status == "queued"
    assert ws.rows[1][0] == "8" and ws.rows[1][5] == "queued"


def test_user_column_order_is_respected_and_missing_columns_appended():
    headers = ["recipe_name", "id", "status"]
    ws = FakeWorksheet([headers, ["Puttu", "1", "queued"]])
    store = SheetStore(ws, FakeWorksheet())
    r = store.get(1)
    store.update(r, ig_caption="hello")
    assert ws.rows[0][:3] == headers and "ig_caption" in ws.rows[0]
    assert ws.rows[1][ws.rows[0].index("ig_caption")] == "hello"


def test_add_and_config_roundtrip():
    store = SheetStore.in_memory()
    r = store.add("Puttu", "പുട്ട്", "breakfast")
    store.set_config("paused", "true")
    store.set_config("new_key", "x")
    fresh = SheetStore(store.recipes_ws, store.config_ws)
    assert fresh.get(r.id).malayalam_name == "പുട്ട്"
    assert fresh.config("paused") == "true" and fresh.config("new_key") == "x"


def test_readonly_store_only_writes_usage():
    base = SheetStore.in_memory()
    base.add("Puttu")
    ro = SheetStore(base.recipes_ws, base.config_ws, readonly=True)
    ro.update(ro.get(1), status="posted")
    ro.set_config("paused", "true")
    ro.set_configs({"images": 1, "images_day": "2026-12-07"})
    fresh = SheetStore(base.recipes_ws, base.config_ws)
    assert fresh.get(1).status == "queued" and fresh.config("paused") == "false"
    assert fresh.config("images") == "1"


# ---- real gspread over mocked HTTP --------------------------------------------
API = "https://sheets.googleapis.com/v4/spreadsheets/SHEET"


@responses.activate
def test_gspread_client_reads_and_writes_over_http():
    import gspread
    from google.auth.credentials import AnonymousCredentials

    meta = {"spreadsheetId": "SHEET", "properties": {"title": "Recipes DB"}, "sheets": [
        {"properties": {"title": "Recipes", "sheetId": 1, "index": 0,
                        "gridProperties": {"rowCount": 100, "columnCount": 14}}},
        {"properties": {"title": "Config", "sheetId": 2, "index": 1,
                        "gridProperties": {"rowCount": 100, "columnCount": 2}}}]}
    responses.get(re.compile(API + r"(\?.*)?$"), json=meta)
    responses.get(re.compile(API + r"/values/(%27)?Recipes.*"),
                  json={"values": [RECIPE_HEADERS, ["1", "Puttu", "", "", "", "queued"]]})
    cfg_rows = [["key", "value"]] + [[k, "x"] for k in (
        "telegram_update_offset", "max_posts_per_day", "post_slots", "paused", "auto_approve", "post_log",
        "gemini_calls", "gemini_day", "images", "images_day")]
    responses.get(re.compile(API + r"/values/(%27)?Config.*"), json={"values": cfg_rows})
    responses.post(re.compile(API + r"/values:batchUpdate"), json={})

    gc = gspread.Client(auth=AnonymousCredentials())
    store = SheetStore.from_spreadsheet(gc.open_by_key("SHEET"))
    r = store.get(1)
    assert r.recipe_name == "Puttu"
    store.update(r, status="drafted")
    body = json.loads(responses.calls[-1].request.body)
    assert body["valueInputOption"] == "RAW"
    ranges = [d["range"] for d in body["data"]]
    assert any(rg.endswith("F2") for rg in ranges)  # status column, row 2
    assert any(d["values"] == [["drafted"]] for d in body["data"])
