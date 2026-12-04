"""Telegram commands and inline-button callbacks (owner only; checked before we get here)."""
from __future__ import annotations

import logging
import re
from datetime import time
from typing import TYPE_CHECKING

from . import scheduler as sch
from .config import HARD_DAILY_CAP
from .models import Recipe, validate_ig_caption

if TYPE_CHECKING:
    from .main import App

log = logging.getLogger(__name__)

HELP = f"""🍛 Kerala Recipes bot: commands

/add <dish> | <notes>: queue a recipe (notes optional)
/queue: upcoming, rolled-over and waiting items
/next: make the next draft now
/approve <id>: approve a draft (or just type "approve" for the latest)
/post <id>: post at the next free slot
/post <id> now: publish right away (doesn't use a daily slot)
/editig <id> <text>: replace the Instagram caption
/editfb <id> <text>: replace the Facebook caption
/cancel <id>: take a scheduled post off the schedule (keeps the draft)
/delete <id>: remove a scheduled or drafted post for good (same as /skip)
/skip <id>: skip a recipe
/limit: show today's count · /limit 4: set scheduled posts per day (1-{HARD_DAILY_CAP})
/slots: show times · /slots 09:00,13:00,16:00,21:00: set posting times (IST)
/pause · /resume
/autoapprove on|off
/images own|ai: your own photos (e.g. from ChatGPT) or AI images
/status: limits, next slot, queue, free-tier usage

📷 Your own photo: send a food photo with the recipe number as caption (like 12) to use it
for that draft, or with a dish name to make a new post from it. Real photos beat AI images.

Replies take about a minute with the instant-reply Worker set up (README step 9),
otherwise 5-10 minutes (6 AM-11 PM IST)."""

RUN_START, RUN_END = time(6, 0), time(23, 0)


class CommandRouter:
    def __init__(self, app: "App"):
        self.app = app

    @property
    def tg(self):
        return self.app.tg

    @property
    def store(self):
        return self.app.store

    # ---- dispatch -----------------------------------------------------------
    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self.on_callback(update["callback_query"])
            return
        message = update.get("message") or {}
        if self._photo_file_id(message):
            self.on_photo(message)
            return
        text = (message.get("text") or "").strip()
        m = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", text, re.S) or \
            re.match(r"^(approve|skip|status|queue|next|help|post|cancel|unschedule|delete)\b[\s:#]*(.*)$",
                     text, re.S | re.I)  # plain words
        if not m:
            self.tg.send("Send /help to see what I can do.")
            return
        cmd, rest = m.group(1).lower(), m.group(2).strip()
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            self.tg.send(f"Unknown command /{cmd}. Send /help.")
            return
        log.info("Command /%s", cmd)
        reply = handler(rest)
        if reply:
            self.tg.send(reply)

    def _recipe(self, raw: str) -> tuple[Recipe | None, str]:
        raw = raw.strip().lstrip("#")
        if not raw.isdigit():
            return None, "Give the recipe number, like /skip 12 (see /queue)."
        r = self.store.get(int(raw))
        return (r, "") if r else (None, f"No recipe #{raw}. See /queue.")

    def _when(self, dt) -> str:
        if not dt:
            return "no free slot in the next 30 days"
        if dt <= self.app.now():
            return f"in the next run, within ~5-10 min ({dt:%H:%M} slot)"
        return sch.human_dt(dt, self.app.now())

    # ---- commands -----------------------------------------------------------
    def cmd_start(self, rest: str) -> str:
        return HELP

    def cmd_help(self, rest: str) -> str:
        return HELP

    def cmd_add(self, rest: str) -> str:
        if not rest:
            return "Usage: /add Kappa biriyani | Kottayam style, for Sunday"
        dish, _, notes = rest.partition("|")
        dish = dish.strip()
        if len(dish) < 2:
            return "Dish name is too short."
        if any(n.strip().lower() == dish.lower() for n in self.store.existing_names()):
            return f'"{dish}" is already in the sheet. See /queue.'
        r = self.store.add(dish, notes=notes.strip())
        return f"✅ Queued {r.label}. Queue size: {len(self.store.by_status('queued'))}."

    def cmd_queue(self, rest: str) -> str:
        app, now = self.app, self.app.now()
        today, later = [], []
        for r, dt in app.plan():
            line = f"• {r.label}: {self._when(dt)}"
            (today if dt and dt.date() == now.date() else later).append(line)
        drafts = self.store.by_status("drafted")
        queued = self.store.by_status("queued")
        failed = self.store.by_status("failed")
        out = ["📋 Queue"]
        out += ["\n✅ Approved, posting today:"] + (today or ["• nothing"])
        if later:
            out += ["\n➡️ Rolled over / later days:"] + later
        out += ["\n📝 Drafts waiting for you:"] + ([f"• {r.label}" for r in drafts] or ["• none"])
        out.append(f"\n🍲 Queued recipes ({len(queued)}):")
        out += [f"• {r.label}" for r in queued[:10]] or ["• none (I'll ask Gemini for ideas)"]
        if len(queued) > 10:
            out.append(f"…and {len(queued) - 10} more")
        if failed:
            out += ["\n❌ Failed:"] + [f"• {r.label}: {r.error[:80]}" for r in failed[:5]]
        return "\n".join(out)

    def cmd_next(self, rest: str) -> str:
        self.tg.send("⏳ Making a draft, give me a minute…")
        r = self.app.create_draft()
        return f"Draft {r.label} is above. Tap ✅ Approve when it looks good."

    def cmd_post(self, rest: str) -> str | None:
        parts = rest.split()
        if not parts:
            return "Usage: /post 12 (next free slot) or /post 12 now"
        r, err = self._recipe(parts[0])
        if not r:
            return err
        if len(parts) > 1 and parts[1].lower() == "now":
            return self.app.post_now(r)
        if r.ig_post_url or r.fb_post_url:  # half-posted: just retry the missing platform
            return self.app.post_now(r)
        if not (r.image_url and r.ig_caption):
            return f"{r.label} has no draft yet. Use /next to draft it first."
        if r.status in ("posting",):
            return f"{r.label} is being posted right now."
        self.store.update(r, status="approved", post_date="", error="")
        self.app.sync_schedule()
        return f"✅ {r.label} will post {self._when(self.app.slot_of(r))}."

    def _edit(self, rest: str, field: str, platform: str) -> str:
        m = re.match(r"^#?(\d+)\s+(.+)$", rest, re.S)
        if not m:
            return f"Usage: /edit{platform[:2].lower()} 12 your new caption text"
        r, err = self._recipe(m.group(1))
        if not r:
            return err
        if r.status in ("posted", "posting"):
            return f"{r.label} is already posted, so the caption can't change here."
        text = m.group(2).strip()
        if field == "ig_caption":
            problem = validate_ig_caption(text)
            if problem:
                return f"❌ {problem}"
        self.store.update(r, **{field: text})
        return f"✏️ {platform} caption for {r.label} updated ({len(text)} chars)."

    def cmd_editig(self, rest: str) -> str:
        return self._edit(rest, "ig_caption", "Instagram")

    def cmd_editfb(self, rest: str) -> str:
        return self._edit(rest, "fb_caption", "Facebook")

    def cmd_approve(self, rest: str) -> str:
        """/approve 12, or just "approve" for the latest draft."""
        if rest.strip():
            r, err = self._recipe(rest.split()[0])
            if not r:
                return err
        else:
            drafts = self.store.by_status("drafted")
            if not drafts:
                return "No drafts waiting. See /queue."
            r = drafts[-1]
        return self.app.approve(r)

    def cmd_images(self, rest: str) -> str:
        v = rest.strip().lower()
        if v not in ("ai", "own"):
            mode = "own (you send photos)" if self.app.own_images else "ai (Cloudflare FLUX)"
            return (f"🖼 Image source: {mode}.\n/images own: I write captions + a ChatGPT prompt and wait for your "
                    "photo.\n/images ai: I make an AI image for every draft.")
        self.store.set_config("image_source", v)
        if v == "own":
            return ("✅ Images: your own. Each draft comes with a ChatGPT prompt: make the image in ChatGPT, "
                    "save it, and send it to me with the recipe number as caption.")
        return "✅ Images: AI (Cloudflare FLUX) for every draft."

    def cmd_cancel(self, rest: str) -> str:
        """Take an approved post off the schedule but keep it as a draft."""
        r, err = self._recipe(rest)
        if not r:
            return err
        if r.status in ("posted", "posting"):
            return f"{r.label} is already published, so it can't be unscheduled."
        if r.status != "approved":
            return f"{r.label} isn't scheduled (it's {r.status}). Use /delete {r.id} to drop it."
        self.store.update(r, status="drafted", post_date="")
        self.app.sync_schedule()
        return (f"↩️ {r.label} is off the schedule and back to a draft. Approve it again anytime, "
                f"or /delete {r.id} to drop it.")

    def cmd_unschedule(self, rest: str) -> str:
        return self.cmd_cancel(rest)

    def cmd_delete(self, rest: str) -> str:
        r, err = self._recipe(rest)
        if not r:
            return err
        if r.status in ("posted", "posting"):
            return (f"{r.label} is already published. Delete it from the Instagram/Facebook app "
                    "(⋯ on the post → Delete).")
        self.store.update(r, status="skipped", post_date="")
        self.app.sync_schedule()
        return f"🗑 {r.label} removed. It won't be posted. (Set its status back to queued in the Sheet to undo.)"

    def cmd_skip(self, rest: str) -> str:
        r, err = self._recipe(rest)
        if not r:
            return err
        if r.status in ("posted", "posting"):
            return f"{r.label} is already posted."
        self.store.update(r, status="skipped", post_date="")
        self.app.sync_schedule()
        return f"⏭ Skipped {r.label}."

    def cmd_limit(self, rest: str) -> str:
        app, now = self.app, self.app.now()
        count = sch.rolling_count(app.scheduled_times(), now)
        manual = sch.rolling_count(app.manual_times(), now)
        extra = f" (+{manual} manual)" if manual else ""
        if not rest:
            return f"📊 Limit: {app.max_posts} scheduled posts/day. Last 24h: {count}{extra}."
        if not rest.isdigit() or not 1 <= int(rest) <= HARD_DAILY_CAP:
            return f"Give a number from 1 to {HARD_DAILY_CAP}, like /limit 3"
        self.store.set_config("max_posts_per_day", int(rest))
        app.sync_schedule()
        msg = f"✅ Limit set to {rest} scheduled posts/day. Last 24h: {count}{extra}."
        if int(rest) > len(app.slots):
            msg += (f"\nNote: you have {len(app.slots)} slot(s) a day, so add times with /slots "
                    f"to actually post {rest}/day.")
        return msg

    def cmd_slots(self, rest: str) -> str:
        app = self.app
        if not rest:
            return f"🕐 Slots (IST): {sch.format_slots(app.slots)}"
        try:
            slots = sch.parse_slots(rest)
        except ValueError as exc:
            return f"❌ {exc}"
        outside = [t.strftime("%H:%M") for t in slots if not RUN_START <= t <= RUN_END]
        if outside:
            return (f"❌ {', '.join(outside)} is outside 06:00-23:00 IST, when the bot runs. "
                    "Pick times in that range.")
        self.store.set_config("post_slots", sch.format_slots(slots))
        app.sync_schedule()
        return f"✅ Slots set to {sch.format_slots(slots)} IST. Next free slot: {self._when(app.next_free_slot())}."

    def cmd_pause(self, rest: str) -> str:
        self.store.set_config("paused", "true")
        return "⏸ Paused. No new drafts and no scheduled posts until /resume. (/post <id> now still works.)"

    def cmd_resume(self, rest: str) -> str:
        self.store.set_config("paused", "false")
        self.app.sync_schedule()
        return f"▶️ Resumed. Next free slot: {self._when(self.app.next_free_slot())}."

    def cmd_autoapprove(self, rest: str) -> str:
        v = rest.lower().strip()
        if v not in ("on", "off"):
            return f"Auto-approve is {'on' if self.app.auto_approve else 'off'}. Use /autoapprove on or off."
        self.store.set_config("auto_approve", "true" if v == "on" else "false")
        return ("✅ Auto-approve ON: new drafts are scheduled straight away (you still get a preview)."
                if v == "on" else "✅ Auto-approve OFF: I'll wait for your ✅ on each draft.")

    def cmd_status(self, rest: str) -> str:
        app, now = self.app, self.app.now()
        plan = app.plan()
        posted = sch.rolling_count(app.scheduled_times(), now)
        manual = sch.rolling_count(app.manual_times(), now)
        rolled = sum(1 for _, dt in plan if dt and dt.date() > now.date())
        next_post = next((dt for _, dt in plan if dt), None)
        return "\n".join([
            f"📊 Status ({now:%a %d %b, %H:%M} IST)",
            f"Scheduled posts in last 24h: {posted}/{app.max_posts} · manual extras: {manual} "
            f"(hard cap {HARD_DAILY_CAP} total)",
            f"Next scheduled post: {self._when(next_post) if next_post else 'nothing approved'}",
            f"Next free slot: {self._when(app.next_free_slot())}",
            f"Slots: {sch.format_slots(app.slots)} IST",
            f"Queue: {len(self.store.by_status('queued'))} queued · {len(self.store.by_status('drafted'))} "
            f"awaiting approval · {len(plan)} approved",
            f"Rolled over to later days: {rolled}",
            f"Free-tier usage today: {app.usage.summary()}",
            f"Paused: {'yes ⏸' if app.paused else 'no'} · Auto-approve: {'on' if app.auto_approve else 'off'}",
        ])

    # ---- your own photos ----------------------------------------------------
    @staticmethod
    def _photo_file_id(message: dict) -> str | None:
        if message.get("photo"):
            return message["photo"][-1]["file_id"]  # largest size
        doc = message.get("document") or {}
        if str(doc.get("mime_type", "")).startswith("image/"):
            return doc["file_id"]  # sent as a file: full quality
        return None

    def on_photo(self, message: dict) -> None:
        """Photo with caption "12" (use for recipe #12) or a dish name (new recipe)."""
        caption = (message.get("caption") or "").strip()
        caption = re.sub(r"^/(photo|add)(@\w+)?\s*", "", caption, flags=re.I).strip()
        if not caption:
            self.tg.send("📷 Nice photo! Send it again with a caption: the recipe number (like 12) to use it "
                         "for that draft, or a dish name (like Puttu and kadala) to make a new post with it.")
            return
        m = re.fullmatch(r"#?(\d+)", caption)
        if m:
            r, err = self._recipe(m.group(1))
            if not r:
                self.tg.send(err)
                return
        else:
            dish, _, notes = caption.partition("|")
            dish = dish.strip()
            r = next((x for x in self.store.recipes()
                      if x.recipe_name.strip().lower() == dish.lower() and x.status not in ("posted", "posting")),
                     None) or self.store.add(dish, notes=notes.strip())
        self.tg.send(f"📷 Using your photo for {r.label}…")
        photo = self.tg.download_file(self._photo_file_id(message))
        self.app.use_own_photo(r, photo)

    # ---- inline buttons -----------------------------------------------------
    def on_callback(self, cq: dict) -> None:
        action, _, raw_id = (cq.get("data") or "").partition(":")
        message_id = (cq.get("message") or {}).get("message_id")
        self.tg.answer_callback(cq.get("id", ""), "Got it ✔")
        r, err = self._recipe(raw_id)
        if not r:
            self.tg.send(err)
            return
        if r.status in ("posted", "posting", "skipped"):
            self.tg.remove_buttons(message_id)
            self.tg.send(f"{r.label} is already {r.status}.")
            return
        self.tg.remove_buttons(message_id)  # stale buttons can't be tapped twice
        if action == "approve":
            self.tg.send(self.app.approve(r))
        elif action == "newimg":
            self.tg.send(f"🖼 Making a new image for {r.label}…")
            self.app.regenerate_image(r)
        elif action == "newcap":
            self.tg.send(f"✍️ Rewriting captions for {r.label}…")
            self.app.regenerate_caption(r)
        elif action == "skip":
            self.store.update(r, status="skipped", post_date="")
            self.app.sync_schedule()
            self.tg.send(f"⏭ Skipped {r.label}.")
        else:
            self.tg.send("Unknown button.")
