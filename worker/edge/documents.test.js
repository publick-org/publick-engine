// Run with: node --test worker/edge/documents.test.js
//
// The documents host on CloudFront (documents.mjs, on origin response): worker/sites.test.js's tests of the
// Worker's files host, case for case, against the edge function. CloudFront hands it the request as it went to
// the bucket (the path still encoded) and the bucket's response; what it returns is what CloudFront caches and
// serves. Methods other than GET and HEAD never reach the bucket there (the distribution allows only those), but
// a response to one is still passed on untouched.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import { DOCUMENT_PAGES_RETRY_MS, DOCUMENT_PAGES_TTL_MS, DOCUMENT_PAGE_WAIT_MS, DOCUMENT_READ_STALE_MS, MAX_CACHED_DOCUMENTS,
  clearDocumentPages } from "../sites.js";
import { makeDocumentsHandler } from "./documents.mjs";

const PAGE = "https://t-ma.publick.org/meetings/2026-11-24-city-council/";
const HOST = "files.publick.org";
const LISTS = { "files/files.publick.org/t-ma.json": { format: 1, pages: { "/t-ma/minutes/a b.pdf": PAGE } } };

beforeEach(() => clearDocumentPages());

// The sites bucket's reader, over a dict of key -> JSON value, noting each key read.
function reader(objects = LISTS) {
  const reads = [];
  const getObject = async (key) => {
    reads.push(key);
    return key in objects ? JSON.stringify(objects[key]) : null;
  };
  return { reads, getObject };
}

// The origin response event CloudFront gives the function.
function event(uri, { method = "GET", status = 200, headers = {} } = {}) {
  const response = { status: String(status), statusDescription: "OK", headers: {} };
  for (const [key, value] of Object.entries({ "Content-Type": "application/pdf", ETag: '"e"', ...headers })) {
    response.headers[key.toLowerCase()] = [{ key, value }];
  }
  return { Records: [{ cf: { config: { eventType: "origin-response" }, request: { method, uri, querystring: "", headers: {} }, response } }] };
}

const link = (response) => response.headers.link?.[0]?.value ?? null;
const quiet = () => {};

test("a saved PDF names its meeting's page as its canonical address", async () => {
  const { getObject } = reader();
  const handler = makeDocumentsHandler({ getObject, host: "FILES.publick.org" });
  const response = await handler(event("/t-ma/minutes/a%20b.pdf"));
  assert.equal(response.status, "200");
  assert.equal(link(response), `<${PAGE}>; rel="canonical"`);
  assert.equal(response.headers.link[0].key, "Link");
  // The bucket's own answer otherwise, as it gave it.
  assert.equal(response.headers["content-type"][0].value, "application/pdf");
  assert.equal(response.headers.etag[0].value, '"e"');
});

test("a town's archive is kept out of search engines, and no list is read for it", async () => {
  const { reads, getObject } = reader();
  const handler = makeDocumentsHandler({ getObject, host: HOST });
  for (const uri of ["/t-ma/archive/pdf/ab12.pdf", "/t-ma/archive/text/ab12.txt", "/t-ma/archive/manifests/2026.json"]) {
    for (const method of ["GET", "HEAD"]) {
      const response = await handler(event(uri, { method }));
      assert.deepEqual(response.headers["x-robots-tag"], [{ key: "X-Robots-Tag", value: "noindex" }], uri);
      assert.equal(link(response), null);
    }
  }
  assert.deepEqual(reads, []);
  // A missing file is passed on as the bucket gave it; a folder named archive elsewhere isn't the archive.
  assert.equal((await handler(event("/t-ma/archive/pdf/none.pdf", { status: 404 }))).headers["x-robots-tag"], undefined);
  const saved = await handler(event("/t-ma/minutes/archive/a.pdf"));
  assert.equal(saved.headers["x-robots-tag"], undefined);
});

test("HEAD, a range and an unchanged file name the page too; a missing file doesn't", async () => {
  const handler = makeDocumentsHandler({ ...reader(), host: HOST });
  for (const [status, method] of [[206, "GET"], [304, "GET"], [200, "HEAD"]]) {
    const response = await handler(event("/t-ma/minutes/a%20b.pdf", { status, method }));
    assert.equal(response.status, String(status));
    assert.equal(link(response), `<${PAGE}>; rel="canonical"`);
  }
  // A key the bucket hasn't got is a 403 through origin access control, or a 404 where it may list.
  for (const status of [403, 404]) {
    const response = await handler(event("/t-ma/minutes/a%20b.pdf", { status, headers: { "Content-Type": "application/xml" } }));
    assert.equal(response.status, String(status));
    assert.equal(link(response), null);
  }
});

test("a file with no page, or in a folder with no list, is passed through as it is", async () => {
  const handler = makeDocumentsHandler({ ...reader(), host: HOST });
  for (const path of ["/t-ma/minutes/other.pdf", "/other-ma/minutes/a%20b.pdf", "/t-ma.pdf", "/", "/%E0%A4%A.pdf", "/t-ma/agendas/constructor"]) {
    const before = event(path);
    const expected = structuredClone(before.Records[0].cf.response);
    const response = await handler(before);
    assert.deepEqual(response, expected, path);
  }
});

test("the files host never reads a site's manifest, and passes other methods through", async () => {
  const { reads, getObject } = reader();
  const handler = makeDocumentsHandler({ getObject, host: HOST });
  const response = await handler(event("/t-ma/minutes/a%20b.pdf", { method: "POST", status: 405 }));
  assert.equal(response.status, "405");
  assert.equal(link(response), null);
  assert.equal(reads.length, 0);
  await handler(event("/t-ma/minutes/a%20b.pdf"));
  assert.ok(reads.length && reads.every((key) => key.startsWith("files/")));
  // Without its hostname there is no documents host to answer for.
  assert.throws(() => makeDocumentsHandler({ getObject }), /hostname/);
});

test("a list it can't read, or a page that isn't an address, never stops the file", async () => {
  const failing = { getObject: async () => { throw new Error("S3 is down"); } };
  const odd = reader({ "files/files.publick.org/t-ma.json": { format: 1, pages: {
    "/t-ma/minutes/a.pdf": "/meetings/x/", "/t-ma/minutes/b.pdf": "https://t-ma.publick.org/x/>; rel=next",
    "/t-ma/minutes/c.pdf": "https://t-ma.publick.org/réunion/" } } });
  const later = reader({ "files/files.publick.org/t-ma.json": { format: 2, pages: { "/t-ma/minutes/a b.pdf": PAGE } } });
  const broken = { getObject: async () => "{not json" };
  for (const [bucket, path] of [[failing, "/t-ma/minutes/a%20b.pdf"], [odd, "/t-ma/minutes/a.pdf"], [odd, "/t-ma/minutes/b.pdf"],
    [odd, "/t-ma/minutes/c.pdf"], [later, "/t-ma/minutes/a%20b.pdf"], [broken, "/t-ma/minutes/a%20b.pdf"]]) {
    clearDocumentPages();
    const realError = console.error;
    console.error = quiet;
    try {
      const response = await makeDocumentsHandler({ getObject: bucket.getObject, host: HOST, log: quiet })(event(path));
      assert.equal(response.status, "200");
      assert.equal(link(response), null);
    } finally {
      console.error = realError;
    }
  }
});

test("a folder's list is read once in a while, and kept if the bucket stops answering", async () => {
  const objects = { "files/files.publick.org/t-ma.json": { format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } } };
  let down = false;
  let clock = 0;
  const reads = [];
  const getObject = async (key) => {
    reads.push(key);
    if (down) throw new Error("S3 is down");
    return objects[key] ? JSON.stringify(objects[key]) : null;
  };
  const handler = makeDocumentsHandler({ getObject, host: HOST, now: () => clock });
  const realError = console.error;
  console.error = quiet;
  try {
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), `<${PAGE}>; rel="canonical"`);
    clock = 1000;
    assert.equal(link(await handler(event("/t-ma/agendas/b.pdf"))), null);
    assert.equal(reads.length, 1);
    down = true;
    clock = DOCUMENT_PAGES_TTL_MS + 1;
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), `<${PAGE}>; rel="canonical"`);
    assert.equal(reads.length, 2);
    down = false;
    objects["files/files.publick.org/t-ma.json"].pages = {};
    clock = 2 * DOCUMENT_PAGES_TTL_MS + 2;
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), null);
  } finally {
    console.error = realError;
  }
});

test("requests that need a list at once share one read of it, and only PDFs need one", async () => {
  const reads = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let clock = 0;
  const getObject = async (key) => {
    reads.push(key);
    await gate;
    return JSON.stringify({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } });
  };
  const handler = makeDocumentsHandler({ getObject, host: HOST, now: () => clock });
  const asked = [0, 1, 2].map(() => handler(event("/t-ma/minutes/a.pdf")));
  release();
  assert.deepEqual((await Promise.all(asked)).map(link), Array(3).fill(`<${PAGE}>; rel="canonical"`));
  assert.equal(reads.length, 1);
  assert.equal(link(await handler(event("/t-ma/agendas/x.txt"))), null);
  assert.equal(link(await handler(event("/t-ma"))), null);
  assert.equal(reads.length, 1);
  clock = DOCUMENT_PAGES_TTL_MS;
  await Promise.all([0, 1, 2].map(() => handler(event("/t-ma/minutes/a.pdf"))));
  assert.equal(reads.length, 2);
  clock = DOCUMENT_PAGES_TTL_MS + 1;
  assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), `<${PAGE}>; rel="canonical"`);
  assert.equal(reads.length, 2);
});

test("the lists used longest ago make room for others", async () => {
  const half = Math.floor(MAX_CACHED_DOCUMENTS / 2) + 1;
  const list = (folder) => Object.fromEntries(Array.from({ length: half }, (_, i) => [`/${folder}/minutes/${i}.pdf`, PAGE]));
  const reads = [];
  const getObject = async (key) => {
    reads.push(key);
    return JSON.stringify({ format: 1, pages: list(key.split("/")[2].replace(".json", "")) });
  };
  const handler = makeDocumentsHandler({ getObject, host: HOST, now: () => 0 });
  await handler(event("/a-ma/minutes/0.pdf"));
  await handler(event("/b-ma/minutes/0.pdf"));
  await handler(event("/b-ma/minutes/1.pdf"));
  assert.equal(reads.length, 2);
  await handler(event("/a-ma/minutes/0.pdf"));
  assert.equal(reads.length, 3);
});

test("a list it couldn't read is read again a little later, not on every request", async () => {
  let down = true;
  let reads = 0;
  let clock = 0;
  // Failing as the call is made, not later: the read still ends, and isn't left shared for good.
  const getObject = () => {
    reads += 1;
    if (down) throw new Error("S3 is down");
    return Promise.resolve(JSON.stringify({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } }));
  };
  const handler = makeDocumentsHandler({ getObject, host: HOST, now: () => clock });
  const realError = console.error;
  console.error = quiet;
  try {
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), null);
    clock = 1;
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), null);
    assert.equal(reads, 1);
    down = false;
    clock = DOCUMENT_PAGES_RETRY_MS;
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), `<${PAGE}>; rel="canonical"`);
    assert.equal(reads, 2);
  } finally {
    console.error = realError;
  }
});

test("a read that never ends is shared only briefly, and a later request reads again", async () => {
  let calls = 0;
  const getObject = () => {
    calls += 1;
    return calls === 1 ? new Promise(() => {}) : Promise.resolve(JSON.stringify({ format: 1, pages: { "/t-ma/minutes/a.pdf": PAGE } }));
  };
  const handler = makeDocumentsHandler({ getObject, host: HOST, wait: 20, now: () => 0 });
  // The first request isn't held up by it, and has no page.
  assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), null);
  const realNow = Date.now;
  Date.now = () => realNow() + DOCUMENT_READ_STALE_MS;
  try {
    assert.equal(link(await handler(event("/t-ma/minutes/a.pdf"))), `<${PAGE}>; rel="canonical"`);
  } finally {
    Date.now = realNow;
  }
  assert.equal(calls, 2);
});

test("a list slow to read doesn't hold the file up", async () => {
  const handler = makeDocumentsHandler({ getObject: () => new Promise(() => {}), host: HOST });
  const started = Date.now();
  const response = await handler(event("/t-ma/minutes/a.pdf"));
  assert.equal(response.status, "200");
  assert.equal(link(response), null);
  assert.ok(Date.now() - started < DOCUMENT_PAGE_WAIT_MS + 500);
});

test("the packaged function passes the file on when it can't start", async () => {
  // Here lambda.mjs has no config.json beside it: no bucket, region or hostname.
  const { documentsResponse } = await import("./lambda.mjs");
  const before = event("/t-ma/minutes/a%20b.pdf");
  const expected = structuredClone(before.Records[0].cf.response);
  const realError = console.error;
  console.error = quiet;
  try {
    assert.deepEqual(await documentsResponse(before), expected);
  } finally {
    console.error = realError;
  }
});
