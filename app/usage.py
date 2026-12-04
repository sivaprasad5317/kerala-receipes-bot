"""Daily free-tier usage tracking, stored in the Config tab.

Each call is counted *before* it is made, so failed calls (which still use
quota on the provider side) are counted too. When a safe limit is reached we
stop and send one Telegram alert per day instead of failing silently.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from .config import PACIFIC, UTC, IST

log = logging.getLogger(__name__)

KINDS = {
    # kind: (count key, day key, timezone the provider's day resets in, label)
    "gemini": ("gemini_calls", "gemini_day", PACIFIC, "Gemini calls"),
    "image": ("images", "images_day", UTC, "Images"),
}


class QuotaReached(Exception):
    pass


class Usage:
    def __init__(self, store, limits: dict[str, int], alert: Callable[[str, str], None],
                 now_fn: Callable[[], datetime]):
        self.store = store
        self.limits = limits
        self.alert = alert
        self.now_fn = now_fn

    def _day(self, kind: str) -> str:
        return self.now_fn().astimezone(KINDS[kind][2]).strftime("%Y-%m-%d")

    def limit(self, kind: str) -> int:
        # The Config tab may override the env default, but never above it.
        override = self.store.config(f"{KINDS[kind][0]}_daily_limit", "")
        base = self.limits[kind]
        try:
            return min(base, int(override)) if override else base
        except ValueError:
            return base

    def used(self, kind: str) -> int:
        count_key, day_key, _, _ = KINDS[kind]
        if self.store.config(day_key) != self._day(kind):
            return 0
        try:
            return int(self.store.config(count_key, "0") or 0)
        except ValueError:
            return 0

    def remaining(self, kind: str) -> int:
        return max(0, self.limit(kind) - self.used(kind))

    def has(self, kind: str, n: int = 1) -> bool:
        return self.remaining(kind) >= n

    def consume(self, kind: str) -> None:
        count_key, day_key, _, label = KINDS[kind]
        if not self.has(kind):
            self.alert(
                f"⛔ Daily safe limit reached for {label} ({self.used(kind)}/{self.limit(kind)}). "
                f"I've stopped so you never go past the free tier. It resets {self.reset_text(kind)}.",
                f"quota_{kind}_{self._day(kind)}",
            )
            raise QuotaReached(f"{label} daily safe limit reached")
        self.store.set_configs({count_key: self.used(kind) + 1, day_key: self._day(kind)})

    def reset_at(self, kind: str) -> datetime:
        tz = KINDS[kind][2]
        local = self.now_fn().astimezone(tz)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        return midnight.astimezone(IST)

    def reset_text(self, kind: str) -> str:
        return "at " + self.reset_at(kind).strftime("%H:%M IST")

    def summary(self) -> str:
        return " · ".join(
            f"{KINDS[k][3]} {self.used(k)}/{self.limit(k)} (resets {self.reset_at(k).strftime('%H:%M')})"
            for k in KINDS)
