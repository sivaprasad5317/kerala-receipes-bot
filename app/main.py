"""Orchestration and CLI.

    python -m app run              # one cycle: Telegram -> drafts -> due posts
    python -m app generate         # make one draft now
    python -m app post --id 12     # post recipe 12 now (respects the daily limit)
    add --dry-run to any of them: everything runs (drafts, images, Sheet, Telegram)
    except publishing to Facebook/Instagram
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timedelta
from typing import Callable

from . import scheduler as sch
from .commands import CommandRouter
from .config import (DEFAULT_MAX_POSTS, DEFAULT_SLOTS, DRAFT_LOOKAHEAD_HOURS, HARD_DAILY_CAP, IST,
                     MAX_DRAFTS_PER_RUN, Settings)
from .http import redact
from .imagegen import to_post_jpeg
from .models import Recipe
from .telegram_bot import draft_buttons
from .usage import QuotaReached, Usage

log = logging.getLogger("app")


class ConfigMissing(Exception):
    pass


def _truthy(v: str) -> bool:
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


class App:
    def __init__(self, settings: Settings, store, tg, gemini=None, imagegen=None, storage=None, meta=None,
                 now_fn: Callable[[], datetime] | None = None, dry_run: bool = False, inbox=None):
        self.s = settings
        self.store = store
        self.tg = tg
        self.gemini = gemini
        self.imagegen = imagegen
        self.storage = storage
        self.meta = meta
        self.dry_run = dry_run
        self.inbox = inbox  # KVInbox when the instant-reply Worker is set up
        self.now_fn = now_fn or (lambda: datetime.now(IST))
        self.usage = Usage(store, {"gemini": settings.gemini_daily_limit, "image": settings.image_daily_limit},
                           self.alert, self.now_fn)
        if gemini is not None:
            gemini.on_call = lambda: self.usage.consume("gemini")
        if imagegen is not None:
            imagegen.on_call = lambda: self.usage.consume("image")
        self.router = CommandRouter(self)
        self.errors: list[str] = []

    # ---- settings stored in the Config tab ----------------------------------
    def now(self) -> datetime:
        return self.now_fn().astimezone(IST)

    @property
    def max_posts(self) -> int:
        try:
            return sch.effective_limit(int(self.store.config("max_posts_per_day", str(DEFAULT_MAX_POSTS))))
        except ValueError:
            return DEFAULT_MAX_POSTS

    @property
    def slots(self):
        try:
            return sch.parse_slots(self.store.config("post_slots", DEFAULT_SLOTS))
        except ValueError as exc:
            self.alert(f"⚠️ post_slots in the Config tab is invalid ({exc}). Using {DEFAULT_SLOTS}.", "bad_slots")
            return sch.parse_slots(DEFAULT_SLOTS)

    @property
    def paused(self) -> bool:
        return _truthy(self.store.config("paused", "false"))

    @property
    def auto_approve(self) -> bool:
        return _truthy(self.store.config("auto_approve", "false"))

    @property
    def own_images(self) -> bool:
        """True when you supply photos yourself (e.g. made in the ChatGPT app) instead of AI images."""
        return self.store.config("image_source", "ai").strip().lower() == "own"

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

    # ---- posting log & schedule ---------------------------------------------
    def _post_entries(self) -> list[tuple[datetime, bool]]:
        return sch.parse_post_log_entries(self.store.config("post_log", ""))

    def posted_times(self) -> list[datetime]:
        """Every post (scheduled + manual): used for the hard cap."""
        return [t for t, _ in self._post_entries()]

    def scheduled_times(self) -> list[datetime]:
        """Slot posts: these use up slots and max_posts_per_day."""
        return [t for t, manual in self._post_entries() if not manual]

    def manual_times(self) -> list[datetime]:
        return [t for t, manual in self._post_entries() if manual]

    def record_post(self, at: datetime, manual: bool = False) -> None:
        entries = self._post_entries() + [(at, manual)]
        self.store.set_config("post_log", sch.format_post_log(entries, self.now()))

    def _assign(self, n: int) -> list[datetime]:
        return sch.assign_slots(n, self.scheduled_times(), self.now(), self.slots, self.max_posts,
                                other_times=self.manual_times())

    def plan(self) -> list[tuple[Recipe, datetime | None]]:
        far = datetime(2999, 1, 1, tzinfo=IST)
        items = sorted(self.store.by_status("approved"),
                       key=lambda r: (sch.parse_dt(r.post_date) or far, r.id or 0))
        dts = self._assign(len(items))
        return [(r, dts[i] if i < len(dts) else None) for i, r in enumerate(items)]

    def sync_schedule(self) -> list[tuple[Recipe, datetime | None]]:
        plan = self.plan()
        for r, dt in plan:
            if sch.fmt_dt(dt) != r.post_date:
                self.store.update(r, post_date=sch.fmt_dt(dt))
        return plan

    def slot_of(self, recipe: Recipe) -> datetime | None:
        return next((dt for r, dt in self.plan() if r.id == recipe.id), None)

    def next_free_slot(self) -> datetime | None:
        n = len(self.store.by_status("approved"))
        got = self._assign(n + 1)
        return got[n] if len(got) > n else None

    def drafts_needed(self) -> int:
        now = self.now()
        approved = len(self.store.by_status("approved"))
        capacity = self._assign(approved + 50)
        in_window = [dt for dt in capacity if dt < now + timedelta(hours=DRAFT_LOOKAHEAD_HOURS)]
        pending = len(self.store.by_status("drafted"))
        return max(0, len(in_window) - approved - pending)

    # ---- drafts -------------------------------------------------------------
    def _ensure_quota(self, kind: str, n: int = 1) -> None:
        if not self.usage.has(kind, n):
            self.usage.consume(kind)  # sends the (throttled) alert and raises QuotaReached

    def make_drafts(self) -> int:
        n = min(self.drafts_needed(), MAX_DRAFTS_PER_RUN)
        made = 0
        for _ in range(n):
            self.create_draft()
            made += 1
        if n:
            log.info("Created %d draft(s)", made)
        return made

    def create_draft(self, recipe: Recipe | None = None) -> Recipe:
        self.require("drafts")
        queued = self.store.by_status("queued")
        recipe = recipe or (queued[0] if queued else None)
        # Check every quota up front so we never spend a Gemini call and then fail on images.
        if not self.own_images:
            self._ensure_quota("image")
        self._ensure_quota("gemini", 1 if recipe else 2)
        if recipe is None:
            idea = self.gemini.suggest_dish(self.store.existing_names())
            recipe = self.store.add(idea.recipe_name, idea.malayalam_name, idea.notes)
            log.info("Queue was empty; Gemini suggested %s", recipe.label)
        try:
            content = self.gemini.draft(recipe)
            if self.own_images:
                url, jpeg = "", None  # waits for your photo
            else:
                url, jpeg = self.make_image(recipe, content.image_prompt)
        except Exception as exc:
            self.store.update(recipe, error=f"draft: {redact(exc)}"[:400])
            raise
        status = "approved" if self.auto_approve and url else "drafted"
        self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                          image_prompt=content.image_prompt, image_url=url, status=status, error="", post_date="")
        if status == "approved":
            self.sync_schedule()
        self.send_draft(recipe, jpeg)
        return recipe

    def make_image(self, recipe: Recipe, prompt: str) -> tuple[str, bytes]:
        return self._store_image(recipe, self.imagegen.generate(prompt))

    def _store_image(self, recipe: Recipe, raw: bytes) -> tuple[str, bytes]:
        jpeg = to_post_jpeg(raw, self.s.ig_handle if self.s.watermark else "")
        now = self.now()
        suffix = f"-{now:%d%H%M%S}" if recipe.image_url else ""  # new name, so no stale CDN cache
        path = f"images/{now:%Y/%m}/{recipe.id}{suffix}.jpg"
        url = self.storage.upload(path, jpeg, f"Add image for recipe {recipe.id}")
        return url, jpeg

    def send_draft(self, recipe: Recipe, photo: bytes | None = None) -> None:
        head = f"📝 Draft {recipe.label}"
        if recipe.status == "approved":
            slot = self.slot_of(recipe)
            head += f"\n✅ Auto-approved: {sch.human_dt(slot, self.now()) if slot else 'no free slot yet'}"
        buttons = draft_buttons(recipe.id)
        chatgpt = (f"\n\n🎨 For a more realistic photo, paste this into the ChatGPT app, save the image and "
                   f"send it to me with caption {recipe.id}:\n\n{self.chatgpt_prompt(recipe)}")
        if photo or recipe.image_url:
            self.tg.send_photo(photo or recipe.image_url, head + chatgpt)
        else:
            self.tg.send(head + "\n📷 No image yet." + chatgpt)
        self.tg.send(f"📸 Instagram caption #{recipe.id}:\n\n{recipe.ig_caption}")
        self.tg.send(f"📘 Facebook caption #{recipe.id}:\n\n{recipe.fb_caption}", buttons=buttons)

    def chatgpt_prompt(self, recipe: Recipe) -> str:
        base = recipe.image_prompt or f"{recipe.recipe_name}, a Kerala dish, served the traditional way"
        return (f"Create a realistic photo: {base.rstrip('. ')}. Shot on a phone in a real Kerala home, "
                "natural daylight, true-to-life colours, no people, no hands, no text. Portrait 4:5.")

    def approve(self, r: Recipe) -> str:
        if r.status in ("posted", "posting", "skipped"):
            return f"{r.label} is already {r.status}."
        if not r.image_url:
            return (f"📷 {r.label} has no image yet. Send me a photo with caption {r.id} first "
                    "(or tap 🖼 New image for an AI one).")
        if not r.ig_caption:
            return f"{r.label} has no captions yet. Use /next to draft it."
        if r.status != "approved":
            self.store.update(r, status="approved", post_date="", error="")
        self.sync_schedule()
        when = self.slot_of(r)
        if not when:
            return f"✅ Approved {r.label}, but there's no free slot in the next 30 days."
        if when <= self.now():
            return f"✅ Approved {r.label}. Posting in this run ({when:%H:%M} slot)."
        return f"✅ Approved {r.label}. Posting {sch.human_dt(when, self.now())}."

    def regenerate_image(self, recipe: Recipe) -> None:
        self.require("drafts")
        self._ensure_quota("image")
        url, jpeg = self.make_image(recipe, recipe.image_prompt or f"{recipe.recipe_name}, Kerala style")
        self.store.update(recipe, image_url=url)
        self.send_draft(recipe, jpeg)

    def use_own_photo(self, recipe: Recipe, photo: bytes) -> Recipe:
        """Use a photo you sent on Telegram as the post image (no AI image needed).
        Writes captions with Gemini if the recipe doesn't have them yet."""
        missing = [m for m in self.s.missing("drafts") if m not in ("CF_ACCOUNT_ID", "CF_API_TOKEN")]
        if missing:
            raise ConfigMissing(f"Missing GitHub Secrets: {', '.join(missing)}")
        if recipe.status in ("posted", "posting"):
            raise ValueError(f"{recipe.label} is already posted.")
        changes: dict = {"error": ""}
        content = None
        if not recipe.ig_caption:
            self._ensure_quota("gemini")
            content = self.gemini.draft(recipe)
        url, jpeg = self._store_image(recipe, photo)
        changes["image_url"] = url
        if content:
            changes.update(ig_caption=content.instagram_caption, fb_caption=content.facebook_caption,
                           image_prompt=content.image_prompt, post_date="",
                           status="approved" if self.auto_approve else "drafted")
        elif recipe.status in ("queued", "failed", "skipped") or (recipe.status == "drafted" and self.auto_approve):
            changes.update(status="approved" if self.auto_approve else "drafted", post_date="")
        self.store.update(recipe, **changes)
        if recipe.status == "approved":
            self.sync_schedule()
        self.send_draft(recipe, jpeg)
        return recipe

    def regenerate_caption(self, recipe: Recipe) -> None:
        self.require("drafts")
        self._ensure_quota("gemini")
        content = self.gemini.draft(recipe)
        self.store.update(recipe, ig_caption=content.instagram_caption, fb_caption=content.facebook_caption)
        self.send_draft(recipe)

    # ---- posting ------------------------------------------------------------
    def post_recipe(self, r: Recipe, slot_time: datetime | None = None) -> str:
        """Post to both platforms. Idempotent: a platform with a saved link is never posted again."""
        if r.ig_post_url and r.fb_post_url:
            return f"{r.label} is already posted on both."
        if not (r.image_url and r.ig_caption and r.fb_caption):
            return f"{r.label} has no draft yet. Use /next or wait for the next draft."
        if self.dry_run:
            log.info("[dry-run] would post %s with image %s", r.label, r.image_url)
            msg = f"Would post {r.label} to Facebook + Instagram now. Nothing was posted."
            self.tg.send(msg)
            return msg
        self.require("posting")
        first_post = not (r.ig_post_url or r.fb_post_url)
        self.store.update(r, status="posting")
        errors = []
        if not r.fb_post_url:
            try:
                self.store.update(r, fb_post_url=self.meta.post_facebook(r.image_url, r.fb_caption))
            except Exception as exc:
                errors.append(f"Facebook: {redact(exc)}")
        if not r.ig_post_url:
            try:
                ok, info = self.meta.ig_quota_ok()
                if ok:
                    self.store.update(r, ig_post_url=self.meta.post_instagram(r.image_url, r.ig_caption))
                else:
                    errors.append(f"Instagram skipped: {info}")
            except Exception as exc:
                errors.append(f"Instagram: {redact(exc)}")
        posted_any = bool(r.ig_post_url or r.fb_post_url)
        at = slot_time or self.now()
        self.store.update(r, status="posted" if posted_any else "failed", error="; ".join(errors)[:500],
                          post_date=sch.fmt_dt(at) if posted_any else r.post_date)
        if first_post and posted_any:
            self.record_post(at, manual=slot_time is None)
        lines = [f"{'🎉 Posted' if posted_any else '❌ Failed to post'} {r.label}"]
        if r.ig_post_url:
            lines.append(f"📸 Instagram: {r.ig_post_url}")
        if r.fb_post_url:
            lines.append(f"📘 Facebook: {r.fb_post_url}")
        if errors:
            lines.append("⚠️ " + "\n⚠️ ".join(errors))
            lines.append(f"Fix it, then send /post {r.id} now to retry only the missing platform.")
        msg = "\n".join(lines)
        self.tg.send(msg)
        return msg

    def post_now(self, r: Recipe) -> str | None:
        """Manual post: goes out now, on top of the daily slots (only the hard cap applies).
        Retrying a half-posted item doesn't count as a new post."""
        if r.status == "skipped":
            return f"{r.label} is skipped. Approve it first with /post {r.id}."
        partial = bool(r.ig_post_url or r.fb_post_url)
        if not partial:
            now = self.now()
            posted = self.posted_times()
            if not sch.can_post_now(posted, now, HARD_DAILY_CAP):
                nxt = sch.next_time_allowed(posted, now, HARD_DAILY_CAP)
                return (f"⏳ Safety cap reached ({HARD_DAILY_CAP} posts in the last 24h). "
                        f"Earliest manual post: {sch.human_dt(nxt, now)}. Or /post {r.id} to schedule it.")
        self.post_recipe(r)
        return None  # post_recipe already replied

    def post_due(self) -> int:
        count = 0
        for r, dt in self.sync_schedule():
            if dt is None or dt > self.now():
                continue
            if sch.rolling_count(self.scheduled_times(), dt) >= self.max_posts or \
                    sch.rolling_count(self.posted_times(), self.now()) >= HARD_DAILY_CAP:
                continue  # safety net; the planner should already prevent this
            self.post_recipe(r, slot_time=dt)
            count += 1
        return count

    def recover_stuck(self) -> None:
        """A run that died mid-post leaves status 'posting'. Flag it instead of guessing."""
        for r in self.store.by_status("posting"):
            started = sch.parse_dt(r.updated_at)
            if started and self.now() - started < timedelta(minutes=20):
                continue
            self.store.update(r, status="failed" if not (r.ig_post_url or r.fb_post_url) else "posted",
                              error="A run stopped while posting. Check the page, then /post "
                                    f"{r.id} now retries only what's missing (duplicates are detected).")
            self.alert(f"⚠️ {r.label} was interrupted while posting. Check your page. "
                       f"/post {r.id} now retries only the missing platform.", f"stuck_{r.id}")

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

    # ---- one scheduled cycle ------------------------------------------------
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
        self._step("sheet cleanup", self.store.normalize)
        self._step("telegram", self.handle_updates)
        self._step("recovery", self.recover_stuck)
        self._step("schedule", self.sync_schedule)
        if self.paused:
            log.info("Paused: no drafts or scheduled posts")
            return 0
        self._step("drafts", self.make_drafts)
        self._step("posting", self.post_due)
        return 1 if self.errors else 0


# ---- wiring -----------------------------------------------------------------
def build_app(settings: Settings, dry_run: bool = False) -> App:
    from .gemini import Gemini
    from .imagegen import ImageGen
    from .meta import Meta
    from .sheets import SheetStore
    from .storage import GitHubStorage
    from .telegram_bot import Telegram

    # A dry run does everything (drafts, images, Sheet, Telegram) except publishing to Facebook/Instagram.
    store = SheetStore.from_service_account(settings.service_account_info(), settings.sheet_id)
    tg = Telegram(settings.telegram_bot_token, settings.telegram_chat_id, prefix="[DRY RUN] " if dry_run else "")
    gemini = Gemini(settings.gemini_api_key, settings.gemini_model, page_name=settings.page_name,
                    handle=settings.ig_handle)
    imagegen = ImageGen(settings.cf_account_id, settings.cf_api_token, steps=settings.flux_steps)
    storage = GitHubStorage(settings.github_token, settings.github_repository, settings.github_branch)
    meta = Meta(settings.meta_page_token, settings.page_id, settings.ig_user_id, settings.graph_api_version)
    inbox = None
    if settings.cf_kv_namespace_id:
        from .inbox import KVInbox
        inbox = KVInbox(settings.cf_account_id, settings.cf_kv_namespace_id, settings.cf_kv_api_token)
    return App(settings, store, tg, gemini, imagegen, storage, meta, dry_run=dry_run, inbox=inbox)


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
        log.info("DRY RUN: drafts, images and the Sheet are updated; nothing is published to Facebook/Instagram")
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
