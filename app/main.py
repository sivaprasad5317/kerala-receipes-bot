"""Orchestration and CLI.

    python -m app run              # handle your Telegram messages (the Worker starts this)
    python -m app generate         # make one draft now
    python -m app post --id 12     # post recipe 12 now (it needs your photo)
    add --dry-run to any of them: everything runs (drafts, Sheet, Telegram)
    except publishing to Facebook/Instagram

Nothing runs on a timer: every run starts from a Telegram message (or by hand on GitHub).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timedelta
from typing import Callable

from . import guardrails as gr
from . import plan as pl
from . import scheduler as sch
from .commands import CommandRouter
from .config import HARD_DAILY_CAP, IST, STYLE_SUFFIX, UTC, Settings
from .http import redact
from .imagegen import to_post_jpeg
from .models import Recipe
from .telegram_bot import draft_buttons, source_buttons
from .usage import QuotaReached, Usage

log = logging.getLogger("app")


WAITING = ("drafted", "approved", "failed")  # drafts that can still take a photo and be posted
DIRECT_NOTE = "direct post"  # /direct rows; left out of the dish list sent to Gemini
HAND_NOTE = "by hand"  # rows logged with /did (posted outside the bot, e.g. Reels)
MESSAGE_MEMORY = 300  # draft messages remembered so a photo sent as a reply finds its recipe
LATE_LIMIT = timedelta(hours=3)  # a held post more than this late is moved to the next posting time


class ConfigMissing(Exception):
    pass


class App:
    def __init__(self, settings: Settings, store, tg, gemini=None, storage=None, meta=None,
                 now_fn: Callable[[], datetime] | None = None, dry_run: bool = False, inbox=None, lifeos=None):
        self.s = settings
        self.store = store
        self.tg = tg
        self.gemini = gemini
        self.storage = storage
        self.meta = meta
        self.dry_run = dry_run
        self.inbox = inbox  # KVInbox filled by the instant-reply Worker
        self.lifeos = lifeos  # optional LifeOSLink: reports each post to Life OS (never blocks posting)
        self.now_fn = now_fn or (lambda: datetime.now(IST))
        self.usage = Usage(store, {"gemini": settings.gemini_daily_limit}, self.alert, self.now_fn)
        if gemini is not None:
            gemini.on_call = lambda: self.usage.consume("gemini")
            gemini.on_tokens = self.count_tokens
            # Remembered per model, so a model that rejects "thinking off" costs one wasted request, once.
            unsupported = self.store.config("gemini_thinking_unsupported", "")
            gemini.thinking_off = unsupported != settings.gemini_model
            gemini.on_thinking_unsupported = lambda: self.store.set_config(
                "gemini_thinking_unsupported", settings.gemini_model)
        self.router = CommandRouter(self)
        self.errors: list[str] = []

    def now(self) -> datetime:
        return self.now_fn().astimezone(IST)

    @property
    def test_mode(self) -> bool:
        """/test on: every run behaves like a dry run (nothing is published), until /test off."""
        return self.store.config("test_mode", "false").strip().lower() in ("true", "on", "1", "yes")

    def apply_test_mode(self) -> None:
        if not self.dry_run and self.test_mode:
            self.dry_run = True
            self.tg.prefix = "[TEST] "

    def require(self, group: str) -> None:
        missing = self.s.missing(group)
        if missing:
            raise ConfigMissing(f"Missing GitHub Secrets: {', '.join(missing)}")

    # ---- alerts -------------------------------------------------------------
    def alert(self, text: str, key: str | None = None) -> None:
        """Send a Telegram alert, throttled per key so the same problem doesn't spam you."""
        text = redact(text)
        log.warning("ALERT: %s", text)
        if key:
            hours = 24 if key.startswith("quota") else 3
            try:
                sent = json.loads(self.store.config("alerts_sent", "") or "{}")
            except ValueError:
                sent = {}
            now = self.now()
            last = sch.parse_dt(sent.get(key, ""))
            if last and now - last < timedelta(hours=hours):
                return
            sent = {k: v for k, v in sent.items() if (d := sch.parse_dt(v)) and now - d < timedelta(days=2)}
            sent[key] = sch.fmt_dt(now)
            self.store.set_config("alerts_sent", json.dumps(sent))
        try:
            self.tg.send(text)
        except Exception as exc:  # never let an alert crash the run
            log.error("Could not send Telegram alert: %s", redact(exc))

    def count_tokens(self, n: int) -> None:
        """Today's Gemini tokens (Pacific day, like Gemini's own quota), shown in /status."""
        day = self.usage._day("gemini")
        try:
            used = int(self.store.config("gemini_tokens", "0") or 0) if self.store.config("gemini_tokens_day") == day else 0
        except ValueError:
            used = 0
        self.store.set_configs({"gemini_tokens": used + n, "gemini_tokens_day": day})

    def tokens_today(self) -> int:
        if self.store.config("gemini_tokens_day") != self.usage._day("gemini"):
            return 0
        try:
            return int(self.store.config("gemini_tokens", "0") or 0)
        except ValueError:
            return 0

    # ---- posting log (for the safety cap) -----------------------------------
    def posted_times(self) -> list[datetime]:
        return [t for t, _ in sch.parse_post_log_entries(self.store.config("post_log", ""))]

    def record_post(self, at: datetime) -> None:
        entries = sch.parse_post_log_entries(self.store.config("post_log", "")) + [(at, True)]
        self.store.set_config("post_log", sch.format_post_log(entries, self.now()))

    # ---- drafts -------------------------------------------------------------
    def waiting_for_photo(self) -> list[Recipe]:
        """Drafts with captions that are waiting for your image."""
        return [r for r in self.store.recipes()
                if r.status in WAITING and r.ig_caption and r.notes != DIRECT_NOTE]

    # ---- weekly plan -----------------------------------------------------------
    def weekly_plan(self) -> dict[str, pl.DayPlan]:
        return pl.load_plan(self.store.config)[0]

    def items_on(self, day) -> list[Recipe]:
        """Posts made or scheduled on this IST date, plus drafts written for it."""
        out = []
        for r in self.store.recipes():
            when = sch.parse_dt(r.post_date) if r.status in ("posted", "posting") else \
                sch.parse_dt(r.scheduled_at) if r.status == "scheduled" else None
            if when and when.date() == day:
                out.append(r)
            elif r.status in WAITING and r.planned_for == day.isoformat():
                out.append(r)
        return out

    def next_open_day(self):
        """The next day (from today) whose plan is a bot format and that has nothing yet."""
        plan, today = self.weekly_plan(), self.now().date()
        for i in range(14):
            d = today + timedelta(days=i)
            p = plan.get(pl.day_name(d))
            if p and p.fmt != "reel" and not self.items_on(d):
                return d, p
        return None, None

    def recent_openings(self, n: int = 15) -> list[str]:
        posted = sorted((r for r in self.store.recipes() if r.status == "posted" and r.post_date),
                        key=lambda r: r.post_date)[-n:]
        out = []
        for r in posted:
            for cap in (r.ig_caption, r.fb_caption):
                first = next((ln.strip() for ln in (cap or "").splitlines() if ln.strip()), "")
                if first:
                    out.append(first[:120])
        return out

    def create_draft(self, recipe: Recipe | None = None) -> Recipe:
        """Write captions + an image prompt for the next queued dish (or a Gemini idea) and send them.
        The draft is for the next open non-Reel day of the weekly plan, in that day's format."""
        self.require("drafts")
        queued = self.store.by_status("queued")
        recipe = recipe or (queued[0] if queued else None)
        if not self.usage.has("gemini"):
            self.usage.consume("gemini")  # sends the (throttled) alert and raises QuotaReached
        day, plan = self.next_open_day()
        fmt = (recipe.format if recipe and recipe.format in pl.FORMATS and recipe.format != "reel" else None) \
            or (plan.fmt if plan else "photo")
        avoid = self.recent_openings()
        if recipe is None:  # Gemini picks the dish and writes the post in one call
            dishes = [r.recipe_name for r in self.store.recipes() if r.recipe_name and r.notes != DIRECT_NOTE]
            content = self.gemini.draft_new(dishes, fmt=fmt, pillar=plan.pillar if plan else "", avoid=avoid)
            recipe = self.store.add(content.recipe_name, content.malayalam_name, content.notes)
            log.info("Queue was empty; Gemini picked %s", recipe.label)
        else:
            try:
                content = self.gemini.draft(recipe, fmt=fmt, avoid=avoid)
            except Exception as exc:
                self.store.update(recipe, error=f"draft: {redact(exc)}"[:400])
                raise
        self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                          image_prompt=content.image_prompt, image_url="", status="drafted", error="",
                          post_date="", format=fmt, pillar=recipe.pillar or (plan.pillar if plan else ""),
                          planned_for=day.isoformat() if day else "")
        self.send_draft(recipe)
        return recipe

    def log_by_hand(self, fmt: str, dish: str) -> Recipe:
        """/did: a post you made yourself (e.g. a Reel), so the week view and the repeat check know it."""
        now = self.now()
        plan = self.weekly_plan().get(pl.day_name(now.date()))
        r = self.store.add(dish, notes=HAND_NOTE, status="posted")
        self.store.update(r, post_date=sch.fmt_dt(now), format=fmt, media_source="own",
                          pillar=plan.pillar if plan and plan.fmt == fmt else "")
        return r

    def week_view(self, offset_weeks: int = 0) -> str:
        today = self.now().date()
        start = pl.week_start(today) + timedelta(weeks=offset_weeks)
        plan, problems = pl.load_plan(self.store.config)
        lines = [f"📅 Week of {start:%d %b}"]
        done = 0
        for i in range(7):
            d = start + timedelta(days=i)
            p = plan.get(pl.day_name(d))
            head = f"\n{pl.day_name(d)} {d:%d}: {p.label if p else 'not in the plan'}"
            items = self.items_on(d)
            if items:
                done += any(r.status in ("posted", "posting") for r in items)
                for r in items:
                    if r.status in ("posted", "posting"):
                        mark = "✅"
                        what = f"{r.recipe_name} ({pl.FORMATS.get(r.format, 'post')}"
                        what += ", by hand)" if r.notes == HAND_NOTE else ")"
                    elif r.status == "scheduled":
                        mark, what = "🗓", f"#{r.id} {r.recipe_name} at {sch.parse_dt(r.scheduled_at):%H:%M}"
                    else:
                        mark, what = "📝", f"#{r.id} {r.recipe_name}: draft waiting for a photo"
                    head += f"\n   {mark} {what}"
            elif d < today:
                head += "\n   ❌ nothing posted"
            elif p and p.fmt == "reel":
                head += "\n   ⬜ send me the video, or /did reel <dish> if you posted it yourself"
            else:
                head += "\n   ⬜ open: /new drafts for it"
            lines.append(head)
        lines.append(f"\nDays with a post: {done} of 7")
        if problems:
            lines.append("⚠️ weekly_plan in the Config tab has parts I couldn't read: " + ", ".join(problems))
        return "\n".join(lines)

    def send_draft(self, recipe: Recipe) -> None:
        """Three messages: Instagram caption, Facebook caption (with buttons), then the bare image prompt.
        Replying to any of them with a photo posts it."""
        target = ""
        if recipe.planned_for:
            d = sch.parse_dt(recipe.planned_for + " 00:00")
            target = f"\n🗓 For {d:%a %d %b}: {pl.FORMATS.get(recipe.format, recipe.format)}" + \
                (f" · {recipe.pillar}" if recipe.pillar else "")
        ids = [
            self.tg.send(f"📝 {recipe.label}{target}\n\n📸 Instagram:\n\n{recipe.ig_caption}"),
            self.tg.send(f"📘 Facebook #{recipe.id}:\n\n{recipe.fb_caption}", buttons=draft_buttons(recipe.id)),
            self.tg.send(self.image_prompt(recipe), plain=True),
        ]
        self.remember_messages(recipe, ids)

    def remember_messages(self, recipe: Recipe, message_ids) -> None:
        try:
            known = json.loads(self.store.config("draft_messages", "") or "{}")
        except ValueError:
            known = {}
        known.update({str(m): recipe.id for m in message_ids if m})
        keep = sorted(known, key=int)[-MESSAGE_MEMORY:]
        self.store.set_config("draft_messages", json.dumps({k: known[k] for k in keep}))

    def recipe_for_message(self, message_id) -> Recipe | None:
        try:
            rid = json.loads(self.store.config("draft_messages", "") or "{}").get(str(message_id))
        except ValueError:
            return None
        return self.store.get(int(rid)) if rid else None

    def image_prompt(self, recipe: Recipe) -> str:
        base = (recipe.image_prompt or f"{recipe.recipe_name}, a Kerala dish, served the traditional way")
        return f"Create a realistic photo of {base.rstrip('. ')}. {STYLE_SUFFIX} Portrait 4:5 (1080x1350)."

    def regenerate_caption(self, recipe: Recipe) -> None:
        self.require("drafts")
        if not self.usage.has("gemini"):
            self.usage.consume("gemini")  # alerts and raises QuotaReached
        content = self.gemini.draft(recipe, fmt=recipe.format or "photo", avoid=self.recent_openings())
        self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                          image_prompt=content.image_prompt)
        self.send_draft(recipe)

    # ---- your photo -> post ---------------------------------------------------
    def store_photo(self, recipe: Recipe, raw: bytes) -> str:
        self.require("photos")
        jpeg = to_post_jpeg(raw, self.s.ig_handle if self.s.watermark else "")
        now = self.now()
        suffix = f"-{now:%d%H%M%S}" if recipe.image_url else ""  # new name, so no stale CDN cache
        path = f"images/{now:%Y/%m}/{recipe.id}{suffix}.jpg"
        url = self.storage.upload(path, jpeg, f"Add image for recipe {recipe.id}")
        self.store.update(recipe, image_url=url, error="")
        return url

    def photo_and_post(self, recipe: Recipe, photo: bytes) -> None:
        """Your image for a draft: save it and post right away with the draft's captions."""
        if recipe.status in ("posted", "posting") or recipe.ig_post_url or recipe.fb_post_url:
            self.tg.send(f"{recipe.label} is already posted, so I didn't use this photo.")
            return
        if not recipe.ig_caption:  # a new dish sent with a photo: write captions, then let you check them
            self.require("drafts")
            if not self.usage.has("gemini"):
                self.usage.consume("gemini")
            content = self.gemini.draft(recipe, fmt=recipe.format or "photo", avoid=self.recent_openings())
            self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                              image_prompt=content.image_prompt, status="drafted",
                              format=recipe.format or "photo")
            url = self.store_photo(recipe, photo)
            self.tg.send_photo(url, f"📝 {recipe.label}: captions below. Tap 📤 Post now when they look good.")
            ids = [self.tg.send(f"📸 Instagram #{recipe.id}:\n\n{recipe.ig_caption}"),
                   self.tg.send(f"📘 Facebook #{recipe.id}:\n\n{recipe.fb_caption}",
                                buttons=draft_buttons(recipe.id, post=True))]
            self.remember_messages(recipe, ids)
            return
        self.store_photo(recipe, photo)
        if recipe.status == "scheduled":
            self.tg.send(f"🖼 New photo saved for {recipe.label}. It still goes out "
                         f"{sch.human_dt(sch.parse_dt(recipe.scheduled_at), self.now())}.")
            return
        if recipe.status not in WAITING:
            self.store.update(recipe, status="drafted")
        reply = self.post_or_hold(recipe)
        if reply:
            self.tg.send(reply)

    def video_for(self, recipe: Recipe, file_id: str) -> None:
        """Your Reel for a dish: Gemini writes Reel captions, you check them, then 📤 Post now."""
        if recipe.status in ("posted", "posting") or recipe.ig_post_url or recipe.fb_post_url:
            self.tg.send(f"{recipe.label} is already posted, so I didn't use this video.")
            return
        self.require("drafts")
        if not self.usage.has("gemini"):
            self.usage.consume("gemini")
        content = self.gemini.draft(recipe, fmt="reel", avoid=self.recent_openings())
        self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                          image_prompt="", image_url="", status="drafted", format="reel", media_type="reel",
                          video_file_id=file_id, media_source="own")
        ids = [self.tg.send(f"🎬 {recipe.label} as a Reel: captions below. Tap 📤 Post now when they look good.\n\n"
                            f"📸 Instagram:\n\n{recipe.ig_caption}"),
               self.tg.send(f"📘 Facebook #{recipe.id}:\n\n{recipe.fb_caption}",
                            buttons=draft_buttons(recipe.id, post=True))]
        self.remember_messages(recipe, ids)

    def direct_video(self, file_id: str, caption: str, fb_caption: str | None = None, only: str = "") -> Recipe:
        """/direct with a video: your Reel with exactly your caption."""
        first = caption.strip().splitlines()[0]
        name = (first[:57] + "…") if len(first) > 60 else first
        recipe = self.store.add(name, notes=DIRECT_NOTE)
        self.store.update(recipe, ig_caption=caption, fb_caption=fb_caption or caption, status="drafted",
                          platforms=only, format="reel",
                          media_type="reel", video_file_id=file_id, media_source="own")
        reply = self.post_or_hold(recipe, force=True)
        if reply:
            self.tg.send(reply)
        return recipe

    def direct_post(self, photo: bytes, caption: str, fb_caption: str | None = None, only: str = "") -> Recipe:
        """/direct: post your photo with your own caption on both platforms right away. No Gemini.
        Saved as a Sheet row (notes "direct post") so links, retries and the safety cap work as usual."""
        first = caption.strip().splitlines()[0]
        name = (first[:57] + "…") if len(first) > 60 else first
        recipe = self.store.add(name, notes=DIRECT_NOTE)
        self.store.update(recipe, ig_caption=caption, fb_caption=fb_caption or caption, status="drafted",
                          platforms=only)
        self.store_photo(recipe, photo)
        reply = self.post_or_hold(recipe, force=True)  # the repeat check ran on the caption already
        if reply:
            self.tg.send(reply)
        return recipe

    # ---- posting ------------------------------------------------------------
    def post_recipe(self, r: Recipe) -> str:
        """Post to both platforms. Idempotent: a platform with a saved link is never posted again."""
        if (r.ig_post_url or not r.wants_ig) and (r.fb_post_url or not r.wants_fb):
            return f"{r.label} is already posted{' on both' if r.wants_ig and r.wants_fb else ''}."
        is_reel = r.media_type == "reel" and bool(r.video_file_id)
        if not ((r.image_url or is_reel) and r.ig_caption and r.fb_caption):
            msg = f"{r.label} has no photo yet. Reply to its draft with your image."
            self.tg.send(msg)
            return msg
        if self.dry_run:
            log.info("[dry-run] would post %s with %s", r.label, "video" if is_reel else r.image_url)
            where = "Facebook + Instagram" if r.wants_ig and r.wants_fb else ("Instagram" if r.wants_ig else "Facebook")
            msg = f"Would post {r.label} to {where}{' as a Reel' if is_reel else ''} now. Nothing was posted."
            if self.test_mode:
                msg += f"\nTo post it for real: /test off, then /post {r.id}"
            self.tg.send(msg)
            return msg
        self.require("posting")
        first_post = not (r.ig_post_url or r.fb_post_url)
        self.store.update(r, status="posting")
        errors = []
        video = None
        if is_reel:
            try:
                video = self.tg.download_file(r.video_file_id)
            except Exception as exc:
                error = f"Could not download your video from Telegram: {redact(exc)}"
                self.store.update(r, status="failed", error=error[:500])
                msg = f"❌ Failed to post {r.label}\n⚠️ {error}\nSend the video again (under 20 MB)."
                self.tg.send(msg)
                return msg
        fb_new = not r.fb_post_url
        ig_new = not r.ig_post_url
        if not r.fb_post_url and r.wants_fb:
            try:
                url = self.meta.post_facebook_reel(video, r.fb_caption) if is_reel else \
                    self.meta.post_facebook(r.image_url, r.fb_caption)
                self.store.update(r, fb_post_url=url, fb_post_id=getattr(self.meta, "last_fb_id", "") or "")
            except Exception as exc:
                errors.append(f"Facebook: {redact(exc)}")
        if not r.ig_post_url and r.wants_ig:
            try:
                ok, info = self.meta.ig_quota_ok()
                if ok:
                    url = self.meta.post_instagram_reel(video, r.ig_caption) if is_reel else \
                        self.meta.post_instagram(r.image_url, r.ig_caption)
                    self.store.update(r, ig_post_url=url, ig_media_id=getattr(self.meta, "last_ig_id", "") or "")
                else:
                    errors.append(f"Instagram skipped: {info}")
            except Exception as exc:
                errors.append(f"Instagram: {redact(exc)}")
        posted_any = bool(r.ig_post_url or r.fb_post_url)
        at = self.now()
        self.store.update(r, status="posted" if posted_any else "failed", error="; ".join(errors)[:500],
                          post_date=sch.fmt_dt(at) if posted_any else r.post_date)
        if self.lifeos is not None:
            fmt = "reel" if is_reel else (r.format or "photo")
            title = r.recipe_name or r.label
            if fb_new and r.fb_post_url:
                self.lifeos.report("facebook", r.fb_post_id or r.fb_post_url, r.fb_post_url, title, fmt, at, r.media_source)
            if ig_new and r.ig_post_url:
                self.lifeos.report("instagram", r.ig_media_id or r.ig_post_url, r.ig_post_url, title, fmt, at, r.media_source)
        if first_post and posted_any:
            self.record_post(at)
            if not r.pillar:
                p = self.weekly_plan().get(pl.day_name(at.date()))
                if p and p.fmt == (r.format or "photo"):
                    self.store.update(r, pillar=p.pillar)
        lines = [f"{'🎉 Posted' if posted_any else '❌ Failed to post'} {r.label}{' (Reel)' if is_reel else ''}"]
        if r.ig_post_url:
            lines.append(f"📸 Instagram: {r.ig_post_url}")
        if r.fb_post_url:
            lines.append(f"📘 Facebook: {r.fb_post_url}")
        if errors:
            lines.append("⚠️ " + "\n⚠️ ".join(errors))
            lines.append(f"Fix it, then send /post {r.id} to retry "
                         f"{'only the missing platform' if r.wants_ig and r.wants_fb else 'it'}.")
        msg = "\n".join(lines)
        ask = posted_any and not r.media_source and not is_reel
        self.tg.send(msg, buttons=source_buttons(r.id) if ask else None)
        return msg

    # ---- guardrails: daily cap, spacing, posting hours, dish repeats ----------
    def limits(self) -> gr.Limits:
        return gr.load_limits(self.store.config)

    def busy_times(self, exclude: Recipe | None = None) -> list[datetime]:
        """Posts already made (last 48 h) plus posts scheduled for later."""
        times = list(self.posted_times())
        for r in self.store.by_status("scheduled"):
            at = sch.parse_dt(r.scheduled_at)
            if at and (exclude is None or r.id != exclude.id):
                times.append(at)
        return times

    def recent_repeat(self, name: str, exclude_id: int | None = None) -> Recipe | None:
        """A post of the same dish in the last `repeat_days` days, or one already scheduled."""
        days = self.limits().repeat_days
        if days <= 0 or not name:
            return None
        cutoff = self.now() - timedelta(days=days)
        for r in self.store.recipes():
            if r.id == exclude_id or r.notes == DIRECT_NOTE and not r.post_date:
                continue
            when = sch.parse_dt(r.post_date) if r.status in ("posted", "posting") else \
                (self.now() if r.status == "scheduled" else None)
            if when and when >= cutoff and gr.same_dish(r.recipe_name, name):
                return r
        return None

    def repeat_message(self, name: str, other: Recipe, override: str) -> str:
        when = f"posted {other.post_date[:10]}" if other.status != "scheduled" else \
            f"scheduled {sch.human_dt(sch.parse_dt(other.scheduled_at), self.now())}"
        return (f"🔁 {name} looks like {other.label}, {when}. The plan says no dish twice within "
                f"{self.limits().repeat_days} days, so I didn't post it. If it really is different, "
                f"send {override}")

    def post_or_hold(self, r: Recipe, explicit: bool = False, force: bool = False) -> str | None:
        """Post now if the plan's limits allow it, otherwise schedule it for the next posting time.
        `explicit` (/post, 📤 Post now) skips the posting-hours check but never the daily cap.
        `force` (/post! or /add!) skips the dish-repeat check."""
        if r.ig_post_url or r.fb_post_url:  # finishing a half-posted item isn't a new post
            self.post_recipe(r)
            return None
        if not force and r.notes != DIRECT_NOTE:
            other = self.recent_repeat(r.recipe_name, exclude_id=r.id)
            if other:
                return self.repeat_message(r.label, other, f"/post! {r.id}")
        now, lim = self.now(), self.limits()
        events = self.busy_times(exclude=r)
        # hard safety cap across everything, as before
        if not sch.can_post_now(self.posted_times(), now, HARD_DAILY_CAP):
            nxt = sch.next_time_allowed(self.posted_times(), now, HARD_DAILY_CAP)
            return (f"⏳ Safety cap reached ({HARD_DAILY_CAP} posts in the last 24h). "
                    f"Try /post {r.id} again {sch.human_dt(nxt, now)}.")
        # /direct, /ig and /fb are posted by hand on purpose: they skip the plan's daily limit,
        # gap and posting hours (the safety cap above still applies).
        direct = r.notes == DIRECT_NOTE
        reason = None if direct else gr.why_not_now(events, now, lim, check_window=not explicit)
        if reason is None:
            if r.status == "scheduled":
                self.store.update(r, status="drafted", scheduled_at="")
            self.post_recipe(r)
            return None
        return self.hold(r, reason)

    def hold(self, r: Recipe, reason: str) -> str:
        now = self.now()
        at = gr.next_slot(self.busy_times(exclude=r), now, self.limits())
        if at is None:
            self.store.update(r, status="drafted", scheduled_at="")
            return f"⏳ Not posted: {reason}, and I found no free posting time in the next 60 days."
        self.store.update(r, status="scheduled", scheduled_at=sch.fmt_dt(at), error="")
        self.sync_next_due()
        msg = (f"🗓 {r.label} is scheduled for {sch.human_dt(at, now)} because {reason}.\n"
               f"/post {r.id} posts it now if today still has room · /unschedule {r.id} keeps it as a draft.")
        if not self.inbox:
            msg += "\n(No Worker inbox is set up, so it goes out with the first message you send me after that time.)"
        return msg

    def post_now(self, r: Recipe, force: bool = False) -> str | None:
        """/post and the 📤 Post now button."""
        return self.post_or_hold(r, explicit=True, force=force)

    def publish_due(self) -> None:
        """Post scheduled items whose time has come. Very late ones move to the next posting time."""
        now = self.now()
        for r in sorted(self.store.by_status("scheduled"), key=lambda x: x.scheduled_at):
            at = sch.parse_dt(r.scheduled_at)
            if at is None or at > now:
                continue
            if now - at > LATE_LIMIT:
                self.tg.send(f"⏰ {r.label} missed its time ({sch.human_dt(at, now)}). " + self.hold(r, "it was late"))
                continue
            events = self.busy_times(exclude=r)
            lim = self.limits()
            if gr.why_not_now(events, now, lim, check_window=False):
                self.tg.send(self.hold(r, "another post went out first"))
                continue
            self.store.update(r, status="drafted", scheduled_at="")
            self.post_recipe(r)
        self.sync_next_due()

    def next_due(self) -> datetime | None:
        times = [sch.parse_dt(r.scheduled_at) for r in self.store.by_status("scheduled")]
        times = [t for t in times if t]
        return min(times) if times else None

    def sync_next_due(self) -> None:
        """Tell the Worker when to start the next run (its cron checks every 15 minutes)."""
        if not self.inbox:
            return
        due = self.next_due()
        stored = self.store.config("next_due_synced", "")
        value = due.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if due else ""
        if value == stored:
            return
        self.inbox.set_next_due(value or None)
        self.store.set_config("next_due_synced", value)

    def tag_source(self, r: Recipe, source: str) -> str:
        self.store.update(r, media_source=source)
        return f"🏷 {r.label} tagged as {'AI image' if source == 'ai' else 'your own photo'}."

    # ---- results read-back ----------------------------------------------------
    STATS_EVERY = timedelta(hours=12)
    STATS_DAYS = 10  # posts younger than this are refreshed

    def refresh_stats(self, force: bool = False) -> list[str]:
        """Read views and interactions of recent posts from Meta into the Sheet. Returns problems."""
        now = self.now()
        last = sch.parse_dt(self.store.config("stats_refreshed_at", ""))
        if not force and last and now - last < self.STATS_EVERY:
            return []
        if self.dry_run or self.s.missing("posting"):
            return []
        problems: list[str] = []
        for r in self.store.by_status("posted"):
            when = sch.parse_dt(r.post_date)
            if not when or now - when > timedelta(days=self.STATS_DAYS) or not (r.fb_post_id or r.ig_media_id):
                continue
            changes: dict[str, object] = {}
            if r.fb_post_id:
                try:
                    if r.media_type == "reel":
                        st = self.meta.fb_reel_stats(r.fb_post_id)
                        changes.update(fb_avg_watch_s=round(st["avg_watch_ms"] / 1000, 1), fb_follows=st["follows"])
                    else:
                        st = self.meta.fb_post_stats(r.fb_post_id)
                    changes.update(fb_views=st["views"], fb_reactions=st["reactions"],
                                   fb_comments=st["comments"], fb_shares=st["shares"])
                except Exception as exc:
                    problems.append(f"Facebook: {redact(exc)}")
            if r.ig_media_id:
                try:
                    st = self.meta.ig_media_stats(r.ig_media_id)
                    changes.update(ig_views=st["views"], ig_reach=st["reach"], ig_interactions=st["interactions"],
                                   ig_saves=st["saves"], ig_shares=st["shares"])
                except Exception as exc:
                    problems.append(f"Instagram: {redact(exc)}")
            if changes:
                self.store.update(r, stats_at=sch.fmt_dt(now), **changes)
        self.store.set_config("stats_refreshed_at", sch.fmt_dt(now))
        problems = list(dict.fromkeys(p[:200] for p in problems))
        if problems and not force:
            self.alert("📈 Couldn't read post results: " + "; ".join(problems[:2]) +
                       ". The Page token may need the read_insights and instagram_manage_insights "
                       "permissions (README step 5.4).", "stats_problem")
        return problems

    def stats_report(self) -> str:
        problems = self.refresh_stats(force=True)
        today = self.now().date()
        this_week = pl.week_start(today)

        def num(v: str) -> int:
            try:
                return int(float(v))
            except (TypeError, ValueError):
                return 0

        posted = [r for r in self.store.recipes() if r.status == "posted" and sch.parse_dt(r.post_date)]

        def week_line(start, label: str) -> str:
            rows = [r for r in posted if pl.week_start(sch.parse_dt(r.post_date).date()) == start]
            measured = [r for r in rows if r.stats_at]
            by_hand = sum(r.notes == HAND_NOTE for r in rows)
            target_views, target_per100, target_watch = pl.target_for(start)
            head = f"{label} ({start:%d %b}): {len(rows)} posts"
            if by_hand:
                head += f" ({by_hand} by hand, not measured)"
            if not measured:
                return head + ". No results read yet."
            views = sum(num(r.fb_views) for r in measured)
            inter = sum(num(r.fb_reactions) + num(r.fb_comments) + num(r.fb_shares) for r in measured)
            avg = views / len(measured)
            out = [head, f"   Facebook: avg {avg:,.0f} views per post (target {target_views}+) "
                         f"{'✅' if avg >= target_views else '⬜'}"]
            if views:
                per100 = inter / views * 100
                line = f"   {per100:.2f} interactions per 100 views"
                if target_per100:
                    line += f" (target {target_per100}+) {'✅' if per100 >= target_per100 else '⬜'}"
                out.append(line)
            reels = [r for r in measured if r.media_type == "reel" and r.fb_avg_watch_s]
            if reels:
                watch = sum(float(r.fb_avg_watch_s) for r in reels) / len(reels)
                line = f"   Reels ({len(reels)}): avg {watch:.1f} s watched"
                if target_watch:
                    line += f" (target {target_watch}+ s) {'✅' if watch >= target_watch else '⬜'}"
                reel_views = sum(num(r.fb_views) for r in reels)
                if reel_views:
                    follows = sum(num(r.fb_follows) for r in reels) / reel_views * 1000
                    line += f" · {follows:.1f} follows per 1,000 plays (goal {pl.FOLLOWS_PER_1000_TARGET}+)"
                out.append(line)
            ig = [r for r in measured if r.ig_media_id]
            if ig:
                out.append(f"   Instagram: avg {sum(num(r.ig_views) for r in ig) / len(ig):,.0f} views, "
                           f"{sum(num(r.ig_saves) + num(r.ig_shares) for r in ig)} saves + shares")
            return "\n".join(out)

        lines = ["📈 Results (Facebook views; numbers can lag by a day)",
                 week_line(this_week, "This week"), week_line(this_week - timedelta(weeks=1), "Last week")]
        cutoff = self.now() - timedelta(days=30)
        recent = [r for r in posted if sch.parse_dt(r.post_date) >= cutoff and r.stats_at]
        groups = {"ai": "🤖 AI images", "own": "📷 Own photos"}
        parts = []
        for key, label in groups.items():
            g = [r for r in recent if r.media_source == key]
            if g:
                parts.append(f"{label}: {len(g)} posts, avg {sum(num(r.fb_views) for r in g) / len(g):,.0f} views")
        if parts:
            lines.append("\nLast 30 days, " + " · ".join(parts))
        untagged = sum(1 for r in recent if not r.media_source)
        if untagged:
            lines.append(f"{untagged} recent posts aren't tagged AI/own yet.")
        if problems:
            lines.append("\n⚠️ " + "; ".join(problems[:2]) +
                         "\nThe Page token may need the read_insights and instagram_manage_insights permissions.")
        return "\n".join(lines)

    def recover_stuck(self) -> None:
        """A run that died mid-post leaves status 'posting'. Flag it instead of guessing."""
        for r in self.store.by_status("posting"):
            started = sch.parse_dt(r.updated_at)
            if started and self.now() - started < timedelta(minutes=20):
                continue
            self.store.update(r, status="failed" if not (r.ig_post_url or r.fb_post_url) else "posted",
                              error="A run stopped while posting. Check the page, then /post "
                                    f"{r.id} retries only what's missing (duplicates are detected).")
            self.alert(f"⚠️ {r.label} was interrupted while posting. Check your page. "
                       f"/post {r.id} retries only the missing platform.", f"stuck_{r.id}")

    # ---- Telegram -----------------------------------------------------------
    def handle_updates(self) -> int:
        if not self.tg.enabled:
            return 0
        if self.inbox is not None:
            return self._handle_inbox()
        try:
            offset = int(self.store.config("telegram_update_offset", "0") or 0)
        except ValueError:
            offset = 0
        handled = 0
        for update in self.tg.get_updates(offset):
            offset = max(offset, int(update["update_id"]) + 1)
            # Save the offset first: a command is handled at most once, even if this run dies.
            self.store.set_config("telegram_update_offset", offset)
            handled += self._handle_one(update)
        return handled

    def _handle_inbox(self) -> int:
        handled = 0
        for key, update in self.inbox.fetch(wait=self.s.trigger_source == "telegram"):
            self.inbox.delete(key)  # remove first: each message is handled at most once
            handled += self._handle_one(update)
        return handled

    def _handle_one(self, update: dict) -> int:
        if not self.tg.is_from_owner(update):
            log.info("Ignoring update from an unknown chat")
            return 0
        try:
            self.router.handle(update)
        except QuotaReached as exc:
            self.tg.send(f"⛔ {exc}. Nothing was generated.")
        except Exception as exc:
            log.exception("Command failed")
            self.tg.send(f"⚠️ That didn't work: {redact(exc)}")
        return 1

    # ---- one run (started by your Telegram message) ---------------------------
    def _step(self, name: str, fn: Callable[[], object]) -> None:
        try:
            fn()
        except QuotaReached as exc:
            log.warning("%s: %s", name, exc)  # already alerted
        except Exception as exc:
            log.exception("%s failed", name)
            msg = redact(exc)
            self.errors.append(f"{name}: {msg}")
            key = f"err_{name}_{hashlib.sha1(msg.encode()).hexdigest()[:8]}"
            self.alert(f"⚠️ {name} failed: {msg}", key)

    def run(self) -> int:
        """Handle your Telegram messages. Nothing is drafted or posted unless you ask."""
        self._step("sheet cleanup", self.store.normalize)
        self._step("recovery", self.recover_stuck)
        self._step("telegram", self.handle_updates)
        self._step("scheduled posts", self.publish_due)
        self._step("results", self.refresh_stats)
        return 1 if self.errors else 0


# ---- wiring -----------------------------------------------------------------
def build_app(settings: Settings, dry_run: bool = False) -> App:
    from .gemini import Gemini
    from .meta import Meta
    from .sheets import SheetStore
    from .storage import GitHubStorage
    from .telegram_bot import Telegram

    # A dry run does everything (drafts, photos, Sheet, Telegram) except publishing to Facebook/Instagram.
    store = SheetStore.from_service_account(settings.service_account_info(), settings.sheet_id)
    tg = Telegram(settings.telegram_bot_token, settings.telegram_chat_id, prefix="[DRY RUN] " if dry_run else "")
    gemini = Gemini(settings.gemini_api_key, settings.gemini_model, page_name=settings.page_name,
                    handle=settings.ig_handle)
    storage = GitHubStorage(settings.github_token, settings.github_repository, settings.github_branch)
    meta = Meta(settings.meta_page_token, settings.page_id, settings.ig_user_id, settings.graph_api_version)
    inbox = None
    if settings.cf_kv_namespace_id:
        from .inbox import KVInbox
        inbox = KVInbox(settings.cf_account_id, settings.cf_kv_namespace_id, settings.cf_kv_api_token)
    from .lifeos import LifeOSLink
    lifeos = None if dry_run else LifeOSLink.from_settings(settings)
    return App(settings, store, tg, gemini, storage, meta, dry_run=dry_run, inbox=inbox, lifeos=lifeos)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app", description="Kerala recipes auto-poster")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, helptext in (("run", "one full cycle"), ("generate", "create one draft now")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--dry-run", action="store_true", help="do everything except publish to Facebook/Instagram")
    p = sub.add_parser("post", help="post one recipe now")
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    missing = settings.missing("sheets") + settings.missing("telegram")
    if missing:
        log.error("Missing required secrets: %s (see README, step 6)", ", ".join(missing))
        return 2
    if args.dry_run:
        log.info("DRY RUN: drafts, photos and the Sheet are updated; nothing is published to Facebook/Instagram")
    try:
        app = build_app(settings, dry_run=args.dry_run)
    except Exception as exc:
        log.error("Startup failed: %s", redact(exc))
        try:
            from .telegram_bot import Telegram
            Telegram(settings.telegram_bot_token, settings.telegram_chat_id).send(
                f"⚠️ Bot could not start: {redact(exc)}")
        except Exception:
            pass
        return 1
    try:
        app.apply_test_mode()
    except Exception as exc:  # the run itself reports Sheet problems
        log.warning("Could not read test_mode: %s", redact(exc))
    if app.dry_run:
        log.info("Nothing will be published to Facebook/Instagram in this run")

    if args.command == "run":
        return app.run()
    if args.command == "generate":
        app.store.normalize()
        try:
            r = app.create_draft()
            log.info("Draft created: %s", r.label)
            return 0
        except QuotaReached as exc:
            log.warning("%s", exc)
            return 0
        except Exception as exc:
            app.alert(f"⚠️ generate failed: {redact(exc)}")
            return 1
    if args.command == "post":
        r = app.store.get(args.id)
        if not r:
            log.error("No recipe with id %s", args.id)
            return 1
        msg = app.post_now(r)
        if msg:
            log.info("%s", msg)
            app.tg.send(msg)
        return 0 if r.status != "failed" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
