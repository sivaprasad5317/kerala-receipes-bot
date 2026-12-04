"""Image hosting: commit JPEGs to this public repo and serve them from
raw.githubusercontent.com (free, and a public URL Meta can fetch)."""
from __future__ import annotations

import base64
import logging
import os

import requests

from . import http

log = logging.getLogger(__name__)

API = "https://api.github.com"


class StorageError(Exception):
    pass


class GitHubStorage:
    def __init__(self, token: str, repo: str, branch: str = "main", session: requests.Session | None = None):
        self.token = token
        self.repo = repo
        self.branch = branch
        self.session = session or requests.Session()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def raw_url(self, path: str) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/{path}"

    def upload(self, path: str, data: bytes, message: str) -> str:
        url = f"{API}/repos/{self.repo}/contents/{path}"
        body = {"message": message, "content": base64.b64encode(data).decode(), "branch": self.branch}
        existing = http.request(self.session, "GET", url, headers=self._headers(), params={"ref": self.branch})
        if existing.status_code == 200:
            body["sha"] = existing.json().get("sha")
        resp = http.request(self.session, "PUT", url, headers=self._headers(), json=body)
        if resp.status_code not in (200, 201):
            raise StorageError(f"GitHub commit failed (HTTP {resp.status_code}): "
                               f"{http.redact(resp.json().get('message', '') if resp.content else '')}")
        raw = self.raw_url(path)
        self.verify(raw)
        log.info("Committed %s", path)
        return raw

    def verify(self, url: str, attempts: int = 8) -> None:
        for i in range(attempts):
            resp = http.request(self.session, "GET", url, retries=1, timeout=30)
            if resp.status_code == 200:
                return
            http.sleep(3 + 2 * i)
        raise StorageError(f"Image URL did not return 200 after commit: {url}")


class LocalStorage:
    """Used by --dry-run: saves images locally, commits nothing."""

    def __init__(self, folder: str = "dry_run_output"):
        self.folder = folder

    def upload(self, path: str, data: bytes, message: str) -> str:
        dest = os.path.join(self.folder, path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(data)
        log.info("[dry-run] saved image to %s (not committed)", dest)
        return "file://" + os.path.abspath(dest)
