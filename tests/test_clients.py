"""Each API client against mocked HTTP (no real network)."""
import base64
import io
import json
import re

import pytest
import responses
from PIL import Image

from app import http
from app.gemini import Gemini, GeminiError
from app.imagegen import smart_fit, to_post_jpeg
from app.meta import Meta, MetaError
from app.models import Recipe
from app.storage import GitHubStorage, StorageError
from app.telegram_bot import Telegram, split_text
from fakes import FB_CAPTION, IG_CAPTION, png_bytes

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/test-model:generateContent"
G = "https://graph.facebook.com/v25.0/"


def gemini_reply(payload) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


GOOD_DRAFT = {"instagram_caption": IG_CAPTION, "facebook_caption": FB_CAPTION,
              "image_prompt": "Puttu and kadala curry on a banana leaf, overhead"}


# ---- Gemini -------------------------------------------------------------------
@responses.activate
def test_gemini_draft_valid_json():
    responses.post(GEMINI_URL, json=gemini_reply(GOOD_DRAFT))
    calls = []
    g = Gemini("secret-key", "test-model", on_call=lambda: calls.append(1))
    out = g.draft(Recipe(id=1, recipe_name="Puttu"))
    assert out.instagram_caption.startswith("Nalla") and len(calls) == 1
    req = responses.calls[0].request
    assert req.headers["x-goog-api-key"] == "secret-key" and "secret-key" not in req.url
    body = json.loads(req.body)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "Puttu" in body["contents"][0]["parts"][0]["text"]


@responses.activate
def test_gemini_retries_invalid_json_then_succeeds():
    responses.post(GEMINI_URL, json=gemini_reply("not json {"))
    responses.post(GEMINI_URL, json=gemini_reply({**GOOD_DRAFT, "instagram_caption": "too few #tags"}))
    responses.post(GEMINI_URL, json=gemini_reply("```json\n" + json.dumps(GOOD_DRAFT) + "\n```"))
    out = Gemini("k", "test-model").draft(Recipe(id=1, recipe_name="Puttu"))
    assert out.image_prompt
    assert len(responses.calls) == 3
    assert "rejected" in json.loads(responses.calls[2].request.body)["contents"][0]["parts"][0]["text"]


@responses.activate
def test_gemini_gives_up_after_three_invalid():
    for _ in range(3):
        responses.post(GEMINI_URL, json=gemini_reply("{}"))
    with pytest.raises(GeminiError, match="3 times"):
        Gemini("k", "test-model").draft(Recipe(id=1, recipe_name="Puttu"))
    assert len(responses.calls) == 3


@responses.activate
def test_gemini_trims_extra_hashtags():
    many = IG_CAPTION + " " + " ".join(f"#extra{i}" for i in range(10))
    responses.post(GEMINI_URL, json=gemini_reply({**GOOD_DRAFT, "instagram_caption": many}))
    out = Gemini("k", "test-model").draft(Recipe(id=1, recipe_name="Puttu"))
    assert len(re.findall(r"#\w+", out.instagram_caption)) == 5  # Instagram's limit


@responses.activate
def test_gemini_new_dish_and_post_in_one_call_rejects_duplicates():
    responses.post(GEMINI_URL, json=gemini_reply({**GOOD_DRAFT, "recipe_name": "Puttu"}))
    responses.post(GEMINI_URL, json=gemini_reply({**GOOD_DRAFT, "recipe_name": "Avial", "malayalam_name": "അവിയൽ"}))
    s = Gemini("k", "test-model").draft_new(["puttu"])
    assert s.recipe_name == "Avial" and s.instagram_caption and s.image_prompt
    assert "already on the page): puttu" in json.loads(responses.calls[0].request.body)["contents"][0]["parts"][0]["text"]


def gemini_with_usage(data, thoughts=0):
    reply = gemini_reply(data)
    reply["usageMetadata"] = {"promptTokenCount": 600, "candidatesTokenCount": 700,
                              "thoughtsTokenCount": thoughts, "totalTokenCount": 1300 + thoughts}
    return reply


@responses.activate
def test_gemini_turns_thinking_off_caps_output_and_reports_tokens():
    responses.post(GEMINI_URL, json=gemini_with_usage(GOOD_DRAFT))
    seen = []
    g = Gemini("k", "test-model")
    g.on_tokens = seen.append
    g.draft(Recipe(id=1, recipe_name="Puttu"))
    cfg = json.loads(responses.calls[0].request.body)["generationConfig"]
    assert cfg["thinkingConfig"] == {"thinkingBudget": 0} and cfg["maxOutputTokens"] == 2048
    assert seen == [1300]


@responses.activate
def test_gemini_model_that_cannot_turn_thinking_off_falls_back_once():
    responses.post(GEMINI_URL, json={"error": {"message": "Request contains an invalid argument.",
                                                "status": "INVALID_ARGUMENT"}}, status=400)
    responses.post(GEMINI_URL, json=gemini_with_usage(GOOD_DRAFT, thoughts=300))
    calls, remembered = [], []
    g = Gemini("k", "test-model", on_call=lambda: calls.append(1))
    g.on_thinking_unsupported = lambda: remembered.append(1)
    g.draft(Recipe(id=1, recipe_name="Puttu"))
    cfg = json.loads(responses.calls[1].request.body)["generationConfig"]
    assert "thinkingConfig" not in cfg and "maxOutputTokens" not in cfg
    assert g.thinking_off is False and len(calls) == 2 and remembered == [1]


@responses.activate
def test_gemini_400_for_another_reason_is_reported_not_remembered():
    for _ in range(2):
        responses.post(GEMINI_URL, json={"error": {"message": "API key not valid"}}, status=400)
    remembered = []
    g = Gemini("k", "test-model")
    g.on_thinking_unsupported = lambda: remembered.append(1)
    with pytest.raises(GeminiError, match="API key not valid"):
        g.generate_text("hi")
    assert g.thinking_off is True and remembered == []


@responses.activate
def test_gemini_http_error_has_no_key():
    responses.post(GEMINI_URL, json={"error": {"message": "API key not valid. key=abc123"}}, status=400)
    with pytest.raises(GeminiError) as e:
        Gemini("abc123", "test-model").generate_text("hi")
    assert "abc123" not in str(e.value)


# ---- photo processing ---------------------------------------------------------
@pytest.mark.parametrize("size", [(1024, 1024), (1344, 768), (768, 1344), (500, 300)])
def test_post_jpeg_is_1080x1350(size):
    jpeg = to_post_jpeg(png_bytes(size), "@testpage")
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.size == (1080, 1350)


def test_smart_fit_crops_at_most_12_percent():
    img = Image.new("RGB", (1024, 1024))
    img.paste((255, 0, 0), (0, 0, 60, 1024))  # red strip on the left edge
    out = smart_fit(img)
    # A square is scaled ~1.2x and centre-cropped ~73px per side, so the 72px edge strip is cut off,
    # while the gap above and below is padded with a blurred copy (not more cropping).
    assert out.size == (1080, 1350)
    left_px = out.getpixel((2, 675))
    assert not (left_px[0] > 200 and left_px[1] < 50)


# ---- GitHub storage -------------------------------------------------------------
CONTENTS = "https://api.github.com/repos/me/repo/contents/images/2026/12/1.jpg"
RAW = "https://raw.githubusercontent.com/me/repo/main/images/2026/12/1.jpg"


@responses.activate
def test_storage_commits_and_verifies_raw_url():
    responses.get(CONTENTS, status=404)
    responses.put(CONTENTS, json={"content": {}}, status=201)
    responses.get(RAW, status=404)  # CDN not ready yet
    responses.get(RAW, status=200)
    url = GitHubStorage("gh-token", "me/repo").upload("images/2026/12/1.jpg", b"jpegbytes", "msg")
    assert url == RAW
    body = json.loads(responses.calls[1].request.body)
    assert base64.b64decode(body["content"]) == b"jpegbytes" and body["branch"] == "main"
    assert "sha" not in body


@responses.activate
def test_storage_updates_existing_file_with_sha():
    responses.get(CONTENTS, json={"sha": "abc"})
    responses.put(CONTENTS, json={}, status=200)
    responses.get(RAW, status=200)
    GitHubStorage("t", "me/repo").upload("images/2026/12/1.jpg", b"x", "m")
    assert json.loads(responses.calls[1].request.body)["sha"] == "abc"


@responses.activate
def test_storage_raises_if_url_never_200():
    responses.get(CONTENTS, status=404)
    responses.put(CONTENTS, json={}, status=201)
    responses.get(RAW, status=404)
    with pytest.raises(StorageError, match="did not return 200"):
        GitHubStorage("t", "me/repo").upload("images/2026/12/1.jpg", b"x", "m")


# ---- Telegram ---------------------------------------------------------------------
TG = "https://api.telegram.org/bot1:secret/"


@responses.activate
def test_telegram_get_updates_and_owner_check():
    responses.post(TG + "getUpdates", json={"ok": True, "result": [{"update_id": 5}]})
    tg = Telegram("1:secret", "42")
    assert tg.get_updates(5) == [{"update_id": 5}]
    assert "offset=5" in responses.calls[0].request.body
    assert tg.is_from_owner({"message": {"chat": {"id": 42}}})
    assert not tg.is_from_owner({"message": {"chat": {"id": 7}}})
    assert tg.is_from_owner({"callback_query": {"message": {"chat": {"id": 42}}}})
    assert not tg.is_from_owner({"callback_query": {"from": {"id": 42}, "message": {"chat": {"id": 7}}}})


@responses.activate
def test_telegram_send_with_buttons_and_photo_upload():
    responses.post(TG + "sendMessage", json={"ok": True, "result": {"message_id": 1}})
    responses.post(TG + "sendPhoto", json={"ok": True, "result": {"message_id": 2}})
    tg = Telegram("1:secret", "42")
    assert tg.send("hi", buttons=[[{"text": "✅", "callback_data": "approve:1"}]]) == 1
    assert "reply_markup" in responses.calls[0].request.body
    assert tg.send_photo(b"\xff\xd8jpeg", "caption") == 2
    assert b"draft.jpg" in responses.calls[1].request.body


@responses.activate
def test_telegram_error_message_hides_token():
    responses.post(TG + "sendMessage", json={"ok": False, "description": "Forbidden: bot was blocked"})
    with pytest.raises(Exception) as e:
        Telegram("1:secret", "42").send("hi")
    assert "secret" not in str(e.value) and "blocked" in str(e.value)


def test_split_long_text():
    parts = split_text("line\n" * 2000)
    assert all(len(p) <= 4096 for p in parts) and len(parts) == 3


# ---- Meta ----------------------------------------------------------------------------
@responses.activate
def test_facebook_photo_post():
    responses.get(G + "111/posts", json={"data": []})
    responses.post(G + "111/photos", json={"id": "9", "post_id": "111_9"})
    responses.get(G + "111_9", json={"permalink_url": "https://www.facebook.com/p/9"})
    url = Meta("tok", "111", "222").post_facebook("https://img/1.jpg", "Hello")
    assert url == "https://www.facebook.com/p/9"
    body = responses.calls[1].request.body
    assert "url=https" in body and "message=Hello" in body


@responses.activate
def test_facebook_skips_duplicate():
    responses.get(G + "111/posts", json={"data": [{"message": "Hello  world", "permalink_url": "https://fb/1"}]})
    assert Meta("tok", "111", "222").post_facebook("u", "hello world") == "https://fb/1"
    assert len(responses.calls) == 1  # no POST


@responses.activate
def test_facebook_photo_post_is_not_retried_blindly():
    responses.get(G + "111/posts", json={"data": []})
    responses.post(G + "111/photos", json={"error": {"message": "Service unavailable"}}, status=503)
    with pytest.raises(MetaError):
        Meta("tok", "111", "222").post_facebook("u", "m")
    assert len([c for c in responses.calls if c.request.method == "POST"]) == 1


@responses.activate
def test_instagram_container_poll_publish_permalink():
    responses.get(G + "222/media", json={"data": []})
    responses.post(G + "222/media", json={"id": "c1"})
    responses.get(G + "c1", json={"status_code": "IN_PROGRESS"})
    responses.get(G + "c1", json={"status_code": "FINISHED"})
    responses.post(G + "222/media_publish", json={"id": "m1"})
    responses.get(G + "m1", json={"permalink": "https://www.instagram.com/p/abc/"})
    url = Meta("tok", "111", "222", poll_interval=0).post_instagram("https://img/1.jpg", "Caption")
    assert url == "https://www.instagram.com/p/abc/"
    assert "creation_id=c1" in responses.calls[4].request.body


@responses.activate
def test_instagram_container_error():
    responses.get(G + "222/media", json={"data": []})
    responses.post(G + "222/media", json={"id": "c1"})
    responses.get(G + "c1", json={"status_code": "ERROR"})
    with pytest.raises(MetaError, match="could not process"):
        Meta("tok", "111", "222", poll_interval=0).post_instagram("u", "c")


@responses.activate
def test_instagram_publishing_limit():
    responses.get(G + "222/content_publishing_limit",
                  json={"data": [{"quota_usage": 46, "config": {"quota_total": 50, "quota_duration": 86400}}]})
    ok, info = Meta("tok", "111", "222").ig_quota_ok()
    assert not ok and "46/50" in info


@responses.activate
def test_meta_expired_token_message_and_no_token_leak():
    responses.get(G + "222/content_publishing_limit",
                  json={"error": {"message": "Error validating access token", "code": 190}}, status=400)
    with pytest.raises(MetaError) as e:
        Meta("SECRETTOKEN", "111", "222").ig_quota()
    assert "long-lived Page token" in str(e.value) and "SECRETTOKEN" not in str(e.value)


def test_redact():
    s = http.redact("https://x/bot123:ABC/sendMessage?access_token=EAA123&key=zz Bearer abc.def")
    assert "ABC" not in s and "EAA123" not in s and "zz" not in s and "abc.def" not in s


# ---- Instagram caption rules & photo download ------------------------------------
def test_ig_caption_rules():
    from pydantic import ValidationError
    from app.models import DraftContent, validate_ig_caption
    long_hook = "x" * 130 + "\nrest of caption #a #b"
    with pytest.raises(ValidationError, match="hook"):
        DraftContent(instagram_caption=long_hook, facebook_caption=FB_CAPTION, image_prompt="a" * 30)
    with pytest.raises(ValidationError, match="links"):
        DraftContent(instagram_caption="A good hook line here\nFull recipe at https://example.com today #a", facebook_caption=FB_CAPTION,
                     image_prompt="a" * 30)
    assert "allows 5" in validate_ig_caption("hi #a #b #c #d #e #f")
    assert validate_ig_caption("hi #a #b #c #d #e") is None


@responses.activate
def test_telegram_download_file():
    responses.post(TG + "getFile", json={"ok": True, "result": {"file_path": "photos/file_1.jpg"}})
    responses.get("https://api.telegram.org/file/bot1:secret/photos/file_1.jpg", body=b"JPEGDATA")
    assert Telegram("1:secret", "42").download_file("abc") == b"JPEGDATA"


def test_phone_photo_rotation_is_respected():
    img = Image.new("RGB", (1200, 900), (10, 200, 10))
    exif = img.getexif()
    exif[0x0112] = 6  # "rotate 90°": a portrait phone photo stored sideways
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    out = Image.open(io.BytesIO(to_post_jpeg(buf.getvalue())))
    assert out.size == (1080, 1350)
