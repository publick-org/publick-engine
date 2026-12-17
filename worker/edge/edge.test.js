// Run with: node --test worker/edge/edge.test.js
//
// The sites served through CloudFront, as a model of it: the viewer function (viewer.js) with its KeyValueStore,
// CloudFront's cache (keyed by the rewritten path and the query string), the origin function (origin.mjs), the
// bucket behind origin access control (403 for a key it hasn't got; the response-* overrides applied), the
// error pages (a 403 or 5xx from the bucket is the 503 page, with Retry-After), the response headers policy, and
// conditional and HEAD requests. It answers worker/serving.cases.js as the Worker does. What CloudFront itself
// does here is what its documentation says: the query string and path reach the viewer function as received,
// still encoded, and the bucket reads its response-* parameters as SigV4 does, where "+" is no space.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { blobPrefix } from "../blobs.js";
import { MANIFEST, entry, servingCases } from "../serving.cases.js";
import { makeHandler } from "./origin.mjs";
import { MAX_KEYS, changedSites, makeUpdater, siteValue } from "./updater.mjs";

// The viewer function, as CloudFront runs it: its one import is CloudFront's module, given here.
const STORE = new Map();
let storeDown = false;
globalThis.__cloudfront = {
  kvs: () => ({
    async get(key) {
      if (storeDown) throw new Error("store unavailable");
      if (!STORE.has(key)) throw new Error(`key ${key} not found`);
      return STORE.get(key);
    },
    async exists(key) {
      if (storeDown) throw new Error("store unavailable");
      return STORE.has(key);
    },
  }),
};
const SOURCE = readFileSync(new URL("./viewer.js", import.meta.url), "utf8");
assert.match(SOURCE, /^import cf from "cloudfront";$/m);
const viewer = await import(`data:text/javascript,${encodeURIComponent(
  `${SOURCE.replace(/^import cf from "cloudfront";$/m, "const cf = globalThis.__cloudfront;")}\nexport { handler };`)}`);

test("the viewer function stays within CloudFront Functions' limits", () => {
  assert.ok(Buffer.byteLength(SOURCE) <= 10 * 1024, `${Buffer.byteLength(SOURCE)} bytes`);
  // No modules but CloudFront's, and nothing a CloudFront Function hasn't got.
  assert.deepEqual(SOURCE.match(/^import .*$/gm), ['import cf from "cloudfront";']);
  for (const missing of ["setTimeout", "process.", "require(", "fetch("]) assert.ok(!SOURCE.includes(missing), missing);
  // Syntax Node runs but cloudfront-js-2.0 doesn't: CloudFront answers every request with FunctionExecutionError.
  const code = SOURCE.replace(/^\s*\/\/.*$/gm, "");
  assert.ok(!/\bfor\s*\([^;]*?\bof\b/.test(code), "for...of");
  assert.ok(!code.includes("?."), "optional chaining");
});

// What the response headers policy adds to every answer from the cache or the origin.
const POLICY = {
  "strict-transport-security": "max-age=31536000",
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "permissions-policy": "camera=(), microphone=(), geolocation=(self)",
  "content-security-policy": "frame-ancestors 'self'",
  "x-frame-options": "SAMEORIGIN",
};
// The error page, from the bucket's _errors/ folder, with the /_errors/* behavior's own headers.
const ERROR_PAGE = {
  status: 503,
  headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "retry-after": "60" },
  body: "This page is temporarily unavailable. Please try again in a minute.",
};
const ERROR_STATUSES = [403, 500, 502, 503, 504];

function viewerEvent(request) {
  const url = new URL(request.url);
  // Each name and value as received, still encoded, as CloudFront gives them.
  const querystring = {};
  for (const part of url.search.slice(1).split("&").filter(Boolean)) {
    const [name, ...rest] = part.split("=");
    const value = rest.join("=");
    if (querystring[name]) (querystring[name].multiValue ||= [{ value: querystring[name].value }]).push({ value });
    else querystring[name] = { value };
  }
  const headers = { host: { value: url.host } };
  for (const [name, value] of request.headers) if (name !== "cookie") headers[name] = { value };
  const cookies = {};
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const [name, ...rest] = part.trim().split("=");
    if (name) cookies[name] = { value: rest.join("=") };
  }
  return { version: "1.0", request: { method: request.method, uri: url.pathname, querystring, headers, cookies } };
}

// A CloudFront Function's answer, as the viewer receives it.
function fromViewer(answer) {
  const headers = new Headers();
  for (const [name, { value }] of Object.entries(answer.headers || {})) headers.set(name, value);
  for (const [name, { value, attributes }] of Object.entries(answer.cookies || {})) {
    headers.append("set-cookie", `${name}=${value}${attributes ? `; ${attributes}` : ""}`);
  }
  return new Response(answer.body?.data ?? null, { status: answer.statusCode, headers });
}

// The bucket, behind origin access control: GET only, 403 for a key it hasn't got, and what the request's
// response-* parameters ask for in place of the stored headers.
function s3Answer(objects, down, request) {
  if (down) return { status: 500, headers: {}, body: "" };
  const key = decodeURIComponent(request.uri.slice(1));
  if (!(key in objects)) return { status: 403, headers: { "content-type": "application/xml" }, body: "<Error>AccessDenied</Error>" };
  // As SigV4 reads a query: %XX decoded, "+" itself.
  const params = new Map(request.querystring.split("&").filter(Boolean).map((part) => {
    const [name, value = ""] = part.split("=");
    return [decodeURIComponent(name), decodeURIComponent(value)];
  }));
  const body = objects[key];
  return {
    status: 200,
    headers: {
      "content-type": params.get("response-content-type") || "application/octet-stream",
      "cache-control": params.get("response-cache-control") || "",
      etag: `"s3-${key.split("/").pop()}"`,
    },
    body,
  };
}

// The origin function's own answer, as the cache keeps it.
function fromOrigin(answer) {
  const headers = {};
  for (const values of Object.values(answer.headers || {})) headers[values[0].key.toLowerCase()] = values[0].value;
  return { status: Number(answer.status), headers, body: answer.body || "" };
}

// The distribution, for one bucket. The cache is kept for as long as the bucket is the same.
function distribution(site) {
  const manifest = site.manifest || MANIFEST;
  const host = manifest.domain;
  const objects = { [`sites/${host}/current.json`]: JSON.stringify(manifest),
                    [`sites/${host}/builds/${manifest.build}.json`]: JSON.stringify(manifest) };
  if (site.blobs !== false) {
    for (const e of Object.values(manifest.files)) objects[`${blobPrefix(manifest, host)}${e.blob}`] = `content ${e.blob}`;
  }
  STORE.clear();
  STORE.set(host, siteValue(manifest));
  const origin = makeHandler({
    async getObject(key) {
      if (site.down) throw new Error("S3 is down");
      return key in objects ? objects[key] : null;
    },
    log: () => {},
  });
  const cache = new Map();
  const counts = { origin: 0, bucket: 0 };

  async function fetchOrigin(request) {
    counts.origin++;
    const event = { Records: [{ cf: { config: { eventType: "origin-request" }, request: {
      uri: request.uri, querystring: request.querystring, method: "GET", headers: {} } } }] };
    const out = await origin(event);
    if (out.status !== undefined) return fromOrigin(out);
    counts.bucket++;
    return s3Answer(objects, site.down, out);
  }

  async function serve(request) {
    const fromFunction = await viewer.handler(viewerEvent(request));
    if (fromFunction.statusCode !== undefined) return fromViewer(fromFunction);
    const url = new URL(request.url);
    const query = url.search.slice(1);
    const cacheKey = `${fromFunction.uri}?${query}`;
    let stored = cache.get(cacheKey);
    if (!stored) {
      stored = await fetchOrigin({ uri: fromFunction.uri, querystring: query });
      if (ERROR_STATUSES.includes(stored.status)) stored = ERROR_PAGE;
      // Everything else is kept: a build's answers never change (the cache policy's minimum TTL is a year).
      else cache.set(cacheKey, stored);
    }
    const headers = new Headers(stored.headers);
    if (stored !== ERROR_PAGE) for (const [name, value] of Object.entries(POLICY)) headers.set(name, value);
    const tag = headers.get("etag");
    const asked = request.headers.get("If-None-Match");
    if (stored.status === 200 && tag && asked &&
        asked.split(",").map((t) => t.trim().replace(/^W\//, "")).some((t) => t === tag || t === "*")) {
      headers.delete("content-length");
      return new Response(null, { status: 304, headers });
    }
    headers.set("content-length", String(Buffer.byteLength(stored.body)));
    const body = request.method === "HEAD" || [301, 302].includes(stored.status) ? null : stored.body;
    return new Response(body, { status: stored.status, headers });
  }

  return { serve, counts, objects, cache };
}

let current = null;
servingCases(test, (request, site = {}) => {
  // The same bucket keeps its cache from one request to the next, as CloudFront's does.
  const key = JSON.stringify({ ...site, manifest: site.manifest || MANIFEST });
  if (!current || current.key !== key) current = { key, ...distribution(site) };
  storeDown = false;
  return current.serve(request);
});

const get = (path, options = {}) => new Request(`https://t.publick.org${path}`, options);

test("a page is read from the bucket once, then from the cache, whatever the visitor's language", async () => {
  const d = distribution({});
  for (const lang of ["en", "en-US", "fr"]) {
    const response = await d.serve(get("/about/", { headers: { "Accept-Language": lang } }));
    assert.equal(await response.text(), "content about");
  }
  assert.deepEqual(d.counts, { origin: 1, bucket: 1 });
  // A homepage in two languages is made by the origin function, and kept like any other answer.
  await d.serve(get("/"));
  await d.serve(get("/"));
  assert.deepEqual(d.counts, { origin: 2, bucket: 1 });
});

test("a publish is a new build in the store, and the old build's answers are no longer asked for", async () => {
  const d = distribution({});
  assert.equal(await (await d.serve(get("/about/"))).text(), "content about");
  const next = { ...MANIFEST, build: "20261003T110000Z-def", files: { ...MANIFEST.files, "about/index.html": entry("about2") } };
  d.objects[`sites/t.publick.org/builds/${next.build}.json`] = JSON.stringify(next);
  d.objects["blobs/about2"] = "content about2";
  STORE.set("t.publick.org", siteValue(next));
  assert.equal(await (await d.serve(get("/about/"))).text(), "content about2");
  // A rollback is the old build's value again, and its answers are still in the cache.
  STORE.set("t.publick.org", siteValue(MANIFEST));
  const before = d.counts.origin;
  assert.equal(await (await d.serve(get("/about/"))).text(), "content about");
  assert.equal(d.counts.origin, before);
});

test("a build's files are read from where its manifest says", async () => {
  const own = { ...MANIFEST, blobs: "sites/t.publick.org/blobs/" };
  const d = distribution({ manifest: own });
  assert.ok("sites/t.publick.org/blobs/about" in d.objects && !("blobs/about" in d.objects));
  assert.equal(await (await d.serve(get("/about/"))).text(), "content about");
  assert.equal(await (await d.serve(get("/no-such-page/"))).text(), "content missing");
});

test("a store that can't be read is an outage, not a missing site", async () => {
  const d = distribution({});
  storeDown = true;
  try {
    const response = await d.serve(get("/"));
    assert.equal(response.status, 503);
    assert.equal(response.headers.get("Retry-After"), "60");
    assert.equal(response.headers.get("Cache-Control"), "no-store");
  } finally {
    storeDown = false;
  }
});

test("a build the bucket hasn't got is an outage, and isn't kept", async () => {
  const d = distribution({});
  STORE.set("t.publick.org", "20991231T000000Z-zzz");
  assert.equal((await d.serve(get("/about/"))).status, 503);
  assert.equal((await d.serve(get("/about/"))).status, 503);
  assert.equal(d.counts.origin, 2);
});

test("the origin function reads each build's manifest once, and keeps a bounded number of files", async () => {
  const reads = [];
  const objects = {};
  for (const build of ["a", "b", "c"]) {
    objects[`sites/t.publick.org/builds/${build}.json`] = JSON.stringify({ ...MANIFEST, build });
  }
  objects["blobs/home"] = "content home";
  const handler = makeHandler({
    getObject: async (key) => { reads.push(key); return objects[key] ?? null; },
    maxFiles: Object.keys(MANIFEST.files).length * 2,
    log: () => {},
  });
  const ask = (build, path) => handler({ Records: [{ cf: { request: { uri: `/t.publick.org/${build}${path}`, querystring: "" } } }] });
  await ask("a", "/about/");
  await ask("a", "/feed.xml");
  assert.equal(reads.filter((k) => k.endsWith("a.json")).length, 1);
  await ask("b", "/about/");
  await ask("c", "/about/"); // room for two builds: a, used longest ago, makes room
  await ask("b", "/about/");
  await ask("a", "/about/");
  assert.deepEqual(reads.filter((k) => k.includes("/builds/")).map((k) => k.split("/").pop()),
                   ["a.json", "b.json", "c.json", "a.json"]);
});

test("the origin function sends a file to the bucket with its type and cache lifetime", async () => {
  const handler = makeHandler({ getObject: async (key) => (key.endsWith(".json") ? JSON.stringify(MANIFEST) : null) });
  const forward = await handler({ Records: [{ cf: { request: {
    uri: `/t.publick.org/${MANIFEST.build}/static/css/site.css`, querystring: "v=cs" } } }] });
  assert.equal(forward.uri, "/blobs/css");
  // Encoded as SigV4 signs it: a space is %20, never "+", which S3 would read as itself.
  assert.equal(forward.querystring, "response-cache-control=public%2C%20max-age%3D31536000%2C%20immutable&"
    + "response-content-type=text%2Fcss%3B%20charset%3Dutf-8");
});

test("a homepage or 404 page too large for an answer the origin function makes is the bucket's", async () => {
  const big = { ...MANIFEST, files: { ...MANIFEST.files, "index.html": { blob: "big", type: "text/html; charset=utf-8",
                                                                          size: 1_200_000 } } };
  const reads = [];
  const handler = makeHandler({
    getObject: async (key) => { reads.push(key); return key.endsWith(".json") ? JSON.stringify(big) : "x".repeat(1_200_000); },
  });
  const home = await handler({ Records: [{ cf: { request: { uri: `/t.publick.org/${big.build}/`, querystring: "" } } }] });
  assert.equal(home.uri, "/blobs/big");
  assert.ok(!reads.includes("blobs/big"), "not read only to be refused");
  // A file listed smaller than it is is found out when read.
  const lying = { ...big, files: { ...big.files, "404.html": { blob: "big404", type: "text/html; charset=utf-8", size: 10 } } };
  const handler2 = makeHandler({
    getObject: async (key) => (key.endsWith(".json") ? JSON.stringify(lying) : "x".repeat(1_200_000)),
  });
  const missing = await handler2({ Records: [{ cf: { request: { uri: `/t.publick.org/${big.build}/nope/`, querystring: "" } } }] });
  assert.equal(missing.status, "404");
  assert.equal(missing.body, "Not found");
});

// The viewer function on requests a browser's URL would have tidied first.
async function asReceived(uri, querystring = {}, host = "t.publick.org") {
  STORE.clear();
  STORE.set("t.publick.org", siteValue(MANIFEST));
  return viewer.handler({ request: { method: "GET", uri, querystring, headers: { host: { value: host } }, cookies: {} } });
}

test("a path that climbs out of its folder is no page of the site", async () => {
  for (const uri of ["/../x.publick.org/B9/about/", "/about/../../x/", "/./about/", "/about/..", "/a\\b"]) {
    const answer = await asReceived(uri);
    assert.equal(answer.statusCode, 404, uri);
  }
  assert.equal((await asReceived("/.well-known/security.txt")).uri, `/t.publick.org/${MANIFEST.build}/.well-known/security.txt`);
});

test("a distribution for testing names the site by another header, built in in place of Host's", async () => {
  assert.match(SOURCE, /^const HOST_HEADER = "host";$/m);
  const built = SOURCE.replace(/^const HOST_HEADER = "host";$/m, 'const HOST_HEADER = "x-publick-host";')
    .replace(/^import cf from "cloudfront";$/m, "const cf = globalThis.__cloudfront;");
  const testing = await import(`data:text/javascript,${encodeURIComponent(`${built}\nexport { handler };`)}`);
  STORE.clear();
  STORE.set("t.publick.org", siteValue(MANIFEST));
  const answer = await testing.handler({ request: { method: "GET", uri: "/about/", querystring: {}, cookies: {},
    headers: { host: { value: "d111.cloudfront.net" }, "x-publick-host": { value: "t.publick.org" } } } });
  assert.equal(answer.uri, `/t.publick.org/${MANIFEST.build}/about/`);
});

test("the Host's port and a language still encoded are read as the Worker reads them", async () => {
  assert.equal((await asReceived("/about/", {}, "T.publick.org:443")).uri, `/t.publick.org/${MANIFEST.build}/about/`);
  const answer = await asReceived("/about/", { lang: { value: "%65s" }, q: { value: "a%26b" } });
  assert.equal(answer.statusCode, 302);
  assert.equal(answer.headers.location.value, "/about/?q=a%26b");
  assert.equal(answer.cookies.lang.value, "es");
});

// ---- The store's updater ----------------------------------------------------------------------------------

function notice(key, messageId = key) {
  return { messageId, body: JSON.stringify({ Records: [{ eventName: "ObjectCreated:Put", s3: { object: { key } } }] }) };
}

function fakeStore() {
  const store = { values: new Map(), etag: "e0", writes: [] };
  return {
    store,
    async etag() { return store.etag; },
    async update({ ifMatch, puts, deletes }) {
      if (ifMatch !== store.etag) throw Object.assign(new Error("conflict"), { conflict: true });
      assert.ok(puts.length + deletes.length <= MAX_KEYS);
      store.writes.push({ puts, deletes });
      for (const { key, value } of puts) store.values.set(key, value);
      for (const { key } of deletes) store.values.delete(key);
      store.etag = `e${store.writes.length}`;
      return store.etag;
    },
  };
}

test("the store's value is a site's build and its languages", () => {
  assert.equal(siteValue(MANIFEST), `${MANIFEST.build} es`);
  assert.equal(siteValue({ build: "b", files: { "index.html": entry("home") } }), "b");
});

test("the notices name the sites whose current.json changed, and nothing else", () => {
  const sites = changedSites([
    { messageId: "0", body: JSON.stringify({ Records: [{ s3: { object: { key: "sites/%E0%A4%A/current.json" } } }] }) },
    notice("sites/a.publick.org/current.json", "1"),
    notice("sites/A.publick.org/current.json", "2"),
    notice("sites/b.publick.org/builds/x.json", "3"),
    notice("blobs/abc", "4"),
    { messageId: "5", body: JSON.stringify({ Event: "s3:TestEvent" }) },
    { messageId: "6", body: "not json" },
  ]);
  assert.deepEqual([...sites].map(([host, ids]) => [host, [...ids]]), [["a.publick.org", ["1"]]]);
});

test("the engine's queue command's notice names its site (pipeline/deploy.py, store_notice)", () => {
  const body = JSON.stringify({ Records: [{ eventSource: "aws:s3",
    s3: { bucket: { name: "b" }, object: { key: "sites/t.publick.org/current.json" } } }] });
  const sites = changedSites([{ messageId: "1", body }]);
  assert.deepEqual([...sites].map(([host, ids]) => [host, [...ids]]), [["t.publick.org", ["1"]]]);
});

test("the updater writes each site as the bucket has it now, in as few writes as hold them", async () => {
  const objects = {};
  for (let i = 0; i < MAX_KEYS + 3; i++) {
    objects[`sites/s${i}.publick.org/current.json`] = JSON.stringify({ ...MANIFEST, build: `b${i}` });
  }
  const kvs = fakeStore();
  kvs.store.values.set("gone.publick.org", "old");
  const update = makeUpdater({ getObject: async (key) => objects[key] ?? null, store: kvs, log: () => {} });
  const records = [...Object.keys(objects).map((key) => notice(key)), notice("sites/gone.publick.org/current.json"),
                   notice("sites/s0.publick.org/current.json", "again")];
  assert.deepEqual(await update({ Records: records }), { batchItemFailures: [] });
  assert.equal(kvs.store.writes.length, 2);
  assert.equal(kvs.store.values.get("s7.publick.org"), "b7 es");
  assert.ok(!kvs.store.values.has("gone.publick.org"));
});

test("the updater tries again after another write, and reports what it couldn't read or write", async () => {
  const kvs = fakeStore();
  const objects = { "sites/a.publick.org/current.json": JSON.stringify(MANIFEST) };
  const logged = [];
  const update = makeUpdater({
    getObject: async (key) => {
      if (key.includes("broken")) throw new Error("S3 is down");
      return objects[key] ?? null;
    },
    store: kvs,
    log: (line) => logged.push(line),
  });
  await update({ Records: [notice("sites/a.publick.org/current.json")] });
  kvs.store.etag = "changed elsewhere";
  const result = await update({ Records: [notice("sites/a.publick.org/current.json", "a"),
                                          notice("sites/broken.publick.org/current.json", "b")] });
  assert.deepEqual(result, { batchItemFailures: [{ itemIdentifier: "b" }] });
  assert.equal(kvs.store.writes.length, 2);
  assert.match(logged.join("\n"), /broken.publick.org: S3 is down/);
  // A site read before another writer's write is read again: never written older than the bucket has it.
  const later = { ...MANIFEST, build: "20261003T110000Z-new" };
  let reads = 0;
  const racing = makeUpdater({
    getObject: async () => JSON.stringify(reads++ === 0 ? MANIFEST : later),
    store: {
      etag: async () => kvs.store.etag,
      async update(change) {
        if (reads === 1) {
          // Another batch wrote the newer build after this one read the older.
          kvs.store.values.set("a.publick.org", siteValue(later));
          kvs.store.etag = "theirs";
        }
        return kvs.update(change);
      },
    },
    log: () => {},
  });
  await racing({ Records: [notice("sites/a.publick.org/current.json", "r")] });
  assert.equal(kvs.store.values.get("a.publick.org"), siteValue(later));
  // A store that keeps refusing is reported for every message, to be tried again.
  kvs.update = async () => { throw Object.assign(new Error("conflict"), { conflict: true }); };
  const refused = await update({ Records: [notice("sites/a.publick.org/current.json", "c")] });
  assert.deepEqual(refused, { batchItemFailures: [{ itemIdentifier: "c" }] });
});

test("the updater keeps the ETag its write returned, and reads the store's only when it has none", async () => {
  const kvs = fakeStore();
  let described = 0;
  const counted = { etag: async () => { described++; return kvs.etag(); }, update: (change) => kvs.update(change) };
  const waits = [];
  const update = makeUpdater({ getObject: async () => JSON.stringify(MANIFEST), store: counted, log: () => {},
                               sleep: async (ms) => { waits.push(ms); } });
  for (const id of ["1", "2", "3"]) {
    assert.deepEqual(await update({ Records: [notice("sites/a.publick.org/current.json", id)] }), { batchItemFailures: [] });
  }
  assert.equal(described, 1);
  assert.equal(kvs.store.writes.length, 3);
  // Another writer since: the kept ETag meets a conflict, and the ETag and the site are read again.
  const later = { ...MANIFEST, build: "20261003T110000Z-new" };
  kvs.store.etag = "theirs";
  const again = makeUpdater({ getObject: async () => JSON.stringify(later), store: counted, log: () => {} });
  await again({ Records: [notice("sites/a.publick.org/current.json", "x")] }); // its first batch: reads the ETag
  assert.equal(described, 2);
  kvs.store.etag = "theirs again";
  assert.deepEqual(await update({ Records: [notice("sites/a.publick.org/current.json", "4")] }), { batchItemFailures: [] });
  assert.equal(described, 3);
  assert.equal(kvs.store.values.get("a.publick.org"), siteValue(MANIFEST));
  assert.deepEqual(waits, []); // read again at once: only out of date, no one to wait for
  // A write that failed for another reason: the next batch reads the ETag first.
  const failing = { ...counted, update: async () => { throw new Error("throttled"); } };
  const flaky = makeUpdater({ getObject: async () => JSON.stringify(MANIFEST), store: failing, log: () => {} });
  assert.deepEqual(await flaky({ Records: [notice("sites/a.publick.org/current.json", "y")] }),
                   { batchItemFailures: [{ itemIdentifier: "y" }] });
  await flaky({ Records: [notice("sites/a.publick.org/current.json", "z")] });
  assert.equal(described, 5);
});

test("a kept ETag out of date is read again at once, and uses none of a write's tries", async () => {
  const kvs = fakeStore();
  let described = 0;
  const waits = [];
  const store = { etag: async () => { described++; return kvs.etag(); }, update: (change) => kvs.update(change) };
  const update = makeUpdater({ getObject: async () => JSON.stringify(MANIFEST), store, log: () => {},
                               sleep: async (ms) => { waits.push(ms); } });
  await update({ Records: [notice("sites/a.publick.org/current.json", "1")] });
  // Another writer since, and a store that then refuses every write: the first conflict, on the kept ETag, is
  // read again at once, and the write still gets all its tries, each after a wait.
  kvs.store.etag = "moved on";
  store.update = async () => { throw Object.assign(new Error("conflict"), { conflict: true }); };
  described = 0;
  assert.deepEqual(await update({ Records: [notice("sites/a.publick.org/current.json", "2")] }),
                   { batchItemFailures: [{ itemIdentifier: "2" }] });
  assert.equal(described, 8);
  assert.equal(waits.length, 7);
});

test("a manifest in a format the edge can't read leaves the site as it was", async () => {
  const kvs = fakeStore();
  kvs.store.values.set("a.publick.org", "old");
  const update = makeUpdater({
    getObject: async () => JSON.stringify({ ...MANIFEST, format: 2 }), store: kvs, log: () => {} });
  assert.deepEqual(await update({ Records: [notice("sites/a.publick.org/current.json")] }), { batchItemFailures: [] });
  assert.equal(kvs.store.values.get("a.publick.org"), "old");
});

test("batches at once leave the store as the bucket has it last", async () => {
  const kvs = fakeStore();
  const value = (build) => JSON.stringify({ ...MANIFEST, build });
  // Three publishes, each followed by its batch. Each batch first reads its own publish's build, and the
  // earlier the batch, the longer its read takes, so the oldest would be written last; read again, the
  // bucket has the last build.
  const batches = ["b1", "b2", "b3"].map((build, i) => {
    let first = true;
    const getObject = async () => {
      if (!first) return value("b3");
      first = false;
      await new Promise((resolve) => setTimeout(resolve, 10 * (3 - i)));
      return value(build);
    };
    return makeUpdater({ getObject, store: kvs, log: () => {} })({ Records: [notice("sites/a.publick.org/current.json", `m${i}`)] });
  });
  for (const result of await Promise.all(batches)) assert.deepEqual(result, { batchItemFailures: [] });
  assert.equal(kvs.store.values.get("a.publick.org"), siteValue({ ...MANIFEST, build: "b3" }));
});

test("after another write, a site that can't be read again, or a store that can't be read, is tried again", async () => {
  const kvs = fakeStore();
  let reads = 0;
  const bumpingStore = {
    etag: () => kvs.etag(),
    async update(change) {
      if (reads === 2) kvs.store.etag = "theirs"; // another writer, once, after the first reads
      return kvs.update(change);
    },
  };
  const update = makeUpdater({
    getObject: async (key) => {
      reads++;
      if (key.includes("b.") && reads > 2) throw new Error("S3 is down");
      return JSON.stringify(MANIFEST);
    },
    store: bumpingStore,
    log: () => {},
  });
  const result = await update({ Records: [notice("sites/a.publick.org/current.json", "a"),
                                          notice("sites/b.publick.org/current.json", "b")] });
  assert.deepEqual(result, { batchItemFailures: [{ itemIdentifier: "b" }] });
  assert.equal(kvs.store.values.get("a.publick.org"), siteValue(MANIFEST));
  // The store can't be read at all: every message is tried again.
  const down = makeUpdater({
    getObject: async () => JSON.stringify(MANIFEST),
    store: { etag: async () => { throw new Error("no store"); }, update: async () => { throw new Error("no store"); } },
    log: () => {},
  });
  assert.deepEqual(await down({ Records: [notice("sites/a.publick.org/current.json", "x")] }),
                   { batchItemFailures: [{ itemIdentifier: "x" }] });
});

test("a write that keeps meeting others waits longer each time, then is tried again later", async () => {
  const waits = [];
  const update = makeUpdater({
    getObject: async () => JSON.stringify(MANIFEST),
    store: { etag: async () => "e", update: async () => { throw Object.assign(new Error("conflict"), { conflict: true }); } },
    log: () => {},
    sleep: async (ms) => { waits.push(ms); },
  });
  assert.deepEqual(await update({ Records: [notice("sites/a.publick.org/current.json", "x")] }),
                   { batchItemFailures: [{ itemIdentifier: "x" }] });
  assert.equal(waits.length, 7);
  waits.forEach((ms, i) => assert.ok(ms >= 0 && ms <= 100 * (i + 1), `${i}: ${ms}`));
});
