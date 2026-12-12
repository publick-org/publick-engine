// Run with: node --test worker/sites.test.js
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import worker from "./index.js";
import { DOCUMENT_PAGES_RETRY_MS, DOCUMENT_PAGES_TTL_MS, DOCUMENT_PAGE_WAIT_MS, DOCUMENT_READ_STALE_MS, MANIFEST_REFRESH_MS, MAX_CACHED_DOCUMENTS, MANIFEST_TTL_MS, MAX_CACHED_FILES, clearDocumentPages, clearManifests, documentPage,
  loadManifest, movedTo, resolve } from "./sites.js";
import { MAX_FORM_BYTES } from "./digest.js";
import { MANIFEST, entry, servingCases } from "./serving.cases.js";


function bucket(objects) {
  const reads = [];
  return {
    reads,
    async get(key) {
      reads.push(key);
      if (!(key in objects)) return null;
      const value = objects[key];
      return { body: typeof value === "string" ? value : JSON.stringify(value), json: async () => value };
    },
  };
}

function env(manifest = MANIFEST) {
  const objects = { "sites/t.publick.org/current.json": manifest };
  for (const e of Object.values(manifest.files)) objects[`blobs/${e.blob}`] = `content ${e.blob}`;
  return { SITES: bucket(objects) };
}

const get = (path, options = {}) => new Request(`https://t.publick.org${path}`, options);

beforeEach(() => {
  clearManifests();
  clearDocumentPages();
});

// The cases every server of the sites bucket answers the same way (serving.cases.js), answered by this Worker.
// A new site (another manifest, or a bucket in another state) is read afresh, as if published.
let lastSite = null;
let open = 0;
let realError = console.error;
async function serve(request, site = {}) {
  const { manifest = MANIFEST, blobs = true, down = false } = site;
  const key = JSON.stringify([manifest, blobs, down]);
  if (key !== lastSite) {
    clearManifests();
    lastSite = key;
  }
  let e = env(manifest);
  if (!blobs) e = { SITES: bucket({ "sites/t.publick.org/current.json": manifest }) };
  if (down) e = { SITES: { get: async () => { throw new Error("R2 is down"); } } };
  // The Worker logs what fails; the cases expect failures. Silenced while any request is open, so requests
  // made at once still leave console.error as it was.
  if (open++ === 0) {
    realError = console.error;
    console.error = () => {};
  }
  try {
    return await worker.fetch(request, e);
  } finally {
    if (--open === 0) console.error = realError;
  }
}

servingCases(test, serve);

// ---- What this Worker does inside ----

test("movedTo", () => {
  const redirects = { "/meetings/a/": "/meetings/b/" };
  assert.equal(movedTo(redirects, "/meetings/a/"), "/meetings/b/");
  assert.equal(movedTo(redirects, "/meetings/a"), "/meetings/b/");
  assert.equal(movedTo(redirects, "/meetings/a/x"), null);
  assert.equal(movedTo(redirects, "/constructor"), null);
  assert.equal(movedTo(redirects, "/%E0%A4%A"), null);
  assert.equal(movedTo(undefined, "/meetings/a/"), null);
});

test("a request for a newer build's asset has the manifest read again, once in a while", async () => {
  const e = env();
  // Read a moment ago: long enough for a request to have it read again.
  await loadManifest(e, "t.publick.org", Date.now() - MANIFEST_REFRESH_MS - 1);
  await worker.fetch(get("/static/css/site.css?v=cs"), e);
  const reads = () => e.SITES.reads.filter((k) => k.endsWith("current.json")).length;
  assert.equal(reads(), 1);
  // The site is published again, with a new stylesheet, while this instance still holds the old manifest.
  const newer = { ...MANIFEST, build: "20261002T120000Z-def",
                  files: { ...MANIFEST.files, "static/css/site.css": entry("newcss", "text/css; charset=utf-8") } };
  e.SITES = bucket({ "sites/t.publick.org/current.json": newer, "blobs/newcss": "content newcss" });
  e.SITES.reads.push("sites/t.publick.org/current.json"); // as counted above
  const fresh = await worker.fetch(get("/static/css/site.css?v=newc"), e);
  assert.equal(await fresh.text(), "content newcss");
  assert.match(fresh.headers.get("Cache-Control"), /immutable/);
  assert.equal(reads(), 2);
  // A ?v= no build has (a bot's, or a page of a build long gone) doesn't make the instance read it again at once.
  const unknown = await worker.fetch(get("/static/css/site.css?v=zzz"), e);
  assert.equal(unknown.headers.get("Cache-Control"), "public, max-age=300");
  assert.equal(await unknown.text(), "content newcss");
  assert.equal(reads(), 2);
  // Until MANIFEST_REFRESH_MS have passed, by the manifest's own clock.
  await loadManifest(e, "t.publick.org", Date.now() + MANIFEST_REFRESH_MS + 1, { refresh: true });
  assert.equal(reads(), 3);
});

test("a file a newer build added, asked for by its version, has the manifest read again instead of a 404", async () => {
  const e = env();
  await loadManifest(e, "t.publick.org", Date.now() - MANIFEST_REFRESH_MS - 1);
  const newer = { ...MANIFEST, build: "20261002T120000Z-def",
                  files: { ...MANIFEST.files, "static/js/new.js": entry("newjs", "text/javascript; charset=utf-8") } };
  e.SITES = bucket({ "sites/t.publick.org/current.json": newer, "blobs/newjs": "content newjs", "blobs/missing": "content missing" });
  const response = await worker.fetch(get("/static/js/new.js?v=newj"), e);
  assert.equal(response.status, 200);
  assert.equal(await response.text(), "content newjs");
  assert.match(response.headers.get("Cache-Control"), /immutable/);
  // Without a ?v=, a file the manifest doesn't list is a 404 at once, with no read.
  const reads = () => e.SITES.reads.filter((k) => k.endsWith("current.json")).length;
  const before = reads();
  const missing = await worker.fetch(get("/static/js/gone.js"), e);
  assert.equal(missing.status, 404);
  assert.equal(reads(), before);
});

test("a build's files are read from where its manifest says, the site's own or the shared ones", async () => {
  const own = { ...MANIFEST, blobs: "sites/t.publick.org/blobs/" };
  const e = { SITES: bucket({ "sites/t.publick.org/current.json": own, "sites/t.publick.org/blobs/home": "content home" }) };
  const response = await worker.fetch(get("/"), e);
  assert.equal(response.status, 200);
  assert.equal(await response.text(), "content home");
  assert.ok(e.SITES.reads.includes("sites/t.publick.org/blobs/home"));
  // The site's 404 page too; a HEAD request reads no file at all.
  e.SITES = bucket({ "sites/t.publick.org/current.json": own, "sites/t.publick.org/blobs/missing": "content missing" });
  clearManifests();
  const missing = await worker.fetch(get("/no-such-page/"), e);
  assert.equal(missing.status, 404);
  assert.equal(await missing.text(), "content missing");
  assert.equal((await worker.fetch(get("/about/", { method: "HEAD" }), e)).status, 200);
  assert.ok(!e.SITES.reads.some((k) => k.endsWith("/about")));
  // Another site's files, or anywhere else, aren't this site's: the shared ones are read instead.
  for (const blobs of ["sites/o.publick.org/blobs/", "files/", ""]) {
    clearManifests();
    const other = env({ ...MANIFEST, blobs });
    assert.equal(await (await worker.fetch(get("/"), other)).text(), "content home");
    assert.ok(other.SITES.reads.includes("blobs/home"));
  }
});

test("the manifest is reread after its time to live", async () => {
  const e = env();
  await loadManifest(e, "t.publick.org", 0);
  await loadManifest(e, "t.publick.org", MANIFEST_TTL_MS - 1);
  await loadManifest(e, "t.publick.org", MANIFEST_TTL_MS + 1);
  assert.equal(e.SITES.reads.length, 2);
});

test("the manifests kept are bounded by the files they list, and the site used longest ago makes room", async () => {
  // Three sites that fill the allowance between them, and a fourth that needs one of them gone.
  const third = Math.floor(MAX_CACHED_FILES / 3);
  const big = (host) => ({ ...MANIFEST, domain: host,
                           files: Object.fromEntries(Array.from({ length: third }, (_, i) => [`p${i}/index.html`, entry(`b${i}`)])) });
  const e = { SITES: bucket(Object.fromEntries(["a", "b", "c", "d"].map((h) => [`sites/${h}.publick.org/current.json`, big(h)]))) };
  const reads = () => e.SITES.reads.length;
  for (const [i, h] of ["a", "b", "c"].entries()) await loadManifest(e, `${h}.publick.org`, i);
  assert.equal(reads(), 3);
  // a is used again, so b is now the one used longest ago, and makes room for d.
  await loadManifest(e, "a.publick.org", 3);
  await loadManifest(e, "d.publick.org", 4);
  assert.equal(reads(), 4);
  for (const h of ["a", "c", "d"]) await loadManifest(e, `${h}.publick.org`, 5);
  assert.equal(reads(), 4);
  await loadManifest(e, "b.publick.org", 5);
  assert.equal(reads(), 5);
});

test("made-up hostnames are remembered as having no site, and push out only what's used least", async () => {
  const e = env();
  await loadManifest(e, "t.publick.org", 0);
  for (let i = 0; i < 1000; i++) {
    await loadManifest(e, `x${i}.publick.org`, 1);
    // The real site, read through all of this, stays held.
    if (i % 100 === 0) await loadManifest(e, "t.publick.org", 1);
  }
  const before = e.SITES.reads.length;
  await loadManifest(e, "t.publick.org", 2);
  await loadManifest(e, "x0.publick.org", 2);
  assert.equal(e.SITES.reads.length, before);
});

test("a file's content is kept in the data center's cache after its first read", async () => {
  const stored = new Map();
  const realCaches = globalThis.caches;
  globalThis.caches = { default: {
    async match(key) { return stored.has(key) ? new Response(stored.get(key)) : undefined; },
    async put(key, response) {
      assert.match(response.headers.get("Cache-Control"), /immutable/);
      stored.set(key, await response.text());
    },
  } };
  const waits = [];
  const ctx = { waitUntil: (promise) => waits.push(promise) };
  try {
    const e = env();
    const objects = { "sites/t.publick.org/current.json": MANIFEST };
    for (const f of Object.values(MANIFEST.files)) objects[`blobs/${f.blob}`] = `content ${f.blob}`;
    // A bucket whose objects have a stream body, as R2's do.
    e.SITES = { reads: [], async get(key) {
      this.reads.push(key);
      if (!(key in objects)) return null;
      const value = objects[key];
      return { body: new Response(typeof value === "string" ? value : JSON.stringify(value)).body, json: async () => value };
    } };
    const first = await worker.fetch(get("/about/"), e, ctx);
    assert.equal(await first.text(), "content about");
    await Promise.all(waits);
    assert.equal(stored.get("https://t.publick.org/.blobs/about"), "content about");
    const second = await worker.fetch(get("/about/"), e, ctx);
    assert.equal(await second.text(), "content about");
    assert.deepEqual(e.SITES.reads.filter((k) => k.startsWith("blobs/")), ["blobs/about"]);
  } finally {
    if (realCaches === undefined) delete globalThis.caches;
    else globalThis.caches = realCaches;
  }
});

test("resolve", () => {
  const files = MANIFEST.files;
  assert.deepEqual(resolve(files, "/"), { key: "index.html" });
  assert.deepEqual(resolve(files, "/about"), { redirect: "/about/" });
  assert.deepEqual(resolve(files, "/feed.xml"), { key: "feed.xml" });
  assert.deepEqual(resolve(files, "/%zz"), {});
});

test("the Worker's module exports only its handler", async () => {
  // Workers treat every export of the main module as an entry point, and refuse anything else.
  const module = await import("./index.js");
  assert.deepEqual(Object.keys(module), ["default"]);
  assert.equal(typeof module.default.fetch, "function");
});

test("each file's ETag is its blob, and a conditional or HEAD request reads no file", async () => {
  const csv = await worker.fetch(get("/meetings/data/decisions.csv"), env());
  assert.equal(csv.headers.get("ETag"), '"csv"');
  const e = env();
  await worker.fetch(get("/about/", { method: "HEAD" }), e);
  for (const tag of ['"about"', 'W/"about"', '"old", W/"about"']) {
    assert.equal((await worker.fetch(get("/about/", { headers: { "If-None-Match": tag } }), e)).status, 304, tag);
  }
  assert.deepEqual(e.SITES.reads.filter((k) => k.startsWith("blobs/")), []);
  await worker.fetch(get("/about/", { headers: { "If-None-Match": '"home"' } }), e);
  assert.deepEqual(e.SITES.reads.filter((k) => k.startsWith("blobs/")), ["blobs/about"]);
});

test("a manifest in another format is refused, and not read again until its time to live", async () => {
  const e = env({ ...MANIFEST, format: 2 });
  await assert.rejects(loadManifest(e, "t.publick.org", 0), /format 2/);
  await assert.rejects(loadManifest(e, "t.publick.org", 1), /format 2/);
  assert.equal(e.SITES.reads.length, 1);
  await assert.rejects(loadManifest(e, "t.publick.org", MANIFEST_TTL_MS + 1), /format 2/);
  assert.equal(e.SITES.reads.length, 2);
});

test("a bucket that fails is logged, and after a site was read keeps it served from the manifest read before", async () => {
  const e = env();
  const failing = { get: async () => { throw new Error("R2 is down"); } };
  const logged = [];
  const realError = console.error;
  console.error = (message) => logged.push(message);
  try {
    assert.equal((await worker.fetch(get("/"), { SITES: failing })).status, 503);
    await loadManifest(e, "t.publick.org", 0);
    const stale = await loadManifest({ SITES: failing }, "t.publick.org", MANIFEST_TTL_MS + 1);
    assert.equal(stale.build, MANIFEST.build);
  } finally {
    console.error = realError;
  }
  assert.equal(logged.length, 2);
  assert.match(logged[0], /R2 is down/);
});

// ---- The weekly digest's signup (digest.js) ----

const SIGNUP_MANIFEST = { ...MANIFEST, files: { ...MANIFEST.files, "digest/thanks/index.html": entry("thanks") } };

// Buttondown's API, recorded: each call's method, path, headers and body; answers from `answers` ("METHOD path" ->
// [status, body], or a function of the call giving one).
function fakeButtondown(answers) {
  const calls = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const path = url.replace("https://api.buttondown.com/v1", "");
    const method = init.method || "GET";
    const call = { method, path, headers: init.headers, body: init.body ? JSON.parse(init.body) : null };
    calls.push(call);
    const answer = answers[`${method} ${path}`] || [500, { detail: "not expected" }];
    const [status, body] = typeof answer === "function" ? answer(call) : answer;
    return new Response(JSON.stringify(body), { status });
  };
  return { calls, restore: () => { globalThis.fetch = realFetch; } };
}

function signup(fields, headers = { Origin: "https://t.publick.org" }) {
  return new Request("https://t.publick.org/digest/subscribe", {
    method: "POST",
    body: new URLSearchParams(fields),
    headers: { "Content-Type": "application/x-www-form-urlencoded", "CF-Connecting-IP": "203.0.113.9",
               Referer: "https://t.publick.org/digest/", ...headers },
  });
}

async function signUp(answers, fields = { email: "reader@example.org" }, headers = undefined, withKey = true) {
  const fake = fakeButtondown(answers);
  try {
    const e = { ...env(SIGNUP_MANIFEST), ...(withKey ? { BUTTONDOWN_SUBSCRIBE_KEY: "subscribe-key" } : {}) };
    const response = await worker.fetch(signup(fields, headers), e);
    return { response, calls: fake.calls };
  } finally {
    fake.restore();
  }
}

const LOOKUP = "GET /subscribers/reader%40example.org";

test("a new address is added with its town's tag, unconfirmed, and told to check its email", async () => {
  const { response, calls } = await signUp({ [LOOKUP]: [404, {}], "POST /subscribers": [201, {}] });
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].headers.Authorization, "Token subscribe-key");
  // No type and no collision behavior: Buttondown's default, which asks the address to confirm.
  assert.deepEqual(calls[1].body, { email_address: "reader@example.org", tags: ["t-en"],
                                    referrer_url: "https://t.publick.org/digest/", ip_address: "203.0.113.9" });
  assert.equal(calls[1].headers["X-Buttondown-Collision-Behavior"], undefined);
});

test("an address already confirmed gets the town's tag, added to its others", async () => {
  const { response, calls } = await signUp({ [LOOKUP]: [200, { type: "regular", tags: ["u-en"] }], "POST /subscribers": [201, {}] });
  assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  assert.equal(calls[1].headers["X-Buttondown-Collision-Behavior"], "add");
  assert.deepEqual(calls[1].body.tags, ["t-en"]);
  assert.equal(calls[1].body.type, undefined);
});

test("an address that unsubscribed, or never confirmed, is asked to confirm again", async () => {
  for (const type of ["unsubscribed", "unactivated"]) {
    const { calls } = await signUp({ [LOOKUP]: [200, { type }], "POST /subscribers": [201, {}] });
    assert.equal(calls[1].headers["X-Buttondown-Collision-Behavior"], "add");
    assert.equal(calls[1].body.type, "unactivated", type);
  }
});

test("an address Buttondown won't send to is left alone, and answered the same way", async () => {
  for (const type of ["blocked", "complained", "undeliverable"]) {
    const { response, calls } = await signUp({ [LOOKUP]: [200, { type }] });
    assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
    assert.equal(calls.length, 1, type);
  }
});

test("a bot that fills in the hidden field is answered as if done, and nothing is sent", async () => {
  const { response, calls } = await signUp({}, { email: "bot@example.org", website: "https://spam.example" });
  assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  assert.equal(calls.length, 0);
});

test("an address that isn't one, a missing key, or Buttondown failing: the 'didn't work' page", async () => {
  for (const email of ["", "not an address", `${"a".repeat(250)}@example.org`]) {
    const { response, calls } = await signUp({}, { email });
    assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/problem/", email);
    assert.equal(calls.length, 0);
  }
  const { response: noKey, calls: none } = await signUp({}, undefined, undefined, false);
  assert.equal(noKey.headers.get("Location"), "https://t.publick.org/digest/problem/");
  assert.equal(none.length, 0);
  const logged = [];
  const realError = console.error;
  console.error = (message) => logged.push(message);
  try {
    const { response: failed } = await signUp({ [LOOKUP]: [404, {}],
      "POST /subscribers": [400, { code: "email_invalid", detail: "reader@example.org is not valid" }] });
    assert.equal(failed.headers.get("Location"), "https://t.publick.org/digest/problem/");
  } finally {
    console.error = realError;
  }
  // The Worker's logs say what failed, never whose address it was.
  assert.deepEqual(logged, ["Digest signup on t.publick.org: adding a subscriber: HTTP 400 email_invalid"]);
});

// Buttondown's firewall: blocks a signup, unless it's sent past the firewall, up to its limit (429).
const BLOCKED = [400, { code: "subscriber_blocked", detail: "reader@example.org was blocked" }];
const firewall = (past) => (call) => (call.headers["X-Buttondown-Bypass-Firewall"] === "true" ? past : BLOCKED);

test("a signup Buttondown's firewall blocks is sent once more past it", async () => {
  const { response, calls } = await signUp({ [LOOKUP]: [404, {}], "POST /subscribers": firewall([201, {}]) });
  assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  assert.equal(calls.length, 3);
  assert.equal(calls[1].headers["X-Buttondown-Bypass-Firewall"], undefined);
  assert.equal(calls[2].headers["X-Buttondown-Bypass-Firewall"], "true");
  assert.deepEqual(calls[2].body, calls[1].body);
  // An address already there keeps its collision behavior past the firewall.
  const { response: tagged, calls: again } = await signUp({ [LOOKUP]: [200, { type: "regular" }],
    "POST /subscribers": firewall([201, {}]) });
  assert.equal(tagged.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  assert.equal(again.length, 3);
  assert.equal(again[2].headers["X-Buttondown-Collision-Behavior"], "add");
  assert.equal(again[2].headers["X-Buttondown-Bypass-Firewall"], "true");
});

test("a signup blocked past the firewall too, or failing otherwise, isn't sent again", async () => {
  const logged = [];
  const realError = console.error;
  console.error = (message) => logged.push(message);
  try {
    const { response, calls } = await signUp({ [LOOKUP]: [404, {}],
      "POST /subscribers": firewall([429, { code: "rate_limited" }]) });
    assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/problem/");
    assert.equal(calls.length, 3);
    const { calls: invalid } = await signUp({ [LOOKUP]: [404, {}], "POST /subscribers": [400, { code: "email_invalid" }] });
    assert.equal(invalid.length, 2);
  } finally {
    console.error = realError;
  }
  assert.deepEqual(logged, ["Digest signup on t.publick.org: adding a subscriber: HTTP 429 rate_limited",
                            "Digest signup on t.publick.org: adding a subscriber: HTTP 400 email_invalid"]);
});

test("only the town's own pages can sign someone up", async () => {
  for (const origin of ["https://evil.example", "https://u.publick.org", "null"]) {
    const { response, calls } = await signUp({}, undefined, { Origin: origin });
    assert.equal(response.status, 403, origin);
    assert.equal(calls.length, 0);
  }
});

test("signups over the rate limit, by IP or by address, aren't passed on", async () => {
  const fake = fakeButtondown({ [LOOKUP]: [404, {}], "POST /subscribers": [201, {}] });
  const counted = [];
  const limiter = (over) => ({ async limit({ key }) { counted.push(key); return { success: !key.startsWith(over) }; } });
  const realError = console.error;
  console.error = () => {};
  try {
    for (const over of ["ip:", "email:"]) {
      const e = { ...env(SIGNUP_MANIFEST), BUTTONDOWN_SUBSCRIBE_KEY: "k", SIGNUP_LIMITER: limiter(over) };
      const response = await worker.fetch(signup({ email: "Reader@example.org" }), e);
      assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/problem/", over);
    }
    assert.equal(fake.calls.length, 0);
    // The address is counted by its hash, never as written; the IP as Cloudflare gives it.
    assert.ok(counted.includes("ip:203.0.113.9"));
    assert.ok(counted.some((k) => /^email:[0-9a-f]{64}$/.test(k)));
    assert.ok(!counted.some((k) => k.includes("example.org")));
    // Within the limits: signed up as before.
    const e = { ...env(SIGNUP_MANIFEST), BUTTONDOWN_SUBSCRIBE_KEY: "k", SIGNUP_LIMITER: limiter("none:") };
    const response = await worker.fetch(signup({ email: "reader@example.org" }), e);
    assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
    assert.equal(fake.calls.length, 2);
  } finally {
    console.error = realError;
    fake.restore();
  }
});

test("a limiter that fails lets no signup through", async () => {
  const fake = fakeButtondown({ [LOOKUP]: [404, {}], "POST /subscribers": [201, {}] });
  const logged = [];
  const realError = console.error;
  console.error = (message) => logged.push(message);
  try {
    // One that throws, and one that gives no answer the Worker can read.
    for (const SIGNUP_LIMITER of [{ limit: async () => { throw new Error("down"); } }, { limit: async () => undefined }]) {
      const e = { ...env(SIGNUP_MANIFEST), BUTTONDOWN_SUBSCRIBE_KEY: "k", SIGNUP_LIMITER };
      const response = await worker.fetch(signup({ email: "reader@example.org" }), e);
      assert.equal(response.status, 303);
      assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/problem/");
    }
    assert.equal(fake.calls.length, 0);
    assert.ok(logged.length === 2 && logged.every((m) => m.startsWith("Digest signup: the rate limit couldn't be checked")));
    assert.ok(!logged.some((m) => m.includes("example.org")));
  } finally {
    console.error = realError;
    fake.restore();
  }
});

test("a signup from another language's page goes on to that language's answer, where the site has it", async () => {
  const SPANISH = { ...SIGNUP_MANIFEST, files: { ...SIGNUP_MANIFEST.files, "es/digest/thanks/index.html": entry("gracias") } };
  const answers = { [LOOKUP]: [404, {}], "POST /subscribers": [201, {}] };
  const fake = fakeButtondown(answers);
  try {
    const e = { ...env(SPANISH), BUTTONDOWN_SUBSCRIBE_KEY: "k" };
    let response = await worker.fetch(signup({ email: "reader@example.org", lang: "es" }), e);
    assert.equal(response.headers.get("Location"), "https://t.publick.org/es/digest/thanks/");
    // The digest is in English alone: the reader gets the English tag.
    assert.deepEqual(fake.calls[1].body.tags, ["t-en"]);
    response = await worker.fetch(signup({ email: "not an address", lang: "es" }), e);
    assert.equal(response.headers.get("Location"), "https://t.publick.org/es/digest/problem/");
    // English, a language the site has no answer pages in, and anything else: the English pages.
    for (const lang of ["en", "fr", "../x", ""]) {
      response = await worker.fetch(signup({ email: "reader@example.org", lang }), e);
      assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/", lang);
    }
    // A site built before its answer pages were in Spanish (its manifest read again).
    clearManifests();
    response = await worker.fetch(signup({ email: "reader@example.org", lang: "es" }), { ...env(SIGNUP_MANIFEST), BUTTONDOWN_SUBSCRIBE_KEY: "k" });
    assert.equal(response.headers.get("Location"), "https://t.publick.org/digest/thanks/");
  } finally {
    fake.restore();
  }
});

test("a signup that isn't a small URL-encoded form isn't read", async () => {
  const big = await signUp([], { email: "reader@example.org" }, { Origin: "https://t.publick.org", "Content-Length": String(MAX_FORM_BYTES + 1) });
  assert.equal(big.response.status, 303);
  assert.match(big.response.headers.get("Location"), /\/digest\/problem\/$/);
  assert.equal(big.calls.length, 0);
  const upload = await signUp([], { email: "reader@example.org" }, { Origin: "https://t.publick.org", "Content-Type": "multipart/form-data; boundary=x" });
  assert.match(upload.response.headers.get("Location"), /\/digest\/problem\/$/);
  assert.equal(upload.calls.length, 0);
});

test("a signup body longer than the form's, sent with no length, stops being read at the limit", async () => {
  const fake = fakeButtondown([]);
  try {
    let sent = 0;
    const body = new ReadableStream({
      pull(controller) {
        // A form's start, then more than MAX_FORM_BYTES of padding, a kilobyte at a time.
        if (sent > MAX_FORM_BYTES * 4) return controller.close();
        const chunk = sent === 0 ? "email=reader%40example.org&x=" : "a".repeat(1024);
        sent += chunk.length;
        controller.enqueue(new TextEncoder().encode(chunk));
      },
    });
    const request = new Request("https://t.publick.org/digest/subscribe", {
      method: "POST", body, duplex: "half",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Origin: "https://t.publick.org" },
    });
    assert.equal(request.headers.get("Content-Length"), null);
    const response = await worker.fetch(request, { ...env(SIGNUP_MANIFEST), BUTTONDOWN_SUBSCRIBE_KEY: "subscribe-key" });
    assert.match(response.headers.get("Location"), /\/digest\/problem\/$/);
    assert.equal(fake.calls.length, 0);
    assert.ok(sent < MAX_FORM_BYTES * 2, `read ${sent} bytes`);
  } finally {
    fake.restore();
  }
});

test("a site without the digest's signup takes no POST", async () => {
  const response = await worker.fetch(signup({ email: "reader@example.org" }), env());
  assert.equal(response.status, 405);
  const other = await worker.fetch(new Request("https://t.publick.org/digest/", { method: "POST" }), env(SIGNUP_MANIFEST));
  assert.equal(other.status, 405);
});

// The documents bucket (FILES_HOSTS): passed through, with a saved PDF's meeting page as its canonical address.
const PAGE = "https://t-ma.publick.org/meetings/2026-11-24-city-council/";

function filesEnv(lists = { "files/files.publick.org/t-ma.json": { format: 1, pages: { "/t-ma/minutes/a b.pdf": PAGE } } }) {
  return { SITES: bucket(lists), FILES_HOSTS: "files.publick.org, files.example.org" };
}

// The bucket behind the files host: what fetch(request) reaches from a route. Restored after each use.
async function withOrigin(answer, run) {
  const original = globalThis.fetch;
  const asked = [];
  globalThis.fetch = async (request) => {
    asked.push(request);
    return typeof answer === "function" ? answer(request) : answer.clone();
  };
  try {
    return await run(asked);
  } finally {
    globalThis.fetch = original;
  }
}

const pdf = () => new Response("%PDF", { status: 200, headers: { "Content-Type": "application/pdf", ETag: '"e"' } });

test("a saved PDF names its meeting's page as its canonical address", async () => {
  await withOrigin(pdf(), async (asked) => {
    const response = await worker.fetch(new Request("https://FILES.publick.org/t-ma/minutes/a%20b.pdf"), filesEnv());
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("Link"), `<${PAGE}>; rel="canonical"`);
    // The bucket's own answer otherwise, as it gave it.
    assert.equal(response.headers.get("Content-Type"), "application/pdf");
    assert.equal(response.headers.get("ETag"), '"e"');
    assert.equal(await response.text(), "%PDF");
    assert.equal(asked.length, 1);
    assert.equal(asked[0].url, "https://files.publick.org/t-ma/minutes/a%20b.pdf");
  });
});

test("a town's archive is kept out of search engines, and no list is read for it", async () => {
  const e = filesEnv();
  for (const path of ["/t-ma/archive/pdf/ab12.pdf", "/t-ma/archive/manifests/2026.json"]) {
    await withOrigin(pdf(), async (asked) => {
      const response = await worker.fetch(new Request(`https://files.publick.org${path}`), e);
      assert.equal(response.headers.get("X-Robots-Tag"), "noindex");
      assert.equal(response.headers.get("Link"), null);
      assert.equal(await response.text(), "%PDF");
      assert.equal(asked.length, 1);
    });
  }
  assert.deepEqual(e.SITES.reads, []);
  await withOrigin(new Response("Not found", { status: 404 }), async () => {
    const response = await worker.fetch(new Request("https://files.publick.org/t-ma/archive/pdf/none.pdf"), e);
    assert.equal(response.headers.get("X-Robots-Tag"), null);
  });
});

test("HEAD, a range and an unchanged file name the page too; a missing file doesn't", async () => {
  const e = filesEnv();
  const url = "https://files.publick.org/t-ma/minutes/a%20b.pdf";
  for (const [status, request] of [[206, new Request(url, { headers: { Range: "bytes=0-3" } })],
    [304, new Request(url, { headers: { "If-None-Match": '"e"' } })], [200, new Request(url, { method: "HEAD" })]]) {
    await withOrigin(new Response(status === 304 || request.method === "HEAD" ? null : "%PDF", { status }), async () => {
      const response = await worker.fetch(request, e);
      assert.equal(response.status, status);
      assert.equal(response.headers.get("Link"), `<${PAGE}>; rel="canonical"`);
    });
  }
  await withOrigin(new Response("Not found", { status: 404 }), async () => {
    const response = await worker.fetch(new Request(url), e);
    assert.equal(response.status, 404);
    assert.equal(response.headers.get("Link"), null);
  });
});

test("a file with no page, or in a folder with no list, is passed through as it is", async () => {
  const e = filesEnv();
  for (const path of ["/t-ma/minutes/other.pdf", "/other-ma/minutes/a%20b.pdf", "/t-ma.pdf", "/", "/%E0%A4%A.pdf", "/t-ma/agendas/constructor"]) {
    await withOrigin(pdf(), async (asked) => {
      const response = await worker.fetch(new Request(`https://files.publick.org${path}`), e);
      assert.equal(response.status, 200, path);
      assert.equal(response.headers.get("Link"), null, path);
      assert.equal(asked.length, 1, path);
    });
  }
});

test("the files host never reads a site's manifest, and passes other methods through", async () => {
  const e = filesEnv();
  await withOrigin(new Response(null, { status: 405 }), async (asked) => {
    const response = await worker.fetch(new Request("https://files.publick.org/t-ma/minutes/a%20b.pdf", { method: "POST" }), e);
    assert.equal(response.status, 405);
    assert.equal(asked.length, 1);
  });
  assert.ok(e.SITES.reads.every((key) => key.startsWith("files/")));
  // Without FILES_HOSTS the host is just another hostname with no site.
  const response = await worker.fetch(new Request("https://files.publick.org/t-ma/minutes/a%20b.pdf"), { SITES: bucket({}) });
  assert.equal(response.status, 404);
});

test("a list it can't read, or a page that isn't an address, never stops the file", async () => {
  const failing = { SITES: { get: async () => { throw new Error("R2 is down"); } }, FILES_HOSTS: "files.publick.org" };
  const odd = filesEnv({ "files/files.publick.org/t-ma.json": { format: 1, pages: {
    "/t-ma/minutes/a.pdf": "/meetings/x/", "/t-ma/minutes/b.pdf": "https://t-ma.publick.org/x/>; rel=next",
    "/t-ma/minutes/c.pdf": "https://t-ma.publick.org/réunion/" } } });
  const later = filesEnv({ "files/files.publick.org/t-ma.json": { format: 2, pages: { "/t-ma/minutes/a b.pdf": PAGE } } });
  for (const [e, path] of [[failing, "/t-ma/minutes/a%20b.pdf"], [odd, "/t-ma/minutes/a.pdf"], [odd, "/t-ma/minutes/b.pdf"],
    [odd, "/t-ma/minutes/c.pdf"],
    [later, "/t-ma/minutes/a%20b.pdf"]]) {
    await withOrigin(pdf(), async () => {
      const response = await worker.fetch(new Request(`https://files.publick.org${path}`), e);
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("Link"), null);
    });
  }
});

test("a folder's list is read once in a while, and kept if the bucket stops answering", async () => {
  const objects = { "files/files.publick.org/t-ma.json": { format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } } };
  let down = false;
  const reads = [];
  const e = { SITES: { async get(key) {
    reads.push(key);
    if (down) throw new Error("R2 is down");
    return objects[key] ? { json: async () => objects[key] } : null;
  } } };
  const host = "files.publick.org";
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", 0), PAGE);
  assert.equal(await documentPage(e, host, "/t-ma/agendas/b.pdf", 1000), null);
  assert.equal(reads.length, 1);
  down = true;
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", DOCUMENT_PAGES_TTL_MS + 1), PAGE);
  assert.equal(reads.length, 2);
  down = false;
  objects["files/files.publick.org/t-ma.json"].pages = {};
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", 2 * DOCUMENT_PAGES_TTL_MS + 2), null);
});

test("requests that need a list at once share one read of it, and only PDFs need one", async () => {
  const reads = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const e = { SITES: { async get(key) {
    reads.push(key);
    await gate;
    return { json: async () => ({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } }) };
  } } };
  const host = "files.publick.org";
  const asked = [0, 1, 2].map(() => documentPage(e, host, "/t-ma/minutes/a.pdf", 0));
  release();
  assert.deepEqual(await Promise.all(asked), [PAGE, PAGE, PAGE]);
  assert.equal(reads.length, 1);
  // Refreshed at once by several requests, still one read, and still counted once: a list as large as the
  // allowance leaves room for nothing else, but stays itself.
  assert.equal(await documentPage(e, host, "/t-ma/agendas/x.txt", 0), null);
  assert.equal(await documentPage(e, host, "/t-ma", 0), null);
  assert.equal(reads.length, 1);
  await Promise.all([0, 1, 2].map(() => documentPage(e, host, "/t-ma/minutes/a.pdf", DOCUMENT_PAGES_TTL_MS)));
  assert.equal(reads.length, 2);
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", DOCUMENT_PAGES_TTL_MS + 1), PAGE);
  assert.equal(reads.length, 2);
});

test("the lists used longest ago make room for others", async () => {
  const half = Math.floor(MAX_CACHED_DOCUMENTS / 2) + 1;
  const list = (folder) => Object.fromEntries(Array.from({ length: half }, (_, i) => [`/${folder}/minutes/${i}.pdf`, PAGE]));
  const reads = [];
  const e = { SITES: { async get(key) {
    reads.push(key);
    const folder = key.split("/")[2].replace(".json", "");
    return { json: async () => ({ format: 1, pages: list(folder) }) };
  } } };
  const host = "files.publick.org";
  await documentPage(e, host, "/a-ma/minutes/0.pdf", 0);
  await documentPage(e, host, "/b-ma/minutes/0.pdf", 0);
  await documentPage(e, host, "/b-ma/minutes/1.pdf", 0);
  assert.equal(reads.length, 2);
  await documentPage(e, host, "/a-ma/minutes/0.pdf", 0);
  assert.equal(reads.length, 3);
});

test("a list it couldn't read is read again a little later, not on every request", async () => {
  let down = true;
  let reads = 0;
  // Failing as the call is made, not later: the read still ends, and isn't left shared for good.
  const e = { SITES: { get() {
    reads += 1;
    if (down) throw new Error("R2 is down");
    return Promise.resolve({ json: async () => ({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } }) });
  } } };
  const host = "files.publick.org";
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", 0), null);
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", 1), null);
  assert.equal(reads, 1);
  down = false;
  assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", DOCUMENT_PAGES_RETRY_MS), PAGE);
  assert.equal(reads, 2);
});

test("a read that never ends is shared only briefly, and kept going for the request that started it", async () => {
  const waited = [];
  let calls = 0;
  const e = { SITES: { get() {
    calls += 1;
    return calls === 1 ? new Promise(() => {}) : Promise.resolve({ json: async () => ({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } }) });
  } } };
  const host = "files.publick.org";
  const first = documentPage(e, host, "/t-ma/minutes/a.pdf", 0, { waitUntil: (p) => waited.push(p) });
  assert.equal(waited.length, 1);
  const realNow = Date.now;
  Date.now = () => realNow() + DOCUMENT_READ_STALE_MS;
  try {
    assert.equal(await documentPage(e, host, "/t-ma/minutes/a.pdf", 1), PAGE);
  } finally {
    Date.now = realNow;
  }
  assert.equal(calls, 2);
  void first;
});

test("a list slow to read doesn't hold the file up", async () => {
  const e = { SITES: { get: () => new Promise(() => {}) }, FILES_HOSTS: "files.publick.org" };
  const started = Date.now();
  await withOrigin(pdf(), async () => {
    const response = await worker.fetch(new Request("https://files.publick.org/t-ma/minutes/a.pdf"), e);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("Link"), null);
  });
  assert.ok(Date.now() - started < DOCUMENT_PAGE_WAIT_MS + 500);
});
