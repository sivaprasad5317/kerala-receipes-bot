"""Shared HTTP helper: retries with exponential backoff and secret-free logging."""
from __future__ import annotations

import logging
import re
import time

import requests

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}

_TOKEN_IN_PATH = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
_SECRET_PARAM = re.compile(r"((?:access_token|key|token|api_key)=)[^&\s\"']+", re.I)
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I)


def sleep(seconds: float) -> None:
    """Indirection so tests can disable waiting."""
    time.sleep(seconds)


def redact(text: object) -> str:
    s = str(text)
    s = _TOKEN_IN_PATH.sub("/bot***", s)
    s = _SECRET_PARAM.sub(r"\1***", s)
    s = _BEARER.sub(r"\1***", s)
    return s


def safe_url(url: str) -> str:
    return redact(url.split("?", 1)[0])


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(redact(message))
        self.status = status
        self.body = redact(body)[:500]


def request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff: float = 2.0,
    retry_post: bool = True,
    timeout: float = 60,
    **kwargs,
) -> requests.Response:
    """Send a request, retrying connection errors, 429 and 5xx.

    Set retry_post=False for calls that publish something: a retry after a
    timeout could double-post, so we never retry those blindly.
    """
    method = method.upper()
    can_retry = method != "POST" or retry_post
    attempt = 0
    while True:
        attempt += 1
        try:
            resp = session.request(method, url, timeout=timeout, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if not can_retry or attempt > retries:
                raise HttpError(f"{method} {safe_url(url)} failed: {type(exc).__name__}") from None
            wait = backoff * 2 ** (attempt - 1)
            log.warning("%s %s: %s, retrying in %.0fs", method, safe_url(url), type(exc).__name__, wait)
            sleep(wait)
            continue
        if resp.status_code in RETRY_STATUSES and can_retry and attempt <= retries:
            wait = backoff * 2 ** (attempt - 1)
            retry_after = resp.headers.get("Retry-After", "")
            if retry_after.isdigit():
                wait = min(max(wait, int(retry_after)), 60)
            log.warning("%s %s -> %s, retrying in %.0fs", method, safe_url(url), resp.status_code, wait)
            sleep(wait)
            continue
        log.debug("%s %s -> %s", method, safe_url(url), resp.status_code)
        return resp
