"""Minimal Telegram Bot API client (long-polling with getUpdates, no webhook)."""
from __future__ import annotations

import json
import logging

import requests

from . import http

log = logging.getLogger(__name__)

TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024


class TelegramError(Exception):
    pass


def draft_buttons(recipe_id: int, post: bool = False) -> list[list[dict]]:
    row = [{"text": "✍️ New caption", "callback_data": f"newcap:{recipe_id}"},
           {"text": "⏭ Skip", "callback_data": f"skip:{recipe_id}"}]
    if post:
        return [[{"text": "📤 Post now", "callback_data": f"post:{recipe_id}"}], row]
    return [row]


def source_buttons(recipe_id: int) -> list[list[dict]]:
    """Asked after a post, so results can later be compared: AI images vs your own photos."""
    return [[{"text": "🤖 AI image", "callback_data": f"src_ai:{recipe_id}"},
             {"text": "📷 My own photo", "callback_data": f"src_own:{recipe_id}"}]]


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    return chunks


class Telegram:
    def __init__(self, token: str, chat_id: str, session: requests.Session | None = None, prefix: str = ""):
        self.token = token
        self.chat_id = str(chat_id)
        self.session = session or requests.Session()
        self.prefix = prefix  # e.g. "[DRY RUN] "

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, data: dict | None = None, files: dict | None = None, timeout: float = 60):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        resp = http.request(self.session, "POST", url, data=data, files=files, timeout=timeout)
        try:
            body = resp.json()
        except ValueError:
            raise TelegramError(f"Telegram {method}: HTTP {resp.status_code}")
        if not body.get("ok"):
            desc = http.redact(body.get("description", resp.status_code))
            if method == "getUpdates" and "webhook" in str(desc).lower():
                desc += (" (the instant-reply Worker is connected, so add the CF_KV_NAMESPACE_ID secret on GitHub, "
                         "or open the Worker's /teardown link to go back to 5-minute polling)")
            raise TelegramError(f"Telegram {method}: {desc}")
        return body.get("result")

    # ---- receiving ----------------------------------------------------------
    def get_updates(self, offset: int) -> list[dict]:
        return self._call("getUpdates", {
            "offset": offset, "timeout": 0, "limit": 100,
            "allowed_updates": json.dumps(["message", "callback_query"]),
        }) or []

    def is_from_owner(self, update: dict) -> bool:
        """Only the configured chat may control the bot."""
        if "callback_query" in update:
            cq = update["callback_query"]
            chat = (cq.get("message") or {}).get("chat", {}).get("id")
            return str(chat) == self.chat_id
        msg = update.get("message") or {}
        return str(msg.get("chat", {}).get("id")) == self.chat_id

    def download_file(self, file_id: str) -> bytes:
        """Download a photo you sent (Bot API limit: 20 MB)."""
        info = self._call("getFile", {"file_id": file_id})
        url = f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}"
        resp = http.request(self.session, "GET", url, timeout=120)
        if resp.status_code != 200:
            raise TelegramError(f"Could not download the photo (HTTP {resp.status_code})")
        return resp.content

    # ---- sending ------------------------------------------------------------
    def send(self, text: str, buttons: list[list[dict]] | None = None, plain: bool = False) -> int | None:
        """plain=True leaves out the [DRY RUN] prefix (for text you copy, like the image prompt)."""
        if not self.enabled:
            log.info("Telegram not configured; message: %s", text[:200])
            return None
        chunks = split_text(text if plain else self.prefix + text)
        message_id = None
        for i, chunk in enumerate(chunks):
            data = {"chat_id": self.chat_id, "text": chunk, "disable_web_page_preview": "true"}
            if buttons and i == len(chunks) - 1:
                data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
            message_id = self._call("sendMessage", data)["message_id"]
        return message_id

    def send_photo(self, photo: bytes | str, caption: str = "", buttons=None) -> int | None:
        if not self.enabled:
            return None
        data = {"chat_id": self.chat_id, "caption": (self.prefix + caption)[:CAPTION_LIMIT]}
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        if isinstance(photo, (bytes, bytearray)):
            return self._call("sendPhoto", data, files={"photo": ("draft.jpg", photo, "image/jpeg")},
                              timeout=120)["message_id"]
        data["photo"] = photo
        return self._call("sendPhoto", data)["message_id"]

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})
        except (TelegramError, http.HttpError) as exc:
            # Callbacks older than a few minutes can't be answered: harmless.
            log.info("answerCallbackQuery skipped: %s", exc)

    def remove_buttons(self, message_id: int | None) -> None:
        if not message_id or not self.enabled:
            return
        try:
            self._call("editMessageReplyMarkup", {"chat_id": self.chat_id, "message_id": message_id,
                                                  "reply_markup": json.dumps({"inline_keyboard": []})})
        except (TelegramError, http.HttpError) as exc:
            log.info("Could not remove buttons: %s", exc)
