"""Data models: sheet rows and validated Gemini output."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field, field_validator

STATUSES = ("queued", "drafted", "approved", "scheduled", "posting", "posted", "skipped", "failed")

RECIPE_HEADERS = [
    "id", "recipe_name", "malayalam_name", "notes", "post_date", "status",
    "ig_caption", "fb_caption", "image_url", "ig_post_url", "fb_post_url",
    "error", "updated_at",
    # extra column (additive): kept so "New image" can reuse the prompt
    "image_prompt",
    # additive (posting guardrails): when a held post goes out, and whether the image was AI-made
    "scheduled_at", "media_source",
    # additive (weekly plan): post format and content pillar
    "format", "pillar", "planned_for",
    # additive (results read-back): post ids and the latest numbers from Meta
    "fb_post_id", "ig_media_id", "fb_views", "fb_reactions", "fb_comments", "fb_shares",
    "ig_views", "ig_reach", "ig_interactions", "ig_saves", "ig_shares", "stats_at",
    # additive (Reels)
    "media_type", "video_file_id", "fb_avg_watch_s", "fb_follows",
    # additive (/ig and /fb): "ig" or "fb" posts to that platform only; empty = both
    "platforms",
]

# \w misses Malayalam vowel signs (combining marks), so include the block explicitly.
# Instagram rules (Dec 2025): max 5 hashtags per post, 2,200 characters, ~125 characters
# shown before "more". Captions are generated within these limits.
IG_MAX_HASHTAGS = 5
IG_MAX_CHARS = 2200
IG_HOOK_CHARS = 125
FB_MAX_HASHTAGS = 2  # content plan: 1 or 2 hashtags on Facebook

HASHTAG_RE = re.compile(r"(?<![\w#])#[\wഀ-ൿ]+")


@dataclass
class Recipe:
    id: int | None = None
    recipe_name: str = ""
    malayalam_name: str = ""
    notes: str = ""
    post_date: str = ""
    status: str = "queued"
    ig_caption: str = ""
    fb_caption: str = ""
    image_url: str = ""
    ig_post_url: str = ""
    fb_post_url: str = ""
    error: str = ""
    updated_at: str = ""
    image_prompt: str = ""
    scheduled_at: str = ""
    media_source: str = ""  # "ai" | "own" | "" (not tagged yet)
    format: str = ""        # reel | photo | recipe_card | text (see plan.FORMATS)
    pillar: str = ""
    planned_for: str = ""   # YYYY-MM-DD: the plan day a draft was written for
    fb_post_id: str = ""
    ig_media_id: str = ""
    fb_views: str = ""
    fb_reactions: str = ""
    fb_comments: str = ""
    fb_shares: str = ""
    ig_views: str = ""
    ig_reach: str = ""
    ig_interactions: str = ""
    ig_saves: str = ""
    ig_shares: str = ""
    stats_at: str = ""
    media_type: str = ""      # "reel" for videos; empty means photo
    video_file_id: str = ""   # Telegram file id of your video (downloaded again at posting time)
    fb_avg_watch_s: str = ""
    fb_follows: str = ""
    platforms: str = ""       # "ig" = Instagram only, "fb" = Facebook only, "" = both

    @property
    def wants_fb(self) -> bool:
        return self.platforms != "ig"

    @property
    def wants_ig(self) -> bool:
        return self.platforms != "fb"
    row: int = field(default=0, repr=False)  # 1-based sheet row

    @property
    def label(self) -> str:
        name = self.recipe_name
        if self.malayalam_name:
            name += f" ({self.malayalam_name})"
        return f"#{self.id} {name}"


def count_hashtags(text: str) -> int:
    return len(HASHTAG_RE.findall(text))


def trim_hashtags(text: str, keep: int) -> str:
    """Drop hashtags after the first `keep`, tidying the leftover spaces."""
    seen = 0

    def repl(m: re.Match) -> str:
        nonlocal seen
        seen += 1
        return m.group(0) if seen <= keep else ""

    out = HASHTAG_RE.sub(repl, text)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    return out.strip()


class DraftContent(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    instagram_caption: str = Field(min_length=40, max_length=2600)
    facebook_caption: str = Field(min_length=80, max_length=6000)
    image_prompt: str = Field(min_length=20, max_length=1500)

    @field_validator("instagram_caption")
    @classmethod
    def _ig(cls, v: str) -> str:
        if count_hashtags(v) > IG_MAX_HASHTAGS:  # trim instead of wasting a retry
            v = trim_hashtags(v, IG_MAX_HASHTAGS)
        if len(v) > IG_MAX_CHARS:
            raise ValueError(f"instagram_caption is {len(v)} characters, must be under {IG_MAX_CHARS}")
        hook = v.splitlines()[0] if v else ""
        if len(hook) > IG_HOOK_CHARS:
            raise ValueError(f"the first line (hook) is {len(hook)} characters, keep it under {IG_HOOK_CHARS} "
                             "so it shows before Instagram's 'more'")
        if re.search(r"https?://", v):
            raise ValueError("instagram_caption must not contain links (they aren't clickable on Instagram)")
        return v

    @field_validator("facebook_caption")
    @classmethod
    def _fb(cls, v: str) -> str:
        return trim_hashtags(v, FB_MAX_HASHTAGS) if count_hashtags(v) > FB_MAX_HASHTAGS else v


class DishSuggestion(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    recipe_name: str = Field(min_length=2, max_length=80)
    malayalam_name: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=300)


class NewDishDraft(DraftContent):
    """A new dish picked by Gemini plus its post, from one call."""
    recipe_name: str = Field(min_length=2, max_length=80)
    malayalam_name: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=300)


def validate_ig_caption(text: str) -> str | None:
    """Return an error message for a hand-written IG caption, or None if fine."""
    if len(text) > IG_MAX_CHARS:
        return f"Too long: {len(text)} characters (Instagram max is 2,200)."
    if count_hashtags(text) > IG_MAX_HASHTAGS:
        return f"Too many hashtags: {count_hashtags(text)} (Instagram allows {IG_MAX_HASHTAGS})."
    return None
