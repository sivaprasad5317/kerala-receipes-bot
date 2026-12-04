/**
 * Telegram "doorbell" for the Kerala recipes bot. Runs free on Cloudflare Workers.
 *
 * Telegram sends every message / button tap here the moment it happens. The Worker:
 *   1. checks it really comes from Telegram (secret header) and from YOUR chat,
 *   2. stores it in Workers KV (the bot's inbox),
 *   3. answers button taps right away ("⏳ Got it…") so the button stops spinning,
 *   4. starts the GitHub Actions run immediately (workflow_dispatch).
 * The GitHub run then reads the inbox, does the work and replies, usually within about a minute.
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
 * One-time setup: open https://<your-worker>.workers.dev/setup?key=<WEBHOOK_SECRET>
 * To go back to the old 5-minute polling: /teardown?key=<WEBHOOK_SECRET>
 */

const TTL_SECONDS = 2 * 24 * 3600; // Telegram itself only keeps updates ~24h

async function telegram(env, method, body) {
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

async function startGitHubRun(env) {
  const res = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/run.yml/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "kerala-recipes-bot-worker",
      },
      body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main", inputs: { command: "run", source: "telegram" } }),
    },
  );
  if (res.status !== 204) {
    // The 5-minute schedule still picks the message up from the inbox, so nothing is lost.
    console.log(`workflow_dispatch failed: HTTP ${res.status}`);
  }
  return res.status;
}

function chatIdOf(update) {
  const msg = update.message || (update.callback_query && update.callback_query.message) || {};
  return String((msg.chat && msg.chat.id) ?? "");
}

async function setup(url, env, remove) {
  if (url.searchParams.get("key") !== env.WEBHOOK_SECRET) {
    return new Response("Wrong or missing key", { status: 403 });
  }
  const result = remove
    ? await telegram(env, "deleteWebhook", { drop_pending_updates: false })
    : await telegram(env, "setWebhook", {
        url: `${url.origin}/telegram`,
        secret_token: env.WEBHOOK_SECRET,
        allowed_updates: ["message", "callback_query"],
        drop_pending_updates: false, // messages waiting since the last run are delivered here
      });
  const text = result.ok
    ? remove
      ? "✅ Webhook removed. The bot is back to checking Telegram every 5 minutes."
      : "✅ Connected! Telegram now sends messages here instantly. Send /status to your bot to test."
    : `❌ Telegram said: ${result.description}`;
  return new Response(text, { headers: { "Content-Type": "text/plain; charset=utf-8" } });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === "/setup") return setup(url, env, false);
    if (url.pathname === "/teardown") return setup(url, env, true);
    if (request.method !== "POST" || url.pathname !== "/telegram") {
      return new Response("Kerala recipes bot doorbell is running.");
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
    if (chatIdOf(update) !== String(env.TELEGRAM_CHAT_ID)) {
      return new Response("ok"); // strangers are ignored silently
    }
    // Zero-padded so the bot reads them in order.
    const key = `upd:${String(update.update_id).padStart(12, "0")}`;
    await env.INBOX.put(key, JSON.stringify(update), { expirationTtl: TTL_SECONDS });

    if (update.callback_query) {
      ctx.waitUntil(
        telegram(env, "answerCallbackQuery", {
          callback_query_id: update.callback_query.id,
          text: "⏳ Got it, working on it (about a minute)",
        }),
      );
    }
    ctx.waitUntil(startGitHubRun(env));
    return new Response("ok");
  },
};
