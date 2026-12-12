// Run with: node --test worker/scheduler.test.js
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import worker from "./scheduler-index.js";
import {
  ALERT_LABEL, DIGEST_LABEL, DOWN_LABEL, DOWN_LIST_LINES, ENGINE_CRON, RECORDINGS_CRON, RELEASE_CRON, STALE_HOURS, UPTIME_CRON,
  downSites, lastDailyRun, onSchedule, reportDown, siteHosts, startRun, watch, watchSites,
} from "./scheduler.js";
import {
  DIGEST_CRON, DIGEST_DEAD_LETTER_QUEUE, DIGEST_QUEUE_NAME, REPORTED_KEY, markReported, TEST_PREFIX, TOWNS_KEY, deleteTests, digestTowns,
  newestIssue, reportedFailures as reportedFailuresFor, sendDigests, sendQueued, sendTest,
} from "./digest.js";
import { main as digestTest } from "./digest-test.js";
import { SEARCH_CONSOLE, networkSitemaps, submitSitemaps } from "./search.js";

const NOW = new Date("2026-10-02T13:05:00Z");

function statusPage(lastRun) {
  const meta = lastRun ? `<meta name="last-daily-run" content="${lastRun}">` : "";
  return `<!doctype html><html><head>${meta}<title>Network status</title></head><body></body></html>`;
}

function env(page = statusPage("2026-10-02T11:40:00+00:00"), status = 200) {
  return {
    GITHUB_TOKEN: "token",
    REPOSITORY: "publick-org/publick.org",
    WORKFLOW: "network.yml",
    STATUS_URL: "https://publick.org/status/",
    ALERT_ASSIGNEE: "alerts-account",
    SITES: { fetch: async (url) => (url === "https://publick.org/status/" ? new Response(page, { status }) : new Response("", { status: 404 })) },
  };
}

// GitHub's API, recorded: each call's method, path, and body; answers from `routes` ("METHOD path" -> [status, body]).
let calls;
let routes;
const realFetch = globalThis.fetch;

beforeEach(() => {
  calls = [];
  routes = {};
  globalThis.fetch = async (url, init = {}) => {
    const path = url.replace("https://api.github.com", "");
    const method = init.method || "GET";
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : null, headers: init.headers });
    const [status, body] = routes[`${method} ${path.split("?")[0]}`] || [200, []];
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

test("starts a daily run of the network workflow", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [204, null];
  await startRun(env());
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].body, { ref: "main", inputs: { daily: "true" } });
  assert.equal(calls[0].headers.Authorization, "Bearer token");
  assert.equal(calls[0].headers["User-Agent"], "publick-scheduler");
});

test("a refused start is an error, naming the status", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [401, { message: "Bad credentials" }];
  await assert.rejects(startRun(env()), /network\.yml: HTTP 401 .*Bad credentials/);
});

test("reads the last daily run from the status page", async () => {
  assert.equal((await lastDailyRun(env())).toISOString(), "2026-10-02T11:40:00.000Z");
  assert.equal(await lastDailyRun(env(statusPage(null))), null);
  assert.equal(await lastDailyRun(env(statusPage("not a time"))), null);
  assert.equal(await lastDailyRun(env("", 500)), null);
});

test("recent runs: nothing to do", async () => {
  const result = await watch(env(), NOW);
  assert.equal(result.stopped, false);
  assert.deepEqual(calls.map((c) => c.method), ["GET"]);
});

test("no daily run for a day and more opens one issue, assigned", async () => {
  const old = new Date(NOW - (STALE_HOURS + 1) * 3600_000).toISOString();
  routes["POST /repos/publick-org/publick.org/labels"] = [422, { message: "already_exists" }];
  routes["POST /repos/publick-org/publick.org/issues"] = [201, { number: 7 }];
  const result = await watch(env(statusPage(old)), NOW);
  assert.equal(result.stopped, true);
  const issue = calls.find((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues");
  assert.deepEqual(issue.body.labels, [ALERT_LABEL]);
  assert.deepEqual(issue.body.assignees, ["alerts-account"]);
  assert.match(issue.body.body, /more than 30 hours/);
});

test("an issue already open isn't opened again", async () => {
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 7 }]];
  await watch(env(statusPage(null)), NOW);
  assert.ok(!calls.some((c) => c.method === "POST"));
});

test("runs finishing again close the issue", async () => {
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 7 }]];
  routes["POST /repos/publick-org/publick.org/issues/7/comments"] = [201, {}];
  routes["PATCH /repos/publick-org/publick.org/issues/7"] = [200, {}];
  await watch(env(), NOW);
  const close = calls.find((c) => c.method === "PATCH");
  assert.deepEqual(close.body, { state: "closed", state_reason: "completed" });
});

test("a failed start still checks on the runs, and fails the invocation", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [500, { message: "oops" }];
  await assert.rejects(onSchedule({ scheduledTime: NOW.getTime() }, env()), /HTTP 500/);
  assert.ok(calls.some((c) => c.method === "GET" && c.path.startsWith("/repos/publick-org/publick.org/issues")));
});

test("the Worker's scheduled handler starts a run", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: "5 9-14 * * *" }, env());
  assert.ok(calls.some((c) => c.path.endsWith("/dispatches")));
});

test("08:20 starts the engine's release, and nothing else", async () => {
  routes["POST /repos/publick-org/publick-engine/actions/workflows/release.yml/dispatches"] = [204, null];
  await onSchedule({ scheduledTime: NOW.getTime(), cron: RELEASE_CRON }, env());
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path}`),
    ["POST /repos/publick-org/publick-engine/actions/workflows/release.yml/dispatches"]);
  assert.deepEqual(calls[0].body, { ref: "main" });
});

test("08:40 starts the network's engine pull request, and nothing else", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/engine.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: ENGINE_CRON }, env());
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path}`),
    ["POST /repos/publick-org/publick.org/actions/workflows/engine.yml/dispatches"]);
});

test("the recordings cron starts the network's recordings run, and nothing else", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: RECORDINGS_CRON }, env());
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path}`),
    ["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"]);
  assert.deepEqual(calls[0].body, { ref: "main" });
});

test("the network's RECORDINGS_CRON starts the recordings run, and the default cron is then a daily run's", async () => {
  const evening = "23 5,7,13,17,23 * * *";
  routes["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: evening }, { ...env(), RECORDINGS_CRON: evening });
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path}`),
    ["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"]);
  calls.length = 0;
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: RECORDINGS_CRON }, { ...env(), RECORDINGS_CRON: evening });
  assert.ok(calls.some((c) => c.path.endsWith("/network.yml/dispatches")));
  assert.ok(!calls.some((c) => c.path.endsWith("/recordings.yml/dispatches")));
});

test("an empty RECORDINGS_CRON is the default one", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"] = [204, null];
  await worker.scheduled({ scheduledTime: NOW.getTime(), cron: RECORDINGS_CRON }, { ...env(), RECORDINGS_CRON: "" });
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path}`),
    ["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"]);
});

test("a refused recordings start fails the invocation", async () => {
  routes["POST /repos/publick-org/publick.org/actions/workflows/recordings.yml/dispatches"] = [403, { message: "nope" }];
  await assert.rejects(onSchedule({ scheduledTime: NOW.getTime(), cron: RECORDINGS_CRON }, env()),
    /recordings\.yml: HTTP 403/);
});

test("a refused release start fails the invocation, naming the repository", async () => {
  routes["POST /repos/publick-org/publick-engine/actions/workflows/release.yml/dispatches"] = [403, { message: "Resource not accessible" }];
  await assert.rejects(onSchedule({ scheduledTime: NOW.getTime(), cron: RELEASE_CRON }, env()),
    /publick-org\/publick-engine's release\.yml: HTTP 403/);
});

test("a long list of sites down is cut short, within GitHub's limit, and not rewritten while it's the same", async () => {
  const down = Array.from({ length: 3000 }, (_, i) => ({ host: `town-${i}.publick.org`, problem: "x".repeat(500) }));
  routes["GET /repos/publick-org/publick.org/issues"] = [200, []];
  await reportDown(env(), down, NOW);
  const opened = calls.find((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues").body;
  assert.ok(opened.body.length < 65_536);
  assert.match(opened.body, new RegExp(`^- and ${3000 - DOWN_LIST_LINES} more$`, "m"));
  calls.length = 0;
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 3, body: opened.body }]];
  await reportDown(env(), down, NOW);
  assert.ok(!calls.some((c) => c.method === "PATCH"));
  await reportDown(env(), down.slice(1), NOW);
  assert.ok(calls.some((c) => c.method === "PATCH"));
});

test("STARTS off: the daily runs' crons only check on the runs, and the other starts do nothing", async () => {
  const off = { ...env(), STARTS: " Off " };
  for (const cron of [RELEASE_CRON, ENGINE_CRON, UPTIME_CRON, RECORDINGS_CRON]) {
    assert.deepEqual(await onSchedule({ scheduledTime: NOW.getTime(), cron }, off), { skipped: "STARTS is off" });
  }
  assert.deepEqual(calls, []);
  const result = await onSchedule({ scheduledTime: NOW.getTime(), cron: "5 9-14 * * *" }, off);
  assert.equal(result.stopped, false);
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path.split("?")[0]}`), ["GET /repos/publick-org/publick.org/issues"]);
});

test("STARTS off: a network that stopped still opens its issue", async () => {
  routes["GET /repos/publick-org/publick.org/issues"] = [200, []];
  await onSchedule({ scheduledTime: NOW.getTime(), cron: "5 9-14 * * *" },
    { ...env(statusPage("2026-09-30T09:00:00+00:00")), STARTS: "off" });
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues"));
  assert.ok(!calls.some((c) => c.path.endsWith("/dispatches")));
});

// ---- The weekly digest's send (digest.js) ----

// A town's /digest/feed.xml, as pipeline/build_site.py write_digest_feed writes it.
function digestFeed(site, title, link, pubDate, body) {
  const esc = (t) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n' +
    `<title>${esc(site)}: Weekly digest</title><link>${link.replace(/\d{4}-\d{2}-\d{2}\/$/, "")}</link><description>Each week</description>` +
    `<lastBuildDate>Sun, 04 Oct 2026 07:00:00 -0400</lastBuildDate>\n` +
    `<item><title>${esc(title)}</title><link>${link}</link><guid isPermaLink="true">${link}</guid>` +
    `<pubDate>${pubDate}</pubDate><description>${esc(body)}</description></item>\n` +
    `<item><title>Week of September 28, 2026</title><link>https://x/digest/2026-09-28/</link><guid isPermaLink="true">x</guid>` +
    "<pubDate>Sun, 27 Sep 2026 17:30:00 -0400</pubDate><description>old</description></item>\n</channel></rss>\n";
}

const DUE = "Sun, 04 Oct 2026 17:30:00 -0400";  // 21:30 UTC
const FOOTER = '<p><a href="{{ unsubscribe_url }}">Unsubscribe</a>.<br>Publick · PO Box 1, Gloucester, MA 01930</p>';
const BODY = '<p>13 meetings this week.</p>\n<h2>Meetings</h2><p><a href="https://gloucester-ma.publick.org/meetings/x/?ref=digest">Board &amp; Committee</a></p>' + FOOTER;

// The DIGEST_STORE KV namespace: its values, and each write with its options.
function fakeStore(values = {}) {
  const data = new Map(Object.entries(values));
  const metadata = new Map();
  const writes = [];
  return {
    data, writes,
    get: async (key) => (data.has(key) ? data.get(key) : null),
    put: async (key, value, options = {}) => {
      data.set(key, value);
      if (options.metadata) metadata.set(key, options.metadata);
      writes.push({ key, value, options });
    },
    delete: async (key) => { data.delete(key); writes.push({ key, deleted: true }); },
    // KV's list, in key order, a page of `limit` keys at a time, with each key's metadata.
    limit: 1000,
    list: async function ({ prefix = "", cursor } = {}) {
      const names = [...data.keys()].filter((k) => k.startsWith(prefix)).sort();
      const start = cursor ? Number(cursor) : 0;
      const keys = names.slice(start, start + this.limit).map((name) => ({ name, metadata: metadata.get(name) }));
      const done = start + this.limit >= names.length;
      return { keys, list_complete: done, ...(done ? {} : { cursor: String(start + this.limit) }) };
    },
    metadata,
  };
}

function digestEnv(towns = "gloucester-ma.publick.org", feeds = null, store = fakeStore()) {
  feeds ??= {
    "https://gloucester-ma.publick.org/digest/feed.xml": [200, digestFeed("Gloucester Publick", "Week of October 5, 2026",
      "https://gloucester-ma.publick.org/digest/2026-10-05/", DUE, BODY)],
    "https://malden-ma.publick.org/digest/feed.xml": [200, digestFeed("Malden Publick", "Week of October 5, 2026",
      "https://malden-ma.publick.org/digest/2026-10-05/", DUE, `<p>Malden</p>${FOOTER}`)],
  };
  return { ...env(), BUTTONDOWN_SEND_KEY: "send-key", DIGEST_TOWNS: towns, DIGEST_STORE: store,
           SITES: { fetch: async (url) => { const [status, body] = feeds[url] || [404, ""]; return new Response(body, { status }); } } };
}

// Buttondown's API (and GitHub's), recorded, with Buttondown's answers by "METHOD path-without-query".
let buttondownRoutes;

function withButtondown(routesFor) {
  buttondownRoutes = routesFor;
  const github = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    if (!url.startsWith("https://api.buttondown.com/v1")) return github(url, init);
    const path = url.replace("https://api.buttondown.com/v1", "");
    const method = init.method || "GET";
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : null, headers: init.headers });
    const [status, body] = buttondownRoutes[`${method} ${path.split("?")[0]}`] || [500, { detail: "not expected" }];
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  };
}

const TAGS = { results: [{ id: "tag_gloucester", name: "gloucester-ma-en" }, { id: "tag_malden", name: "malden-ma-en" }], next: null };
const at = (iso) => new Date(iso);

test("an issue due is sent once, to its town's readers only", async () => {
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, { id: "em_1" }] });
  const store = fakeStore();
  const results = await sendDigests(digestEnv(undefined, null, store), at("2026-10-04T21:35:00Z"));
  assert.deepEqual(results, [{ host: "gloucester-ma.publick.org", done: "sent", subject: "Gloucester Publick: Week of October 5, 2026" }]);
  const sent = calls.find((c) => c.method === "POST" && c.path === "/emails");
  assert.equal(sent.headers.Authorization, "Token send-key");
  assert.equal(sent.headers["X-Buttondown-Live-Dangerously"], "true");
  assert.equal(sent.body.subject, "Gloucester Publick: Week of October 5, 2026");
  assert.equal(sent.body.body, `<!-- buttondown-editor-mode: fancy -->\n${BODY}`);
  // Without Buttondown's template: the issue's own footer has the unsubscribe link and address.
  assert.equal(sent.body.template, "naked");
  assert.equal(sent.body.status, "about_to_send");
  assert.deepEqual(sent.body.filters, { predicate: "and", groups: [],
    filters: [{ field: "subscriber.tags", operator: "contains", value: "tag_gloucester" }] });
  assert.equal(sent.body.slug, "gloucester-ma-2026-10-05");
  assert.equal(sent.body.archival_mode, "disabled");
  assert.equal(sent.body.canonical_url, "https://gloucester-ma.publick.org/digest/2026-10-05/");
  // Recorded by its town and week before it's sent, and kept; its tag's ID is kept too. Buttondown's emails aren't read.
  assert.deepEqual(store.writes.map((w) => w.key), ["tag/gloucester-ma-en", "sent/gloucester-ma.publick.org/2026-10-05"]);
  assert.equal(store.data.get("tag/gloucester-ma-en"), "tag_gloucester");
  assert.equal(JSON.parse(store.data.get("sent/gloucester-ma.publick.org/2026-10-05")).subject, sent.body.subject);
  assert.equal(store.writes[1].options.expirationTtl, 120 * 24 * 3600);
  assert.ok(!calls.some((c) => c.method === "GET" && c.path.startsWith("/emails")));
  // The next hour: already sent, and nothing asked of Buttondown.
  calls.length = 0;
  const [again] = await sendDigests(digestEnv(undefined, null, store), at("2026-10-04T22:35:00Z"));
  assert.equal(again.done, "already_sent");
  assert.equal(calls.length, 0);
});

test("a send Buttondown refuses is tried again; one whose answer never came isn't", async () => {
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [400, { detail: "no" }] });
  const store = fakeStore();
  await assert.rejects(sendDigests(digestEnv(undefined, null, store), at("2026-10-04T21:35:00Z")), /sending: HTTP 400/);
  assert.ok(!store.data.has("sent/gloucester-ma.publick.org/2026-10-05"));
  buttondownRoutes["POST /emails"] = [201, {}];
  const [result] = await sendDigests(digestEnv(undefined, null, store), at("2026-10-04T22:35:00Z"));
  assert.equal(result.done, "sent");

  const lost = fakeStore({ "tag/gloucester-ma-en": "tag_gloucester" });
  const github = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (url.startsWith("https://api.buttondown.com")) throw new TypeError("network connection lost");
    return github(url, init);
  };
  await assert.rejects(sendDigests(digestEnv(undefined, null, lost), at("2026-10-04T21:35:00Z")),
    /It may have been sent, so it isn't tried again.*delete sent\/gloucester-ma\.publick\.org\/2026-10-05/);
  assert.ok(lost.data.has("sent/gloucester-ma.publick.org/2026-10-05"));
});

test("an issue isn't sent before it's due, nor more than 6 hours late, which is said once", async () => {
  withButtondown({});
  const store = fakeStore({ "tag/gloucester-ma-en": "tag_gloucester" });
  for (const now of ["2026-10-04T21:29:00Z", "2026-10-05T04:31:00Z"]) {
    const [result] = await sendDigests(digestEnv(undefined, null, store), at(now));
    assert.equal(result.done, "not_due", now);
  }
  // In the hour after its window: not sent, and the run fails saying so.
  await assert.rejects(sendDigests(digestEnv(undefined, null, store), at("2026-10-05T03:35:00Z")),
    /gloucester-ma\.publick\.org: this week's issue \("Gloucester Publick: Week of October 5, 2026"\) wasn't sent within 6 hours/);
  // Unless it was sent, or the town has no readers.
  store.data.set("sent/gloucester-ma.publick.org/2026-10-05", "{}");
  assert.equal((await sendDigests(digestEnv(undefined, null, store), at("2026-10-05T03:35:00Z")))[0].done, "already_sent");
  const none = fakeStore({ "tag/gloucester-ma-en": "" });
  assert.equal((await sendDigests(digestEnv(undefined, null, none), at("2026-10-05T03:35:00Z")))[0].done, "no_subscribers");
  assert.equal(calls.length, 0);
});

test("a week whose issue never came fails its last try, once", async () => {
  withButtondown({});
  // The newest issue is due 2026-10-04; the next week's would be due 2026-10-11 at 21:30 UTC.
  for (const now of ["2026-10-11T21:35:00Z", "2026-10-12T01:35:00Z", "2026-10-12T03:35:00Z", "2026-10-12T21:35:00Z"]) {
    const [result] = await sendDigests(digestEnv(), at(now));
    assert.equal(result.done, "not_due", now);
  }
  await assert.rejects(sendDigests(digestEnv(), at("2026-10-12T02:35:00Z")),
    /gloucester-ma\.publick\.org: this week's issue isn't in its feed by its last try \(the newest is "Gloucester Publick: Week of October 5, 2026"\)/);
  assert.equal(calls.length, 0);
});

test("an issue already sent isn't sent again, even with a new subject", async () => {
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
  const store = fakeStore({ "sent/gloucester-ma.publick.org/2026-10-05": '{"subject":"An earlier subject"}' });
  const [result] = await sendDigests(digestEnv(undefined, null, store), at("2026-10-05T00:35:00Z"));
  assert.equal(result.done, "already_sent");
  assert.equal(calls.length, 0);
});

test("tags are listed only for a town whose tag isn't stored, and a town without one is looked for daily", async () => {
  withButtondown({ "GET /tags": [200, { results: [{ id: "tag_malden", name: "malden-ma-en" }], next: null }], "POST /emails": [201, {}] });
  const store = fakeStore();
  const results = await sendDigests(digestEnv("gloucester-ma.publick.org, malden-ma.publick.org", null, store),
    at("2026-10-04T21:35:00Z"));
  assert.deepEqual(results.map((r) => r.done), ["no_subscribers", "sent"]);
  // One listing for both towns in a run.
  assert.equal(calls.filter((c) => c.path.startsWith("/tags")).length, 1);
  assert.equal(store.data.get("tag/gloucester-ma-en"), "");
  assert.equal(store.writes.find((w) => w.key === "tag/gloucester-ma-en").options.expirationTtl, 24 * 3600);
  assert.deepEqual(store.writes.find((w) => w.key === "tag/malden-ma-en").options, {});
  calls.length = 0;
  await sendDigests(digestEnv("gloucester-ma.publick.org, malden-ma.publick.org", null, store), at("2026-10-04T22:35:00Z"));
  assert.ok(!calls.some((c) => c.path.startsWith("/tags")));
});

test("tags past the pages read fail the run rather than miss a town's", async () => {
  withButtondown({ "GET /tags": [200, { results: [{ id: "t", name: "other-xx-en" }], next: "https://api.buttondown.com/v1/tags?page=2" }] });
  await assert.rejects(sendDigests(digestEnv(), at("2026-10-04T21:35:00Z")), /listing tags: more than 100 pages/);
  assert.ok(!calls.some((c) => c.method === "POST"));
});

test("a send needs DIGEST_STORE", async () => {
  withButtondown({});
  const unbound = { ...digestEnv(), DIGEST_STORE: undefined };
  await assert.rejects(sendDigests(unbound, at("2026-10-04T21:35:00Z")), /DIGEST_STORE KV namespace isn't bound/);
});

test("a town no one has signed up for yet sends nothing", async () => {
  withButtondown({ "GET /tags": [200, { results: [], next: null }] });
  const [result] = await sendDigests(digestEnv(), at("2026-10-04T21:35:00Z"));
  assert.equal(result.done, "no_subscribers");
  assert.ok(!calls.some((c) => c.method === "POST"));
});

test("an issue without an unsubscribe link isn't sent", async () => {
  for (const [body, error] of [[BODY.replace("{{ unsubscribe_url }}", "#"), /no unsubscribe link/]]) {
    withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
    const feeds = { "https://gloucester-ma.publick.org/digest/feed.xml": [200, digestFeed("Gloucester Publick",
      "Week of October 5, 2026", "https://gloucester-ma.publick.org/digest/2026-10-05/", DUE, body)] };
    await assert.rejects(sendDigests(digestEnv("gloucester-ma.publick.org", feeds), at("2026-10-04T21:35:00Z")), error);
    assert.ok(!calls.some((c) => c.method === "POST"));
    calls.length = 0;
  }
});

test("a town whose site isn't published yet sends nothing, and doesn't fail the run", async () => {
  const feeds = { "https://holyoke-ma.publick.org/digest/feed.xml": [404, "No site here."],
                  "https://malden-ma.publick.org/digest/feed.xml": [200, digestFeed("Malden Publick", "Week of October 5, 2026",
                    "https://malden-ma.publick.org/digest/2026-10-05/", DUE, `<p>Malden</p>${FOOTER}`)] };
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
  const results = await sendDigests(digestEnv("holyoke-ma.publick.org, malden-ma.publick.org", feeds), at("2026-10-04T21:35:00Z"));
  assert.deepEqual(results.map((r) => r.done), ["no_site", "sent"]);
  calls.length = 0;
  // A published site without its feed is still a failure.
  withButtondown({});
  await assert.rejects(sendDigests(digestEnv("holyoke-ma.publick.org", { "https://holyoke-ma.publick.org/digest/feed.xml": [404, "Not found"] }),
                                   at("2026-10-04T21:35:00Z")), /holyoke-ma\.publick\.org: its feed: HTTP 404/);
});

test("no towns named, nothing is read or sent", async () => {
  withButtondown({});
  assert.deepEqual(await sendDigests(digestEnv(""), at("2026-10-04T21:35:00Z")), []);
  assert.equal(calls.length, 0);
});

test("one town failing doesn't stop the next; the run fails naming it, and opens one issue", async () => {
  const feeds = { "https://gloucester-ma.publick.org/digest/feed.xml": [503, ""],
                  "https://malden-ma.publick.org/digest/feed.xml": [200, digestFeed("Malden Publick", "Week of October 5, 2026",
                    "https://malden-ma.publick.org/digest/2026-10-05/", DUE, `<p>Malden</p>${FOOTER}`)] };
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
  routes["GET /repos/publick-org/publick.org/issues"] = [200, []];
  routes["POST /repos/publick-org/publick.org/labels"] = [201, {}];
  routes["POST /repos/publick-org/publick.org/issues"] = [201, { number: 9 }];
  const controller = { cron: DIGEST_CRON, scheduledTime: at("2026-10-04T21:35:00Z").getTime() };
  await assert.rejects(onSchedule(controller, digestEnv("gloucester-ma.publick.org, malden-ma.publick.org", feeds)),
    /gloucester-ma\.publick\.org: its feed: HTTP 503/);
  const sent = calls.filter((c) => c.method === "POST" && c.path === "/emails");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].body.filters.filters[0].value, "tag_malden");
  const issue = calls.find((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues");
  assert.equal(issue.body.title, "The weekly digest didn't send");
  assert.deepEqual(issue.body.labels, [DIGEST_LABEL]);
  assert.match(issue.body.body, /gloucester-ma\.publick\.org: its feed: HTTP 503/);
  // Not a daily run.
  assert.ok(!calls.some((c) => c.path.includes("/dispatches")));
});

// ---- The digest's towns from DIGEST_STORE, and the send split over a queue ----

// A Queue producer binding: each sendBatch's messages.
function fakeQueue({ fails = false } = {}) {
  const batches = [];
  return { batches, sendBatch: async (messages) => { if (fails) throw new Error("queue unavailable"); batches.push(messages); } };
}

// A batch as Queues delivers it to the consumer: each message with its tries, and whether it was acknowledged.
function queueBatch(bodies, queue = DIGEST_QUEUE_NAME, attempts = 1) {
  const messages = bodies.map((body) => ({ body, attempts, acked: false, ack() { this.acked = true; } }));
  return { queue, messages };
}

test("the digest's towns are read from DIGEST_STORE, and from DIGEST_TOWNS only until it has them", async () => {
  const store = fakeStore();
  assert.deepEqual(await digestTowns({ DIGEST_TOWNS: "a.publick.org, b.publick.org", DIGEST_STORE: store }),
    ["a.publick.org", "b.publick.org"]);
  store.data.set(TOWNS_KEY, "c.publick.org,d.publick.org\nC.publick.org");
  assert.deepEqual(await digestTowns({ DIGEST_TOWNS: "a.publick.org", DIGEST_STORE: store }), ["c.publick.org", "d.publick.org"]);
  // An empty list stored is no towns, not a fall back to the variable.
  store.data.set(TOWNS_KEY, "");
  assert.deepEqual(await digestTowns({ DIGEST_TOWNS: "a.publick.org", DIGEST_STORE: store }), []);
  assert.deepEqual(await digestTowns({ DIGEST_TOWNS: "a.publick.org" }), ["a.publick.org"]);
});

test("a send reads its towns from DIGEST_STORE", async () => {
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
  const store = fakeStore({ [TOWNS_KEY]: "malden-ma.publick.org" });
  const results = await sendDigests(digestEnv("gloucester-ma.publick.org", null, store), at("2026-10-04T21:35:00Z"));
  assert.deepEqual(results.map((r) => [r.host, r.done]), [["malden-ma.publick.org", "sent"]]);
});

test("with a queue, the run only puts each town on it, a hundred to a request", async () => {
  withButtondown({});
  const hosts = Array.from({ length: 250 }, (_, i) => `town-${i}.publick.org`);
  const queue = fakeQueue();
  const store = fakeStore({ [TOWNS_KEY]: hosts.join(",") });
  const results = await sendDigests({ ...digestEnv("", null, store), DIGEST_QUEUE: queue }, at("2026-10-04T21:35:00Z"));
  assert.equal(results.length, 250);
  assert.ok(results.every((r) => r.done === "queued"));
  assert.deepEqual(queue.batches.map((b) => b.length), [100, 100, 50]);
  const queued = queue.batches.flat();
  assert.deepEqual(queued.map((m) => m.body.host).sort(), [...hosts].sort());
  assert.ok(queued.every((m) => m.body.at === "2026-10-04T21:35:00.000Z"));
  // In a new order each run.
  const again = fakeQueue();
  await sendDigests({ ...digestEnv("", null, store), DIGEST_QUEUE: again }, at("2026-10-04T22:35:00Z"));
  assert.notDeepEqual(again.batches.flat().map((m) => m.body.host), queued.map((m) => m.body.host));
  // No feed read, nothing sent: that's the consumer's.
  assert.equal(calls.length, 0);
});

test("a queue that refuses the towns fails the run, naming them", async () => {
  withButtondown({});
  const env = { ...digestEnv("gloucester-ma.publick.org"), DIGEST_QUEUE: fakeQueue({ fails: true }) };
  await assert.rejects(sendDigests(env, at("2026-10-04T21:35:00Z")),
    /gloucester-ma\.publick\.org: not put on the queue: queue unavailable/);
});

test("the consumer sends each town for its run, and records one that fails for the next run to report", async () => {
  const feeds = { "https://gloucester-ma.publick.org/digest/feed.xml": [503, ""],
                  "https://malden-ma.publick.org/digest/feed.xml": [200, digestFeed("Malden Publick", "Week of October 5, 2026",
                    "https://malden-ma.publick.org/digest/2026-10-05/", DUE, `<p>Malden</p>${FOOTER}`)] };
  withButtondown({ "GET /tags": [200, TAGS], "POST /emails": [201, {}] });
  const store = fakeStore();
  const env = { ...digestEnv("", feeds, store), DIGEST_QUEUE: fakeQueue() };
  const run = "2026-10-04T21:35:00.000Z";
  const batch = queueBatch([{ host: "gloucester-ma.publick.org", at: run }, { host: "malden-ma.publick.org", at: run },
                            { host: "malden-ma.publick.org", at: run }]);
  await sendQueued(batch, env, at("2026-10-04T21:36:00Z"));
  assert.ok(batch.messages.every((m) => m.acked));
  // Malden sent once, though delivered twice.
  assert.equal(calls.filter((c) => c.method === "POST" && c.path === "/emails").length, 1);
  const failed = [...store.data.keys()].filter((k) => k.startsWith("failed/"));
  assert.deepEqual(failed, ["failed/2026-10-04T21:36:00.000Z/gloucester-ma.publick.org"]);
  assert.equal(store.data.get("failed-hours/2026-10-04T21"), "");
  assert.equal(store.writes.find((w) => w.key === failed[0]).options.expirationTtl, 14 * 24 * 3600);

  // The next hour's run reports it, once, in one issue, and puts the towns on the queue again.
  store.data.set(TOWNS_KEY, "gloucester-ma.publick.org,malden-ma.publick.org");
  routes["GET /repos/publick-org/publick.org/issues"] = [200, []];
  routes["POST /repos/publick-org/publick.org/labels"] = [201, {}];
  routes["POST /repos/publick-org/publick.org/issues"] = [201, { number: 9 }];
  const controller = { cron: DIGEST_CRON, scheduledTime: at("2026-10-04T22:35:00Z").getTime() };
  await assert.rejects(onSchedule(controller, env),
    /gloucester-ma\.publick\.org \(the run at 2026-10-04 21:35 UTC\): its feed: HTTP 503/);
  assert.equal(env.DIGEST_QUEUE.batches.length, 1);
  const issues = calls.filter((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues");
  assert.equal(issues.length, 1);
  assert.match(issues[0].body.body, /gloucester-ma\.publick\.org \(the run at 2026-10-04 21:35 UTC\): its feed: HTTP 503/);
  assert.equal(store.data.get(REPORTED_KEY), "2026-10-04T22:30:00.000Z");
  assert.deepEqual((await sendDigests(env, at("2026-10-04T23:35:00Z"))).map((r) => r.host).sort(),
    ["gloucester-ma.publick.org", "malden-ma.publick.org"]);
});

test("a failure recorded in the last few minutes waits for the next run's report", async () => {
  withButtondown({});
  const store = fakeStore({ [TOWNS_KEY]: "gloucester-ma.publick.org" });
  store.limit = 1;  // one key a page, so the report reads every page
  await store.put("failed/2026-10-04T22:20:00.000Z/a.publick.org", "", { metadata: { run: "2026-10-04T21:35:00.000Z", message: "x" } });
  await store.put("failed/2026-10-04T22:33:00.000Z/b.publick.org", "", { metadata: { run: "2026-10-04T22:35:00.000Z", message: "y" } });
  await store.put("failed-hours/2026-10-04T22", "");
  const env = { ...digestEnv("", null, store), DIGEST_QUEUE: fakeQueue() };
  const first = await sendDigests(env, at("2026-10-04T22:35:00Z")).catch((e) => e);
  assert.ok(first.errors.length === 1 && /a\.publick\.org/.test(first.message));
  // Not marked reported until the report is made: the next run reads it again.
  assert.equal(store.data.get(REPORTED_KEY), undefined);
  await markReported(env, first.reportedUntil);
  await assert.rejects(sendDigests(env, at("2026-10-04T23:35:00Z")), (e) => e.errors.length === 1 && /b\.publick\.org/.test(e.message));
  await markReported(env, "2026-10-04T23:30:00.000Z");
  assert.equal((await sendDigests(env, at("2026-10-05T00:35:00Z"))).length, 1);
  assert.equal(store.data.get(REPORTED_KEY), "2026-10-05T00:30:00.000Z");
});

test("a report of many failures is cut short to fit in a GitHub comment, and marked reported once it's made", async () => {
  withButtondown({});
  const store = fakeStore({ [TOWNS_KEY]: "a.publick.org" });
  for (let i = 0; i < 500; i++) {
    await store.put(`failed/2026-10-04T22:0${i % 10}:00.000Z/town-${i}.publick.org`, "",
      { metadata: { run: "2026-10-04T21:35:00.000Z", message: `its feed: HTTP 503 ${"x".repeat(900)}` } });
  }
  await store.put("failed-hours/2026-10-04T22", "");
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 4 }]];
  routes["POST /repos/publick-org/publick.org/issues/4/comments"] = [201, {}];
  const env = { ...digestEnv("", null, store), DIGEST_QUEUE: fakeQueue() };
  await assert.rejects(onSchedule({ cron: DIGEST_CRON, scheduledTime: at("2026-10-04T22:35:00Z").getTime() }, env));
  const posted = calls.find((c) => c.path === "/repos/publick-org/publick.org/issues/4/comments");
  assert.ok(posted.body.body.length < 65_536);
  assert.match(posted.body.body, /- and 420 more/);
  assert.equal(store.data.get(REPORTED_KEY), "2026-10-04T22:30:00.000Z");
});

test("a report GitHub refuses leaves the failures for the next run", async () => {
  withButtondown({});
  const store = fakeStore({ [TOWNS_KEY]: "a.publick.org" });
  await store.put("failed/2026-10-04T22:00:00.000Z/b.publick.org", "", { metadata: { run: "2026-10-04T21:35:00.000Z", message: "x" } });
  await store.put("failed-hours/2026-10-04T22", "");
  routes["GET /repos/publick-org/publick.org/issues"] = [500, {}];
  const env = { ...digestEnv("", null, store), DIGEST_QUEUE: fakeQueue() };
  await assert.rejects(onSchedule({ cron: DIGEST_CRON, scheduledTime: at("2026-10-04T22:35:00Z").getTime() }, env));
  assert.equal(store.data.get(REPORTED_KEY), undefined);
});

test("a town whose tries all stopped, or whose message came too late, is recorded as not reached", async () => {
  withButtondown({});
  const store = fakeStore();
  const env = { ...digestEnv("", null, store), DIGEST_QUEUE: fakeQueue() };
  const dead = queueBatch([{ host: "a.publick.org", at: "2026-10-04T21:35:00.000Z" }], DIGEST_DEAD_LETTER_QUEUE, 4);
  await sendQueued(dead, env, at("2026-10-04T21:50:00Z"));
  const late = queueBatch([{ host: "b.publick.org", at: "2026-10-04T21:35:00.000Z" }]);
  await sendQueued(late, env, at("2026-10-04T22:40:00Z"));
  const bad = queueBatch([{ nothing: true }]);
  await sendQueued(bad, env, at("2026-10-04T21:50:00Z"));
  assert.ok([dead, late, bad].every((b) => b.messages[0].acked));
  assert.match(store.metadata.get("failed/2026-10-04T21:50:00.000Z/a.publick.org").message, /not reached: its tries in the queue all stopped/);
  assert.match(store.metadata.get("failed/2026-10-04T22:40:00.000Z/b.publick.org").message, /not reached: its message came 65 minutes/);
  // Reported together, in one line that counts them.
  const { errors } = await reportedFailuresFor(env, at("2026-10-04T23:35:00Z"));
  assert.equal(errors.length, 1);
  assert.match(errors[0].message, /^2 towns weren't reached by the queue's consumer .*: a\.publick\.org, b\.publick\.org\./);
  assert.equal(calls.length, 0);
});

test("the scheduler's Worker hands the queue's batches to the digest's consumer", async () => {
  withButtondown({});
  const store = fakeStore();
  const batch = queueBatch([{ host: "a.publick.org", at: "2020-01-01T00:00:00.000Z" }]);
  await worker.queue(batch, { ...digestEnv("", null, store) });
  assert.ok(batch.messages[0].acked);
  assert.equal([...store.data.keys()].filter((k) => k.startsWith("failed/")).length, 1);
});

test("the newest issue in a feed, with the site's name and its body unescaped", () => {
  const issue = newestIssue(digestFeed("Gloucester Publick", "Week of October 5, 2026",
    "https://gloucester-ma.publick.org/digest/2026-10-05/", DUE, BODY));
  assert.equal(issue.subject, "Gloucester Publick: Week of October 5, 2026");
  assert.equal(issue.due.toISOString(), "2026-10-04T21:30:00.000Z");
  assert.equal(issue.body, BODY);
  assert.equal(newestIssue('<rss version="2.0"><channel>\n<title>X: Weekly digest</title></channel></rss>'), null);
});

test("a test is a draft, sent at once to the addresses given and no subscriber", async () => {
  withButtondown({ "POST /emails": [201, { id: "em_test" }], "POST /emails/em_test/send-draft": [200, {}] });
  const issue = newestIssue(digestFeed("Gloucester Publick", "Week of October 5, 2026",
    "https://gloucester-ma.publick.org/digest/2026-10-05/", DUE, BODY));
  assert.equal(await sendTest("send-key", issue, ["a@example.org"]), "[Test] Gloucester Publick: Week of October 5, 2026");
  const [made, sent] = calls;
  assert.equal(made.body.status, "draft");
  assert.equal(made.body.template, "naked");
  assert.equal(made.body.subject, "[Test] Gloucester Publick: Week of October 5, 2026");
  assert.equal(made.body.body, `<!-- buttondown-editor-mode: fancy -->\n${BODY}`);
  // Not the issue's slug (Sunday's email takes it), nor its readers.
  assert.ok(!("slug" in made.body) && !("filters" in made.body));
  assert.equal(made.body.archival_mode, "disabled");
  assert.equal(sent.method, "POST");
  assert.equal(sent.path, "/emails/em_test/send-draft");
  assert.deepEqual(sent.body, { recipients: ["a@example.org"] });
  await assert.rejects(sendTest("send-key", issue, []), /no addresses/);
});

test("a test's subject is never taken for the issue sent", async () => {
  // Sunday's send finds an email already sent by its subject: a test's isn't it.
  withButtondown({ "GET /emails": [200, { results: [{ subject: `${TEST_PREFIX}Gloucester Publick: Week of October 5, 2026`, status: "draft" }], next: null }],
                   "GET /tags": [200, TAGS], "POST /emails": [201, { id: "em_1" }] });
  const [result] = await sendDigests(digestEnv(), at("2026-10-04T21:35:00Z"));
  assert.equal(result.done, "sent");
});

test("earlier tests' drafts are deleted, but not one still sending, nor any other draft", async () => {
  withButtondown({
    "GET /emails": [200, { results: [
      { id: "em_old", subject: "[Test] Gloucester Publick: Week of October 5, 2026", creation_date: "2026-10-04T20:00:00Z" },
      { id: "em_new", subject: "[Test] Malden Publick: Week of October 5, 2026", creation_date: "2026-10-04T21:31:00Z" },
      { id: "em_mine", subject: "A draft of someone's", creation_date: "2026-10-01T00:00:00Z" },
    ], next: null }],
    "DELETE /emails/em_old": [204, null],
  });
  assert.equal(await deleteTests("send-key", at("2026-10-04T21:35:00Z")), 1);
  assert.equal(new URL(`https://x${calls[0].path}`).searchParams.get("status"), "draft");
  assert.deepEqual(calls.filter((c) => c.method === "DELETE").map((c) => c.path), ["/emails/em_old"]);
});

test("the test command sends a built site's issue, and never prints the addresses", async () => {
  const { mkdtemp, writeFile } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const feed = join(await mkdtemp(join(tmpdir(), "digest-test-")), "feed.xml");
  await writeFile(feed, digestFeed("Gloucester Publick", "Week of October 5, 2026",
    "https://gloucester-ma.publick.org/digest/2026-10-05/", DUE, BODY));
  withButtondown({ "GET /emails": [200, { results: [], next: null }], "POST /emails": [201, { id: "em_test" }],
                   "POST /emails/em_test/send-draft": [200, {}] });
  const printed = [];
  const log = console.log;
  console.log = (line) => printed.push(line);
  try {
    await digestTest([feed], { BUTTONDOWN_SEND_KEY: "send-key", DIGEST_TEST_RECIPIENTS: "a@example.org, b@example.org" });
  } finally {
    console.log = log;
  }
  assert.deepEqual(calls.at(-1).body, { recipients: ["a@example.org", "b@example.org"] });
  assert.deepEqual(printed, ['Sent "[Test] Gloucester Publick: Week of October 5, 2026" to 2 addresses.']);
  await assert.rejects(digestTest([feed], { BUTTONDOWN_SEND_KEY: "send-key" }), /DIGEST_TEST_RECIPIENTS isn't set/);
  await assert.rejects(digestTest(["not a host!"], { BUTTONDOWN_SEND_KEY: "k", DIGEST_TEST_RECIPIENTS: "a@example.org" }),
    /neither a feed file nor a site's hostname/);
});

test("the digest's Cron Trigger names its days, as Cloudflare takes them", () => {
  // Cloudflare numbers days 1 (Sunday) to 7 and refused "0,1" (2026-10-06); names mean the same everywhere.
  const days = DIGEST_CRON.split(" ")[4];
  assert.match(days, /^(SUN|MON|TUE|WED|THU|FRI|SAT)(,(SUN|MON|TUE|WED|THU|FRI|SAT))*$/);
  assert.equal(DIGEST_CRON.split(" ").length, 5);
});

// ---- The hourly uptime check ----

const SITEMAP = `<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://publick.org/sitemap-home.xml</loc></sitemap>
  <sitemap><loc>https://gloucester-ma.publick.org/sitemap.xml</loc></sitemap>
  <sitemap><loc>https://malden-ma.publick.org/sitemap.xml</loc></sitemap>
</sitemapindex>`;
const PAGE = "<!doctype html><html><body>Publick</body></html>";

// The sites Worker: the sitemap, and each homepage as `pages` says (host -> [status, body], or a list of them in turn).
function sitesEnv(pages = {}, sitemapStatus = 200) {
  const seen = {};
  return {
    ...env(),
    SITES: {
      fetch: async (url) => {
        if (url === "https://publick.org/sitemap.xml") return new Response(SITEMAP, { status: sitemapStatus });
        const host = new URL(url).host;
        const answers = pages[host] || [[200, PAGE]];
        const list = Array.isArray(answers[0]) ? answers : [answers];
        const [status, body] = list[Math.min(seen[host] = (seen[host] ?? -1) + 1, list.length - 1)];
        if (status === "throw") throw new Error(body);
        return new Response(body, { status });
      },
    },
  };
}
const noWait = async () => {};

test("the sites to check: the homepage and each town in the sitemap", async () => {
  assert.deepEqual(await siteHosts(sitesEnv()), ["publick.org", "gloucester-ma.publick.org", "malden-ma.publick.org"]);
});

test("a site down is one that fails twice; once is a blip", async () => {
  const blip = sitesEnv({ "malden-ma.publick.org": [[503, "temporarily unavailable"], [200, PAGE]] });
  assert.deepEqual(await downSites(blip, noWait), []);
  const down = sitesEnv({
    "malden-ma.publick.org": [503, "This page is temporarily unavailable."],
    "gloucester-ma.publick.org": ["throw", "manifest format 2, this Worker reads 1"],
  });
  assert.deepEqual(await downSites(down, noWait), [
    { host: "gloucester-ma.publick.org", problem: "manifest format 2, this Worker reads 1" },
    { host: "malden-ma.publick.org", problem: "HTTP 503" },
  ]);
  assert.deepEqual(await downSites(sitesEnv({ "publick.org": [200, "<html>"] }), noWait),
    [{ host: "publick.org", problem: "an empty or partial page" }]);
  assert.deepEqual(await downSites(sitesEnv({}, 500), noWait),
    [{ host: "publick.org", problem: "its sitemap didn't load (https://publick.org/sitemap.xml: HTTP 500)" }]);
});

test("a site down opens one issue, assigned, naming it", async () => {
  routes["POST /repos/publick-org/publick.org/labels"] = [201, {}];
  routes["POST /repos/publick-org/publick.org/issues"] = [201, { number: 9 }];
  await watchSites(sitesEnv({ "malden-ma.publick.org": [503, ""] }), NOW, noWait);
  const issue = calls.find((c) => c.method === "POST" && c.path === "/repos/publick-org/publick.org/issues");
  assert.equal(issue.body.title, "malden-ma.publick.org isn't loading");
  assert.deepEqual(issue.body.labels, [DOWN_LABEL]);
  assert.deepEqual(issue.body.assignees, ["alerts-account"]);
  assert.match(issue.body.body, /^- malden-ma\.publick\.org: HTTP 503$/m);
});

test("while sites are down, the issue changes only when the list does", async () => {
  const body = "These Publick sites aren't loading:\n\n- malden-ma.publick.org: HTTP 503\n";
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 9, body }]];
  await watchSites(sitesEnv({ "malden-ma.publick.org": [503, ""] }), NOW, noWait);
  assert.deepEqual(calls.map((c) => c.method), ["GET"]);
  routes["PATCH /repos/publick-org/publick.org/issues/9"] = [200, {}];
  await watchSites(sitesEnv({ "malden-ma.publick.org": [503, ""], "publick.org": [503, ""] }), NOW, noWait);
  const update = calls.find((c) => c.method === "PATCH");
  assert.match(update.body.body, /- publick\.org: HTTP 503\n- malden-ma\.publick\.org: HTTP 503/);
});

test("every site loading again closes the issue", async () => {
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 9, body: "- malden-ma.publick.org: HTTP 503" }]];
  routes["POST /repos/publick-org/publick.org/issues/9/comments"] = [201, {}];
  routes["PATCH /repos/publick-org/publick.org/issues/9"] = [200, {}];
  await watchSites(sitesEnv(), NOW, noWait);
  assert.deepEqual(calls.find((c) => c.method === "PATCH").body, { state: "closed", state_reason: "completed" });
});

test("the uptime check's Cron Trigger checks the sites and starts no run", async () => {
  await onSchedule({ scheduledTime: NOW.getTime(), cron: UPTIME_CRON }, sitesEnv());
  assert.ok(!calls.some((c) => c.path.endsWith("/dispatches")));
  assert.deepEqual(calls.map((c) => `${c.method} ${c.path.split("?")[0]}`), ["GET /repos/publick-org/publick.org/issues"]);
});

// Search Console (search.js): a service account with a key made for the test, and Google's two APIs recorded.
async function serviceAccount() {
  const keys = await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true, ["sign", "verify"]);
  const der = Buffer.from(await crypto.subtle.exportKey("pkcs8", keys.privateKey)).toString("base64");
  const pem = `-----BEGIN PRIVATE KEY-----\n${der.match(/.{1,64}/g).join("\n")}\n-----END PRIVATE KEY-----\n`;
  return {
    publicKey: keys.publicKey,
    json: JSON.stringify({ client_email: "sitemaps@example.iam.gserviceaccount.com", private_key: pem,
      token_uri: "https://oauth2.googleapis.com/token" }),
  };
}

// Google's answers: the token, and Search Console's sitemaps (`known`); each call recorded in `google`.
let google;
function googleApis(known, { listStatus = 200 } = {}) {
  google = [];
  const github = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    if (!url.startsWith("https://oauth2.googleapis.com/") && !url.startsWith(SEARCH_CONSOLE)) return github(url, init);
    const method = init.method || "GET";
    google.push({ method, url, body: init.body ? String(init.body) : null, headers: init.headers || {} });
    if (url === "https://oauth2.googleapis.com/token") return Response.json({ access_token: "google-token" });
    if (method === "GET") {
      return listStatus === 200 ? Response.json({ sitemap: known.map((path) => ({ path })) })
        : new Response("forbidden", { status: listStatus });
    }
    return new Response(null, { status: 204 });
  };
}

const SITEMAPS = `${SEARCH_CONSOLE}/sites/sc-domain%3Apublick.org/sitemaps`;

test("the network's sitemaps: the index, and each one it lists", async () => {
  assert.deepEqual(await networkSitemaps(sitesEnv()), [
    "https://publick.org/sitemap.xml", "https://publick.org/sitemap-home.xml",
    "https://gloucester-ma.publick.org/sitemap.xml", "https://malden-ma.publick.org/sitemap.xml",
  ]);
});

test("only the sitemaps Search Console doesn't have are submitted", async () => {
  const account = await serviceAccount();
  googleApis(["https://publick.org/sitemap.xml", "https://publick.org/sitemap-home.xml",
    "https://gloucester-ma.publick.org/sitemap.xml"]);
  const result = await submitSitemaps({ ...sitesEnv(), GSC_SERVICE_ACCOUNT_JSON: account.json }, NOW);
  assert.deepEqual(result, { submitted: ["https://malden-ma.publick.org/sitemap.xml"] });
  assert.deepEqual(google.map((c) => `${c.method} ${c.url}`), [
    "POST https://oauth2.googleapis.com/token",
    `GET ${SITEMAPS}`,
    `PUT ${SITEMAPS}/https%3A%2F%2Fmalden-ma.publick.org%2Fsitemap.xml`,
  ]);
  assert.ok(google.slice(1).every((c) => c.headers.Authorization === "Bearer google-token"));
});

test("the token is asked for with a JWT the service account signed", async () => {
  const account = await serviceAccount();
  googleApis([]);
  await submitSitemaps({ ...sitesEnv(), GSC_SERVICE_ACCOUNT_JSON: account.json }, NOW);
  const form = new URLSearchParams(google[0].body);
  assert.equal(form.get("grant_type"), "urn:ietf:params:oauth:grant-type:jwt-bearer");
  const [header, claims, signature] = form.get("assertion").split(".");
  const decode = (part) => JSON.parse(Buffer.from(part, "base64url").toString());
  assert.deepEqual(decode(header), { alg: "RS256", typ: "JWT" });
  const iat = NOW.getTime() / 1000;
  assert.deepEqual(decode(claims), { iss: "sitemaps@example.iam.gserviceaccount.com",
    scope: "https://www.googleapis.com/auth/webmasters", aud: "https://oauth2.googleapis.com/token", iat, exp: iat + 3600 });
  assert.ok(await crypto.subtle.verify("RSASSA-PKCS1-v1_5", account.publicKey, Buffer.from(signature, "base64url"),
    new TextEncoder().encode(`${header}.${claims}`)));
  assert.equal(google.filter((c) => c.method === "PUT").length, 4);
});

test("without the service account's key, nothing is read or submitted", async () => {
  googleApis([]);
  const result = await submitSitemaps(sitesEnv(), NOW);
  assert.deepEqual(result.submitted, []);
  assert.deepEqual(google, []);
});

test("a daily run's start submits new sitemaps; Search Console refusing fails the invocation, not the run", async () => {
  const account = await serviceAccount();
  routes["POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches"] = [204, null];
  googleApis([], { listStatus: 403 });
  const scheduler = { ...sitesEnv(), SITES: { fetch: async (url) => (url === "https://publick.org/status/"
    ? new Response(statusPage("2026-10-02T11:40:00+00:00")) : sitesEnv().SITES.fetch(url)) } };
  await assert.rejects(onSchedule({ scheduledTime: NOW.getTime() }, { ...scheduler, GSC_SERVICE_ACCOUNT_JSON: account.json }),
    /listing Search Console's sitemaps: HTTP 403/);
  assert.ok(calls.some((c) => c.path.endsWith("/dispatches")));
  googleApis([]);
  const [, , search] = await onSchedule({ scheduledTime: NOW.getTime() }, { ...scheduler, GSC_SERVICE_ACCOUNT_JSON: account.json });
  assert.equal(search.submitted.length, 4);
});
