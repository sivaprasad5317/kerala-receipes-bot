/**
 * Telegram "doorbell" for the Kerala recipes bot. Runs free on Cloudflare Workers.
 *
 * Telegram sends every message / button tap here the moment it happens. The Worker:
 *   1. checks it really comes from Telegram (secret header) and from YOUR chat,
 *   2. stores it in Workers KV (the bot's inbox),
 *   3. answers button taps right away ("⏳ Got it…") so the button stops spinning,
 *   4. starts the GitHub Actions run immediately (workflow_dispatch).
 * Scheduled posts: with a Cron Trigger (Worker → Settings → Triggers → Cron Triggers → every 15 minutes),
 * every 15 minutes it reads the bot's next post time (KV key meta:next_due) and starts a run once it has passed.
 * If anything goes wrong it tells you in Telegram, with the fix.
 *
 * Settings (Worker → Settings → Variables and Secrets):
 *   TELEGRAM_BOT_TOKEN  (secret)  from BotFather
 *   TELEGRAM_CHAT_ID    (text)    your chat id
 *   WEBHOOK_SECRET      (secret)  any long random string: letters, numbers, _ and - only
 *   GITHUB_TOKEN        (secret)  fine-grained token for your repo with "Actions: Read and write"
 *   GITHUB_REPO         (text)    e.g. yourname/kerala-receipes-bot
 *   GITHUB_BRANCH       (text)    optional, default main
 * Binding (Worker → Settings → Bindings → KV namespace): variable name INBOX
 *
 * Links (replace KEY with your WEBHOOK_SECRET):
 *   /check?key=KEY     checks every setting and shows what to fix
 *   /setup?key=KEY     connects Telegram to this Worker (runs the checks first)
 *   /teardown?key=KEY  disconnects Telegram from this Worker (the bot then only runs when started on GitHub)
 */

const TTL_SECONDS = 2 * 24 * 3600; // Telegram itself only keeps updates ~24h
const SECRET_RE = /^[A-Za-z0-9_-]{1,256}$/;

async function telegram(env, method, body) {
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  try {
    return await res.json();
  } catch {
    return { ok: false, description: `HTTP ${res.status}` };
  }
}

function notify(env, text) {
  return telegram(env, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text }).catch(() => null);
}

function githubHeaders(env) {
  return {
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "kerala-recipes-bot-worker",
  };
}

function githubHint(status) {
  return (
    {
      401: "GITHUB_TOKEN is wrong or expired. Make a new fine-grained token and paste it into the Worker's GITHUB_TOKEN secret.",
      403: "GITHUB_TOKEN doesn't have permission. Edit the token: Repository access must include your repo, and Permissions → Actions must be 'Read and write'.",
      404: "GitHub can't find the repo or workflow. Check GITHUB_REPO is exactly owner/repo-name (e.g. sivaprasad5317/kerala-receipes-bot) and that the token's Repository access includes that repo.",
      422: "GitHub rejected the run request. Make sure .github/workflows/run.yml in the repo is the latest version and GITHUB_BRANCH (if set) is main.",
    }[status] || "Unexpected GitHub response."
  );
}

async function startGitHubRun(env, source = "telegram") {
  if (!env.GITHUB_REPO || !env.GITHUB_TOKEN) {
    return { ok: false, status: 0, hint: "GITHUB_REPO or GITHUB_TOKEN is missing in the Worker's settings." };
  }
  const repo = String(env.GITHUB_REPO).trim().replace(/^https:\/\/github\.com\//, "").replace(/\/$/, "");
  const res = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/run.yml/dispatches`, {
    method: "POST",
    headers: githubHeaders(env),
    body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { command: "run", source } }),
  });
  if (res.status === 204) return { ok: true, status: 204 };
  return { ok: false, status: res.status, hint: githubHint(res.status) };
}

function chatIdOf(update) {
  const msg = update.message || (update.callback_query && update.callback_query.message) || {};
  return String((msg.chat && msg.chat.id) ?? "");
}

// ---- configuration check --------------------------------------------------------
async function runChecks(env, origin, { dispatch = true } = {}) {
  const rows = [];
  const add = (ok, name, detail) => rows.push({ ok, line: `${ok ? "✅" : "❌"} ${name}${detail ? `: ${detail}` : ""}` });

  add(SECRET_RE.test(env.WEBHOOK_SECRET || ""), "WEBHOOK_SECRET", "only letters, numbers, _ and -");
  add(/^-?\d+$/.test(String(env.TELEGRAM_CHAT_ID || "").trim()), "TELEGRAM_CHAT_ID", String(env.TELEGRAM_CHAT_ID || "missing"));

  if (!env.TELEGRAM_BOT_TOKEN) add(false, "TELEGRAM_BOT_TOKEN", "missing");
  else {
    const me = await telegram(env, "getMe", {});
    add(!!me.ok, "TELEGRAM_BOT_TOKEN", me.ok ? `bot @${me.result.username}` : me.description);
    if (me.ok) {
      const info = await telegram(env, "getWebhookInfo", {});
      const r = info.result || {};
      const expected = `${origin}/telegram`;
      if (!r.url) add(false, "Telegram webhook", "not connected yet: open the /setup link");
      else if (r.url !== expected) add(false, "Telegram webhook", `points to ${r.url}, expected ${expected}: open the /setup link`);
      else add(!r.last_error_message, "Telegram webhook",
        r.last_error_message ? `last error: ${r.last_error_message} (${r.pending_update_count} waiting)` : "connected");
    }
  }

  if (!env.INBOX || typeof env.INBOX.put !== "function") {
    add(false, "INBOX binding", "missing: Worker → Settings → Bindings → Add → KV namespace, variable name INBOX");
  } else {
    try {
      await env.INBOX.put("meta:check", String(Date.now()), { expirationTtl: 60 });
      add(true, "INBOX binding", "KV works");
    } catch (e) {
      add(false, "INBOX binding", String(e));
    }
  }

  if (!env.GITHUB_REPO || !env.GITHUB_TOKEN) {
    add(false, "GitHub", "GITHUB_REPO or GITHUB_TOKEN missing");
  } else {
    const repo = String(env.GITHUB_REPO).trim();
    const res = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/run.yml`, { headers: githubHeaders(env) });
    if (res.status !== 200) add(false, `GitHub repo ${repo}`, `HTTP ${res.status}. ${githubHint(res.status)}`);
    else if (dispatch) {
      const run = await startGitHubRun(env);
      add(run.ok, "GitHub can start runs", run.ok ? "yes (a normal run was just started as a test)" : `HTTP ${run.status}. ${run.hint}`);
    } else add(true, `GitHub repo ${repo}`, "found");
  }
  return { allOk: rows.every((r) => r.ok), text: rows.map((r) => r.line).join("\n") };
}

function textResponse(text, status = 200) {
  return new Response(text, { status, headers: { "Content-Type": "text/plain; charset=utf-8" } });
}

async function adminPage(url, env, action) {
  if (!env.WEBHOOK_SECRET || url.searchParams.get("key") !== env.WEBHOOK_SECRET) {
    return textResponse("Wrong or missing key. The link must end with ?key= followed by your WEBHOOK_SECRET.", 403);
  }
  if (action === "teardown") {
    const r = await telegram(env, "deleteWebhook", { drop_pending_updates: false });
    return textResponse(r.ok ? "✅ Disconnected. The bot now only runs when you start it on GitHub (Actions → Run workflow)."
                             : `❌ Telegram said: ${r.description}`);
  }
  if (action === "setup") {
    const r = await telegram(env, "setWebhook", {
      url: `${url.origin}/telegram`,
      secret_token: env.WEBHOOK_SECRET,
      allowed_updates: ["message", "callback_query"],
      drop_pending_updates: false, // messages waiting since the last run are delivered here
    });
    if (!r.ok) return textResponse(`❌ Telegram said: ${r.description}`);
  }
  const check = await runChecks(env, url.origin);
  const head = check.allOk
    ? (action === "setup" ? "✅ Connected! Everything checks out. Send /status to your bot." : "✅ Everything checks out.")
    : "Some settings need fixing (❌ below). Fix them, press Deploy, then open this link again.";
  return textResponse(`${head}\n\n${check.text}`);
}

// ---- scheduled posts ----------------------------------------------------------------
const RETRY_MS = 30 * 60 * 1000; // if a run didn't clear the due time, start another after 30 minutes

async function checkDue(env, now = Date.now()) {
  if (!env.INBOX || typeof env.INBOX.get !== "function") return "no-inbox";
  const due = await env.INBOX.get("meta:next_due");
  if (!due) return "nothing";
  const dueMs = Date.parse(due);
  if (Number.isNaN(dueMs) || dueMs > now) return "later";
  const last = await env.INBOX.get("meta:dispatched");
  const [lastDue, lastAt] = String(last || "").split("|");
  if (lastDue === due && now - Number(lastAt) < RETRY_MS) return "already-started";
  await env.INBOX.put("meta:dispatched", `${due}|${now}`, { expirationTtl: 2 * 24 * 3600 });
  const run = await startGitHubRun(env, "cron");
  if (!run.ok) {
    await notify(env, `⚠️ Scheduled post: couldn't start the bot on GitHub (HTTP ${run.status}). ${run.hint}`);
    return "failed";
  }
  return "started";
}

// ---- main ------------------------------------------------------------------------
export { checkDue };

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(checkDue(env));
  },

  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === "/setup") return adminPage(url, env, "setup");
    if (url.pathname === "/check") return adminPage(url, env, "check");
    if (url.pathname === "/teardown") return adminPage(url, env, "teardown");
    if (request.method !== "POST" || url.pathname !== "/telegram") {
      return textResponse("Kerala recipes bot doorbell is running. Open /check?key=YOUR_WEBHOOK_SECRET to test it.");
    }
    if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("Forbidden", { status: 403 });
    }
    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("ok"); // never make Telegram retry junk
    }
    if (chatIdOf(update) !== String(env.TELEGRAM_CHAT_ID).trim()) {
      return new Response("ok"); // strangers are ignored silently
    }

    if (update.callback_query) {
      ctx.waitUntil(telegram(env, "answerCallbackQuery", {
        callback_query_id: update.callback_query.id,
        text: "⏳ Got it, working on it (about a minute)",
      }));
    }

    try {
      // Zero-padded so the bot reads them in order.
      const key = `upd:${String(update.update_id).padStart(12, "0")}`;
      await env.INBOX.put(key, JSON.stringify(update), { expirationTtl: TTL_SECONDS });
    } catch (e) {
      ctx.waitUntil(notify(env, "⚠️ Instant replies: the Worker couldn't save your message. Add the KV binding "
        + "(Worker → Settings → Bindings → KV namespace, variable name INBOX), Deploy, then send it again."));
      return new Response("ok");
    }

    ctx.waitUntil(startGitHubRun(env).then((run) => {
      if (!run.ok) {
        return notify(env, `⚠️ Instant replies: couldn't start the bot on GitHub (HTTP ${run.status}). ${run.hint}\n`
          + "Your message is saved: once that's fixed, send me anything and I'll handle it.");
      }
    }).catch((e) => notify(env, `⚠️ Instant replies: couldn't reach GitHub (${e}).`)));
    return new Response("ok");
  },
};
