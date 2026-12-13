"""The weekly content plan and caption rules (pure functions).

The plan gives each weekday a format and a pillar (Config key `weekly_plan`). Reels start from your
video (send it to the bot) and photo drafts from /new, so /new drafts for the next open non-Reel day
and writes the caption for that day's format.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

FORMATS = {
    "reel": "Reel",
    "photo": "Photo + question",
    "recipe_card": "Recipe card",
    "text": "Story / community post",
}

DEFAULT_PLAN = ("Mon=reel/Breakfast, Tue=photo/Food culture, Wed=reel/Kerala food abroad, "
                "Thu=recipe_card/Festival special, Fri=reel/Tea-time snack, Sat=text/Community, "
                "Sun=reel/One-dish classic")


@dataclass
class DayPlan:
    day: str        # "Mon"
    fmt: str        # key of FORMATS
    pillar: str

    @property
    def label(self) -> str:
        return f"{FORMATS.get(self.fmt, self.fmt)} · {self.pillar}"


def parse_plan(text: str) -> tuple[dict[str, DayPlan], list[str]]:
    """'Mon=reel/Breakfast, Tue=photo/Food culture, …' -> {weekday: DayPlan}. Bad parts are reported."""
    plan, problems = {}, []
    for part in re.split(r"[,;\n]+", text or ""):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\w{3})\w*\s*=\s*([a-z_]+)\s*/\s*(.+)", part, re.I)
        if not m or m.group(1).title() not in DAYS or m.group(2).lower() not in FORMATS:
            problems.append(f'"{part}"')
            continue
        d = m.group(1).title()
        plan[d] = DayPlan(d, m.group(2).lower(), m.group(3).strip())
    return plan, problems


def load_plan(get) -> tuple[dict[str, DayPlan], list[str]]:
    plan, problems = parse_plan(get("weekly_plan", DEFAULT_PLAN))
    if not plan:
        plan, _ = parse_plan(DEFAULT_PLAN)
    return plan, problems


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def day_name(d: date) -> str:
    return DAYS[d.weekday()]


# ---- captions -------------------------------------------------------------------
# What Facebook gets for each format (Instagram rules stay the same: hook + short lines + 5 hashtags).
FB_GUIDE = {
    "photo": ("Line 1: the dish name plus a reason to care. Line 2: one specific either-or question that is "
              "easy to answer (e.g. 'Ripe nendran or slightly raw: which do you use?'). Then 2-4 short lines of "
              "tips or memory. No full recipe."),
    "recipe_card": ("Line 1: the dish name plus a reason to care. Line 2: a save prompt "
                    "(e.g. 'Save this for Christmas morning'). Then a short ingredient list with quantities "
                    "(bullet lines) and 4-6 numbered steps, with one substitution tip for Gulf or Western "
                    "supermarkets."),
    "text": ("A short warm memory or story about the dish or Kerala food culture (3-5 sentences), ending with one "
             "question people can answer in a few words. No recipe."),
    "reel": ("Line 1: the dish name plus a reason to care. Then 2-3 key tips only. "
             "End with 'Full recipe in the comments.'"),
}

BANNED_PHRASES = [
    "there is something very comforting", "let me know in the comments", "watch till the end",
    "watch until the end", "don't forget to like", "comment below",
]

_MALAYALAM = re.compile(r"[ഀ-ൿ]")
_LETTER = re.compile(r"[A-Za-zഀ-ൿ]")


def malayalam_share(text: str) -> float:
    letters = _LETTER.findall(text or "")
    return len(_MALAYALAM.findall(text or "")) / len(letters) if letters else 0.0


def opening(text: str, words: int = 5) -> str:
    first = next((ln for ln in (text or "").splitlines() if ln.strip()), "")
    return " ".join(re.sub(r"[^a-z0-9 ]", "", first.lower()).split()[:words])


def caption_problem(text: str, recent_openings: list[str], which: str) -> str | None:
    """Plan rules for one caption: English, no stock phrases, no opening reused from recent posts."""
    low = (text or "").lower()
    for phrase in BANNED_PHRASES:
        if phrase in low:
            return f'{which} uses the stock phrase "{phrase}", write something specific instead'
    if malayalam_share(text) > 0.3:
        return f"{which} is not mostly English: write it in English (dish names in brackets are fine)"
    start = opening(text)
    if start and start in recent_openings:
        return f'{which} starts like a recent post ("{start}…"): open in a different way'
    return None


# ---- weekly targets (30-day plan, 14 Dec 2026 to 10 Jan 2027) --------------------
# (week starting Monday, avg Facebook views per post, interactions per 100 views, Reel watch seconds)
WEEK_TARGETS = [
    (date(2026, 12, 14), 150, None, None),
    (date(2026, 12, 21), 200, 1.0, 6),
    (date(2026, 12, 28), 250, None, 7),
    (date(2027, 1, 4), 300, 1.5, 8),
]
FOLLOWS_PER_1000_TARGET = 5  # week 4 target, from Facebook Reels (the only follows the API gives per post)


def target_for(week: date) -> tuple[int, float | None, int | None]:
    views, per100, watch = WEEK_TARGETS[0][1], None, None
    for start, v, p, w in WEEK_TARGETS:
        if week >= start:
            views = v
            per100 = p if p is not None else per100
            watch = w if w is not None else watch
    return views, per100, watch
