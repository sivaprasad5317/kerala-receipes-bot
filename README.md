# 🍛 Kerala Recipes Poster

**100% free** posting for your Kerala recipes page on Instagram + Facebook, controlled from your phone
through a Telegram bot. You make the photo in ChatGPT, the bot does everything else.

- **Page:** [PAGE NAME] · **Instagram:** [@handle]
- **How it works:**
  1. You send `/new` (or `/add Puttu and kadala`). Gemini writes the Instagram and Facebook captions and an
     image prompt. You get them as 3 messages; the last one is just the prompt, ready to copy.
  2. You paste the prompt into ChatGPT and send the image back to the bot as a reply to the draft.
  3. The bot posts it to Instagram + Facebook and replies with the links, within the content plan's
     limits (1 post a day by default, posting hours, no dish twice within 30 days). A photo that doesn't
     fit is scheduled for the next posting time instead.
- **Drafts and posts start from your messages.** The only timer is the Worker's 15-minute check for
  scheduled posts (setup step 9G). Each message starts a run on
  GitHub through a small free Cloudflare Worker (setup step 9), and the reply comes in about a minute.
- **Your data:** everything lives in one Google Sheet, which you can edit in the Google Sheets phone app.

---

## ⚠️ The zero-cost rules (read this first)

This project only uses free tiers that need **no credit card and no billing account**. Keep it that way:

1. **Never link a billing account to your Google Cloud project**, and never click "Upgrade", "Set up billing"
   or "Activate full account" in Google Cloud or Google AI Studio. Without billing, Google simply returns
   an error when a quota is used up; it can't charge you.
2. **Never upgrade Cloudflare to Workers Paid** or add a payment method there. On the free plan the Worker
   and KV just stop for the day if a free limit is ever reached.
3. **Keep the GitHub repo public.** Public repos get unlimited free Actions minutes. (Private repos have a
   monthly cap.)
4. Meta (Facebook/Instagram) and Telegram APIs are free. Never "boost" a post from the API app.
5. **Images:** the bot never calls a paid image API. OpenAI's image API and Google's Gemini image API
   both need billing, so images come from the ChatGPT (or Gemini) app, made by you.

The bot also enforces **safe daily limits below the free quotas** and messages you on Telegram when it
stops for the day, instead of failing silently.

**Public repo means:** your code, the photos in `images/` and the Actions logs are public. Your Sheet and
all keys stay private (keys live in GitHub Secrets, which are never shown in logs).

---

## 📊 Free limits

| Service | Free quota | Bot's safe limit | Resets |
|---|---|---|---|
| Cloudflare Workers (instant replies) | 100,000 requests/day | One per Telegram message/tap | Daily |
| Cloudflare Workers KV (inbox) | ~1,000 writes, 1,000 deletes, 1,000 lists, 100,000 reads per day | ~1 write + 1 delete + a few lists per message | 00:00 UTC |
| GitHub Actions (public repo) | Unlimited minutes on standard runners | One short run per message you send | – |
| Gemini API free tier | Depends on the model. Reported figures range from ~20 requests/day (Flash) to several hundred (Flash-Lite). Check your project's limits in AI Studio. | **15 calls/day** (each retry counts) | Midnight Pacific = **13:30 IST** (12:30 during US summer time) |
| Google Sheets API | 300 requests/min per project, 60/min per user | A few dozen per run | Every minute |
| Instagram Content Publishing | 50 API posts per 24h | Hard cap 25 posts/day; skips IG if usage ≥ 45 | Rolling 24h |
| Telegram Bot API | Free | – | – |
| GitHub repo size | ~1 GB recommended | Photos are ~300–500 KB each (4/day ≈ 600 MB/year) | – |

Each draft is **1 Gemini call** of roughly 1,200–1,500 tokens, also when Gemini picks the dish. "Thinking" is
switched off (captions don't need it), answers are capped at 2,048 tokens, and `/status` shows today's
token count. Retries (rare) and ✍️ New caption cost one more call each. You can lower the safe limit any time with
the `GEMINI_DAILY_LIMIT` secret, or the `gemini_calls_daily_limit` key in the Config tab. They can only go *lower* than the
secret, never higher.

> I couldn't load Google's or Meta's official docs pages while building this, so the defaults are deliberately
> conservative: `GEMINI_MODEL=gemini-flash-lite-latest` (Google's always-current Flash-Lite alias) and
> `GRAPH_API_VERSION=v25.0` (confirmed by Meta; supported until 2028). Check AI Studio → *Rate limits* for
> your project, and Meta's Graph API changelog for a newer stable version (one report mentions v27.0).
> Change either one by adding a GitHub Secret with that name. No code change is needed.

---

## 📱 Phone commands cheat sheet

Only your own Telegram chat (`TELEGRAM_CHAT_ID`) is obeyed. Everyone else is silently ignored.

| Command | What it does |
|---|---|
| `/new` · `/new 3` | Draft the next dish from your saved ideas (or Gemini picks one). Up to 5 at once |
| `/add Kappa biriyani \| Kottayam style` | Draft this dish now (the part after `\|` is optional notes) |
| `/idea Avial` | Save a dish for a later `/new` (or type it into the Sheet) |
| 📷 image as a **reply** to a draft | Posts it to Instagram + Facebook with that draft's captions, or schedules it if today's limit is used or it's outside posting hours |
| 📷 image with caption `12` | Same, for draft #12 |
| 📷 image with no caption | Same, when only one draft is waiting for a photo (otherwise I ask which) |
| 📷 image with caption `Pazham pori` | New dish from your photo: I write captions and show them with a 📤 Post now button |
| `/queue` | Drafts waiting for your photo, saved ideas |
| `/prompt 12` | Send #12's image prompt again |
| `/post 12` | Post now (ignores posting hours, never the daily limit), or retry a post that failed (only the missing platform is posted) |
| `/post! 12` · `/add! Avial` | Same as `/post` / `/add`, but skip the 30-day dish repeat check |
| `/unschedule 12` | Keep a scheduled post as a draft instead |
| `/week` · `/week next` | The weekly plan (format + pillar per day) with what's posted ✅, scheduled 🗓, drafted 📝 or missing ❌ |
| `/stats` | This week and last week against the 30-day plan's targets (avg Facebook views per post, interactions per 100 views), Instagram views and saves + shares, and 🤖 AI images vs 📷 own photos over the last 30 days |
| 🎬 video with caption `Mutta Roast` (or as a reply to a draft) | Gemini writes Reel captions, you tap 📤 Post now, and it goes out as a Facebook Reel and an Instagram Reel (same daily limit, posting hours and repeat check). `/direct your caption…` works with a video too |
| `/did reel Mutta Roast` | Log a post you made yourself in the apps today (formats `reel`, `photo`, `recipe_card`, `text`), so the week view and the 30-day repeat check know about it |
| 🤖 AI image · 📷 My own photo | Buttons under every "Posted" message: tag the image so results can be compared later |
| `/editig 12 new caption…` | Replace the Instagram caption before you send the photo (max 2,200 chars, 5 hashtags) |
| `/editfb 12 new caption…` | Replace the Facebook caption |
| `/delete 12` | Drop a draft (same as `/skip 12`). Published posts are deleted in the IG/FB app |
| `/status` | Posts today against the limit, next scheduled post, drafts waiting, free-tier usage |
| 📷 photo with caption `/direct your caption…` | Posts that photo with exactly your caption on Instagram + Facebook (same limits; `/direct!` skips the repeat check). No Gemini, no draft. Instagram rules still checked (max 5 hashtags, 2,200 chars) |
| 📷 photo with caption `/direct` then `IG: …` and `FB: …` lines | Different captions: Instagram gets the `IG:` part, Facebook the `FB:` part. Leave the labels out and both get the same caption, as before |
| 📷 photo (or video) with caption `/ig your caption…` | Instagram only, right away. Same as `/direct` otherwise (works as a reply too, `/test` applies) |
| 📷 photo (or video) with caption `/fb your caption…` | Facebook only, right away (no 5-hashtag limit) |
| `/direct your caption…` as a **reply** to a photo | Same, for captions longer than Telegram's 1,024-character photo caption limit |
| `/test on` · `/test off` | Test mode: everything works (drafts, your photo, the Sheet) but nothing is published; you get "Would post…" instead |
| `/help` | The list |

**Draft buttons:** ✍️ New caption · ⏭ Skip.

**A draft is 3 messages:** 📸 the Instagram caption, 📘 the Facebook caption, and the image prompt on its
own (nothing else in it, so you can long-press → Copy → paste into ChatGPT). Reply to any of the three with
your image. Tip: send the image as a **file** (📎 → File) for full quality. The bot fixes the rotation,
fits it to Instagram's 4:5 (1080×1350) and adds your watermark.

**Weekly plan:** `/new` writes the draft for the next open day of the plan that isn't a Reel day, in that
day's format, and Gemini picks a dish for that day's pillar. The default plan (Config key `weekly_plan`):
Mon Reel/Breakfast, Tue Photo + question/Food culture, Wed Reel/Kerala food abroad, Thu Recipe card/Festival
special, Fri Reel/Tea-time snack, Sat Story post/Community, Sun Reel/One-dish classic. Each Facebook
caption follows its format: a question for photo days, ingredients and steps for recipe cards, a memory
and a question for story posts. Captions never reuse the opening line of the last 15 posts, never use stock
lines ("There is something very comforting…", "let me know in the comments"), and must be mostly English
(`/direct!` overrides that for your own caption).

**Reels:** send the video as a normal Telegram video (Telegram compresses it) or as a file, under
**20 MB** (the most a Telegram bot may download) and **3-90 seconds** (Facebook's Reels limit). The plan
says 20-30 seconds, vertical 9:16; the bot warns about anything else. The video is never stored on GitHub:
at posting time the bot downloads it from Telegram and uploads it straight to Facebook (`/video_reels`) and
Instagram (resumable upload, shared to the feed). `/stats` shows Facebook Reels' average watch time against
the plan's target (6 s, 7 s, then 8 s) and follows per 1,000 plays. AI/own buttons aren't shown for
Reels (they're your own videos).

**Captions:** written in plain, warm English and kept within Instagram's rules: a hook under ~110
characters (Instagram cuts the caption at about 125 with "… more"), 2–4 short lines, a call to action,
at most **5 hashtags** (Instagram's limit since December 2025), no links. Facebook gets the caption for that
day's format (see Weekly plan above) and at most 2 hashtags.

---

## 🛠 Setup (step by step)

You need about an hour once. Most steps work on a phone. For Meta (step 5), a laptop is easier, or use
your phone browser's **"Desktop site"** option.

### 1. Cloudflare account (free, no card)
1. Sign up at **dash.cloudflare.com** (free plan, no payment method).
2. **Account ID:** in the dashboard go to **Workers & Pages**. The Account ID is in the right sidebar. You
   can also copy it from the URL (`dash.cloudflare.com/<ACCOUNT_ID>/...`). You'll use it in step 9.
3. ❌ Don't add a payment method or upgrade to Workers Paid.

### 2. Gemini API key (AI Studio, no billing)
1. Open **aistudio.google.com** and sign in.
2. **Get API key → Create API key** (let it create a new project).
3. ❌ Never click "Set up billing" / "Upgrade". Free-tier keys just get "quota exceeded" errors, never bills.
4. Optional: in AI Studio check the free-tier models and limits for your project. If you prefer another
   free model, put its exact id in the `GEMINI_MODEL` secret.
5. Note: on the free tier Google may use prompts to improve its products. Here that's just recipe names.

### 3. Google Sheet + service account (no billing)
1. **Make the Sheet:** create an empty Google Sheet (any name). Copy its ID from the URL:
   `docs.google.com/spreadsheets/d/`**`THIS_LONG_PART`**`/edit`. The bot creates the **Recipes** and
   **Config** tabs itself on the first run.
2. **Google Cloud project:** go to **console.cloud.google.com** → project picker → **New project**
   (e.g. `kerala-bot`). If it asks for billing, **say no / close it**: the Sheets API doesn't need billing.
3. **Enable the API:** **APIs & Services → Library** → search **Google Sheets API** → **Enable**.
4. **Service account:** **IAM & Admin → Service Accounts → Create service account** (name: `sheets-bot`,
   skip the optional role steps) → open it → **Keys → Add key → Create new key → JSON**. A `.json` file
   downloads.
5. **Share the Sheet** with the service account's email (the `client_email` in the JSON, like
   `sheets-bot@kerala-bot.iam.gserviceaccount.com`) as **Editor**.
6. Keep the JSON file safe. You'll paste its whole content into a GitHub Secret. Never commit it.

### 4. Telegram bot + your chat id
1. In Telegram open **@BotFather** → `/newbot` → pick a name and username → copy the **token**.
2. Open your new bot and send it any message (e.g. "hi").
3. In a browser open `https://api.telegram.org/bot<TOKEN>/getUpdates` (put your token in). Find
   `"chat":{"id":123456789` → that number is your **TELEGRAM_CHAT_ID**.
4. Don't set a webhook by hand: the Worker in step 9 connects it for you.

### 5. Meta: Instagram + Facebook Page + token
1. **Instagram professional account:** Instagram app → Settings → *Account type and tools* →
   **Switch to professional account** (Creator or Business).
2. **Link it to your Facebook Page:** in the Facebook app/site, go to your Page → **Settings → Linked accounts →
   Instagram → Connect** (or from Instagram: Edit profile → Page).
3. **Create a Meta app:** **developers.facebook.com → My Apps → Create app**. Pick the option for managing
   Pages / "Other" → **Business** type. Leave the app in **Development mode**: as the app's admin you can
   use it on your own Page without App Review.
4. **Get a user token:** open **Graph API Explorer** (Tools menu) → choose your app → **User Token** → add
   permissions: `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`, `instagram_basic`,
   `instagram_content_publish`, and for `/stats`: `read_insights`, `instagram_manage_insights`
   (add `business_management` too if your Page is in a Business portfolio) →
   **Generate Access Token** → approve for your Page and Instagram account.
5. **Make it long-lived:** open **Access Token Debugger** (Tools menu) → paste the token → **Debug** →
   **Extend Access Token** → copy the new long-lived user token.
6. **Get the Page token + PAGE_ID:** in Graph API Explorer paste the long-lived user token and run
   `GET me/accounts`. Copy your Page's `access_token` (this is **META_PAGE_ACCESS_TOKEN**) and `id`
   (**PAGE_ID**). Check it in the Access Token Debugger: it should say **Expires: Never**.
7. **IG_USER_ID:** run `GET <PAGE_ID>?fields=instagram_business_account` → the `id` inside is your
   **IG_USER_ID** (a number starting with `1784…`).

### 6. GitHub: repo + secrets
1. Create a **public** repository (e.g. `kerala-recipes-bot`) and upload this project's files
   (`git push`, or **Add file → Upload files** on github.com).
2. **Settings → Secrets and variables → Actions → New repository secret**, add each:

| Secret | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | from BotFather |
| `TELEGRAM_CHAT_ID` | your chat id |
| `GEMINI_API_KEY` | from AI Studio |
| `GEMINI_MODEL` | optional, default `gemini-flash-lite-latest` |
| `CF_ACCOUNT_ID` | Cloudflare account id |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | the **entire** content of the JSON key file |
| `SHEET_ID` | the Sheet id |
| `META_PAGE_ACCESS_TOKEN` | long-lived Page token |
| `PAGE_ID` | Facebook Page id |
| `IG_USER_ID` | Instagram user id |
| `GRAPH_API_VERSION` | optional, default `v25.0` |
| `PAGE_NAME` | e.g. your page name |
| `IG_HANDLE` | e.g. `@yourhandle` (used for the watermark + CTA) |
| `WATERMARK` | optional, `true` (default) or `false` |

`GITHUB_TOKEN` is provided automatically: don't add it. The workflow already has `contents: write` so it
can commit your photos. If commits fail with 403, go to **Settings → Actions → General → Workflow permissions**
and pick **Read and write permissions**.

### 7. Dry run (nothing is published)
1. **Actions** tab → **Kerala recipes bot** → **Run workflow** → tick **Dry run** → Run.
2. A dry run does **everything except publishing to Facebook/Instagram**: it reads your Telegram messages,
   writes drafts to the Sheet and sends them to you marked **[DRY RUN]**. A photo you sent is saved, and
   you get "Would post …" instead of a real post.

Want to rehearse with zero API calls? On a computer:
```bash
pip install -r requirements-dev.txt
python scripts/dry_run_mocked.py   # every API mocked: /add → draft → reply with photo → posted
pytest                             # all HTTP mocked
node --test worker/worker.test.mjs   # Worker tests
```

### 7b. Test from your phone (nothing is published)
1. Send `/test on`. Every reply is now marked **[TEST]** (the image prompt stays clean, for copying).
2. Send `/new`, copy the prompt into ChatGPT, reply to the draft with the image. Instead of posting, you get
   "Would post #N…". The draft, the photo and the Sheet row are real.
3. Send `/test off`. To publish a draft you tested, send `/post <number>`.

### 8. Go live
Do step 9 first: without it the bot only runs when you press **Run workflow** on GitHub.
1. Send `/status` to your bot. A reply in about a minute means everything is connected.
2. Send `/new`, copy the prompt into ChatGPT, and reply to the draft with the image. It's posted and you
   get the Instagram + Facebook links.

### 9. Instant replies from Telegram (required, free, ~15 minutes once)

There's no timer, so this is what starts the bot: every message, photo or button tap starts it right away,
day or night, and buttons show "⏳ Got it" instantly. You never need to open GitHub.

How it works: a tiny free Cloudflare Worker (`worker/worker.js`) receives your Telegram messages, keeps
them in a free Workers KV "inbox", and starts the GitHub run. Same Cloudflare account, no card.

**A. GitHub token for the Worker**
1. github.com → your photo → **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate new token**.
2. Name: `telegram-worker`. Expiration: the longest offered (set a calendar reminder to renew it).
3. **Repository access: Only select repositories** → `kerala-receipes-bot`.
4. **Permissions → Repository permissions → Actions: Read and write**. Nothing else.
5. Generate and copy the token.

**B. The KV inbox**
1. dash.cloudflare.com → **Storage & Databases → Workers KV → Create** → name `recipes-inbox`.
2. Copy its **ID** (the namespace ID).

**C. Cloudflare token for the bot to read the inbox**
1. Cloudflare → your profile → **API Tokens → Create Token → Create Custom Token**.
2. Permissions: **Account → Workers KV Storage → Edit**. Account resources: your account. Create, copy.

**D. Add 2 GitHub Secrets** (repo → Settings → Secrets and variables → Actions):
`CF_KV_NAMESPACE_ID` = the ID from B, `CF_KV_API_TOKEN` = the token from C.

**E. Create the Worker**
1. Cloudflare → **Workers & Pages → Create → Create Worker** (Hello World) → name `recipes-doorbell` →
   **Deploy**.
2. **Edit code** → delete everything → paste the whole of
   [`worker/worker.js`](worker/worker.js) (on GitHub open the file → **Raw** → select all → copy) → **Deploy**.
3. Worker → **Settings → Bindings → Add → KV namespace**: variable name `INBOX`, namespace `recipes-inbox`.
4. Worker → **Settings → Variables and Secrets → Add**:

| Name | Type | Value |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Secret | from BotFather |
| `TELEGRAM_CHAT_ID` | Text | your chat id |
| `WEBHOOK_SECRET` | Secret | make one up: 20+ letters/numbers, `_` and `-` allowed (e.g. `kerala_7Fq2mZ9xL4pW8`) |
| `GITHUB_TOKEN` | Secret | the token from A |
| `GITHUB_REPO` | Text | `sivaprasad5317/kerala-receipes-bot` |

   Then **Deploy** again.

**F. Connect Telegram**: in your phone browser open
`https://recipes-doorbell.<your-subdomain>.workers.dev/setup?key=<your WEBHOOK_SECRET>`.
You should see **✅ Connected!** and a list of green ticks. Send `/status` to the bot: the reply comes in about a minute.

**Something not working?** Open `https://recipes-doorbell.<your-subdomain>.workers.dev/check?key=<your WEBHOOK_SECRET>`.
It tests every setting (bot token, chat id, Telegram connection, INBOX binding, GitHub token and repo name)
and shows ✅ or ❌ with the fix next to each one. If the Worker can't start a GitHub run, it also tells you
in Telegram why.

If the Worker can't start a run (for example the GitHub token expired), it tells you in Telegram and
nothing is lost: your messages wait in the inbox for 2 days. Fix it, then send any message, or press
**Run workflow** on GitHub. `/teardown` instead of `/setup` disconnects the Worker.

**G. Scheduled posts (Cron Trigger, free)**: Worker → **Settings → Triggers → Cron Triggers → Add** →
`*/15 * * * *` (every 15 minutes) → **Add**. Each check reads one KV key, and only starts a GitHub run when a
scheduled post is due. Without it, a scheduled post goes out with the first message you send after its time.
(Paste the latest `worker/worker.js` first: the cron needs its `scheduled` handler.)

---

## 🚀 Posting, retries and deleting

- **Posting follows the content plan:** when your image arrives it's posted right away if all of these hold,
  otherwise it's scheduled for the next free posting time and you get a 🗓 message:
  - fewer than `daily_post_limit` posts today (IST). Default **1**, at most 2 (the plan's ceiling);
  - at least `min_gap_hours` (default **4**) since the last post;
  - inside `post_window` (default **09:00-22:00** IST). `/post <id>` and 📤 Post now skip this one only.
  Scheduled posts use `post_times` (default **11:00,19:30** IST, the plan's morning vs evening test).
  A scheduled post that is more than 3 hours late (Worker down) moves to the next time instead of
  going out at night. All five values are in the Sheet's **Config** tab; `/status` flags a bad value.
- **`/direct`, `/ig` and `/fb` skip these limits:** you choose those posts by hand, so they go out right
  away whatever the daily limit, gap or posting hours say. Only the 25-a-day safety cap applies. They still
  count as posts, so a planned post after them still waits for its turn.
- **No repeats:** the same dish isn't posted again within `repeat_days` (default **30**). The check knows
  common spellings (biryani/biriyani, kozhi/chicken). `/add!`, `/post!`, `/direct!` or a photo caption
  starting with `!` skip it when it really is a different dish.
- **Safety cap:** at most **25 posts in 24h** (Instagram's API limit is 50). Before every Instagram publish
  the bot also checks `content_publishing_limit` and skips IG (still posting FB) if usage is near the quota.
- **Never double-posts:** each platform's link is saved as soon as it's live. Retries only do the missing
  platform, and before posting the bot also checks your recent posts for the same caption. A photo sent for
  an already-posted dish is ignored.
- **One platform fails?** The other still posts, you get the error on Telegram, and `/post <id>` retries
  only the missing one. If both fail, fix the problem and send `/post <id>` or the photo again.
- **Drop a draft:** `/delete 12`. Undo by setting its status back to `queued` in the Sheet.
- **Already published?** Delete it in the Instagram / Facebook app (⋯ on the post → Delete). The bot
  can't remove published posts.

## 🗂 The Google Sheet

**Recipes** tab: `id, recipe_name, malayalam_name, notes, post_date, status, ig_caption, fb_caption,
image_url, ig_post_url, fb_post_url, error, updated_at, image_prompt, scheduled_at, media_source, format, pillar, planned_for`
(`media_source` is `ai` or `own`, from the buttons under each "Posted" message.) Plus `format`, `pillar`
and `planned_for` (the plan day a draft was written for). Rows logged with `/did` have notes `by hand`.
Reels: `media_type` (`reel`), `video_file_id`, `fb_avg_watch_s`, `fb_follows`.
Results: `fb_post_id`, `ig_media_id`, then `fb_views, fb_reactions, fb_comments, fb_shares, ig_views, ig_reach,
ig_interactions, ig_saves, ig_shares, stats_at`. Posts from the last 10 days are re-read at most every
12 hours (on any run) and every time you send `/stats`. Facebook views use `post_media_view` (Meta retired
`post_impressions` in Nov 2025). Posts made before this version have no saved ids, so they aren't measured.

- **Add a recipe from the Sheets app:** type a `recipe_name` (and optionally `malayalam_name`, `notes`)
  on a new row. Leave `id` and `status` blank and the bot fills them in (`queued`).
- `status` is one of `queued` (saved idea) `/ drafted` (waiting for your photo) `/ posted / skipped / failed`
  (plus a short-lived `posting` while it publishes; `approved` rows from the old
  version still take a photo). You can change it by hand. For example, set a skipped row back to `queued`.
- You can edit captions directly in the Sheet before you send the photo.
- `image_prompt` is the dish description used in the prompt you copy into ChatGPT.
- `platforms` is `ig` or `fb` for `/ig` and `/fb` posts (one platform only); empty means both.

**Config** tab (key / value), all editable from your phone:

| Key | Meaning |
|---|---|
| `telegram_update_offset`, `draft_messages` | bot bookkeeping, don't edit |
| `post_log` | times of recent posts (for the 25/day safety cap), don't edit |
| `gemini_calls`, `gemini_day` | today's free-tier usage counter |
| `gemini_tokens`, `gemini_tokens_day` | Gemini tokens used today (shown in `/status`) |
| `alerts_sent` | stops the same alert repeating, don't edit |
| `daily_post_limit` | posts per IST day, 1 (default) or 2 |
| `min_gap_hours` | hours between two posts (default 4) |
| `post_window` | when posts may go out on their own, like `09:00-22:00` (IST) |
| `post_times` | when held posts are scheduled, like `11:00,19:30` (IST) |
| `repeat_days` | no dish twice within this many days (default 30; 0 turns the check off) |
| `weekly_plan` | `Mon=reel/Breakfast, Tue=photo/Food culture, …`: format (`reel`, `photo`, `recipe_card`, `text`) and pillar per day |
| `next_due_synced` | next scheduled post as told to the Worker, don't edit |

Keys from the old scheduled version (`post_slots`, `max_posts_per_day`, `paused`, `auto_approve`,
`image_source`, `images`, `images_day`) are no longer used. You can delete those rows.

---

## 🔗 Optional: Life OS link

After each post, the bot can tell Life OS (your planner) what went out, so that day's slot fills itself and the week's post count is right. Facebook posts go to the **Kerala Recipes** brand and Instagram posts to **Dude With Fork**. They are kept separate.

- It only sends. Life OS never calls the bot, and the bot never reads anything back.
- If Life OS is down or the secret is wrong, the post still goes out. The run log notes the failure, and nothing is retried.
- It is off until you add both secrets:
  1. In Life OS, make a secret (`openssl rand -base64 36`) and set it as the Worker secret `CONTENT_HOOK_SECRET`.
  2. Here, add these repository Secrets: `LIFEOS_HOOK_URL` = `https://<your Life OS address>/hook/publish` and `LIFEOS_HOOK_SECRET` = the same secret.
- Dry runs and `/test on` send nothing.

## 🧯 Troubleshooting

| Problem | Fix |
|---|---|
| Bot doesn't reply / buttons do nothing | Check the Actions tab for a run started a few seconds after your message. If there's none, open the Worker's `/check` link (below). Also check `TELEGRAM_CHAT_ID`. |
| `getUpdates: Conflict … webhook is active` | The Worker is connected but the bot doesn't know: add the `CF_KV_NAMESPACE_ID` and `CF_KV_API_TOKEN` GitHub Secrets. |
| "Could not read the Telegram inbox … Authentication error" | The `CF_KV_API_TOKEN` secret is missing or its token lacks **Workers KV Storage: Edit**. Check `CF_KV_NAMESPACE_ID` is the inbox's 32-character ID, not its name. |
| "Which draft is this for?" | More than one draft is waiting. Send the image as a reply to the draft, or with its number as caption. |
| You message the bot, nothing happens, no GitHub run starts | Open the Worker's `/check?key=…` link and fix every ❌. Most common: `GITHUB_REPO` misspelt (it is `sivaprasad5317/kerala-receipes-bot`), token missing **Actions: Read and write**, INBOX binding missing, or the old worker.js still deployed. |
| Worker setup page says "Wrong or missing key" | The `key=` in the link must exactly match the Worker's `WEBHOOK_SECRET`. |
| "Missing GitHub Secrets: …" | Add the named secret (exact spelling) in Settings → Secrets → Actions. |
| Sheets `403` / `PERMISSION_DENIED` | Share the Sheet with the service account email as **Editor**, and make sure the Google Sheets API is enabled. |
| Can't create a service account key | Only happens on work/school (organization) Google accounts. Use a personal Gmail account for the Cloud project. |
| Gemini `404 model not found` | Set `GEMINI_MODEL` to a current free model id shown in AI Studio. |
| Gemini `429` | Free quota hit early (Google changes limits). Lower `GEMINI_DAILY_LIMIT`, or pick a model with a bigger free quota. |
| "⛔ Daily safe limit reached" | Working as designed: it resumes after the reset time in the message. |
| Meta `(#200)` / `(#10)` permission error | Token is missing a permission. Redo step 5.4–5.6 with all permissions ticked. |
| Meta code `190` / "token expired" | Make a new long-lived Page token (step 5.5–5.6) and update the secret. |
| Instagram "could not process the image" | The image URL must be public: keep the repo public. Check the `image_url` link opens in a browser. |
| Photo commit `403` | Settings → Actions → General → Workflow permissions → **Read and write**. |
| "interrupted while posting" | A run stopped mid-post. Check the page, then `/post <id>`: duplicates are detected, and only the missing platform is posted. |
| Want to stop everything | Just stop messaging the bot: nothing runs on its own. To switch it off completely: Actions tab → workflow → ⋯ → **Disable workflow**. |

## 🧑‍💻 For developers

```
app/
  config.py        settings, limits, photo style text for the prompt
  sheets.py        Recipes + Config tabs (gspread), in-memory twin for tests
  gemini.py        captions + image prompt (strict JSON, pydantic, 3 retries) + dish ideas
  imagegen.py      your photo → 1080x1350 JPEG (rotation, smart pad/crop, watermark)
  storage.py       commit the photo via GitHub API, verify raw URL returns 200
  inbox.py         reads your Telegram messages from the Worker's KV inbox
  telegram_bot.py  messages, photos, buttons (getUpdates fallback)
  commands.py      all /commands, photo matching and button callbacks
  scheduler.py     rolling 24h counter for the safety cap (pure functions)
  plan.py          weekly plan (format + pillar per day), caption rules per format, English check
  guardrails.py    content-plan limits: posts per day, gap, posting hours, next slot, dish repeats
  meta.py          Facebook /photos, Instagram /media → poll → /media_publish, quota check
  usage.py         daily free-tier counters + alerts
  main.py          drafts, photo → post, the run + CLI
worker/worker.js   Cloudflare Worker: Telegram webhook → KV inbox → starts the GitHub run
```

```bash
python -m app run [--dry-run]
python -m app generate [--dry-run]
python -m app post --id 12 [--dry-run]
```
For local runs, copy `.env.example` to `.env` and fill it in. `.env` is git-ignored.
