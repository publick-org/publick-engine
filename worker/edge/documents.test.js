// Run with: node --test worker/edge/documents.test.js
//
// The documents host on CloudFront (documents.mjs, on origin response): worker/sites.test.js's tests of the
// Worker's files host, case for case, against the edge function. CloudFront hands it the request as it went to
// the bucket (the path still encoded) and the bucket's response; what it returns is what CloudFront caches and
// serves. Methods other than GET and HEAD never reach the bucket there (the distribution allows only those), but
// a response to one is still passed on untouched.
import assert from "node:assert/strict";
import { test } from "node:test";

import { documentsHandler } from "./documents.mjs";

// The origin response event CloudFront gives the function.
function event(uri, { method = "GET", status = 200, headers = {} } = {}) {
  const response = { status: String(status), statusDescription: "OK", headers: {} };
  for (const [key, value] of Object.entries({ "Content-Type": "application/pdf", ETag: '"e"', ...headers })) {
    response.headers[key.toLowerCase()] = [{ key, value }];
  }
  return { Records: [{ cf: { config: { eventType: "origin-response" }, request: { method, uri, querystring: "", headers: {} }, response } }] };
}

const NOINDEX = [{ key: "X-Robots-Tag", value: "noindex" }];
const quiet = () => {};

test("every file found is kept out of search engines, and is otherwise the bucket's answer", async () => {
  for (const uri of ["/t-ma/minutes/a%20b.pdf", "/t-ma/agendas/x.txt", "/t-ma/archive/pdf/ab12.pdf",
    "/t-ma/archive/manifests/2026.json", "/t-ma.pdf", "/", "/%E0%A4%A.pdf", "/t-ma/agendas/constructor"]) {
    const before = event(uri);
    const expected = structuredClone(before.Records[0].cf.response);
    const response = documentsHandler(before);
    assert.deepEqual(response.headers["x-robots-tag"], NOINDEX, uri);
    assert.equal(response.headers.link, undefined, uri);
    delete response.headers["x-robots-tag"];
    assert.deepEqual(response, expected, uri);
  }
});

test("HEAD, a range and an unchanged file are kept out too; a missing file is passed on as it is", async () => {
  for (const [status, method] of [[200, "HEAD"], [206, "GET"], [304, "GET"], [304, "HEAD"]]) {
    const response = documentsHandler(event("/t-ma/minutes/a%20b.pdf", { status, method }));
    assert.equal(response.status, String(status));
    assert.deepEqual(response.headers["x-robots-tag"], NOINDEX, `${method} ${status}`);
  }
  // A key the bucket hasn't got is a 403 through origin access control, or a 404 where it may list.
  for (const status of [301, 403, 404, 500]) {
    const before = event("/t-ma/minutes/a%20b.pdf", { status, headers: { "Content-Type": "application/xml" } });
    const expected = structuredClone(before.Records[0].cf.response);
    assert.deepEqual(documentsHandler(before), expected, String(status));
  }
});

test("other methods are passed through", async () => {
  const before = event("/t-ma/minutes/a%20b.pdf", { method: "POST", status: 200 });
  const expected = structuredClone(before.Records[0].cf.response);
  assert.deepEqual(documentsHandler(before), expected);
});

test("the packaged function adds the header with no config.json, and passes the file on if it fails", async () => {
  // Here lambda.mjs has no config.json beside it, and needs none.
  const { documentsResponse } = await import("./lambda.mjs");
  const response = await documentsResponse(event("/t-ma/minutes/a%20b.pdf"));
  assert.deepEqual(response.headers["x-robots-tag"], NOINDEX);
  // A response with no headers object can't take the header: it goes on as it came.
  const odd = event("/t-ma/minutes/a%20b.pdf");
  odd.Records[0].cf.response.headers = null;
  const expected = structuredClone(odd.Records[0].cf.response);
  const realError = console.error;
  console.error = quiet;
  try {
    assert.deepEqual(await documentsResponse(odd), expected);
  } finally {
    console.error = realError;
  }
});
