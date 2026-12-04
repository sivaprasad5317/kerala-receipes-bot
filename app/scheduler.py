"""Pure scheduling logic: slots, the rolling 24h counter and rollover.

All datetimes are timezone-aware IST.

How it works
- Every approved item is assigned a slot in priority order (already-scheduled
  first, then by id), walking forward through slot times.
- A slot is skipped if posting there would put more than the daily limit into
  the 24 hours ending at that slot. Items that don't fit today simply land in
  the next day's slots: that's the rollover.
- The daily limit covers scheduled slot posts. Manual "/post <id> now" posts are
  extra: they don't use up a slot, and only count toward the hard cap of 25.
- Scheduled posts are logged at their slot time, so normal GitHub cron delays
  (a 13:00 post going out at 13:09) don't push tomorrow's 13:00 post back.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Iterable, Sequence

from .config import HARD_DAILY_CAP, IST, SLOT_GRACE_MINUTES

WINDOW = timedelta(hours=24)
DT_FORMAT = "%Y-%m-%d %H:%M"
_SLOT_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_slots(text: str) -> list[time]:
    """'13:00, 19:30' -> [time(13,0), time(19,30)]. Raises ValueError on bad input."""
    parts = [p.strip() for p in str(text).replace(" ", ",").split(",") if p.strip()]
    if not parts:
        raise ValueError("Give at least one time, like 13:00,19:30")
    out = set()
    for p in parts:
        m = _SLOT_RE.match(p)
        if not m:
            raise ValueError(f'"{p}" is not a valid time. Use 24-hour HH:MM, like 13:00 or 19:30')
        out.add(time(int(m.group(1)), int(m.group(2))))
    if len(out) > HARD_DAILY_CAP:
        raise ValueError(f"At most {HARD_DAILY_CAP} slots per day")
    return sorted(out)


def format_slots(slots: Sequence[time]) -> str:
    return ",".join(t.strftime("%H:%M") for t in slots)


def effective_limit(max_posts: int) -> int:
    return max(1, min(int(max_posts), HARD_DAILY_CAP))


def parse_dt(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in (DT_FORMAT, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=IST)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(IST) if dt.tzinfo else dt.replace(tzinfo=IST)
    except ValueError:
        return None


def fmt_dt(dt: datetime | None) -> str:
    return dt.astimezone(IST).strftime(DT_FORMAT) if dt else ""


def human_dt(dt: datetime, now: datetime) -> str:
    dt = dt.astimezone(IST)
    day = dt.date() - now.astimezone(IST).date()
    when = {0: "today", 1: "tomorrow"}.get(day.days, dt.strftime("%a %d %b"))
    return f"{when} {dt.strftime('%H:%M')} IST"


def rolling_count(times: Iterable[datetime], at: datetime) -> int:
    """Posts in the 24 hours ending at `at`: (at - 24h, at]."""
    start = at - WINDOW
    return sum(1 for t in times if start < t <= at)


def slot_datetimes(slots: Sequence[time], start: datetime, end: datetime) -> list[datetime]:
    """All slot datetimes in [start, end), in order."""
    start, end = start.astimezone(IST), end.astimezone(IST)
    slots = sorted(slots)
    out = []
    day = start.date()
    while True:
        for t in slots:
            dt = datetime.combine(day, t, tzinfo=IST)
            if dt >= end:
                return out
            if dt >= start:
                out.append(dt)
        day += timedelta(days=1)


def assign_slots(
    n_items: int,
    posted_times: Sequence[datetime],
    now: datetime,
    slots: Sequence[time],
    max_per_day: int,
    grace: timedelta = timedelta(minutes=SLOT_GRACE_MINUTES),
    horizon_days: int = 30,
    other_times: Sequence[datetime] = (),
) -> list[datetime]:
    """Return up to n_items slot datetimes, earliest first.

    Includes recently-passed slots (within `grace`) that nothing was posted in,
    so a slightly late cron run still posts them. `posted_times` are scheduled
    posts (they use up slots and the daily limit); `other_times` are manual posts,
    which only count toward the hard cap.
    """
    if n_items <= 0 or not slots:
        return []
    limit = effective_limit(max_per_day)
    events = sorted(posted_times)
    result: list[datetime] = []
    for dt in slot_datetimes(slots, now - grace, now + timedelta(days=horizon_days)):
        if len(result) >= n_items:
            break
        if dt <= now and any(dt <= t <= now for t in events):
            continue  # this slot was already used
        at = max(dt, now)
        if rolling_count(events, at) >= limit:
            continue  # full: roll over to a later slot
        if rolling_count(list(events) + list(other_times), at) >= HARD_DAILY_CAP:
            continue  # safety cap across manual + scheduled posts
        events.append(dt if dt <= now else at)
        result.append(dt)
    return result


def next_free_slot(posted_times, now, slots, max_per_day, already_assigned: int = 0) -> datetime | None:
    got = assign_slots(already_assigned + 1, posted_times, now, slots, max_per_day)
    return got[already_assigned] if len(got) > already_assigned else None


def can_post_now(posted_times: Sequence[datetime], now: datetime, max_per_day: int) -> bool:
    return rolling_count(posted_times, now) < effective_limit(max_per_day)


def next_time_allowed(posted_times: Sequence[datetime], now: datetime, max_per_day: int) -> datetime:
    """Earliest moment a manual post would fit in the rolling window."""
    limit = effective_limit(max_per_day)
    inside = sorted(t for t in posted_times if now - WINDOW < t <= now)
    if len(inside) < limit:
        return now
    return inside[len(inside) - limit] + WINDOW + timedelta(minutes=1)


MANUAL_TAG = " manual"


def parse_post_log_entries(text: str) -> list[tuple[datetime, bool]]:
    """Entries are 'YYYY-MM-DD HH:MM' (scheduled) or 'YYYY-MM-DD HH:MM manual'."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        manual = part.endswith(MANUAL_TAG.strip()) and part != MANUAL_TAG.strip()
        dt = parse_dt(part[: -len(MANUAL_TAG.strip())] if manual else part)
        if dt:
            out.append((dt, manual))
    return out


def parse_post_log(text: str) -> list[datetime]:
    """All post times, scheduled and manual."""
    return [dt for dt, _ in parse_post_log_entries(text)]


def format_post_log(entries: Iterable, now: datetime, keep_hours: int = 48) -> str:
    """Accepts datetimes (scheduled) or (datetime, manual) pairs."""
    cutoff = now - timedelta(hours=keep_hours)
    pairs = [e if isinstance(e, tuple) else (e, False) for e in entries]
    return ",".join(fmt_dt(t) + (MANUAL_TAG if m else "") for t, m in sorted(pairs) if t > cutoff)
