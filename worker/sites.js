// How the network's Worker (index.js) serves every Publick site from the
// sites bucket (see pipeline/deploy.py). Kept apart from index.js, whose
// module may export only the Worker's handler.
//
// The site is chosen by the request's hostname: gloucester-ma.publick.org is
// read from sites/gloucester-ma.publick.org/current.json, a manifest mapping
// each path to a blob. Paths resolve as GitHub Pages resolved them: /about/
// serves about/index.html, /about redirects to /about/, and anything unknown
// gets the site's 404.html with status 404: its language's, for a path under a
// language's folder (/es/... gets es/404.html). An address the manifest lists
// in its redirects (a meeting's page that moved when its listings were shown
// as one meeting, pipeline/identity.py) is a permanent redirect to its new
// address; the build's own page there, for other hosts, isn't served.
//
// A site in more than one language (English at the root, Spanish under /es/)
// opens its homepage in the language the visitor's browser asks for first:
// / redirects to /es/ for a browser set to Spanish. The language switch on
// every page links with ?lang=<language>, which remembers the choice in a
// cookie, over the browser's, for the homepage. Every other address is served
// as asked, so a shared link opens in the language it was shared in.
//
// A hostname in FILES_HOSTS (wrangler.toml's [vars]: files.publick.org, the
// towns' documents bucket) is passed through to the bucket as asked, and a
// saved agenda or minutes there gets a Link header naming its meeting's page
// as its canonical address (documentPage()), so search engines list the page,
// with its summary, rather than the PDF; a file of a town's archive
// (ARCHIVE_PATH) gets X-Robots-Tag: noindex instead. A rollback leaves the list as the
// latest publish wrote it: a page it names that the older build lacks is a
// 404, which search engines take as no canonical.
//
// The addresses that take a POST are the weekly digest's signup form's
// (digest.js), on a site whose digest has a signup (its digest/thanks/ page),
// and the address alerts' (alerts.js), on a site with alerts (its alerts/thanks/
// page) and the alerts' database.
//
// Under load: each file's content (a blob, named by its hash, so it never
// changes) is kept in the data center's cache (the Cache API) after its first
// read, so a busy page is read from the bucket once per data center rather than
// once per visit. If the bucket can't be read, a site keeps being served from
// the manifest this Worker instance last read; with none, the visitor gets a
// plain "try again shortly" (503), never Cloudflare's error page.

import { SIGNUP_PATH, subscribe } from "./digest.js";
import { PATHS as ALERTS_PATHS, route as alerts } from "./alerts.js";
import { blobPrefix } from "./blobs.js";

export const FORMAT = 1;
// How long a Worker instance reuses a site's manifest before reading it again.
export const MANIFEST_TTL_MS = 60_000;
// How much of the sites' manifests an instance keeps, counted in files listed (a hostname with no site, or a
// manifest it can't read, counts as one): about 225 bytes of memory each once parsed, so about 34 MB of the
// instance's 128 MB, however many sites there are. The site used longest ago makes room, so requests for
// made-up hostnames (*.publick.org reaches this Worker) push out only each other and sites nobody is reading.
export const MAX_CACHED_FILES = 150_000;
const IMMUTABLE = "public, max-age=31536000, immutable";
const SHORT = "public, max-age=300";

// How soon after reading a site's manifest an instance may read it again for a request that asks for
// a newer build's asset (route()): one read in this many milliseconds, however many such requests come.
export const MANIFEST_REFRESH_MS = 5_000;

const manifests = new Map(); // hostname -> {manifest, fetchedAt, error, weight}, used longest ago first
let cachedFiles = 0; // the sum of the weights in manifests
// The cookie that remembers the language a visitor chose with the switch.
export const LANG_COOKIE = "lang";
const YEAR = 365 * 24 * 60 * 60;

// The site's manifest, read from the bucket at most once per MANIFEST_TTL_MS (refresh: read now, unless
// it was read within MANIFEST_REFRESH_MS). A manifest in a format this Worker doesn't read is remembered
// as such for as long, so a site stuck that way costs one read per TTL, not one per request.
export async function loadManifest(env, host, now = Date.now(), { refresh = false } = {}) {
  const cached = manifests.get(host);
  if (cached && now - cached.fetchedAt < (refresh ? MANIFEST_REFRESH_MS : MANIFEST_TTL_MS)) {
    // Used now: to the back of the queue for eviction.
    manifests.delete(host);
    manifests.set(host, cached);
    if (cached.error) throw cached.error;
    return cached.manifest;
  }
  let manifest;
  try {
    const object = await env.SITES.get(`sites/${host}/current.json`);
    manifest = object ? await object.json() : null;
  } catch (error) {
    // The bucket didn't answer: keep serving the site as last read, and try again on the next request.
    if (cached?.manifest) {
      console.error(`${host}: reading the manifest failed, serving the one read before: ${error.message}`);
      return cached.manifest;
    }
    throw error;
  }
  let error = null;
  if (manifest && manifest.format !== FORMAT) {
    error = new Error(`${host}: manifest format ${manifest.format}, this Worker reads ${FORMAT}`);
    manifest = null;
  }
  const weight = Math.max(1, Object.keys(manifest?.files || {}).length);
  forget(host);
  // The sites used longest ago make room; one site larger than the whole allowance is still kept, alone.
  while (manifests.size && cachedFiles + weight > MAX_CACHED_FILES) forget(manifests.keys().next().value);
  manifests.set(host, { manifest, fetchedAt: now, error, weight });
  cachedFiles += weight;
  if (error) throw error;
  return manifest;
}

function forget(host) {
  const cached = manifests.get(host);
  if (!cached) return;
  manifests.delete(host);
  cachedFiles -= cached.weight;
}

export function clearManifests() {
  manifests.clear();
  cachedFiles = 0;
}

// How long an instance reuses a town's list of saved PDFs and their pages (documentPage()) before reading
// it again, and how many of their entries it keeps (about 200 bytes each once parsed, so about 20 MB).
export const DOCUMENT_PAGES_TTL_MS = 300_000;
export const MAX_CACHED_DOCUMENTS = 100_000;
// How long a PDF waits for its page to be found before it's served without it.
export const DOCUMENT_PAGE_WAIT_MS = 1_000;
// After a read that failed, how long before the list is read again; and how long a read in progress is
// shared before a request starts its own (one whose request ended may never finish).
export const DOCUMENT_PAGES_RETRY_MS = 30_000;
export const DOCUMENT_READ_STALE_MS = 5_000;
const DOCUMENT_PAGES_FORMAT = 1;
const documentLists = new Map(); // key -> {pages, fetchedAt, weight}, used longest ago first
const documentReads = new Map(); // key -> {reading, startedAt}: the read in progress, shared by the requests that need it
let cachedDocuments = 0;

export function clearDocumentPages() {
  documentLists.clear();
  documentReads.clear();
  cachedDocuments = 0;
}

// The hostnames this Worker passes through to the documents bucket.
export function filesHosts(env) {
  return String(env.FILES_HOSTS || "").split(",").map((h) => h.trim().toLowerCase()).filter(Boolean);
}

function keepDocumentList(key, pages, now) {
  const old = documentLists.get(key);
  if (old) {
    documentLists.delete(key);
    cachedDocuments -= old.weight;
  }
  const weight = Math.max(1, Object.keys(pages).length);
  // The lists used longest ago make room; one larger than the whole allowance is still kept, alone.
  while (documentLists.size && cachedDocuments + weight > MAX_CACHED_DOCUMENTS) {
    const oldest = documentLists.keys().next().value;
    cachedDocuments -= documentLists.get(oldest).weight;
    documentLists.delete(oldest);
  }
  const entry = { pages, fetchedAt: now, weight };
  documentLists.set(key, entry);
  cachedDocuments += weight;
  return entry;
}

// A town's list, read from the bucket once however many requests ask for it meanwhile (ctx.waitUntil keeps the
// read going if the request that started it ends first). If the bucket can't be read, the list read before, or
// else none, is kept for DOCUMENT_PAGES_RETRY_MS before trying again.
function readDocumentList(env, ctx, key, now) {
  const shared = documentReads.get(key);
  if (shared && Date.now() - shared.startedAt < DOCUMENT_READ_STALE_MS) return shared.reading;
  // Begun after this function returns, so it's in documentReads before anything in it can finish.
  const reading = Promise.resolve().then(async () => {
    try {
      const object = await env.SITES.get(key);
      const data = object ? await object.json() : null;
      const pages = data && data.format === DOCUMENT_PAGES_FORMAT && data.pages && typeof data.pages === "object" ? data.pages : {};
      return keepDocumentList(key, pages, now);
    } catch (error) {
      console.error(`${key}: reading the saved PDFs' pages failed: ${error.message}`);
      return keepDocumentList(key, documentLists.get(key)?.pages || {}, now - DOCUMENT_PAGES_TTL_MS + DOCUMENT_PAGES_RETRY_MS);
    } finally {
      if (documentReads.get(key)?.reading === reading) documentReads.delete(key);
    }
  });
  documentReads.set(key, { reading, startedAt: Date.now() });
  if (ctx?.waitUntil) ctx.waitUntil(reading);
  return reading;
}

// The page of the meeting a saved PDF belongs to, or null: from the list pipeline/deploy.py stores at
// files/<host>/<prefix>.json for the town whose folder the PDF is in, read at most once per DOCUMENT_PAGES_TTL_MS.
export async function documentPage(env, host, pathname, now = Date.now(), ctx = null) {
  let path;
  try {
    path = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  const [, folder, ...rest] = path.split("/");
  if (!rest.length || !/\.pdf$/i.test(path) || !/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(folder)) return null;
  const key = `files/${host}/${folder}.json`;
  let list = documentLists.get(key);
  if (list && now - list.fetchedAt < DOCUMENT_PAGES_TTL_MS) {
    documentLists.delete(key);
    documentLists.set(key, list);
  } else {
    list = await readDocumentList(env, ctx, key, now);
  }
  const page = Object.hasOwn(list.pages, path) ? list.pages[path] : null;
  // Only an address that can stand in a Link header as it is: printable ASCII, nothing that ends the <...>.
  return typeof page === "string" && /^https:\/\/[\x21-\x7e]+$/.test(page) && !/[<>"]/.test(page) ? page : null;
}

// A request to the documents bucket: passed through as asked, with its meeting's page as a saved PDF's
// canonical address. Finding the page never stops the file being served, nor holds it up for long.
// A town's document archive, /<prefix>/archive/ and anything under it (pipeline/document_archive.py): its files
// have no meeting page, so they're kept out of search engines instead; the record is the town's own address.
export const ARCHIVE_PATH = /^\/[^/]+\/archive\//;

async function serveDocument(request, env, ctx, url) {
  if (ARCHIVE_PATH.test(url.pathname)) {
    const response = await fetch(request);
    if (!(response.ok || response.status === 304)) return response;
    const answer = new Response(response.body, response);
    answer.headers.set("X-Robots-Tag", "noindex");
    return answer;
  }
  let lookup = Promise.resolve(null);
  if (request.method === "GET" || request.method === "HEAD") {
    let timer;
    lookup = Promise.race([
      documentPage(env, url.hostname.toLowerCase(), url.pathname, Date.now(), ctx).catch((error) => {
        console.error(`${url.pathname}: finding its page failed: ${error.message}`);
        return null;
      }),
      new Promise((resolve) => { timer = setTimeout(() => resolve(null), DOCUMENT_PAGE_WAIT_MS); }),
    ]).finally(() => clearTimeout(timer));
  }
  const [response, page] = await Promise.all([fetch(request), lookup]);
  if (!page || !(response.ok || response.status === 304)) return response;
  const answer = new Response(response.body, response);
  try {
    answer.headers.set("Link", `<${page}>; rel="canonical"`);
  } catch (error) {
    console.error(`${url.pathname}: its page can't be a header: ${error.message}`);
  }
  return answer;
}

// Whether the manifest lists a file: its own keys only, so a path like /constructor isn't
// taken for one of every object's built-in properties.
const listed = (files, key) => Object.hasOwn(files, key);

// Where a moved page's address now leads (the manifest's redirects, by path: "/meetings/old/"), with or
// without its trailing slash; or null.
export function movedTo(redirects, pathname) {
  if (!redirects) return null;
  let path;
  try {
    path = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  for (const candidate of path.endsWith("/") ? [path] : [path, `${path}/`]) {
    if (Object.hasOwn(redirects, candidate)) return redirects[candidate];
  }
  return null;
}

// The manifest entry for a URL path, or a redirect to its canonical form.
export function resolve(files, pathname) {
  let path;
  try {
    path = decodeURIComponent(pathname);
  } catch {
    return {};
  }
  if (path.includes("\0")) return {};
  const rel = path.replace(/^\/+/, "");
  if (rel === "" || rel.endsWith("/")) return { key: `${rel}index.html` };
  if (listed(files, rel)) return { key: rel };
  if (listed(files, `${rel}/index.html`)) return { redirect: `${pathname}/` };
  if (listed(files, `${rel}.html`)) return { key: `${rel}.html` };
  return {};
}

// The site's languages besides English: its folders with their own home page (es/index.html).
export function siteLanguages(files) {
  return Object.keys(files).filter((k) => /^[a-z]{2}\/index\.html$/.test(k)).map((k) => k.slice(0, 2));
}

// The language a visitor asks for, among English and the site's others: the one they chose
// with the switch (the cookie), or else the first of their browser's that the site has.
export function chosenLanguage(request, languages) {
  const offered = ["en", ...languages];
  const cookie = (request.headers.get("Cookie") || "").split(";").map((c) => c.trim().split("="))
    .find(([name]) => name === LANG_COOKIE);
  if (cookie && offered.includes(cookie[1])) return cookie[1];
  const asked = (request.headers.get("Accept-Language") || "").split(",").map((part, i) => {
    const [tag, ...params] = part.trim().split(";");
    const q = params.map((p) => p.trim()).find((p) => p.startsWith("q="));
    return { lang: tag.trim().toLowerCase().split("-")[0], q: q ? Number(q.slice(2)) || 0 : 1, i };
  }).filter((a) => a.q > 0 && offered.includes(a.lang)).sort((a, b) => b.q - a.q || a.i - b.i);
  return asked.length ? asked[0].lang : "en";
}

// Browsers that have seen a site over HTTPS ask for it only over HTTPS for a year. Not for every
// subdomain (files.publick.org and any other hostname on the zone are served elsewhere) and not
// preloaded, so it can be taken back by sending max-age=0.
const HSTS = "max-age=31536000";
// No other site may show these pages in a frame (the pages' own CSP is a <meta> tag, which can't
// say so). X-Frame-Options for browsers that don't read frame-ancestors.
const FRAMING = { "Content-Security-Policy": "frame-ancestors 'self'", "X-Frame-Options": "SAMEORIGIN" };
// What the pages may ask the browser for: a visitor's location, for the ward lookup (site/static/js/wards.js),
// and nothing else, on these pages or in anything they frame.
const PERMISSIONS = "camera=(), microphone=(), geolocation=(self)";
// A page that isn't there, or the plain answers below: kept briefly, so a scanner's repeats don't each
// reach this Worker.
const BRIEF = "public, max-age=60";

// A plain answer for when the site can't be served right now, with a hint to try again.
export function unavailable() {
  return new Response("This page is temporarily unavailable. Please try again in a minute.", {
    status: 503,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", "Retry-After": "60" },
  });
}

// A plain answer in words, with the headers every answer carries.
function plain(text, status, headers = {}) {
  return new Response(text, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": status === 404 ? BRIEF : "no-store",
      "Strict-Transport-Security": HSTS,
      "X-Content-Type-Options": "nosniff",
      ...headers,
    },
  });
}

// A blob's content: from the data center's cache, or else the bucket (then cached, without delaying
// the response). Blobs are named by their content's hash, so a cached copy is never out of date.
// Without the Cache API (tests, local runs) or if it fails, straight from the bucket.
async function blobBody(env, ctx, host, prefix, hash) {
  const cache = globalThis.caches?.default;
  const cacheKey = `https://${host}/.blobs/${hash}`;
  if (cache) {
    try {
      const hit = await cache.match(cacheKey);
      if (hit) return hit.body;
    } catch (error) {
      console.error(`Cache read for ${hash} failed: ${error.message}`);
    }
  }
  const object = await env.SITES.get(`${prefix}${hash}`);
  if (!object) return null;
  if (!cache) return object.body;
  const [body, copy] = object.body.tee();
  const put = cache.put(cacheKey, new Response(copy, { headers: { "Cache-Control": IMMUTABLE } }))
    .catch((error) => console.error(`Cache write for ${hash} failed: ${error.message}`));
  if (ctx?.waitUntil) ctx.waitUntil(put);
  return body;
}

// A moved page's permanent redirect, kept by browsers and caches for no longer than a page is: a
// rollback to a build where the address was still a page of its own takes effect as quickly.
function moved(location) {
  return new Response(null, {
    status: 301,
    headers: { Location: location, "Cache-Control": SHORT, "Strict-Transport-Security": HSTS },
  });
}

function redirect(location, headers = {}) {
  return new Response(null, {
    status: 302,
    headers: { Location: location, "Cache-Control": "no-store", "Strict-Transport-Security": HSTS, ...headers },
  });
}

// Whether a URL's ?v= names the file it's served: the pages link assets with ?v=<the first characters of
// the hash of the file's content> (pipeline/build_site.py versioned), and a blob is named by that hash.
// A ?v= that doesn't match asks for another build's file: a page of the build before, still open in a
// browser, or of the build after, served by a page from an instance that has read it (route()).
export function versionMatches(url, entry) {
  const v = url.searchParams.get("v");
  return Boolean(v) && entry.blob.startsWith(v);
}

function cacheControl(url, entry, status) {
  if (status === 404) return BRIEF;
  if (status !== 200) return "no-store";
  // A URL whose ?v= names its content never changes meaning, so browsers may keep the file for good.
  // One that doesn't match is kept only briefly: it must not keep the wrong file under that name.
  return versionMatches(url, entry) ? IMMUTABLE : SHORT;
}

// Whether an If-None-Match header names the file: any of its tags, weak ones as Cloudflare makes them when
// it compresses the answer on the way out (W/"..."), which is what browsers then send back.
export function unchanged(request, entry) {
  const header = request.headers.get("If-None-Match");
  if (!header) return false;
  return header.split(",").map((tag) => tag.trim().replace(/^W\//, "")).some((tag) => tag === `"${entry.blob}"` || tag === "*");
}

async function serve(request, env, ctx, url, manifest, entry, status, vary = null) {
  const headers = new Headers({
    "Content-Type": entry.type,
    "Cache-Control": cacheControl(url, entry, status),
    ETag: `"${entry.blob}"`,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": HSTS,
    "Permissions-Policy": PERMISSIONS,
    ...FRAMING,
  });
  // A page another language's visitors are redirected from depends on who asks.
  if (vary) headers.set("Vary", vary);
  if (status === 200 && unchanged(request, entry)) {
    return new Response(null, { status: 304, headers });
  }
  headers.set("Content-Length", String(entry.size));
  if (request.method === "HEAD") return new Response(null, { status, headers });
  const host = url.hostname.toLowerCase();
  const body = await blobBody(env, ctx, host, blobPrefix(manifest, host), entry.blob);
  if (!body) return unavailable();
  return new Response(body, { status, headers });
}

export async function handle(request, env, ctx) {
  try {
    return await route(request, env, ctx);
  } catch (error) {
    // The bucket failing, or a manifest this Worker can't read: a plain 503, not Cloudflare's error page.
    console.error(`${request.url}: ${error.stack || error.message}`);
    return unavailable();
  }
}

async function route(request, env, ctx) {
  const url = new URL(request.url);
  if (filesHosts(env).includes(url.hostname.toLowerCase())) return serveDocument(request, env, ctx, url);
  if (request.method === "POST" && url.pathname === SIGNUP_PATH) {
    const manifest = await loadManifest(env, url.hostname.toLowerCase());
    if (manifest && manifest.files["digest/thanks/index.html"]) return subscribe(request, env, url, manifest);
  }
  if (request.method === "POST" && ALERTS_PATHS.includes(url.pathname)) {
    const answer = await alerts(request, env, url, await loadManifest(env, url.hostname.toLowerCase()), ctx);
    if (answer) return answer;
  }
  if (request.method !== "GET" && request.method !== "HEAD") {
    return plain("Method not allowed", 405, { Allow: "GET, HEAD" });
  }
  const host = url.hostname.toLowerCase();
  if (host.startsWith("www.")) {
    return moved(`${url.protocol}//${host.slice(4)}${url.pathname}${url.search}`);
  }
  let manifest = await loadManifest(env, host);
  if (!manifest) return plain("No site here.", 404);
  // A ?v= this manifest doesn't know, on a file it lists or on one it doesn't have yet: for up to a minute
  // after a publish, a page from an instance that has read the new build links its assets by a version, or
  // names a file, that an instance still on the old build hasn't got. Read the manifest again (at most once
  // in MANIFEST_REFRESH_MS, whatever the request asks), so the new file is served, rather than the old one
  // as if it were the new one for good (cacheControl), or a 404 the browser keeps for a minute.
  if (url.searchParams.has("v")) {
    const { key } = resolve(manifest.files, url.pathname);
    if (!key || !listed(manifest.files, key) || !versionMatches(url, manifest.files[key])) {
      manifest = (await loadManifest(env, host, Date.now(), { refresh: true })) || manifest;
    }
  }
  const target = movedTo(manifest.redirects, url.pathname);
  // Only to another page of the site: "//other.site/" would leave it.
  if (target && /^\/(?![/\\])/.test(target)) return moved(`${url.origin}${target}${url.search}`);
  const { key, redirect: canonical } = resolve(manifest.files, url.pathname);
  if (canonical) return moved(`${url.origin}${canonical}${url.search}`);
  const languages = siteLanguages(manifest.files);
  let vary = null;
  if (languages.length) {
    // The language switch: remember the choice, then show the page without ?lang.
    const choice = url.searchParams.get("lang");
    if (choice !== null) {
      url.searchParams.delete("lang");
      const cookie = choice === "en" || languages.includes(choice)
        ? { "Set-Cookie": `${LANG_COOKIE}=${choice}; Path=/; Max-Age=${YEAR}; SameSite=Lax; Secure` } : {};
      // One leading slash only: "//other.site/?lang=es" would otherwise send the visitor to another site.
      return redirect(`/${url.pathname.replace(/^[/\\]+/, "")}${url.search}`, cookie);
    }
    // The homepage, for a visitor who asks for another language.
    if (url.pathname === "/") {
      vary = "Accept-Language, Cookie";
      const lang = chosenLanguage(request, languages);
      if (lang !== "en" && manifest.files[`${lang}/index.html`]) return redirect(`/${lang}/${url.search}`, { Vary: vary });
    }
  }
  if (key && listed(manifest.files, key)) return serve(request, env, ctx, url, manifest, manifest.files[key], 200, vary);
  const folder = url.pathname.split("/")[1];
  const notFound = /^[a-z]{2}$/.test(folder) && manifest.files[`${folder}/404.html`] ? `${folder}/404.html` : "404.html";
  const missing = manifest.files[notFound];
  if (missing) return serve(request, env, ctx, url, manifest, missing, 404);
  return plain("Not found", 404);
}
