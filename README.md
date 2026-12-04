# 🍛 Kerala Recipes Auto-Poster

Fully automated, **100% free** posting for your Kerala recipes page on Instagram + Facebook,
controlled from your phone through a Telegram bot.

- **Page:** [PAGE NAME] · **Instagram:** [@handle]
- **How it works:** every 5 minutes (6 AM–11 PM IST) GitHub Actions wakes up and:
  1. reads your Telegram commands and button taps,
  2. drafts just enough posts for your upcoming slots, one per run (Gemini writes English captions,
     Cloudflare FLUX makes the photo, or you send your own),
  3. posts approved drafts whose slot time has arrived, then replies with the live links.
- **Your data:** everything lives in one Google Sheet, which you can edit in the Google Sheets phone app.

> ⚡ **Set up the instant-reply Worker (step 9) and replies take about a minute, any time of day, with
> no need to open GitHub.** Without it:
>
> ⏱ **Replies and button taps take about 5–10 minutes.** There is no server: the bot only "wakes up" when
> GitHub's scheduler runs it (every 5 minutes, GitHub's minimum), and GitHub cron is often a few minutes
> late. Taps and messages are never lost: they wait in Telegram until the next run. **Between 11 PM and
> 6 AM IST the bot sleeps**, so anything you send at night is handled at 6 AM. To handle them right away,
> use **Actions → Kerala recipes bot → Run workflow**.

---

## ⚠️ The zero-cost rules (read this first)

This project only uses free tiers that need **no credit card and no billing account**. Keep it that way:

1. **Never link a billing account to your Google Cloud project**, and never click "Upgrade", "Set up billing"
   or "Activate full account" in Google Cloud or Google AI Studio. Without billing, Google simply returns
   an error when a quota is used up; it can't charge you.
2. **Never upgrade Cloudflare to Workers Paid** or add a payment method there. On the free plan, Workers AI
   just stops for the day when the free allocation is used.
3. **Keep the GitHub repo public.** Public repos get unlimited free Actions minutes. (Private repos have a
   monthly cap.)
4. Meta (Facebook/Instagram) and Telegram APIs are free. Never "boost" a post from the API app.

The bot also enforces **safe daily limits below the free quotas** and messages you on Telegram when it
stops for the day, instead of failing silently.

**Public repo means:** your code, the images in `images/` and the Actions logs are public. Your Sheet and
all keys stay private (keys live in GitHub Secrets, which are never shown in logs).

---

## 📊 Free limits

| Service | Free quota | Bot's safe limit | Resets |
|---|---|---|---|
| Cloudflare Workers (instant replies) | 100,000 requests/day | One per Telegram message/tap | Daily |
| Cloudflare Workers KV (inbox) | ~1,000 writes, 1,000 deletes, 1,000 lists, 100,000 reads per day | ~1 write + 1 delete per message, ~300 lists/day | 00:00 UTC |
| GitHub Actions (public repo) | Unlimited minutes on standard runners | ~205 short runs/day (every 5 min) | – |
| Cloudflare Workers AI (FLUX.1 schnell) | 10,000 neurons/day (one 8-step image ≈ 100 neurons, approx.) | **20 images/day** | 00:00 UTC = **05:30 IST** |
| Gemini API free tier | Depends on the model. Reported figures range from ~20 requests/day (Flash) to several hundred (Flash-Lite). Check your project's limits in AI Studio. | **15 calls/day** (each retry counts) | Midnight Pacific = **13:30 IST** (12:30 during US summer time) |
| Google Sheets API | 300 requests/min per project, 60/min per user | A few dozen per run | Every minute |
| Instagram Content Publishing | 50 API posts per 24h | 4 scheduled/day + your manual extras, hard cap 25/day; skips IG if usage ≥ 45 | Rolling 24h |
| Telegram Bot API | Free | – | – |
| GitHub repo size | ~1 GB recommended | Images are ~300–500 KB each (~2/day ≈ 300 MB/year) | – |

You can lower the safe limits any time with the `GEMINI_DAILY_LIMIT` / `IMAGE_DAILY_LIMIT` secrets, or the
`gemini_calls_daily_limit` / `images_daily_limit` keys in the Config tab. They can only go *lower* than the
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
| `/add Kappa biriyani \| Kottayam style` | Queue a recipe (the part after `\|` is optional notes) |
| `/queue` | Approved (today), rolled-over, drafts waiting, queued recipes |
| `/next` | Make the next draft right now |
| `/approve 12` · or just type `approve` | Approve draft #12 (plain "approve" = your latest draft). Same as the ✅ button |
| `/post 12` | Post #12 at the next free slot |
| `/cancel 12` | Take #12 off the schedule but keep it as a draft (approve again later) |
| `/delete 12` | Remove #12 for good: it won't be posted (for already-published posts, delete in the IG/FB app) |
| `/post 12 now` | Extra post right away, on top of your 4 daily slots (doesn't use one up; only the 25/day safety cap applies). For a half-posted item, retries only the missing platform |
| `/editig 12 new caption…` | Replace the Instagram caption (multi-line is fine; max 2,200 chars, 5 hashtags) |
| `/editfb 12 new caption…` | Replace the Facebook caption |
| `/skip 12` | Skip a recipe |
| `/limit` · `/limit 4` | Show today's count · set scheduled posts per day (1–25) |
| `/slots` · `/slots 09:00,13:00,16:00,21:00` | Show · set posting times (IST, 24-hour, between 06:00 and 23:00) |
| `/pause` · `/resume` | Stop/restart drafts and scheduled posts (`/post 12 now` still works) |
| `/autoapprove on` / `off` | Auto-schedule new drafts without waiting for ✅ |
| `/images own` / `ai` | `own`: drafts come with captions + a ChatGPT prompt and wait for your photo (no AI image made). `ai`: Cloudflare makes an image for every draft (default) |
| `/status` | Posts today vs limit, next slot, queue, rolled-over, free-tier usage, paused |
| `/help` | The list |
| 📷 photo with caption `12` | Use your own photo for recipe #12 (replaces the AI image, keeps the captions) |
| 📷 photo with caption `Pazham pori` | New post from your photo: adds the dish and writes captions, no AI image |

**Draft buttons:** ✅ Approve · 🖼 New image · ✍️ New caption · ⏭ Skip.

**Captions:** written in plain, warm English and kept within Instagram's rules: a hook under ~110
characters (Instagram cuts the caption at about 125 with "… more"), 2–4 short lines, a call to action,
at most **5 hashtags** (Instagram's limit since December 2025), no links. Facebook gets a longer, story-style
post with ingredients and steps and up to 3 hashtags.

## 🖼 Getting better-looking photos

AI food photos can look "too perfect". Here's what helps, best first:

1. **Use ChatGPT images (free, manual, ~30 seconds a post).** Every draft includes a ready-made
   **ChatGPT prompt** under the photo. Copy it into the ChatGPT app, save the image it makes, and send it to
   the bot with the recipe number as caption (like `12`). Send `/images own` if you want to skip the
   Cloudflare image completely: drafts then arrive with captions + prompt and wait for your photo.
   There's no free way for the bot to fetch images from ChatGPT by itself: ChatGPT has no API for that,
   and OpenAI's image API is pay-per-image, which breaks the zero-cost rule.
2. **Use real photos (best, free).** Snap the dish on your phone and send it to the bot (see the 📷 rows
   above). For full quality, send it as a **file** (📎 → File) rather than a compressed photo. The bot fixes
   the rotation, crops/pads it to Instagram's 4:5 (1080×1350) and adds your watermark. Real home-cooked
   photos also do better with a food audience than AI images.
3. **Tap 🖼 New image** when an AI image looks off: each one is a fresh attempt.
4. **The bot already pushes for realism:** Gemini describes how the dish really looks and is served,
   every prompt ends with a "candid phone photo in a Kerala home kitchen, natural light, small
   imperfections, not CGI" style, and FLUX runs at its highest quality setting (8 steps).
5. **Other free options, if you want to try later:** Cloudflare's newer FLUX.2 models (klein 4B / 9B)
   look more realistic, but they use much more of the free daily allowance (for 9B, reportedly only a
   handful of images a day). I couldn't confirm their request format from here, so they aren't wired in
   yet. Google's Gemini image models (Nano Banana) need billing, so they're out under the zero-cost rule.

---

## 🛠 Setup (step by step)

You need about an hour once. Most steps work on a phone. For Meta (step 5), a laptop is easier, or use
your phone browser's **"Desktop site"** option.

### 1. Cloudflare: account ID + Workers AI token (free, no card)
1. Sign up at **dash.cloudflare.com** (free plan, no payment method).
2. **Account ID:** in the dashboard go to **Workers & Pages** (or **AI → Workers AI**). The Account ID is
   in the right sidebar. You can also copy it from the URL (`dash.cloudflare.com/<ACCOUNT_ID>/...`).
3. **Token:** **AI → Workers AI → Use REST API → Create a Workers AI API Token**. Copy the token now
   (it's shown once).
4. ❌ Don't add a payment method or upgrade to Workers Paid.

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
4. Don't set a webhook for this bot. The bot uses `getUpdates` polling.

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
   `instagram_content_publish` (add `business_management` too if your Page is in a Business portfolio) →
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
| `CF_API_TOKEN` | Workers AI token |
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
can commit images. If commits fail with 403, go to **Settings → Actions → General → Workflow permissions**
and pick **Read and write permissions**.

### 7. Dry run (nothing is published)
1. **Actions** tab → **Kerala recipes bot** → **Run workflow** → tick **Dry run** → Run.
   (Works in the **GitHub mobile app** too: repo → Actions → the workflow → Run workflow.)
2. A dry run does **everything except publishing to Facebook/Instagram**: it reads your Telegram commands,
   makes one draft (with an empty queue it asks Gemini for a dish), saves the image, writes the row to the
   Sheet and sends you the draft marked **[DRY RUN]** with the buttons. If an approved post is due, it
   tells you "Would post …" instead of posting it. A dry run uses 1–2 Gemini calls and 1 image.
3. Drafts made in a dry run are real: approve them and the next normal run posts them at their slot.

Want to rehearse with zero API calls? On a computer:
```bash
pip install -r requirements-dev.txt
python scripts/dry_run_mocked.py   # every API mocked: add → draft → approve → post → dry-run
pytest                             # 113 tests, all HTTP mocked
node --test worker/worker.test.mjs   # Worker tests
```

### 8. Go live
1. Send `/status` to your bot. Within ~5–10 minutes you'll get a reply, which means everything is connected.
2. `/add` a few dishes (or type them straight into the Sheet).
3. The bot drafts for your next slots, sends them to you, and posts each one you ✅ approve at its slot.
   It replies with the Instagram + Facebook links.

### 9. Instant replies from Telegram (recommended, free, ~15 minutes once)

Without this, the bot only checks Telegram every 5 minutes (6 AM–11 PM IST), and you sometimes have to
press **Run workflow** on GitHub. With it, every message, photo or button tap starts the bot right away,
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

To switch back to 5-minute polling at any time, open the same link with `/teardown` instead of `/setup`
and delete the `CF_KV_NAMESPACE_ID` secret. If the Worker can't start a run (for example the GitHub token
expired), nothing is lost: the 5-minute schedule still picks messages up from the inbox.

---

## 🚀 Post right now, cancel or delete

- **Publish immediately:** `/post 12 now` (or type `post 12 now`). It goes out on Instagram + Facebook in
  the next run (about a minute with step 9), and replies with the links. It doesn't use one of your 4 daily
  slots. Only the 25/day safety cap applies.
- **Brand-new post right now:** send a photo with the dish name as caption (or `/next`), then
  `/post <number> now` once the draft arrives.
- **Unschedule but keep it:** `/cancel 12`. It goes back to a draft; approve it again whenever you like.
- **Delete a scheduled post:** `/delete 12` (same as `/skip 12`). It won't be posted, and the next post
  moves up into the freed slot. Undo by setting its status back to `queued` in the Sheet.
- **Already published?** Delete it in the Instagram / Facebook app (⋯ on the post → Delete). The bot
  can't remove published posts.

---

## 📅 How scheduling works

- **Slots:** `post_slots` (default **`09:00,13:00,16:00,21:00`** IST: morning, afternoon, evening, night).
  Approved items post at the next free slot.
- **Daily limit:** `max_posts_per_day` (default **4**) covers the scheduled slot posts, enforced as a
  **rolling 24 hours**.
- **Anything extra is on command:** `/post <id> now` posts right away, on top of the 4 slots. It doesn't use
  up a slot or push the scheduled posts back. The only limit on extras is a hard cap of **25 posts in 24h**
  (scheduled + manual together) built into the code; Instagram's API limit is 50. Before every Instagram
  publish the bot also checks `content_publishing_limit` and skips IG (still posting FB) if usage is near
  the quota.
- **Rollover:** extra approved posts move to the next day's slots automatically (`/queue` shows them).
- **Late runs:** if GitHub runs a few minutes late, the slot is still posted (up to 60 min late). Scheduled
  posts count at their slot time, so a 13:00 post that went out at 13:09 doesn't push tomorrow's 13:00
  post back. A slot missed by more than an hour rolls to the next free slot.
- **No waste:** drafts are only made for free slots in the next 24h, minus drafts already waiting for you,
  and **one image per run** (so with 4 slots you get 4 drafts over the first hour of runs). If you don't
  approve, it doesn't keep generating. Need more? Send `/next`.
- **Never double-posts:** each platform's link is saved as soon as it's live. Retries only do the missing
  platform, and before posting the bot also checks your recent posts for the same caption.
- **One platform fails?** The other still posts, you get the error on Telegram, and `/post <id> now` retries
  only the missing one (it doesn't count as a new post).

## 🗂 The Google Sheet

**Recipes** tab: `id, recipe_name, malayalam_name, notes, post_date, status, ig_caption, fb_caption,
image_url, ig_post_url, fb_post_url, error, updated_at, image_prompt`

- **Add a recipe from the Sheets app:** type a `recipe_name` (and optionally `malayalam_name`, `notes`)
  on a new row. Leave `id` and `status` blank and the bot fills them in (`queued`).
- `status` is one of `queued / drafted / approved / posted / skipped / failed` (plus a short-lived
  `posting` while it publishes). You can change it by hand. For example, set a skipped row back to `queued`.
- You can edit captions directly in the Sheet before the post time.
- `image_prompt` is an extra column, used so 🖼 New image keeps the same idea.

**Config** tab (key / value), all editable from your phone:

| Key | Meaning |
|---|---|
| `max_posts_per_day` | scheduled posts per day, 1–25 (default 4, same as `/limit`) |
| `post_slots` | default `09:00,13:00,16:00,21:00` |
| `paused`, `auto_approve` | `true` / `false` |
| `image_source` | `ai` (Cloudflare makes images) or `own` (you send photos, e.g. from ChatGPT); same as `/images` |
| `telegram_update_offset` | bot bookkeeping, don't edit |
| `post_log` | times of recent posts (rolling counter; manual ones end in `manual`), don't edit |
| `gemini_calls`, `gemini_day`, `images`, `images_day` | today's free-tier usage counters |
| `alerts_sent` | stops the same alert repeating, don't edit |

---

## 🧯 Troubleshooting

| Problem | Fix |
|---|---|
| Bot doesn't reply / buttons do nothing | Without step 9: wait 5–10 min (taps are handled on the next run), and between 11 PM and 6 AM IST the bot sleeps, so use **Run workflow** or set up step 9. With step 9: check the Actions tab for a run started a few seconds after your message; if there's none, check the Worker's `GITHUB_TOKEN` and `GITHUB_REPO`. Also check `TELEGRAM_CHAT_ID`. |
| `getUpdates: Conflict … webhook is active` | The Worker is connected but the bot doesn't know: add the `CF_KV_NAMESPACE_ID` (and `CF_KV_API_TOKEN`) GitHub Secrets, or open the Worker's `/teardown` link. |
| You message the bot, nothing happens, no GitHub run starts | Open the Worker's `/check?key=…` link and fix every ❌. Most common: `GITHUB_REPO` misspelt (it is `sivaprasad5317/kerala-receipes-bot`), token missing **Actions: Read and write**, INBOX binding missing, or the old worker.js still deployed. |
| Worker setup page says "Wrong or missing key" | The `key=` in the link must exactly match the Worker's `WEBHOOK_SECRET`. |
| `Conflict: can't use getUpdates while webhook is active` | Open `https://api.telegram.org/bot<TOKEN>/deleteWebhook` once. |
| "Missing GitHub Secrets: …" | Add the named secret (exact spelling) in Settings → Secrets → Actions. |
| Sheets `403` / `PERMISSION_DENIED` | Share the Sheet with the service account email as **Editor**, and make sure the Google Sheets API is enabled. |
| Can't create a service account key | Only happens on work/school (organization) Google accounts. Use a personal Gmail account for the Cloud project. |
| Gemini `404 model not found` | Set `GEMINI_MODEL` to a current free model id shown in AI Studio. |
| Gemini `429` | Free quota hit early (Google changes limits). Lower `GEMINI_DAILY_LIMIT`, or pick a model with a bigger free quota. |
| "⛔ Daily safe limit reached" | Working as designed: it resumes after the reset time in the message. |
| Meta `(#200)` / `(#10)` permission error | Token is missing a permission. Redo step 5.4–5.6 with all permissions ticked. |
| Meta code `190` / "token expired" | Make a new long-lived Page token (step 5.5–5.6) and update the secret. |
| Instagram "could not process the image" | The image URL must be public: keep the repo public. Check the `image_url` link opens in a browser. |
| Image commit `403` | Settings → Actions → General → Workflow permissions → **Read and write**. |
| "interrupted while posting" | A run stopped mid-post. Check the page, then `/post <id> now`: duplicates are detected, and only the missing platform is posted. |
| Scheduled runs stopped | GitHub turns off cron in repos with no activity for 60 days. Image commits count as activity, but if it happens: Actions tab → workflow → **Enable workflow**. |
| Want to stop everything | `/pause`, or Actions tab → workflow → ⋯ → **Disable workflow**. |

## 🧑‍💻 For developers

```
app/
  config.py        settings, limits, style suffix
  sheets.py        Recipes + Config tabs (gspread), in-memory twin for tests
  gemini.py        captions + image prompt (strict JSON, pydantic, 3 retries) + dish ideas
  imagegen.py      Workers AI FLUX schnell → 1080x1350 JPEG (smart pad/crop, watermark)
  storage.py       commit image via GitHub API, verify raw URL returns 200
  telegram_bot.py  getUpdates polling, messages, photos, buttons
  commands.py      all /commands and button callbacks
  scheduler.py     slots, rolling 24h counter, rollover (pure functions)
  meta.py          Facebook /photos, Instagram /media → poll → /media_publish, quota check
  usage.py         daily free-tier counters + alerts
  main.py          the run cycle + CLI
```

```bash
python -m app run [--dry-run]
python -m app generate [--dry-run]
python -m app post --id 12 [--dry-run]
```
For local runs, copy `.env.example` to `.env` and fill it in. `.env` is git-ignored.
