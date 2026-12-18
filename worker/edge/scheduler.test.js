// Run with: node --test worker/edge/scheduler.test.js
import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { afterEach, beforeEach, test } from "node:test";

import { DOWN_LABEL } from "../scheduler.js";
import {
  QUEUE_BATCH, STALE_MINUTES, UPTIME_BATCH, githubToken, homeCheckDue, hostProblem, makeMarks, makeScheduler, sitemapFailure,
} from "./scheduler-jobs.mjs";

const AT = "2026-12-11T09:05:00Z";
const NOW = new Date("2026-12-11T09:05:20Z");
const ENV = {
  SCHEDULER_MODE: "on",
  REPOSITORY: "publick-org/publick.org",
  WORKFLOW: "network.yml",
  BRANCH: "main",
  ENGINE_REPOSITORY: "publick-org/publick-engine",
  RELEASE_WORKFLOW: "release.yml",
  ENGINE_WORKFLOW: "engine.yml",
  RECORDINGS_WORKFLOW: "recordings.yml",
  ARCHIVE_WORKFLOW: "archive.yml",
  ALERT_ASSIGNEE: "alerts-account",
};

// The marks table in memory, answering the document client's put, update and delete as makeMarks sends them.
function fakeDb() {
  const items = new Map();
  const failed = () => Object.assign(new Error("The conditional request failed"), { name: "ConditionalCheckFailedException" });
  return {
    items,
    async put({ Item, ConditionExpression }) {
      if (ConditionExpression && items.has(Item.pk)) throw failed();
      items.set(Item.pk, { ...Item });
    },
    async get({ Key }) {
      return { Item: items.has(Key.pk) ? structuredClone(items.get(Key.pk)) : undefined };
    },
    async delete({ Key }) {
      items.delete(Key.pk);
    },
    async update({ Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues }) {
      const item = items.get(Key.pk) || { pk: Key.pk };
      if (ConditionExpression === "attribute_not_exists(reported)" && item.reported) throw failed();
      if (UpdateExpression === "ADD done :batch SET expires = if_not_exists(expires, :expires)") {
        item.done = new Set([...(item.done || []), ...ExpressionAttributeValues[":batch"]]);
        item.expires ??= ExpressionAttributeValues[":expires"];
      } else if (UpdateExpression === "REMOVE reported") {
        delete item.reported;
      } else if (UpdateExpression === "SET reported = :yes") {
        item.reported = true;
      } else {
        throw new Error(`unexpected update ${UpdateExpression}`);
      }
      items.set(Key.pk, item);
      return { Attributes: structuredClone(item) };
    },
  };
}

// The web, recorded: GitHub's API from `routes` ("METHOD path" -> [status, body]), and each site's robots.txt
// from `sites` (host -> [status, body], or a function giving it); every call in `calls`.
let calls;
let routes;
let sites;
const realFetch = globalThis.fetch;

beforeEach(() => {
  calls = [];
  routes = {};
  sites = {};
  globalThis.fetch = async (url, init = {}) => {
    const method = init.method || "GET";
    calls.push({ url, method, body: init.body ? JSON.parse(init.body) : null, headers: init.headers });
    if (new URL(url).host === "api.github.com") {
      const path = url.replace("https://api.github.com", "").split("?")[0];
      const [status, body] = routes[`${method} ${path}`] || [200, []];
      return new Response(status === 204 ? null : JSON.stringify(body), { status });
    }
    const { host, pathname } = new URL(url);
    let answer = sites[`${host}${pathname}`] || sites[host];
    if (typeof answer === "function") answer = answer();
    if (!answer) throw new TypeError("fetch failed");
    return new Response(answer[1], { status: answer[0] });
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

const ROBOTS = [200, "User-agent: *\nAllow: /\n"];

function sitemap(hosts) {
  return `<?xml version="1.0"?><sitemapindex>` +
    `<sitemap><loc>https://publick.org/sitemap-home.xml</loc></sitemap>` +
    hosts.map((h) => `<sitemap><loc>https://${h}/sitemap.xml</loc></sitemap>`).join("") + "</sitemapindex>";
}

function scheduler({ env = {}, secrets = { github: "token", searchConsole: "" }, db = fakeDb(), queued = [], now = NOW } = {}) {
  const lines = [];
  const asked = { secrets: 0 };
  const made = makeScheduler({
    env: { ...ENV, ...env },
    secrets: async () => { asked.secrets += 1; return secrets; },
    enqueue: async (bodies) => {
      assert.ok(bodies.length <= QUEUE_BATCH);
      queued.push(...bodies);
    },
    marks: makeMarks({ db, table: "marks", now: () => now }),
    now: () => now,
    log: (line) => lines.push(line),
    sleep: async () => {},
  });
  return { ...made, lines, asked, db, queued };
}

const dispatches = () => calls.filter((c) => c.method === "POST" && c.url.endsWith("/dispatches"));

test("dry: says what it would start, and touches neither GitHub nor the secrets", async () => {
  const s = scheduler({ env: { SCHEDULER_MODE: "dry" } });
  for (const job of ["release", "engine", "daily", "recordings", "archive", "coverage", "home"]) await s.run({ job, at: AT });
  assert.equal(calls.length, 0);
  assert.equal(s.asked.secrets, 0);
  assert.match(s.lines[0], /^DRY: would start publick-org\/publick-engine's release\.yml \(release at 2026-12-11 09:05 UTC\)$/);
  assert.match(s.lines[2], /^DRY: would start a daily run of publick-org\/publick\.org's network\.yml/);
});

test("anything but \"on\" is dry", async () => {
  const s = scheduler({ env: { SCHEDULER_MODE: undefined } });
  await s.run({ job: "engine", at: AT });
  assert.equal(calls.length, 0);
});

test("starts each job's workflow in its repository", async () => {
  const s = scheduler();
  for (const job of ["release", "engine", "recordings", "archive", "coverage"]) await s.run({ job, at: AT });
  assert.deepEqual(dispatches().map((c) => c.url.replace("https://api.github.com/repos/", "")), [
    "publick-org/publick-engine/actions/workflows/release.yml/dispatches",
    "publick-org/publick.org/actions/workflows/engine.yml/dispatches",
    "publick-org/publick.org/actions/workflows/recordings.yml/dispatches",
    "publick-org/publick.org/actions/workflows/archive.yml/dispatches",
    "publick-org/publick.org/actions/workflows/coverage.yml/dispatches",
  ]);
  assert.deepEqual(dispatches()[0].body, { ref: "main" });
  assert.equal(dispatches()[0].headers.Authorization, "Bearer token");
});

test("a schedule delivered twice starts its workflow once", async () => {
  const db = fakeDb();
  const first = scheduler({ db });
  const again = scheduler({ db });
  assert.deepEqual(await first.run({ job: "release", at: AT }), { job: "release", started: true });
  assert.deepEqual(await again.run({ job: "release", at: AT }), { job: "release", started: false });
  assert.equal(dispatches().length, 1);
  assert.match(again.lines[0], /was started already/);
  // The next day's is its own.
  await again.run({ job: "release", at: "2026-12-12T08:20:00Z" });
  assert.equal(dispatches().length, 2);
});

test("a start GitHub refuses gives its claim back, so the next try starts it", async () => {
  const db = fakeDb();
  routes["POST /repos/publick-org/publick.org/actions/workflows/engine.yml/dispatches"] = [500, { message: "oops" }];
  await assert.rejects(scheduler({ db }).run({ job: "engine", at: AT }), /engine\.yml: HTTP 500/);
  assert.equal(db.items.size, 0);
  routes["POST /repos/publick-org/publick.org/actions/workflows/engine.yml/dispatches"] = [204, null];
  assert.equal((await scheduler({ db }).run({ job: "engine", at: AT })).started, true);
});

test("no token: nothing is claimed or started", async () => {
  const db = fakeDb();
  await assert.rejects(scheduler({ db, secrets: { github: "" } }).run({ job: "daily", at: AT }), /GitHub token isn't set/);
  assert.equal(db.items.size, 0);
  assert.equal(calls.length, 0);
});

test("a daily run's start, and new sitemaps skipped without Search Console's key", async () => {
  const s = scheduler();
  await s.run({ job: "daily", at: AT });
  assert.deepEqual(dispatches().map((c) => c.body), [{ ref: "main", inputs: { daily: "true" } }]);
  assert.match(s.lines.at(-1), /^Sitemaps: GSC_SERVICE_ACCOUNT_JSON isn't set$/);
});

test("sitemaps failing fail the invocation but keep the claim: the try again submits them without starting the run twice", async () => {
  const db = fakeDb();
  const s = scheduler({ db, secrets: { github: "token", searchConsole: '{"token_uri": "https://oauth2.example/token"}' } });
  sites["publick.org/sitemap.xml"] = [503, "down"];
  await assert.rejects(s.run({ job: "daily", at: AT }), /^Error: submitting sitemaps to Search Console: the network's sitemap index didn't load \(HTTP 503\)$/);
  assert.equal(s.lines.at(-1), "FAILED: submitting sitemaps to Search Console: the network's sitemap index didn't load (HTTP 503)");
  const again = scheduler({ db });
  assert.deepEqual(await again.run({ job: "daily", at: AT }), { job: "daily", started: false });
  assert.match(again.lines.at(-1), /^Sitemaps: /);
  assert.equal(dispatches().length, 1);
});

test("a malformed key is logged without its contents, and the run still starts", async () => {
  const s = scheduler({ secrets: { github: "token", searchConsole: '{"private_key": "SECRET' } });
  await s.run({ job: "daily", at: AT });
  assert.equal(dispatches().length, 1);
  assert.ok(s.lines.some((l) => l === "FAILED: the Search Console key isn't valid JSON: sitemaps aren't submitted"));
  assert.ok(!s.lines.join("\n").includes("SECRET"));
  await assert.rejects(githubToken('{"app_id": 1, "private_key": "SECRET'), (e) => !e.message.includes("SECRET"));
});

test("live, a schedule's invocation without its time is refused", async () => {
  await assert.rejects(scheduler().run({ job: "release" }), /needs its schedule's time/);
  assert.equal(calls.length, 0);
});

test("an unknown job, or a time that isn't one, is an error", async () => {
  await assert.rejects(scheduler().run({ job: "digest", at: AT }), /no job "digest"/);
  await assert.rejects(scheduler().run({ job: "daily", at: "soon" }), /isn't a time/);
});

test("the uptime run puts the sites on the queue in batches", async () => {
  const towns = Array.from({ length: 2 * UPTIME_BATCH + 7 }, (_, i) => `town-${i}.publick.org`);
  sites["publick.org/sitemap.xml"] = [200, sitemap(towns)];
  const s = scheduler();
  const result = await s.run({ job: "uptime", at: "2026-12-11T09:50:00Z" });
  assert.deepEqual(result, { job: "uptime", sites: towns.length + 1, batches: 3 });
  assert.deepEqual(s.queued.map((b) => [b.batch, b.total, b.hosts.length]), [[0, 3, 50], [1, 3, 50], [2, 3, 8]]);
  assert.equal(s.queued[0].hosts[0], "publick.org");
  assert.equal(s.queued[0].run, "2026-12-11T09:50:00.000Z");
  // Only the sitemap was read: no site is loaded by the run itself.
  assert.deepEqual(calls.map((c) => c.url), ["https://publick.org/sitemap.xml"]);
});

test("a sitemap that doesn't load is reported as the homepage down", async () => {
  sites["publick.org/sitemap.xml"] = [503, "down"];
  routes[`GET /repos/publick-org/publick.org/issues`] = [200, []];
  const s = scheduler();
  const { down } = await s.run({ job: "uptime", at: "2026-12-11T09:50:00Z" });
  assert.deepEqual(down, [{ host: "publick.org", problem: "its sitemap didn't load (https://publick.org/sitemap.xml: HTTP 503)" }]);
  assert.equal(s.queued.length, 0);
  assert.equal(calls.filter((c) => c.method === "POST" && c.url.endsWith("/issues")).length, 1);
  // Delivered twice: reported once.
  await scheduler({ db: s.db }).run({ job: "uptime", at: "2026-12-11T09:50:00Z" });
  assert.equal(calls.filter((c) => c.method === "POST" && c.url.endsWith("/issues")).length, 1);
});

test("an issue GitHub refuses is written by the batch's try again", async () => {
  const run = "2026-12-11T09:50:00.000Z";
  const db = fakeDb();
  sites["a.publick.org"] = [503, ""];
  routes["GET /repos/publick-org/publick.org/issues"] = [500, { message: "oops" }];
  const now = new Date("2026-12-11T09:51:00Z");
  await assert.rejects(scheduler({ db, now }).check({ run, batch: 0, total: 1, hosts: ["a.publick.org"] }), /HTTP 500/);
  routes["GET /repos/publick-org/publick.org/issues"] = [200, []];
  const { down } = await scheduler({ db, now }).check({ run, batch: 0, total: 1, hosts: ["a.publick.org"] });
  assert.equal(down.length, 1);
  assert.equal(calls.filter((c) => c.method === "POST" && c.url.endsWith("/repos/publick-org/publick.org/issues")).length, 1);
});

test("each batch is checked on its own; the one that completes the run writes the issue", async () => {
  const run = "2026-12-11T09:50:00.000Z";
  const now = new Date("2026-12-11T09:51:00Z");
  const db = fakeDb();
  sites["a.publick.org"] = ROBOTS;
  sites["b.publick.org"] = [503, "Try again shortly"];
  sites["c.publick.org"] = ROBOTS;
  let tries = 0;
  sites["d.publick.org"] = () => (++tries === 1 ? [500, ""] : ROBOTS); // down once, then up: not reported
  const first = await scheduler({ db, now }).check({ run, batch: 0, total: 2, hosts: ["a.publick.org", "b.publick.org"] });
  assert.deepEqual(first, { batch: 0, down: [{ host: "b.publick.org", problem: "HTTP 503" }] });
  assert.equal(calls.filter((c) => new URL(c.url).host === "api.github.com").length, 0);

  const s = scheduler({ db, now });
  const { down } = await s.check({ run, batch: 1, total: 2, hosts: ["c.publick.org", "d.publick.org"] });
  assert.deepEqual(down, [{ host: "b.publick.org", problem: "HTTP 503" }]);
  const opened = calls.find((c) => c.method === "POST" && c.url.endsWith("/repos/publick-org/publick.org/issues"));
  assert.equal(opened.body.title, "b.publick.org isn't loading");
  assert.deepEqual(opened.body.labels, [DOWN_LABEL]);
  assert.match(opened.body.body, /as of 2026-12-11 09:50 UTC \(each tried twice, from AWS, at \/robots\.txt\)/);
  assert.ok(calls.some((c) => c.url === "https://b.publick.org/robots.txt"));

  // A batch delivered again after the report doesn't write it again.
  const again = await scheduler({ db, now }).check({ run, batch: 1, total: 2, hosts: ["c.publick.org"] });
  assert.equal(again.batch, 1);
  assert.equal(calls.filter((c) => c.method === "POST" && c.url.endsWith("/issues")).length, 1);
});

test("every site up closes the open issue", async () => {
  sites["a.publick.org"] = ROBOTS;
  routes["GET /repos/publick-org/publick.org/issues"] = [200, [{ number: 7, body: "- a.publick.org: HTTP 503" }]];
  const s = scheduler({ now: new Date("2026-12-11T09:52:00Z") });
  await s.check({ run: "2026-12-11T09:50:00.000Z", batch: 0, total: 1, hosts: ["a.publick.org"] });
  assert.deepEqual(calls.filter((c) => c.method === "PATCH").map((c) => c.body), [{ state: "closed", state_reason: "completed" }]);
});

test("dry: the check logs what's down and writes no issue", async () => {
  sites["a.publick.org"] = [404, "Not found"];
  const s = scheduler({ env: { SCHEDULER_MODE: "dry" }, now: new Date("2026-12-11T09:52:00Z") });
  const result = await s.check({ run: "2026-12-11T09:50:00.000Z", batch: 0, total: 1, hosts: ["a.publick.org"] });
  assert.equal(result.dry, true);
  assert.match(s.lines.at(-1), /down: a\.publick\.org \(HTTP 404\)/);
  assert.equal(calls.filter((c) => new URL(c.url).host === "api.github.com").length, 0);
  assert.equal(s.asked.secrets, 0);
});

test("a batch that arrives too late isn't checked", async () => {
  const now = new Date(Date.parse("2026-12-11T09:50:00Z") + (STALE_MINUTES + 1) * 60_000);
  const s = scheduler({ now });
  assert.deepEqual(await s.check({ run: "2026-12-11T09:50:00.000Z", batch: 0, total: 1, hosts: ["a.publick.org"] }), { stale: true });
  assert.equal(calls.length, 0);
  assert.match(s.lines.at(-1), /^FAILED: uptime 2026-12-11 09:50 UTC: batch 0 of 1 came too late/);
});

test("a site's problem: its status, a wrong robots.txt, or no answer", async () => {
  sites["ok.publick.org"] = ROBOTS;
  sites["err.publick.org"] = [500, "error"];
  sites["page.publick.org"] = [200, "<html>a page</html>"];
  assert.equal(await hostProblem("ok.publick.org"), null);
  assert.equal(await hostProblem("err.publick.org"), "HTTP 500");
  assert.equal(await hostProblem("page.publick.org"), "an empty or wrong robots.txt");
  assert.equal(await hostProblem("gone.publick.org"), "fetch failed");
  assert.equal(await hostProblem("page.publick.org", "/"), null);
});

test("the batches report once, in order, however often each is written", async () => {
  const marks = makeMarks({ db: fakeDb(), table: "marks" });
  assert.equal(await marks.batchDone("r", 1, 2, [{ host: "b", problem: "x" }]), null);
  assert.equal(await marks.batchDone("r", 1, 2, [{ host: "b", problem: "x" }]), null);
  assert.deepEqual(await marks.batchDone("r", 0, 2, [{ host: "a", problem: "y" }]),
    [{ host: "a", problem: "y" }, { host: "b", problem: "x" }]);
  assert.equal(await marks.batchDone("r", 0, 2, []), null);
});

test("a GitHub token is used as it is", async () => {
  assert.equal(await githubToken(" github_pat_abc \n"), "github_pat_abc");
  assert.equal(calls.length, 0);
});

test("a GitHub App's key makes an installation token, kept until near its end", async () => {
  const { privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const key = JSON.stringify({ app_id: 123, installation_id: 456, private_key: privateKey.export({ type: "pkcs1", format: "pem" }) });
  const now = new Date("2026-12-11T09:00:00Z");
  routes["POST /app/installations/456/access_tokens"] = [201, { token: "ghs_installation", expires_at: "2026-12-11T10:00:00Z" }];
  assert.equal(await githubToken(key, now), "ghs_installation");
  const jwt = calls[0].headers.Authorization.replace("Bearer ", "").split(".");
  assert.equal(jwt.length, 3);
  assert.equal(JSON.parse(Buffer.from(jwt[1], "base64url")).iss, "123");
  assert.equal(await githubToken(key, new Date("2026-12-11T09:50:00Z")), "ghs_installation");
  assert.equal(calls.length, 1);
  routes["POST /app/installations/456/access_tokens"] = [201, { token: "ghs_next", expires_at: "2026-12-11T11:00:00Z" }];
  assert.equal(await githubToken(key, new Date("2026-12-11T09:56:00Z")), "ghs_next");
});

test("a sitemaps failure is told by its step and status, never by its message or name", () => {
  const err = (message, fields = {}) => Object.assign(new Error(message), fields);
  assert.equal(sitemapFailure(err("SECRET", { step: "token", status: 400 })), "Google refused the access token (HTTP 400)");
  assert.equal(sitemapFailure(err("SECRET", { step: "list", status: 403 })), "Search Console didn't list its sitemaps (HTTP 403)");
  assert.equal(sitemapFailure(err("SECRET", { step: "submit", status: 500 })), "Search Console refused a sitemap (HTTP 500)");
  assert.equal(sitemapFailure(err("SECRET", { step: "index", status: 503 })), "the network's sitemap index didn't load (HTTP 503)");
  assert.equal(sitemapFailure(err("MIIEvSECRET", { name: "SECRET" })), "reading the key, or signing with it, failed");
  assert.equal(sitemapFailure(err("x", { step: "constructor", status: "SECRET" })), "reading the key, or signing with it, failed");
});

test("the archive job starts archive.yml once a night, with its inputs' defaults, and defaults its name", async () => {
  const db = fakeDb();
  const env = { ARCHIVE_WORKFLOW: undefined };
  assert.deepEqual(await scheduler({ db, env }).run({ job: "archive", at: "2026-12-11T02:41:00Z" }), { job: "archive", started: true });
  assert.deepEqual(await scheduler({ db, env }).run({ job: "archive", at: "2026-12-11T02:41:00Z" }), { job: "archive", started: false });
  assert.deepEqual(dispatches().map((c) => [c.url.replace("https://api.github.com/repos/", ""), c.body]), [
    ["publick-org/publick.org/actions/workflows/archive.yml/dispatches", { ref: "main" }],
  ]);
});

test("the coverage job starts coverage.yml once a night, for every state (its inputs' defaults), and defaults its name", async () => {
  const db = fakeDb();
  const env = { COVERAGE_WORKFLOW: undefined };
  assert.deepEqual(await scheduler({ db, env }).run({ job: "coverage", at: "2026-12-19T04:17:00Z" }), { job: "coverage", started: true });
  assert.deepEqual(await scheduler({ db, env }).run({ job: "coverage", at: "2026-12-19T04:17:00Z" }), { job: "coverage", started: false });
  assert.deepEqual(dispatches().map((c) => [c.url.replace("https://api.github.com/repos/", ""), c.body]), [
    ["publick-org/publick.org/actions/workflows/coverage.yml/dispatches", { ref: "main" }],
  ]);
});

test("the home job starts the network workflow's home check, never a daily run, once for its time", async () => {
  const db = fakeDb();
  const at = "2026-12-15T10:04:00Z";
  const first = scheduler({ db });
  assert.deepEqual(await first.run({ job: "home", at }), { job: "home", started: true });
  assert.deepEqual(await scheduler({ db }).run({ job: "home", at }), { job: "home", started: false });
  assert.deepEqual(dispatches().map((c) => [c.url.replace("https://api.github.com/repos/", ""), c.body]), [
    ["publick-org/publick.org/actions/workflows/network.yml/dispatches", { ref: "main", inputs: { home_check: "true" } }],
  ]);
  assert.equal(first.lines[0], "Started a home check of publick-org/publick.org's network.yml (home at 2026-12-15 10:04 UTC)");
  // Twenty minutes on is a start of its own; and no sitemaps are submitted with it.
  await scheduler({ db }).run({ job: "home", at: "2026-12-15T10:24:00Z" });
  assert.equal(dispatches().length, 2);
  assert.ok(dispatches().every((c) => !("daily" in c.body.inputs)));
  assert.ok(!calls.some((c) => c.url.includes("sitemap")));
});

test("the home job starts no check when publick.org's home-check.json says there's nothing to do", async () => {
  const db = fakeDb();
  const at = "2026-12-15T10:04:00Z";
  const file = (check) => { sites["publick.org/home-check.json"] = [200, JSON.stringify(check)]; };
  file({ built: "2026-12-15T09:10:00Z", launch_pending: false, refresh_after: null });
  const idle = scheduler({ db });
  assert.deepEqual(await idle.run({ job: "home", at }), { job: "home", started: false, idle: true });
  assert.equal(dispatches().length, 0);
  assert.equal(idle.asked.secrets, 0);
  assert.match(idle.lines[0], /^home at 2026-12-15 10:04 UTC: no town waiting to launch and no status page due/);
  // A refresh not due yet: nothing either.
  file({ built: "2026-12-15T09:10:00Z", launch_pending: false, refresh_after: "2026-12-15T10:05:00Z" });
  assert.equal((await scheduler({ db }).run({ job: "home", at })).started, false);
  // Its time come, or a town waiting to launch: a check, once.
  file({ built: "2026-12-15T09:10:00Z", launch_pending: false, refresh_after: "2026-12-15T10:04:00Z" });
  assert.equal((await scheduler({ db, now: new Date(at) }).run({ job: "home", at })).started, true);
  file({ built: "2026-12-15T09:10:00Z", launch_pending: true, refresh_after: null });
  assert.equal((await scheduler({ db }).run({ job: "home", at: "2026-12-15T10:24:00Z" })).started, true);
  assert.equal(dispatches().length, 2);
});

test("a home-check.json that can't be read, or doesn't say, starts the check", async () => {
  const url = "https://publick.org/home-check.json";
  const due = (answer) => {
    sites["publick.org/home-check.json"] = answer;
    return homeCheckDue({ fetch: (u, init) => fetch(u, init) }, url, NOW);
  };
  assert.deepEqual(await due([404, "Not found"]), { due: true, why: "its file answered HTTP 404" });
  assert.equal((await due([200, "<html>"])).due, true);
  assert.equal((await due([200, "{}"])).due, true);
  assert.equal((await due([200, JSON.stringify({ launch_pending: false })])).due, true);
  assert.equal((await due([200, JSON.stringify({ launch_pending: false, refresh_after: "soon" })])).due, true);
  assert.equal((await due([200, JSON.stringify({ launch_pending: false, refresh_after: null })])).due, false);
  delete sites["publick.org/home-check.json"];
  assert.deepEqual(await homeCheckDue({ fetch: (u, init) => fetch(u, init) }, url, NOW),
    { due: true, why: "its file couldn't be read (TypeError)" });
});

test("dry: the home job says what it would start", async () => {
  const s = scheduler({ env: { SCHEDULER_MODE: "dry" } });
  await s.run({ job: "home", at: AT });
  assert.equal(calls.length, 0);
  assert.equal(s.lines[0], "DRY: would start a home check of publick-org/publick.org's network.yml (home at 2026-12-11 09:05 UTC)");
});

test("a home check GitHub refuses fails the invocation and gives its claim back", async () => {
  const db = fakeDb();
  const path = "POST /repos/publick-org/publick.org/actions/workflows/network.yml/dispatches";
  routes[path] = [422, { message: "Unexpected inputs provided: [\"home_check\"]" }];
  await assert.rejects(scheduler({ db }).run({ job: "home", at: AT }), /network\.yml's home check: HTTP 422/);
  assert.equal(db.items.size, 0);
  routes[path] = [204, null];
  assert.equal((await scheduler({ db }).run({ job: "home", at: AT })).started, true);
});
