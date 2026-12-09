// The sites' CloudFront Function, on viewer request (cloudfront-js-2.0): every request to a site, before
// CloudFront's cache. It answers what needs no files (another method, www., the language switch, the homepage's
// language) and sends the rest on, rewritten to /<host>/<build>/<path>, so the build is part of the cache key: a
// publish or a rollback is one key in the store, and the old build's pages simply stop being asked for.
//
// The KeyValueStore associated with the function holds, for each site's hostname, "<build> <languages>": its
// live build (the build named in sites/<host>/current.json, pipeline/deploy.py) and its languages besides
// English, the folders with their own home page ("20261209T140805Z-ab12cd34ef es"). Whatever writes the store
// from the bucket writes that.
//
// The rest happens on a cache miss, in origin.mjs: the path resolved through the build's manifest, redirects,
// each site's 404 page, and the files themselves. serving.cases.js is what the two answer, together.
//
// A CloudFront Function has no timers, environment, file system or modules beyond CloudFront's, and is at most
// 10 KB: keep it small and plain. Its runtime is ES 5.1 with some later syntax, and has no for...of: a function using
// it fails on every request (SyntaxError), though Node runs it.
import cf from "cloudfront";

const store = cf.kvs();
// The request header that names the site. A distribution with no hostnames of its own (one for testing, at
// CloudFront's own address) is built with another in its place, so each request can name the site it means.
const HOST_HEADER = "host";
const HSTS = "max-age=31536000";
const SHORT = "public, max-age=300";
const BRIEF = "public, max-age=60";
const LANG_COOKIE = "lang";
const YEAR = 365 * 24 * 60 * 60;

function answer(status, headers, text) {
  const response = { statusCode: status, headers: { "strict-transport-security": { value: HSTS } } };
  Object.keys(headers).forEach((name) => {
    response.headers[name] = { value: headers[name] };
  });
  if (text !== undefined) {
    response.headers["content-type"] = { value: "text/plain; charset=utf-8" };
    response.headers["x-content-type-options"] = { value: "nosniff" };
    response.body = { encoding: "text", data: text };
  }
  return response;
}

// The query string as received, without the parameters named in `drop`, with its "?"; or "".
function search(querystring, drop) {
  const parts = [];
  Object.keys(querystring).forEach((name) => {
    if (name === drop) return;
    const item = querystring[name];
    const values = item.multiValue ? item.multiValue.map((v) => v.value) : [item.value];
    values.forEach((value) => parts.push(value === "" ? name : `${name}=${value}`));
  });
  return parts.length ? `?${parts.join("&")}` : "";
}

// The language a visitor asks for, among English and the site's others: the one they chose with the switch (the
// cookie), or else the first of their browser's that the site has. As worker/sites.js chosenLanguage().
function chosenLanguage(request, languages) {
  const offered = ["en"].concat(languages);
  const cookie = request.cookies[LANG_COOKIE];
  if (cookie && offered.includes(cookie.value)) return cookie.value;
  const header = request.headers["accept-language"];
  const asked = (header ? header.value : "").split(",").map((part, i) => {
    const params = part.trim().split(";");
    const q = params.slice(1).map((p) => p.trim()).find((p) => p.startsWith("q="));
    return { lang: params[0].trim().toLowerCase().split("-")[0], q: q ? Number(q.slice(2)) || 0 : 1, i };
  }).filter((a) => a.q > 0 && offered.includes(a.lang)).sort((a, b) => b.q - a.q || a.i - b.i);
  return asked.length ? asked[0].lang : "en";
}

async function handler(event) {
  const request = event.request;
  if (request.method !== "GET" && request.method !== "HEAD") {
    return answer(405, { allow: "GET, HEAD", "cache-control": "no-store" }, "Method not allowed");
  }
  // The hostname, without a port ("t.publick.org:443"), as the Worker's URL has it.
  const named = request.headers[HOST_HEADER];
  const host = (named ? named.value : "").toLowerCase().replace(/:\d*$/, "");
  // Only where the hostname is CloudFront's own, which answers only its alternate domain names: a header a
  // client sets (a test distribution's) could name any www. host and make this an open redirect.
  if (HOST_HEADER === "host" && host.startsWith("www.")) {
    return answer(301, { location: `https://${host.slice(4)}${request.uri}${search(request.querystring)}`,
                         "cache-control": SHORT });
  }
  let site;
  try {
    site = await store.get(host);
  } catch (error) {
    let known = true;
    try {
      known = await store.exists(host);
    } catch (e) {
      // The store can't be read at all: an outage, below.
    }
    if (!known) return answer(404, { "cache-control": BRIEF }, "No site here.");
    return answer(503, { "cache-control": "no-store", "retry-after": "60" },
                  "This page is temporarily unavailable. Please try again in a minute.");
  }
  const words = String(site).trim().split(/\s+/);
  const build = words[0];
  const languages = words.slice(1).filter((l) => /^[a-z]{2}$/.test(l));
  if (languages.length) {
    // The language switch: remember the choice, then show the page without ?lang.
    const choice = request.querystring[LANG_COOKIE];
    if (choice) {
      // As received, still encoded ("%65s").
      let lang = choice.value;
      try {
        lang = decodeURIComponent(lang);
      } catch (e) {
        // Not a language.
      }
      const response = answer(302, {
        // One leading slash only: "//other.site/?lang=es" would otherwise send the visitor to another site.
        location: `/${request.uri.replace(/^[\/\\]+/, "")}${search(request.querystring, LANG_COOKIE)}`,
        "cache-control": "no-store",
      });
      if (lang === "en" || languages.includes(lang)) {
        response.cookies = { [LANG_COOKIE]: { value: lang, attributes: `Path=/; Max-Age=${YEAR}; SameSite=Lax; Secure` } };
      }
      return response;
    }
    // The homepage, for a visitor who asks for another language. Answered here, before the cache, so the cached
    // homepage needn't vary by who asks.
    if (request.uri === "/") {
      const lang = chosenLanguage(request, languages);
      if (lang !== "en") {
        return answer(302, { location: `/${lang}/${search(request.querystring)}`, "cache-control": "no-store",
                             vary: "Accept-Language, Cookie" });
      }
    }
  }
  // A path that climbs out of its folder ("/../other.site/...") is no page of the site, whatever reads it after.
  if (/(^|\/)\.\.?(\/|$)/.test(request.uri) || request.uri.includes("\\")) {
    return answer(404, { "cache-control": BRIEF }, "Not found");
  }
  request.uri = `/${host}/${build}${request.uri}`;
  return request;
}
