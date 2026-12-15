"""Telegram commands, photos and inline-button callbacks (owner only; checked before we get here)."""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING

from . import guardrails as gr
from . import plan as pl
from . import scheduler as sch
from .config import MAX_DRAFTS_PER_COMMAND
from .models import Recipe, validate_ig_caption

if TYPE_CHECKING:
    from .main import App

log = logging.getLogger(__name__)

TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # Telegram Bot API: bots can download files up to 20 MB
REEL_MIN_S, REEL_MAX_S = 3, 90         # Facebook Reels API limits
PLAN_REEL_S = (15, 45)                 # the content plan's Reel length

HELP = """🍛 Kerala Recipes bot

/new: draft the next dish (/new 3 for three)
/add <dish> | <notes>: draft this dish now (notes optional)
/idea <dish> | <notes>: save a dish for a later /new

Each draft comes as 3 messages: Instagram caption, Facebook caption, image prompt.
Make the image (ChatGPT or your own photo), then send it as a reply to any of the 3 messages
(or with the number as caption, like 12). I post it to Instagram + Facebook, within the plan's limits:
max posts a day, a gap between posts and posting hours (Config tab). Otherwise I schedule it
for the next posting time and post it then.

/week: this week's plan (format and pillar per day) and what's done · /week next
/did <format> <dish>: log a post you made yourself today, like /did reel Mutta Roast
  (formats: reel, photo, recipe_card, text), so the week view and repeat check know about it.
🎬 Reels: send your vertical video (under 20 MB, 3-90 s; the plan says 20-30 s) with the dish name
  as caption, or as a reply to a draft. I write Reel captions, you tap 📤 Post now.
  /direct <caption> works with a video too.
/stats: this week and last week against the plan's targets, AI images vs own photos
/queue: drafts waiting for a photo, scheduled posts, saved ideas
/prompt <id>: send a draft's image prompt again
/post <id>: post now (if today has room) or retry a post that failed
/unschedule <id>: keep a scheduled post as a draft instead
The same dish isn't posted twice within 30 days. To post it anyway: /add! dish or /post! <id>
/editig <id> <text> · /editfb <id> <text>: replace a caption
/delete <id>: drop a draft (same as /skip)
/status: posts today and free-tier usage
/direct <caption>: send as a photo's caption and I post that photo with that caption
  (no Gemini, same caption on Instagram + Facebook). For a long caption, reply to a photo with /direct <caption>.
  Different captions: put IG: and FB: on their own lines after /direct.
/ig <caption> · /fb <caption>: same as /direct, but Instagram only or Facebook only
/test on|off: test mode, everything works but nothing is published

After each post, tap 🤖 AI image or 📷 My own photo so we can compare how each does."""

SPLIT_RE = re.compile(r"^[ \t]*(ig|insta|instagram|fb|facebook)[ \t]*:[ \t]*", re.I | re.M)


def split_direct_caption(text: str) -> tuple[str, str, str]:
    """/direct text -> (instagram, facebook, problem). Without IG:/FB: lines both get the same text.
    With them, each platform gets its own part:
        IG: the Instagram caption
        FB: the Facebook caption"""
    parts = SPLIT_RE.split(text)
    if len(parts) == 1:
        return text, text, ""
    if parts[0].strip():
        return "", "", "Start the caption with IG: or FB: when you use them (or leave both out for one caption)."
    found: dict[str, str] = {}
    for label, body in zip(parts[1::2], parts[2::2]):
        key = "ig" if label.lower().startswith("i") else "fb"
        if key in found:
            return "", "", f"{'IG' if key == 'ig' else 'FB'}: appears twice. Use it once."
        found[key] = body.strip()
    if set(found) != {"ig", "fb"} or not all(found.values()):
        return "", "", ("Give both captions, each on its own line:\nIG: your Instagram caption\n"
                         "FB: your Facebook caption\n(or leave both labels out to use one caption for both)")
    return found["ig"], found["fb"], ""


DIRECT_RE = re.compile(r"^/direct(!?)(?:@\w+)?(?:\s+(.*))?$", re.S | re.I)
ONLY_RE = re.compile(r"^/(ig|fb)(!?)(?:@\w+)?(?:\s+(.*))?$", re.S | re.I)  # /ig, /fb: one platform only

RETIRED = {
    "approve": "No approval step any more: send the photo as a reply to the draft and I post it.",
    "slots": "Posting times are in the Sheet's Config tab: post_times (like 11:00,19:30) and post_window.",
    "limit": "The daily limit is daily_post_limit in the Sheet's Config tab (1 or 2).",
    "pause": "Nothing runs on its own any more, so there's nothing to pause.",
    "resume": "Nothing runs on its own any more, so there's nothing to resume.",
    "autoapprove": "No approval step any more: send the photo and I post it.",
    "images": "Images now always come from you: copy the prompt into ChatGPT and send me the image.",
    "cancel": "Use /unschedule <id> to keep a scheduled post as a draft, or /delete <id> to drop it.",
}


class CommandRouter:
    def __init__(self, app: "App"):
        self.app = app
        self.force = False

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
        direct = DIRECT_RE.match((message.get("caption") or message.get("text") or "").strip())
        if direct:
            self.on_direct(message, (direct.group(2) or "").strip(), force=bool(direct.group(1)))
            return
        only = ONLY_RE.match((message.get("caption") or message.get("text") or "").strip())
        if only:
            self.on_direct(message, (only.group(3) or "").strip(), force=bool(only.group(2)),
                           only=only.group(1).lower())
            return
        if self._photo_file_id(message):
            self.on_photo(message)
            return
        if self._video(message):
            self.on_video(message)
            return
        text = (message.get("text") or "").strip()
        m = re.match(r"^/(\w+)(?:!)?(?:@\w+)?\s*(.*)$", text, re.S) or \
            re.match(r"^(new|next|skip|status|queue|help|post|delete|prompt)\b[\s:#]*(.*)$",
                     text, re.S | re.I)  # plain words
        if not m:
            self.tg.send("Send /help to see what I can do.")
            return
        cmd, rest = m.group(1).lower(), m.group(2).strip()
        self.force = text.startswith(f"/{m.group(1)}!")  # /add! and /post! skip the dish-repeat check
        if cmd in RETIRED:
            self.tg.send(RETIRED[cmd])
            return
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
            return None, "Give the recipe number, like /delete 12 (see /queue)."
        r = self.store.get(int(raw))
        return (r, "") if r else (None, f"No recipe #{raw}. See /queue.")

    @staticmethod
    def _dish(rest: str) -> tuple[str, str]:
        dish, _, notes = rest.partition("|")
        return dish.strip(), notes.strip()

    # ---- commands -----------------------------------------------------------
    def cmd_start(self, rest: str) -> str:
        return HELP

    def cmd_help(self, rest: str) -> str:
        return HELP

    def cmd_new(self, rest: str) -> str | None:
        n = int(rest) if rest.isdigit() else 1
        if not 1 <= n <= MAX_DRAFTS_PER_COMMAND:
            return f"Give a number from 1 to {MAX_DRAFTS_PER_COMMAND}, like /new 3"
        for _ in range(n):
            self.app.create_draft()
        return None

    def cmd_next(self, rest: str) -> str | None:
        return self.cmd_new(rest)

    def cmd_add(self, rest: str) -> str | None:
        dish, notes = self._dish(rest)
        if len(dish) < 2:
            return "Usage: /add Kappa biriyani | Kottayam style"
        if not self.force:
            other = self.app.recent_repeat(dish)
            if other and other.status in ("posted", "posting", "scheduled"):
                return self.app.repeat_message(f'"{dish}"', other, f"/add! {rest}")
        existing = next((r for r in self.store.recipes()
                         if r.recipe_name.strip().lower() == dish.lower()
                         and r.status not in ("posted", "posting", "skipped")), None)
        if existing and existing.status in ("drafted", "approved") and existing.ig_caption:
            self.app.send_draft(existing)
            return None
        recipe = existing or self.store.add(dish, notes=notes)
        self.app.create_draft(recipe)
        return None

    def cmd_idea(self, rest: str) -> str:
        dish, notes = self._dish(rest)
        if len(dish) < 2:
            return "Usage: /idea Kappa biriyani | Kottayam style"
        if any(n.strip().lower() == dish.lower() for n in self.store.existing_names()):
            return f'"{dish}" is already in the sheet. See /queue.'
        r = self.store.add(dish, notes=notes)
        return f"💡 Saved {r.label}. /new drafts it. Ideas saved: {len(self.store.by_status('queued'))}."

    def cmd_queue(self, rest: str) -> str:
        waiting = self.app.waiting_for_photo()
        queued = self.store.by_status("queued")
        out = ["📋 Queue", "\n📷 Drafts waiting for your photo:"]
        out += [f"• {r.label}" + (f" (last try failed: {r.error[:60]})" if r.status == "failed" else "")
                for r in waiting] or ["• none. Send /new"]
        scheduled = sorted(self.store.by_status("scheduled"), key=lambda r: r.scheduled_at)
        if scheduled:
            now = self.app.now()
            out.append("\n🗓 Scheduled:")
            out += [f"• {r.label}: {sch.human_dt(sch.parse_dt(r.scheduled_at), now)}" for r in scheduled]
        out.append(f"\n💡 Saved ideas ({len(queued)}):")
        out += [f"• {r.label}" for r in queued[:10]] or ["• none (I'll ask Gemini for ideas)"]
        if len(queued) > 10:
            out.append(f"…and {len(queued) - 10} more")
        return "\n".join(out)

    def cmd_prompt(self, rest: str) -> str | None:
        r, err = self._recipe(rest)
        if not r:
            return err
        self.app.remember_messages(r, [self.tg.send(self.app.image_prompt(r), plain=True)])
        return None

    def cmd_post(self, rest: str) -> str | None:
        parts = rest.split()
        if not parts:
            return "Usage: /post 12 (it needs your photo first)"
        r, err = self._recipe(parts[0])
        if not r:
            return err
        if r.status == "posting":
            return f"{r.label} is being posted right now."
        if (r.ig_post_url or not r.wants_ig) and (r.fb_post_url or not r.wants_fb):
            return f"{r.label} is already posted. Nothing to retry."
        if not r.image_url or not r.ig_caption:
            return f"{r.label} has no photo yet. Reply to its draft with your image and I'll post it."
        return self.app.post_now(r, force=self.force)

    def cmd_week(self, rest: str) -> str:
        return self.app.week_view(1 if rest.strip().lower() in ("next", "+1") else 0)

    def cmd_stats(self, rest: str) -> str:
        return self.app.stats_report()

    def cmd_did(self, rest: str) -> str:
        m = re.match(r"^(\w+)\s+(.+)$", rest.strip(), re.S)
        if not m or m.group(1).lower() not in pl.FORMATS:
            return "Usage: /did reel Mutta Roast (formats: " + ", ".join(pl.FORMATS) + ")"
        fmt, dish = m.group(1).lower(), m.group(2).strip()
        other = self.app.recent_repeat(dish)
        r = self.app.log_by_hand(fmt, dish)
        out = f"✅ Logged {r.label} as today's {pl.FORMATS[fmt]} (by hand)."
        if other:
            out += f"\n🔁 Heads-up: {other.label} was posted {other.post_date[:10]}, within the repeat window."
        return out + "\nSee the week: /week"

    def cmd_unschedule(self, rest: str) -> str:
        r, err = self._recipe(rest)
        if not r:
            return err
        if r.status != "scheduled":
            return f"{r.label} isn't scheduled (it's {r.status})."
        self.store.update(r, status="drafted", scheduled_at="")
        self.app.sync_next_due()
        return f"↩️ {r.label} is a draft again. /post {r.id} when you want it out."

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

    def cmd_delete(self, rest: str) -> str:
        r, err = self._recipe(rest)
        if not r:
            return err
        if r.status in ("posted", "posting"):
            return (f"{r.label} is already published. Delete it from the Instagram/Facebook app "
                    "(⋯ on the post → Delete).")
        was_scheduled = r.status == "scheduled"
        self.store.update(r, status="skipped", post_date="", scheduled_at="")
        if was_scheduled:
            self.app.sync_next_due()
        return f"🗑 {r.label} dropped. (Set its status back to queued in the Sheet to undo.)"

    def cmd_skip(self, rest: str) -> str:
        return self.cmd_delete(rest)

    def cmd_test(self, rest: str) -> str:
        v = rest.strip().lower()
        if v not in ("on", "off"):
            return (f"🧪 Test mode is {'ON' if self.app.test_mode else 'off'}. "
                    "/test on: drafts, photos and the Sheet work as normal, but nothing is published. /test off: back to real posts.")
        self.store.set_config("test_mode", "true" if v == "on" else "false")
        if v == "on":
            return ("🧪 Test mode ON. Try everything: /new, reply with an image… I'll say \"Would post\" instead of "
                    "posting. Send /test off when you're done.")
        return "✅ Test mode off. Images you send now are posted for real."

    def cmd_status(self, rest: str) -> str:
        app, now = self.app, self.app.now()
        posted = sch.rolling_count(app.posted_times(), now)
        lim = app.limits()
        today = gr.posts_on(app.posted_times(), now.date())
        nxt = app.next_due()
        lines = [
            f"📊 Status ({now:%a %d %b, %H:%M} IST)",
            f"Posts today: {today} of {lim.per_day} allowed · last 24h: {posted}",
            f"Posting hours {lim.window[0]:%H:%M}-{lim.window[1]:%H:%M}, times "
            f"{sch.format_slots(lim.times)}, at least {lim.min_gap.seconds // 3600} h apart, "
            f"no repeat dish within {lim.repeat_days} days",
            f"Next scheduled post: {sch.human_dt(nxt, now) if nxt else 'none'}",
            f"Drafts waiting for your photo: {len(app.waiting_for_photo())}",
            f"Saved ideas: {len(self.store.by_status('queued'))}",
            f"Free-tier usage today: {app.usage.summary()} · {app.tokens_today():,} tokens",
            f"Test mode: {'ON 🧪 (nothing is published)' if app.test_mode else 'off'}",
        ]
        if lim.problems:
            lines.append("⚠️ Config tab: " + "; ".join(lim.problems))
        return "\n".join(lines)

    # ---- your photos --------------------------------------------------------
    @staticmethod
    def _photo_file_id(message: dict) -> str | None:
        if message.get("photo"):
            return message["photo"][-1]["file_id"]  # largest size
        doc = message.get("document") or {}
        if str(doc.get("mime_type", "")).startswith("image/"):
            return doc["file_id"]  # sent as a file: full quality
        return None

    @staticmethod
    def _video(message: dict) -> dict | None:
        """{file_id, duration, size, width, height} for a video sent as video or as a file."""
        v = message.get("video")
        if not v:
            doc = message.get("document") or {}
            if not str(doc.get("mime_type", "")).startswith("video/"):
                return None
            v = doc
        return {"file_id": v["file_id"], "duration": v.get("duration"), "size": v.get("file_size") or 0,
                "width": v.get("width"), "height": v.get("height")}

    def _video_problem(self, v: dict) -> tuple[str | None, str]:
        """(blocking problem, warning)."""
        if v["size"] > TG_DOWNLOAD_LIMIT:
            return (f"🎬 This video is {v['size'] / 1024 / 1024:.0f} MB. Telegram only lets bots download up to "
                    "20 MB: export it at 720p (or send it as a normal video so Telegram compresses it) and "
                    "send it again."), ""
        d = v["duration"]
        if d is not None and not REEL_MIN_S <= d <= REEL_MAX_S:
            return f"🎬 This video is {d} s. Facebook Reels must be {REEL_MIN_S}-{REEL_MAX_S} s.", ""
        warn = []
        if d is not None and not PLAN_REEL_S[0] <= d <= PLAN_REEL_S[1]:
            warn.append(f"it's {d} s (the plan says 20-30 s while watch time is under 8 s)")
        if v["width"] and v["height"] and v["width"] >= v["height"]:
            warn.append("it isn't vertical (Reels should be 9:16)")
        return None, ("⚠️ Heads-up: " + " and ".join(warn) + ".") if warn else ""

    def on_video(self, message: dict) -> None:
        v = self._video(message)
        problem, warn = self._video_problem(v)
        if problem:
            self.tg.send(problem)
            return
        r, err = self._photo_target(message)
        if not r:
            self.tg.send(err.replace("📷", "🎬").replace("photo", "video"))
            return
        if warn:
            self.tg.send(warn)
        self.tg.send(f"🎬 Got it. Writing Reel captions for {r.label}…")
        self.app.video_for(r, v["file_id"])

    def _photo_target(self, message: dict) -> tuple[Recipe | None, str]:
        """Which recipe a photo is for: caption number or dish name, the draft message it replies to,
        or the only draft waiting for a photo."""
        caption = (message.get("caption") or "").strip()
        caption = re.sub(r"^/(photo|add|post)(@\w+)?\s*", "", caption, flags=re.I).strip()
        m = re.fullmatch(r"#?(\d+)", caption)
        if m:
            return self._recipe(m.group(1))
        if caption:
            force = caption.startswith("!")
            dish, notes = self._dish(caption.lstrip("! "))
            other = None if force else self.app.recent_repeat(dish)
            if other and other.status in ("posted", "posting", "scheduled"):
                return None, self.app.repeat_message(f'"{dish}"', other, f"the photo again with caption !{dish}")
            r = next((x for x in self.store.recipes()
                      if x.recipe_name.strip().lower() == dish.lower() and x.status not in ("posted", "posting")),
                     None)
            return (r or self.store.add(dish, notes=notes)), ""
        reply = message.get("reply_to_message") or {}
        if reply:
            r = self.app.recipe_for_message(reply.get("message_id"))
            if r:
                return r, ""
            m = re.search(r"#(\d+)", (reply.get("text") or "") + " " + (reply.get("caption") or ""))
            if m:
                return self._recipe(m.group(1))
        waiting = self.app.waiting_for_photo()
        if len(waiting) == 1:
            return waiting[0], ""
        if not waiting:
            return None, ("📷 No draft is waiting for a photo. Send /new for a draft, or send the photo again "
                          "with a dish name as caption (like Puttu and kadala).")
        return None, ("📷 Which draft is this for? Send it again as a reply to the draft, or with its number "
                      "as caption: " + ", ".join(r.label for r in waiting[:8]))

    def on_photo(self, message: dict) -> None:
        r, err = self._photo_target(message)
        if not r:
            self.tg.send(err)
            return
        if r.status in ("posted", "posting") or r.ig_post_url or r.fb_post_url:
            self.tg.send(f"{r.label} is already posted, so I didn't use this photo.")
            return
        self.tg.send(f"📷 Got it. {'Working on' if r.ig_caption else 'Writing captions for'} {r.label}…")
        photo = self.tg.download_file(self._photo_file_id(message))
        self.app.photo_and_post(r, photo)

    # ---- /direct: your photo + your caption, posted as is --------------------
    def on_direct(self, message: dict, caption: str, force: bool = False, only: str = "") -> None:
        """Photo with caption "/direct <text>", or "/direct <text>" as a reply to a photo.
        /ig and /fb (only="ig"/"fb") do the same for one platform."""
        cmd = f"/{only}" if only else "/direct"
        file_id = self._photo_file_id(message) or self._photo_file_id(message.get("reply_to_message") or {})
        video = self._video(message) or self._video(message.get("reply_to_message") or {})
        if not file_id and video:
            problem, warn = self._video_problem(video)
            if problem:
                self.tg.send(problem)
                return
        if not file_id and not video:
            self.tg.send(f"📷 {cmd} needs a photo: send the photo with the caption {cmd} your caption, "
                         f"or reply to a photo with {cmd} your caption.")
            return
        if not caption:
            self.tg.send(f"✍️ Add the caption after {cmd}, like: {cmd} Sunday puttu and kadala 🥥 #keralafood")
            return
        if only:  # /ig or /fb: one caption, one platform
            fb_caption = caption
        else:
            caption, fb_caption, problem = split_direct_caption(caption)
            if problem:
                self.tg.send(f"❌ Not posted. {problem}")
                return
        problem = validate_ig_caption(caption) if only != "fb" else None
        if problem:
            self.tg.send(f"❌ Not posted. {'Instagram caption: ' if fb_caption != caption else ''}{problem}")
            return
        if not force:
            first = caption.strip().splitlines()[0]
            cutoff = self.app.now() - timedelta(days=self.app.limits().repeat_days)
            for r in self.store.recipes():
                when = sch.parse_dt(r.post_date)
                if r.status in ("posted", "posting") and when and when >= cutoff and r.notes != "direct post" \
                        and gr.mentions_dish(first, r.recipe_name):
                    self.tg.send(self.app.repeat_message("This caption", r, f"it again with {cmd}! instead of {cmd}"))
                    return
            if max(pl.malayalam_share(caption), pl.malayalam_share(fb_caption)) > 0.3:
                self.tg.send("🔤 The plan says English captions only, and this one is mostly Malayalam, "
                             f"so I didn't post it. To post it anyway: {cmd}! instead of {cmd}")
                return
        if not file_id:
            self.tg.send(f"📤 Got it: your Reel with your caption{self._only_text(only)}…")
            self.app.direct_video(video["file_id"], caption, fb_caption, only=only)
            return
        self.tg.send(f"📤 Got it: your photo with your caption{self._only_text(only)}…")
        self.app.direct_post(self.tg.download_file(file_id), caption, fb_caption, only=only)

    @staticmethod
    def _only_text(only: str) -> str:
        return {"ig": ", Instagram only", "fb": ", Facebook only"}.get(only, "")

    # ---- inline buttons -----------------------------------------------------
    def on_callback(self, cq: dict) -> None:
        action, _, raw_id = (cq.get("data") or "").partition(":")
        message_id = (cq.get("message") or {}).get("message_id")
        self.tg.answer_callback(cq.get("id", ""), "Got it ✔")
        r, err = self._recipe(raw_id)
        if not r:
            self.tg.send(err)
            return
        if action in ("src_ai", "src_own"):  # tag a post: AI image or your own photo
            self.tg.remove_buttons(message_id)
            self.tg.send(self.app.tag_source(r, action[4:]))
            return
        self.tg.remove_buttons(message_id)  # stale buttons can't be tapped twice
        if r.status in ("posted", "posting", "skipped"):
            self.tg.send(f"{r.label} is already {r.status}.")
            return
        if action == "newcap":
            self.tg.send(f"✍️ Rewriting captions for {r.label}…")
            self.app.regenerate_caption(r)
        elif action == "skip":
            self.store.update(r, status="skipped", post_date="")
            self.tg.send(f"⏭ Skipped {r.label}.")
        elif action == "post":
            reply = self.app.post_now(r)
            if reply:
                self.tg.send(reply)
        else:  # buttons on drafts from the old version (approve / new image)
            self.tg.send(f"That button is from the old version. Reply to the draft of {r.label} with your photo "
                         f"and I'll post it, or /prompt {r.id} for the image prompt.")
