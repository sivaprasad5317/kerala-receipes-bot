"""Posting guardrails from the content plan (pure functions, IST datetimes).

- At most `daily_post_limit` posts per IST calendar day (1 by default, never more than 2),
  with at least `min_gap_hours` between two posts.
- A post that arrives outside the posting window, or when the day is full, is held and
  scheduled for the next posting time instead of going out at 3 AM or in a burst.
- The same dish is not posted again within `repeat_days` days (30 by default).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable, Sequence

from .config import IST
from .scheduler import parse_slots

PLAN_MAX_PER_DAY = 2  # the plan's ceiling: never more than 2 posts a day in total

DEFAULTS = {
    "daily_post_limit": "1",
    "post_times": "11:00,19:30",
    "post_window": "09:00-22:00",
    "min_gap_hours": "4",
    "repeat_days": "30",
}


@dataclass
class Limits:
    per_day: int
    times: list[time]
    window: tuple[time, time]
    min_gap: timedelta
    repeat_days: int
    problems: list[str]


def _int(value: str, default: int, lo: int, hi: int) -> tuple[int, str | None]:
    try:
        v = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default, f'"{value}" is not a number'
    if v < lo or v > hi:
        return max(lo, min(hi, v)), f"{v} is outside {lo}-{hi}, using {max(lo, min(hi, v))}"
    return v, None


def parse_window(text: str) -> tuple[time, time]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m:
        raise ValueError(f'"{text}" is not a window like 09:00-22:00')
    a, b = time(int(m.group(1)), int(m.group(2))), time(int(m.group(3)), int(m.group(4)))
    if a >= b:
        raise ValueError(f'"{text}": the start must be before the end')
    return a, b


def load_limits(get) -> Limits:
    """`get(key, default)` reads the Config tab. Bad values fall back to defaults and are reported."""
    problems = []
    per_day, p = _int(get("daily_post_limit", DEFAULTS["daily_post_limit"]), 1, 1, PLAN_MAX_PER_DAY)
    if p:
        problems.append(f"daily_post_limit: {p}")
    gap, p = _int(get("min_gap_hours", DEFAULTS["min_gap_hours"]), 4, 0, 23)
    if p:
        problems.append(f"min_gap_hours: {p}")
    days, p = _int(get("repeat_days", DEFAULTS["repeat_days"]), 30, 0, 365)
    if p:
        problems.append(f"repeat_days: {p}")
    try:
        times = parse_slots(get("post_times", DEFAULTS["post_times"]))
    except ValueError as exc:
        problems.append(f"post_times: {exc}")
        times = parse_slots(DEFAULTS["post_times"])
    try:
        window = parse_window(get("post_window", DEFAULTS["post_window"]))
    except ValueError as exc:
        problems.append(f"post_window: {exc}")
        window = parse_window(DEFAULTS["post_window"])
    return Limits(per_day, times, window, timedelta(hours=gap), days, problems)


def in_window(at: datetime, lim: Limits) -> bool:
    t = at.astimezone(IST).time()
    return lim.window[0] <= t <= lim.window[1]


def posts_on(events: Iterable[datetime], day: date) -> int:
    return sum(1 for e in events if e.astimezone(IST).date() == day)


def fits(events: Sequence[datetime], at: datetime, lim: Limits) -> bool:
    """Would one more post at `at` keep the day under the cap and the gap to every other post?"""
    if posts_on(events, at.astimezone(IST).date()) >= lim.per_day:
        return False
    return all(abs(at - e) >= lim.min_gap for e in events)


def why_not_now(events: Sequence[datetime], now: datetime, lim: Limits, check_window: bool) -> str | None:
    if posts_on(events, now.astimezone(IST).date()) >= lim.per_day:
        return f"today's limit of {lim.per_day} post{'s' if lim.per_day > 1 else ''} is used"
    close = [e for e in events if abs(now - e) < lim.min_gap]
    if close:
        return f"the last post was less than {lim.min_gap.seconds // 3600} h ago"
    if check_window and not in_window(now, lim):
        w = lim.window
        return f"it's outside posting hours ({w[0]:%H:%M}-{w[1]:%H:%M} IST)"
    return None


def next_slot(events: Sequence[datetime], now: datetime, lim: Limits, horizon_days: int = 60) -> datetime | None:
    """Earliest posting time after `now` that fits the daily cap and the gap."""
    day = now.astimezone(IST).date()
    for _ in range(horizon_days):
        for t in lim.times:
            at = datetime.combine(day, t, tzinfo=IST)
            if at > now and fits(events, at, lim):
                return at
        day += timedelta(days=1)
    return None


# ---- dish repeats -------------------------------------------------------------
_SPELLINGS = [  # common Kerala spelling variants, so "biriyani" matches "biryani"
    (r"biriyani|biriyaani|biryaani", "biryani"), (r"payasam|payasham", "payasam"),
    (r"ularthiyathu|ularthu|olathiyathu", "ularthiyathu"), (r"appam|aapam", "appam"),
    (r"kozhi|chicken", "chicken"), (r"meen|fish", "fish"), (r"mutta|egg", "egg"),
    (r"chemmeen|prawns?|shrimp", "prawn"), (r"erachi|irachi|meat", "meat"),
]
_FILLER = r"\b(kerala|style|recipe|traditional|homemade|easy|the|and|with|a|of|in)\b"


def dish_key(name: str) -> str:
    s = (name or "").lower()
    for pattern, repl in _SPELLINGS:
        s = re.sub(pattern, repl, s)
    s = re.sub(_FILLER, " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def same_dish(a: str, b: str) -> bool:
    ka, kb = dish_key(a), dish_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    return len(ka) >= 5 and len(kb) >= 5 and difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.88


def mentions_dish(text: str, dish: str) -> bool:
    """For /direct: does the caption's first line name this dish?"""
    k = dish_key(dish)
    return len(k) >= 5 and k in dish_key(text)
