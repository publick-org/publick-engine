// The sites' Lambda@Edge function, on origin request: a request CloudFront's cache couldn't answer, which the
// viewer function (viewer.js) has rewritten to /<host>/<build>/<path>. It reads that build's manifest from the
// sites bucket (pipeline/deploy.py), answers as worker/sites.js does with the same resolve() and movedTo(),
// and either sends the request on to the bucket for the file's blob, with the file's content type and cache
// lifetime as S3's response-* overrides, or answers itself: a redirect, the site's 404 page, or the homepage
// of a site in more than one language (which varies by who asks).
//
// A build's manifest never changes, so each instance keeps the manifests it has read, up to MAX_CACHED_FILES
// files in all, the ones used longest ago making room. Whatever CloudFront caches, it caches by build, so a
// publish needs no purge.
//
// makeHandler({ getObject }) takes the bucket's reader: getObject(key) is the object's body as a string, or
// null if there is none, and throws if the bucket can't be read. lambda.mjs gives it S3's.
import { blobPrefix } from "../blobs.js";
import { FORMAT, MAX_CACHED_FILES, movedTo, resolve, siteLanguages, versionMatches } from "../sites.js";

const IMMUTABLE = "public, max-age=31536000, immutable";
const SHORT = "public, max-age=300";
const BRIEF = "public, max-age=60";
// The headers every answer has. CloudFront's response headers policy sets them too; an answer made here
// carries its own, as worker/sites.js's do.
const HEADERS = {
  "Strict-Transport-Security": "max-age=31536000",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=(self)",
  "Content-Security-Policy": "frame-ancestors 'self'",
  "X-Frame-Options": "SAMEORIGIN",
};
const UNAVAILABLE = "This page is temporarily unavailable. Please try again in a minute.";
// The most an answer made by a Lambda@Edge function on origin request may hold (1 MB, less its headers'
// room). A larger page is sent to the bucket as any other file is (made()).
export const MAX_MADE_BYTES = 1_000_000 - 20_000;

function answer(status, headers, body = "") {
  const all = { ...HEADERS, ...headers };
  const response = { status: String(status), headers: {} };
  for (const [key, value] of Object.entries(all)) response.headers[key.toLowerCase()] = [{ key, value }];
  if (body) response.body = body;
  return response;
}

export function unavailable() {
  return answer(503, { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", "Retry-After": "60" },
                UNAVAILABLE);
}

export function makeHandler({ getObject, maxFiles = MAX_CACHED_FILES, log = console.error }) {
  const manifests = new Map(); // "<host>/<build>" -> {manifest, weight}, used longest ago first
  let cachedFiles = 0;

  async function load(host, build) {
    const name = `${host}/${build}`;
    const cached = manifests.get(name);
    if (cached) {
      manifests.delete(name);
      manifests.set(name, cached);
      return cached.manifest;
    }
    const text = await getObject(`sites/${host}/builds/${build}.json`);
    if (text === null) throw new Error(`${host}: no build ${build}`);
    const manifest = JSON.parse(text);
    if (manifest.format !== FORMAT) throw new Error(`${host}: manifest format ${manifest.format}, this reads ${FORMAT}`);
    const weight = Math.max(1, Object.keys(manifest.files || {}).length);
    while (manifests.size && cachedFiles + weight > maxFiles) {
      const [oldest, { weight: w }] = manifests.entries().next().value;
      manifests.delete(oldest);
      cachedFiles -= w;
    }
    manifests.set(name, { manifest, weight });
    cachedFiles += weight;
    return manifest;
  }

  // The request, sent on to the bucket for the file's blob, with its type and cache lifetime as S3's
  // response-* parameters (encoded as SigV4 signs them: a space as %20, never "+").
  function forward(request, host, manifest, entry, cacheControl) {
    request.uri = `/${blobPrefix(manifest, host)}${entry.blob}`;
    request.querystring = [["response-cache-control", cacheControl], ["response-content-type", entry.type]]
      .map(([name, value]) => `${name}=${encodeURIComponent(value)}`).join("&");
    return request;
  }

  // A file's own answer, made here from its blob: for answers the bucket's can't be (another status, Vary).
  // null if the file is too large for an answer made here.
  async function made(host, manifest, entry, status, headers) {
    if (entry.size > MAX_MADE_BYTES) return null;
    const body = await getObject(`${blobPrefix(manifest, host)}${entry.blob}`);
    if (body === null) throw new Error(`${host}: no blob ${entry.blob}`);
    if (Buffer.byteLength(body) > MAX_MADE_BYTES) return null;
    return answer(status, { "Content-Type": entry.type, ETag: `"${entry.blob}"`, ...headers }, body);
  }

  async function route(request) {
    const parts = /^\/([^/]+)\/([^/]+)(\/.*)$/.exec(request.uri);
    if (!parts) return answer(404, { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": BRIEF }, "No site here.");
    const [, host, build, path] = parts;
    const search = request.querystring ? `?${request.querystring}` : "";
    const manifest = await load(host, build);
    const moved = (location) => answer(301, { Location: `https://${host}${location}${search}`, "Cache-Control": SHORT });
    const target = movedTo(manifest.redirects, path);
    // Only to another page of the site: "//other.site/" would leave it.
    if (target && /^\/(?![/\\])/.test(target)) return moved(target);
    const { key, redirect: canonical } = resolve(manifest.files, path);
    if (canonical) return moved(canonical);
    if (key && Object.hasOwn(manifest.files, key)) {
      const entry = manifest.files[key];
      // The homepage of a site in more than one language: the viewer function sends visitors who ask for
      // another language to its own, so this is the English one, which browsers must keep apart by who asks.
      // One too large to make here is served from the bucket, without Vary: browsers may keep it for five
      // minutes after a visitor chooses another language.
      if (path === "/" && siteLanguages(manifest.files).length) {
        const home = await made(host, manifest, entry, 200, { "Cache-Control": SHORT, Vary: "Accept-Language, Cookie" });
        if (home) return home;
      }
      return forward(request, host, manifest, entry, versionMatches(new URL(`https://${host}${path}${search}`), entry)
        ? IMMUTABLE : SHORT);
    }
    const folder = path.split("/")[1];
    const notFound = /^[a-z]{2}$/.test(folder) && manifest.files[`${folder}/404.html`] ? `${folder}/404.html` : "404.html";
    if (Object.hasOwn(manifest.files, notFound)) {
      const page = await made(host, manifest, manifest.files[notFound], 404, { "Cache-Control": BRIEF });
      if (page) return page;
    }
    return answer(404, { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": BRIEF }, "Not found");
  }

  return async function handler(event) {
    const request = event.Records[0].cf.request;
    try {
      return await route(request);
    } catch (error) {
      // The bucket failing, or a build that can't be read: a plain 503, never CloudFront's own error page.
      log(`${request.uri}: ${error.stack || error.message}`);
      return unavailable();
    }
  };
}
