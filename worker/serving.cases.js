// What serving a site looks like from outside: the requests a visitor's browser, a search engine or a
// scanner sends, and the answers they get. Written against serve(request, site), not against one
// implementation, so any server of the sites bucket (worker/sites.js today) can be held to the same
// answers. Each runner registers these cases with its own serve():
//
//   servingCases(test, serve)
//
// serve(request, site) answers a Request, a standard one, for the bucket described by site:
//   manifest  the live build's manifest of the site at t.publick.org (MANIFEST unless given)
//   blobs     false: the manifest's files are missing from the bucket
//   down      true: the bucket answers nothing at all
// and returns a standard Response.
//
// What an implementation does inside (how often it reads a manifest, what it keeps in memory, the ETag it
// chooses) is tested beside it, not here.
import assert from "node:assert/strict";

export function entry(blob, type = "text/html; charset=utf-8") {
  return { blob, type, size: `content ${blob}`.length };
}

// A blob's content in every case: "content <blob>".
export const MANIFEST = {
  format: 1,
  domain: "t.publick.org",
  build: "20261002T110000Z-abc",
  files: {
    "index.html": entry("home"),
    "about/index.html": entry("about"),
    "404.html": entry("missing"),
    "es/index.html": entry("inicio"),
    "es/404.html": entry("no-encontrada"),
    "es/about/index.html": entry("acerca"),
    "feed.xml": entry("feed", "application/xml; charset=utf-8"),
    "static/css/site.css": entry("css", "text/css; charset=utf-8"),
    "meetings/data/decisions.csv": entry("csv", "text/csv; charset=utf-8"),
  },
};

const HSTS = "max-age=31536000";
const SHORT = "public, max-age=300";
const BRIEF = "public, max-age=60";

const get = (path, options = {}) => new Request(`https://t.publick.org${path}`, options);

export function servingCases(test, serve) {
  test("serves pages by clean URL", async () => {
    for (const [path, body] of [["/", "home"], ["/about/", "about"], ["/feed.xml", "feed"]]) {
      const response = await serve(get(path));
      assert.equal(response.status, 200, path);
      assert.equal(await response.text(), `content ${body}`);
    }
    const csv = await serve(get("/meetings/data/decisions.csv"));
    assert.equal(csv.headers.get("Content-Type"), "text/csv; charset=utf-8");
    assert.equal(csv.headers.get("X-Content-Type-Options"), "nosniff");
    assert.equal(csv.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin");
  });

  test("asks browsers for HTTPS only, for a year, on this host alone", async () => {
    for (const path of ["/", "/feed.xml", "/no-such-page/", "/about", "/?lang=en"]) {
      const response = await serve(get(path));
      assert.equal(response.headers.get("Strict-Transport-Security"), HSTS, path);
    }
  });

  test("redirects a folder without its slash, keeping the query", async () => {
    const response = await serve(get("/about?x=1"));
    assert.equal(response.status, 301);
    assert.equal(response.headers.get("Location"), "https://t.publick.org/about/?x=1");
    assert.equal(response.headers.get("Cache-Control"), SHORT);
  });

  test("a moved page's address is a permanent redirect to its new one, in each language", async () => {
    const manifest = {
      ...MANIFEST,
      files: { ...MANIFEST.files, "meetings/old/index.html": entry("moved"), "meetings/new/index.html": entry("new") },
      redirects: { "/meetings/old/": "/meetings/new/", "/es/meetings/old/": "/es/meetings/new/" },
    };
    for (const [path, location] of [
      ["/meetings/old/", "https://t.publick.org/meetings/new/"],
      ["/meetings/old", "https://t.publick.org/meetings/new/"],
      ["/es/meetings/old/", "https://t.publick.org/es/meetings/new/"],
    ]) {
      const response = await serve(get(path), { manifest });
      assert.equal(response.status, 301, path);
      assert.equal(response.headers.get("Location"), location, path);
      assert.equal(response.headers.get("Cache-Control"), SHORT);
    }
    // With the language switch too: the move and the switch, in either order, end on the new page with the
    // choice remembered.
    let path = "/meetings/old/?lang=es";
    const cookies = [];
    for (let hops = 0; hops < 3; hops++) {
      const response = await serve(get(path), { manifest });
      if (response.status === 200) break;
      assert.ok([301, 302].includes(response.status), path);
      if (response.headers.get("Set-Cookie")) cookies.push(response.headers.get("Set-Cookie"));
      const next = new URL(response.headers.get("Location"), "https://t.publick.org");
      path = `${next.pathname}${next.search}`;
    }
    assert.equal(path, "/meetings/new/");
    assert.match(cookies.join("; "), /^lang=es;/);
    // The new page, and every other, is served as before.
    assert.equal(await (await serve(get("/meetings/new/"), { manifest })).text(), "content new");
    assert.equal((await serve(get("/about/"), { manifest })).status, 200);
  });

  test("a manifest without redirects redirects nothing", async () => {
    const files = { ...MANIFEST.files, "meetings/old/index.html": entry("moved") };
    assert.equal(await (await serve(get("/meetings/old/"), { manifest: { ...MANIFEST, files } })).text(), "content moved");
  });

  test("a redirect leading off the site is ignored", async () => {
    const files = { ...MANIFEST.files, "meetings/old/index.html": entry("moved") };
    const manifest = { ...MANIFEST, files, redirects: { "/meetings/old/": "//other.site/", "/about/": "https://other.site/" } };
    assert.equal((await serve(get("/meetings/old/"), { manifest })).status, 200);
    assert.equal((await serve(get("/about/"), { manifest })).status, 200);
  });

  test("unknown paths get the site's 404 page", async () => {
    // Names every object has (/constructor, /__proto__) are paths like any other.
    for (const path of ["/nope", "/nope/", "/about/extra", "/%E0%A4%A", "/..%2f..%2fetc/passwd",
                        "/constructor", "/__proto__", "/toString", "/hasOwnProperty", "/valueOf.html"]) {
      const response = await serve(get(path));
      assert.equal(response.status, 404, path);
      assert.equal(await response.text(), "content missing", path);
      // Kept briefly, so a scanner's repeats don't each reach the server; never for long, in case the page appears.
      assert.equal(response.headers.get("Cache-Control"), BRIEF, path);
    }
  });

  test("unknown paths in a language's folder get that language's 404 page", async () => {
    for (const path of ["/es/nope/", "/es/about/extra"]) {
      const response = await serve(get(path));
      assert.equal(response.status, 404, path);
      assert.equal(await response.text(), "content no-encontrada");
    }
    // A folder that isn't a language's, or a language the site doesn't have, gets the English page.
    for (const path of ["/fr/nope/", "/esx/nope/"]) {
      assert.equal(await (await serve(get(path))).text(), "content missing", path);
    }
  });

  test("the homepage opens in the language the browser asks for first", async () => {
    const spanish = { "Accept-Language": "es-US,es;q=0.9,en;q=0.8" };
    const response = await serve(get("/?x=1", { headers: spanish }));
    assert.equal(response.status, 302);
    assert.equal(response.headers.get("Location"), "/es/?x=1");
    assert.equal(response.headers.get("Vary"), "Accept-Language, Cookie");
    // English first, or a language the site doesn't have: the English homepage, which says it depends on both.
    for (const asked of ["en-US,en;q=0.9,es;q=0.8", "fr-FR,fr;q=0.9", "", "es;q=0"]) {
      const page = await serve(get("/", { headers: { "Accept-Language": asked } }));
      assert.equal(page.status, 200, asked);
      assert.equal(await page.text(), "content home");
      assert.equal(page.headers.get("Vary"), "Accept-Language, Cookie", asked);
    }
  });

  test("any other address opens as asked, so a shared link keeps its language", async () => {
    const spanish = { "Accept-Language": "es", Cookie: "lang=es" };
    const about = await serve(get("/about/", { headers: spanish }));
    assert.equal(about.status, 200);
    assert.equal(await about.text(), "content about");
    assert.equal(about.headers.get("Vary"), null);
    assert.equal((await serve(get("/feed.xml", { headers: spanish }))).status, 200);
    const es = await serve(get("/es/about/", { headers: { "Accept-Language": "en", Cookie: "lang=en" } }));
    assert.equal(await es.text(), "content acerca");
  });

  test("the language switch is remembered over the browser's language", async () => {
    const chose = await serve(get("/about/?lang=en"));
    assert.equal(chose.status, 302);
    assert.equal(chose.headers.get("Location"), "/about/");
    assert.match(chose.headers.get("Set-Cookie"), /^lang=en; Path=\/; Max-Age=\d+; SameSite=Lax; Secure$/);
    assert.equal(chose.headers.get("Cache-Control"), "no-store");
    const english = await serve(get("/", { headers: { "Accept-Language": "es", Cookie: "a=1; lang=en" } }));
    assert.equal(await english.text(), "content home");
    const spanish = await serve(get("/", { headers: { "Accept-Language": "en", Cookie: "lang=es" } }));
    assert.equal(spanish.headers.get("Location"), "/es/");
    // A language the site doesn't have isn't remembered.
    const unknown = await serve(get("/about/?lang=fr"));
    assert.equal(unknown.status, 302);
    assert.equal(unknown.headers.get("Set-Cookie"), null);
  });

  test("the language switch never redirects to another site", async () => {
    for (const path of ["//example.com/?lang=es", "///example.com/?lang=es", "/\\example.com/?lang=es"]) {
      const response = await serve(get(path));
      assert.equal(response.status, 302, path);
      assert.equal(response.headers.get("Location"), "/example.com/", path);
    }
  });

  test("a site in English only ignores the browser's language", async () => {
    const files = Object.fromEntries(Object.entries(MANIFEST.files).filter(([k]) => !k.startsWith("es/")));
    const manifest = { ...MANIFEST, files };
    const page = await serve(get("/", { headers: { "Accept-Language": "es" } }), { manifest });
    assert.equal(page.status, 200);
    assert.equal(page.headers.get("Vary"), null);
    // Nor is ?lang= a switch there: the page is served as asked.
    assert.equal((await serve(get("/about/?lang=es"), { manifest })).status, 200);
  });

  test("an unknown hostname has no site", async () => {
    const response = await serve(new Request("https://other.publick.org/"));
    assert.equal(response.status, 404);
    // A plain answer, with the headers every answer carries, kept briefly.
    assert.equal(response.headers.get("Strict-Transport-Security"), HSTS);
    assert.equal(response.headers.get("Cache-Control"), BRIEF);
    assert.equal(response.headers.get("X-Content-Type-Options"), "nosniff");
  });

  test("assets whose ?v= names their content are cached for good, everything else briefly", async () => {
    // ?v= is the start of the hash of the file's content, which is the blob's name.
    const versioned = await serve(get("/static/css/site.css?v=cs"));
    assert.equal(versioned.headers.get("Cache-Control"), "public, max-age=31536000, immutable");
    assert.equal(await versioned.text(), "content css");
    const plain = await serve(get("/static/css/site.css"));
    assert.equal(plain.headers.get("Cache-Control"), SHORT);
    const page = await serve(get("/"));
    assert.equal(page.headers.get("Cache-Control"), SHORT);
    // A ?v= that names other content (a build before or after the one served) must not keep this file for good.
    const other = await serve(get("/static/css/site.css?v=4d569b50fe"));
    assert.equal(other.status, 200);
    assert.equal(other.headers.get("Cache-Control"), SHORT);
  });

  test("a HEAD has the length and no body; a request naming the file's own tag gets a 304", async () => {
    const head = await serve(get("/about/", { method: "HEAD" }));
    assert.equal(head.status, 200);
    assert.equal(head.headers.get("Content-Length"), String("content about".length));
    assert.equal(await head.text(), "");
    const tag = (await serve(get("/about/"))).headers.get("ETag");
    assert.ok(tag, "an ETag");
    const strong = tag.replace(/^W\//, "");
    // As sent, weak (as a cache that compresses the answer makes it), or in a list of tags.
    for (const asked of [tag, strong, `W/${strong}`, `"old", W/${strong}`]) {
      assert.equal((await serve(get("/about/", { headers: { "If-None-Match": asked } }))).status, 304, asked);
    }
    assert.equal((await serve(get("/about/", { headers: { "If-None-Match": '"some-other-file"' } }))).status, 200);
  });

  test("only GET and HEAD are allowed", async () => {
    for (const method of ["POST", "PUT", "DELETE"]) {
      const response = await serve(get("/", { method }));
      assert.equal(response.status, 405, method);
      assert.equal(response.headers.get("Allow"), "GET, HEAD");
      assert.equal(response.headers.get("Strict-Transport-Security"), HSTS);
    }
  });

  test("www redirects to the bare hostname", async () => {
    const response = await serve(new Request("https://www.publick.org/about/?x=1"));
    assert.equal(response.status, 301);
    assert.equal(response.headers.get("Location"), "https://publick.org/about/?x=1");
    assert.equal(response.headers.get("Strict-Transport-Security"), HSTS);
    assert.equal(response.headers.get("Cache-Control"), SHORT);
  });

  test("pages say what they may ask the browser for", async () => {
    for (const path of ["/", "/no-such-page/"]) {
      const response = await serve(get(path));
      assert.equal(response.headers.get("Permissions-Policy"), "camera=(), microphone=(), geolocation=(self)", path);
    }
  });

  test("no other site may frame the pages", async () => {
    for (const path of ["/", "/no-such-page/"]) {
      const response = await serve(get(path));
      assert.equal(response.headers.get("Content-Security-Policy"), "frame-ancestors 'self'", path);
      assert.equal(response.headers.get("X-Frame-Options"), "SAMEORIGIN", path);
    }
  });

  test("a missing file is an outage, not a 404", async () => {
    const response = await serve(get("/"), { blobs: false });
    assert.equal(response.status, 503);
    assert.equal(response.headers.get("Cache-Control"), "no-store");
  });

  test("a manifest in a format the server doesn't read is an outage", async () => {
    const response = await serve(get("/"), { manifest: { ...MANIFEST, format: 2 } });
    assert.equal(response.status, 503);
  });

  test("a bucket that answers nothing is a plain 503, with a hint to try again", async () => {
    const response = await serve(get("/about/"), { down: true });
    assert.equal(response.status, 503);
    assert.equal(response.headers.get("Retry-After"), "60");
    assert.equal(response.headers.get("Cache-Control"), "no-store");
    assert.match(response.headers.get("Content-Type"), /^text\/plain/);
    assert.match(await response.text(), /try again/i);
  });
}
