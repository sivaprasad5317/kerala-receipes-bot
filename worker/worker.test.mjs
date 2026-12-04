// Run with: node --test worker/worker.test.mjs   (no npm packages needed; all network calls are mocked)
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./worker.js";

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
  assert.match(await ok.text(), /Connected/);
  const body = JSON.parse(calls.find((x) => x.url.endsWith("/setWebhook")).init.body);
  assert.equal(body.url, "https://bot.example.workers.dev/telegram");
  assert.equal(body.secret_token, "s3cret_value");
});
