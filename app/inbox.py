"""Instant-reply inbox: Telegram updates stored by the Cloudflare Worker (worker/worker.js)
in Workers KV. Used instead of getUpdates when CF_KV_NAMESPACE_ID is set."""
from __future__ import annotations

import json
import logging
from urllib.parse import quote

import requests

from . import http

log = logging.getLogger(__name__)

API = "https://api.cloudflare.com/client/v4/accounts/{account}/storage/kv/namespaces/{ns}"
PREFIX = "upd:"


class InboxError(Exception):
    pass


class KVInbox:
    def __init__(self, account_id: str, namespace_id: str, api_token: str, session: requests.Session | None = None):
        self.base = API.format(account=account_id, ns=namespace_id)
        self.token = api_token
        self.session = session or requests.Session()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def _keys(self) -> list[str]:
        resp = http.request(self.session, "GET", f"{self.base}/keys", headers=self._headers(),
                            params={"prefix": PREFIX, "limit": 1000})
        body = resp.json() if resp.content else {}
        if resp.status_code != 200 or not body.get("success", False):
            errs = "; ".join(str(e.get("message", e)) for e in body.get("errors", [])) or f"HTTP {resp.status_code}"
            raise InboxError(f"Could not read the Telegram inbox (Workers KV): {http.redact(errs)}. "
                             "Check CF_KV_NAMESPACE_ID and that the token has 'Workers KV Storage: Edit'.")
        return sorted(k["name"] for k in body.get("result", []))

    def fetch(self, wait: bool = False, attempts: int = 4, delay: float = 8) -> list[tuple[str, dict]]:
        """Return (key, update) pairs, oldest first. With wait=True (a run started by the Worker),
        retry a few times: a brand-new KV entry can take some seconds to show up."""
        keys = self._keys()
        tries = 1
        while wait and not keys and tries < attempts:
            http.sleep(delay)
            keys = self._keys()
            tries += 1
        out = []
        for key in keys:
            resp = http.request(self.session, "GET", f"{self.base}/values/{quote(key, safe='')}",
                                headers=self._headers())
            if resp.status_code == 404:
                continue  # already handled by another run
            if resp.status_code != 200:
                raise InboxError(f"Could not read inbox entry {key}: HTTP {resp.status_code}")
            try:
                out.append((key, json.loads(resp.text)))
            except ValueError:
                log.warning("Dropping unreadable inbox entry %s", key)
                self.delete(key)
        return out

    def delete(self, key: str) -> None:
        resp = http.request(self.session, "DELETE", f"{self.base}/values/{quote(key, safe='')}",
                            headers=self._headers())
        if resp.status_code not in (200, 404):
            raise InboxError(f"Could not clear inbox entry {key}: HTTP {resp.status_code}")

    # ---- next scheduled post, read by the Worker's cron (key "meta:next_due") ----
    NEXT_DUE = "meta:next_due"

    def set_next_due(self, iso_utc: str | None) -> None:
        """The Worker starts a run once this time has passed. None clears it."""
        url = f"{self.base}/values/{quote(self.NEXT_DUE, safe='')}"
        if iso_utc:
            resp = http.request(self.session, "PUT", url, headers=self._headers(), data=iso_utc.encode())
            ok = resp.status_code == 200
        else:
            resp = http.request(self.session, "DELETE", url, headers=self._headers())
            ok = resp.status_code in (200, 404)
        if not ok:
            raise InboxError(f"Could not save the next post time for the Worker: HTTP {resp.status_code}")
