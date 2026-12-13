// Run with: node --test worker/worker.test.mjs   (no npm packages needed; all network calls are mocked)
import assert from "node:assert/strict";
import { test } from "node:test";
import worker, { checkDue } from "./worker.js";

function makeEnv() {
  const store = new Map();
  return {
    TELEGRAM_BOT_TOKEN: "123:abc",
    TELEGRAM_CHAT_ID: "42",
    WEBHOOK_SECRET: "s3cret_value",
    GITHUB_TOKEN: "gh_token",
    GITHUB_REPO: "me/kerala-receipes-bot",
    INBOX: {
      store,
      async put(k, v, opts) { store.set(k, { v, opts }); },
      async get(k) { return store.has(k) ? store.get(k).v : null; },
    },
  };
}

function mockFetch() {
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).includes("api.github.com")) return new Response(null, { status: 204 });
    return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
  };
  return calls;
}

function ctx() {
  const pending = [];
  return { waitUntil: (p) => pending.push(p), done: () => Promise.all(pending) };
}

const post = (body, secret = "s3cret_value") =>
  new Request("https://bot.example.workers.dev/telegram", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": secret, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

test("stores owner's message and starts a GitHub run", async () => {
  const calls = mockFetch();
  const env = makeEnv();
  const c = ctx();
  const res = await worker.fetch(post({ update_id: 77, message: { chat: { id: 42 }, text: "/status" } }), env, c);
  await c.done();
  assert.equal(res.status, 200);
  const saved = env.INBOX.store.get("upd:000000000077");
  assert.equal(JSON.parse(saved.v).message.text, "/status");
  assert.equal(saved.opts.expirationTtl, 172800);
  const gh = calls.find((x) => x.url.includes("/actions/workflows/run.yml/dispatches"));
  assert.ok(gh, "workflow_dispatch called");
  assert.equal(gh.init.headers.Authorization, "Bearer gh_token");
  assert.deepEqual(JSON.parse(gh.init.body), { ref: "main", inputs: { command: "run", source: "telegram" } });
});

test("button tap is answered immediately", async () => {
  const calls = mockFetch();
  const env = makeEnv();
  const c = ctx();
  await worker.fetch(post({ update_id: 5, callback_query: { id: "cb1", data: "approve:3", message: { chat: { id: 42 } } } }), env, c);
  await c.done();
  const ans = calls.find((x) => x.url.endsWith("/answerCallbackQuery"));
  assert.equal(JSON.parse(ans.init.body).callback_query_id, "cb1");
});

test("rejects requests without the secret and ignores strangers", async () => {
  const calls = mockFetch();
  const env = makeEnv();
  let c = ctx();
  const bad = await worker.fetch(post({ update_id: 1, message: { chat: { id: 42 } } }, "wrong"), env, c);
  assert.equal(bad.status, 403);
  c = ctx();
  const stranger = await worker.fetch(post({ update_id: 2, message: { chat: { id: 999 }, text: "/pause" } }), env, c);
  await c.done();
  assert.equal(stranger.status, 200);
  assert.equal(env.INBOX.store.size, 0);
  assert.equal(calls.length, 0);
});

test("setup registers the webhook only with the right key", async () => {
  const calls = mockFetch();
  const env = makeEnv();
  const denied = await worker.fetch(new Request("https://bot.example.workers.dev/setup?key=nope"), env, ctx());
  assert.equal(denied.status, 403);
  const ok = await worker.fetch(new Request("https://bot.example.workers.dev/setup?key=s3cret_value"), env, ctx());
  assert.match(await ok.text(), /Connected|need fixing/);
  const body = JSON.parse(calls.find((x) => x.url.endsWith("/setWebhook")).init.body);
  assert.equal(body.url, "https://bot.example.workers.dev/telegram");
  assert.equal(body.secret_token, "s3cret_value");
});

// ---- error reporting and /check --------------------------------------------------
function mockFetchWith(githubStatus, webhookInfo = { url: "https://bot.example.workers.dev/telegram" }) {
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    calls.push({ url: u, init });
    if (u.includes("/dispatches")) return new Response(null, { status: githubStatus });
    if (u.includes("api.github.com")) return new Response("{}", { status: githubStatus === 204 ? 200 : githubStatus });
    if (u.endsWith("/getMe")) return Response.json({ ok: true, result: { username: "kerala_bot" } });
    if (u.endsWith("/getWebhookInfo")) return Response.json({ ok: true, result: webhookInfo });
    return Response.json({ ok: true, result: true });
  };
  return calls;
}

test("tells you in Telegram when GitHub refuses to start the run", async () => {
  const calls = mockFetchWith(404);
  const env = makeEnv();
  const c = ctx();
  await worker.fetch(post({ update_id: 9, message: { chat: { id: 42 }, text: "post 2 now" } }), env, c);
  await c.done();
  const sent = calls.filter((x) => x.url.endsWith("/sendMessage")).map((x) => JSON.parse(x.init.body).text);
  assert.equal(sent.length, 1);
  assert.match(sent[0], /HTTP 404/);
  assert.match(sent[0], /GITHUB_REPO/);
  assert.ok(env.INBOX.store.has("upd:000000000009"), "message still saved for the scheduled run");
});

test("tells you when the INBOX binding is missing", async () => {
  const calls = mockFetchWith(204);
  const env = makeEnv();
  delete env.INBOX;
  const c = ctx();
  const res = await worker.fetch(post({ update_id: 10, message: { chat: { id: 42 }, text: "/status" } }), env, c);
  await c.done();
  assert.equal(res.status, 200);
  const sent = calls.filter((x) => x.url.endsWith("/sendMessage")).map((x) => JSON.parse(x.init.body).text);
  assert.match(sent[0], /INBOX/);
});

test("/check lists every setting with a fix", async () => {
  mockFetchWith(403, { url: "", pending_update_count: 3 });
  const env = makeEnv();
  const res = await worker.fetch(new Request("https://bot.example.workers.dev/check?key=s3cret_value"), env, ctx());
  const text = await res.text();
  assert.match(text, /✅ TELEGRAM_BOT_TOKEN: bot @kerala_bot/);
  assert.match(text, /❌ Telegram webhook: not connected yet/);
  assert.match(text, /✅ INBOX binding/);
  assert.match(text, /❌ GitHub repo me\/kerala-receipes-bot: HTTP 403/);
});

test("/check all green", async () => {
  mockFetchWith(204);
  const res = await worker.fetch(new Request("https://bot.example.workers.dev/check?key=s3cret_value"), makeEnv(), ctx());
  const text = await res.text();
  assert.match(text, /^✅ Everything checks out/);
  assert.match(text, /GitHub can start runs: yes/);
});

test("cron starts a run only once the next post time has passed", async () => {
  const calls = mockFetch();
  const env = makeEnv();
  const t = Date.parse("2026-12-14T05:30:00Z");
  assert.equal(await checkDue(env, t), "nothing");
  await env.INBOX.put("meta:next_due", "2026-12-14T05:30:00Z");
  assert.equal(await checkDue(env, t - 60000), "later");
  assert.equal(calls.length, 0);
  assert.equal(await checkDue(env, t + 60000), "started");
  const gh = calls.find((x) => x.url.includes("/dispatches"));
  assert.deepEqual(JSON.parse(gh.init.body), { ref: "main", inputs: { command: "run", source: "cron" } });
  assert.equal(await checkDue(env, t + 16 * 60000), "already-started");
  assert.equal(await checkDue(env, t + 45 * 60000), "started"); // the bot didn't clear it: try again
});
