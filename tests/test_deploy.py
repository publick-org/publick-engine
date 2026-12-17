"""Publishing built sites to the sites bucket, rolling back, and pruning."""

import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from pipeline import deploy

NOW = datetime(2026, 10, 2, 11, 0, tzinfo=timezone.utc)


class FakeBucket:
    """An S3 client over a dict, with S3's errors for missing keys and two keys per listing page."""

    def __init__(self):
        self.objects = {}  # key -> {"body", "type", "modified"}
        self.puts = []
        self.listed = []
        self.clock = NOW

    def put_object(self, Bucket, Key, Body, ContentType=None, CacheControl=None):
        self.objects[Key] = {"body": bytes(Body), "type": ContentType, "modified": self.clock}
        self.puts.append(Key)

    def _get(self, key, operation):
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey" if operation == "GetObject" else "404"}}, operation)
        return self.objects[key]

    def get_object(self, Bucket, Key, Range=None):
        body = self._get(Key, "GetObject")["body"]
        if Range:
            first, last = Range.removeprefix("bytes=").split("-")
            body = body[int(first):int(last) + 1]
        self.reads = getattr(self, "reads", []) + [(Key, Range)]
        return {"Body": type("Body", (), {"read": lambda self: body})()}

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self._get(Key, "HeadObject")["body"])}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None, Delimiter=None):
        self.listed.append((Prefix, Delimiter))
        # With a delimiter, each folder under the prefix once, as S3's CommonPrefixes, in the same pages.
        entries = sorted({k[:len(Prefix) + k[len(Prefix):].index(Delimiter) + 1]
                          if Delimiter and Delimiter in k[len(Prefix):] else k
                          for k in self.objects if k.startswith(Prefix)})
        start = int(ContinuationToken or 0)
        page = entries[start:start + 2]
        more = start + 2 < len(entries)
        return {"Contents": [{"Key": k, "LastModified": self.objects[k]["modified"]} for k in page if k in self.objects],
                "CommonPrefixes": [{"Prefix": k} for k in page if k not in self.objects],
                "IsTruncated": more, **({"NextContinuationToken": str(start + 2)} if more else {})}

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)
        return {}

    def json(self, key):
        return json.loads(self.objects[key]["body"])


def make_site(path, pages: dict):
    for rel, text in {"index.html": "<h1>Home</h1>", **pages}.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    return path


@pytest.fixture
def bucket():
    return FakeBucket()


def test_publishes_the_built_site(bucket, site_dir):
    result = deploy.publish(bucket, "b", site_dir, "gloucester-ma.publick.org", town="gloucester", now=NOW)
    live = bucket.json("sites/gloucester-ma.publick.org/current.json")
    assert live == bucket.json(f"sites/gloucester-ma.publick.org/builds/{result['build']}.json")
    assert live["domain"] == "gloucester-ma.publick.org" and live["format"] == deploy.FORMAT
    assert "CNAME" not in live["files"] and ".nojekyll" not in live["files"]
    assert live["files"]["index.html"]["type"] == "text/html; charset=utf-8"
    assert live["files"]["static/css/site.css"]["type"] == "text/css; charset=utf-8"
    assert live["files"]["feed.xml"]["type"] == "application/xml; charset=utf-8"
    assert live["files"]["static/fonts/public-sans-400.woff2"]["type"] == "font/woff2"
    for rel, entry in live["files"].items():
        assert bucket.objects[f"blobs/{entry['blob']}"]["body"] == (site_dir / rel).read_bytes()
    assert result["uploaded"] == len({e["blob"] for e in live["files"].values()})


def test_goes_live_only_after_every_file_is_uploaded(bucket, tmp_path):
    site = make_site(tmp_path, {"about/index.html": "About", "static/site.css": "body{}"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    assert bucket.puts[-1] == "sites/t.publick.org/current.json"
    assert bucket.puts[-2].startswith("sites/t.publick.org/builds/")
    assert all(k.startswith("blobs/") for k in bucket.puts[:-2])


def test_republishing_uploads_only_changed_files(bucket, tmp_path):
    site = make_site(tmp_path, {"about/index.html": "About", "static/site.css": "body{}"})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    assert first["uploaded"] == 3
    again = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1))
    assert again["uploaded"] == 0 and again["previous"] == first["build"]
    (site / "about/index.html").write_text("About, updated")
    assert deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=2))["uploaded"] == 1


def test_sites_share_identical_files(bucket, tmp_path):
    a = make_site(tmp_path / "a", {"static/site.css": "body{}"})
    b = make_site(tmp_path / "b", {"static/site.css": "body{}", "index.html": "<h1>B</h1>"})
    deploy.publish(bucket, "b", a, "a.publick.org", now=NOW)
    deploy.publish(bucket, "b", b, "b.publick.org", now=NOW)
    assert len([k for k in bucket.objects if k.startswith("blobs/")]) == 3


def test_publish_reuploads_a_file_prune_could_take(bucket, tmp_path):
    """A file no build uses may be pruned at any moment. Publishing it again makes it new, so a prune running
    before this build's manifest is written keeps it."""
    site = make_site(tmp_path, {})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    old = "blobs/" + hashlib.sha256(b"<h1>Back again</h1>").hexdigest()
    bucket.put_object(Bucket="b", Key=old, Body=b"<h1>Back again</h1>")
    bucket.objects[old]["modified"] = NOW - timedelta(days=30)
    (site / "index.html").write_text("<h1>Back again</h1>")
    bucket.clock = NOW + timedelta(days=1)
    real_put = deploy.put_json

    def prune_before_manifest(client, bucket_name, key, data):
        if key.endswith(".json") and "/builds/" in key:
            deploy.prune(client, bucket_name, now=bucket.clock)
        real_put(client, bucket_name, key, data)

    deploy.put_json = prune_before_manifest
    try:
        deploy.publish(bucket, "b", site, "t.publick.org", now=bucket.clock)
    finally:
        deploy.put_json = real_put
    assert old in bucket.objects


def test_moved_pages_are_the_manifests_redirects(bucket, tmp_path):
    """The build's moved pages (build_site.REDIRECTS_FILE) go in the manifest, for the Worker to redirect;
    the file itself isn't published."""
    from pipeline import build_site
    assert deploy.REDIRECTS == build_site.REDIRECTS_FILE
    site = make_site(tmp_path, {"meetings/new/index.html": "New", "meetings/old/index.html": "Moved",
                                deploy.REDIRECTS: json.dumps({"/meetings/old/": "/meetings/new/"})})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    live = bucket.json("sites/t.publick.org/current.json")
    assert live["redirects"] == {"/meetings/old/": "/meetings/new/"}
    assert deploy.REDIRECTS not in live["files"] and "meetings/old/index.html" in live["files"]
    # A build from before moved pages were listed has none.
    (site / deploy.REDIRECTS).unlink()
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1))
    assert bucket.json("sites/t.publick.org/current.json")["redirects"] == {}


STORE = ("files.publick.org", "t-ma")
PAGE = "https://t-ma.publick.org/meetings/2026-11-24-city-council/"


def test_saved_pdfs_pages_are_stored_for_the_town_s_folder(bucket, tmp_path):
    """The build's list of saved PDFs and their meetings' pages (build_site.DOCUMENT_PAGES_FILE) is stored for
    the Worker at files/<host>/<prefix>.json, after the site goes live, and named in the manifest; the file itself
    isn't published. Only the town's own PDFs, and pages on the site being published."""
    from pipeline import build_site
    assert deploy.DOCUMENT_PAGES == build_site.DOCUMENT_PAGES_FILE
    site = make_site(tmp_path, {deploy.DOCUMENT_PAGES: json.dumps({
        "https://files.publick.org/t-ma/minutes/a%20b.pdf": PAGE,
        "https://FILES.publick.org/t-ma/agendas/c.pdf": PAGE,
        # Not the town's to name: another scheme, host or folder, a page on another site or not an address.
        "http://files.publick.org/t-ma/minutes/d.pdf": PAGE,
        "https://files.example.org/t-ma/minutes/d.pdf": PAGE,
        "https://files.publick.org/other-ma/minutes/d.pdf": PAGE,
        "https://files.publick.org/t-ma.pdf": PAGE,
        "https://files.publick.org/t-ma/minutes/e.pdf": "https://other-ma.publick.org/meetings/x/",
        "https://files.publick.org/t-ma/minutes/f.pdf": "/meetings/x/",
    })})
    result = deploy.publish(bucket, "b", site, "t-ma.publick.org", now=NOW, documents=STORE)
    assert bucket.puts[-1] == "files/files.publick.org/t-ma.json"
    stored = bucket.json("files/files.publick.org/t-ma.json")
    assert stored["format"] == deploy.DOCUMENT_PAGES_FORMAT and stored["build"] == result["build"]
    assert stored["pages"] == {"/t-ma/minutes/a b.pdf": PAGE, "/t-ma/agendas/c.pdf": PAGE}
    assert result["document_pages"] == 2
    live = bucket.json("sites/t-ma.publick.org/current.json")
    assert deploy.DOCUMENT_PAGES not in live["files"] and live["document_pages"] == ["files/files.publick.org/t-ma.json"]
    # A build without the list (an older engine's) leaves the stored one as it was.
    (site / deploy.DOCUMENT_PAGES).unlink()
    assert deploy.publish(bucket, "b", site, "t-ma.publick.org", now=NOW + timedelta(days=1), documents=STORE)["document_pages"] == 0
    assert bucket.json("files/files.publick.org/t-ma.json")["pages"] == stored["pages"]
    assert bucket.json("sites/t-ma.publick.org/current.json")["document_pages"] == []


def test_a_publish_without_the_town_s_bucket_stores_no_list(bucket, tmp_path):
    # A preview, or a site that isn't a town's, whatever its build lists.
    site = make_site(tmp_path, {deploy.DOCUMENT_PAGES: json.dumps({"https://files.publick.org/t-ma/minutes/a.pdf": PAGE})})
    assert deploy.publish(bucket, "b", site, "preview-t-ma.example.org", now=NOW)["document_pages"] == 0
    assert not [k for k in bucket.objects if k.startswith("files/")]


def test_document_store():
    config = {"slug": "t", "site": {"domain": "t-ma.publick.org"},
              "storage": {"bucket": "b", "public_url": "https://Files.publick.org/", "prefix": "t-ma"}}
    assert deploy.document_store(config, "T-MA.publick.org") == STORE
    # Its default prefix is the config's name.
    unnamed = {**config, "storage": {"bucket": "b", "public_url": "https://files.publick.org"}}
    assert deploy.document_store(unnamed, "t-ma.publick.org") == ("files.publick.org", "t")
    assert deploy.document_store(config, "preview-t-ma.example.org") is None
    assert deploy.document_store({k: v for k, v in config.items() if k != "storage"}, "t-ma.publick.org") is None
    # A bucket under a path, or a folder of more than one part: not as the Worker looks them up.
    for storage in ({"public_url": "https://files.publick.org/docs"}, {"prefix": "ma/t"}, {"prefix": "_t"},
                    {"public_url": "http://files.publick.org"}):
        assert deploy.document_store({**config, "storage": {**config["storage"], **storage}}, "t-ma.publick.org") is None


def test_prune_leaves_the_saved_pdfs_pages(bucket, tmp_path):
    site = make_site(tmp_path, {deploy.DOCUMENT_PAGES: json.dumps(
        {"https://files.publick.org/t-ma/minutes/a.pdf": "https://t-ma.publick.org/meetings/a/"})})
    deploy.publish(bucket, "b", site, "t-ma.publick.org", now=NOW, documents=STORE)
    deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=30))
    assert "files/files.publick.org/t-ma.json" in bucket.objects


def test_a_redirect_to_a_page_the_build_lacks_isnt_published(bucket, tmp_path):
    site = make_site(tmp_path, {deploy.REDIRECTS: json.dumps({"/meetings/old/": "/meetings/gone/"})})
    with pytest.raises(SystemExit, match="/meetings/gone/"):
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    assert not bucket.puts


def test_needs_a_built_site(bucket, tmp_path):
    with pytest.raises(SystemExit, match="no index.html"):
        deploy.publish(bucket, "b", tmp_path, "t.publick.org", now=NOW)


def publish_days(bucket, site, domain, days):
    names = []
    for day in range(days):
        (site / "index.html").write_text(f"<h1>Day {day}</h1>")
        bucket.clock = NOW + timedelta(days=day)
        names.append(deploy.publish(bucket, "b", site, domain, now=bucket.clock)["build"])
    return names


class FakeWorker:
    """Serves the homepage as Cloudflare passes it on, without an ETag: the old build's page for the
    first `stale` requests, then the new one."""

    def __init__(self, page: bytes, stale=0, status=200):
        self.page, self.stale, self.status, self.urls = page, stale, status, []

    def __call__(self, url):
        self.urls.append(url)
        content = b"<html>old build</html>" if len(self.urls) <= self.stale else self.page
        return type("Response", (), {"status_code": self.status, "headers": {}, "content": content})()


def test_check_waits_for_the_worker_to_serve_the_new_build(site_dir):
    clock = iter(range(0, 1000, 10))
    worker = FakeWorker((site_dir / "index.html").read_bytes(), stale=3)
    result = deploy.check_live("t.publick.org", site_dir, "test", get=worker, sleep=lambda s: None,
                               clock=lambda: next(clock))
    assert result["ok"] and worker.urls == ["https://t.publick.org/"] * 4


def test_check_fails_when_the_live_site_isnt_the_build(site_dir):
    blob = deploy.sha256(site_dir / "index.html")
    now = [0.0]

    def sleep(s):
        now[0] += s
    page = (site_dir / "index.html").read_bytes()
    for worker in (FakeWorker(page, stale=99), FakeWorker(page, status=404)):
        now[0] = 0.0
        result = deploy.check_live("t.publick.org", site_dir, "test", get=worker, sleep=sleep, clock=lambda: now[0])
        assert not result["ok"] and result["blob"] == blob
        assert len(worker.urls) == deploy.CHECK_SECONDS // deploy.CHECK_EVERY + 1, "it asks for the whole wait"


def test_rollback_makes_the_previous_build_live(bucket, tmp_path):
    site = make_site(tmp_path, {})
    names = publish_days(bucket, site, "t.publick.org", 3)
    assert deploy.rollback(bucket, "b", "t.publick.org") == {"domain": "t.publick.org", "build": names[1],
                                                               "previous": names[2]}
    assert deploy.rollback(bucket, "b", "t.publick.org")["build"] == names[0]
    with pytest.raises(SystemExit, match="no build before"):
        deploy.rollback(bucket, "b", "t.publick.org")
    assert deploy.rollback(bucket, "b", "t.publick.org", names[2])["build"] == names[2]
    assert bucket.json("sites/t.publick.org/current.json")["build"] == names[2]


def test_rollback_refuses_a_build_with_missing_files(bucket, tmp_path):
    site = make_site(tmp_path, {})
    names = publish_days(bucket, site, "t.publick.org", 2)
    old = bucket.json(f"sites/t.publick.org/builds/{names[0]}.json")
    del bucket.objects[f"blobs/{old['files']['index.html']['blob']}"]
    with pytest.raises(SystemExit, match="missing 1 files"):
        deploy.rollback(bucket, "b", "t.publick.org")
    assert bucket.json("sites/t.publick.org/current.json")["build"] == names[1]


def test_prune_keeps_recent_and_live_builds_and_their_files(bucket, tmp_path):
    site = make_site(tmp_path / "t", {"static/site.css": "body{}"})
    names = publish_days(bucket, site, "t.publick.org", 6)
    other = make_site(tmp_path / "o", {"static/site.css": "body{}"})
    deploy.publish(bucket, "b", other, "o.publick.org", now=NOW)
    deploy.rollback(bucket, "b", "t.publick.org", names[0])
    bucket.clock = NOW + timedelta(days=10)

    before = set(bucket.objects)
    dry = deploy.prune(bucket, "b", keep=2, dry_run=True, now=bucket.clock)
    assert dry["builds_deleted"] == 3 and dry["blobs_deleted"] == 3
    assert set(bucket.objects) == before

    result = deploy.prune(bucket, "b", keep=2, now=bucket.clock)
    assert result == {**dry, "dry_run": False} and result["sites"] == 2
    assert deploy.builds(bucket, "b", "t.publick.org") == [names[0], names[4], names[5]]
    for domain in ("t.publick.org", "o.publick.org"):
        for build in deploy.builds(bucket, "b", domain):
            for entry in bucket.json(f"sites/{domain}/builds/{build}.json")["files"].values():
                assert f"blobs/{entry['blob']}" in bucket.objects


def test_prune_spares_new_files_not_yet_in_a_manifest(bucket, tmp_path):
    site = make_site(tmp_path, {})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    bucket.put_object(Bucket="b", Key="blobs/" + "0" * 64, Body=b"uploading")
    assert deploy.prune(bucket, "b", now=NOW + timedelta(hours=1))["blobs_deleted"] == 0
    assert deploy.prune(bucket, "b", now=NOW + timedelta(days=3))["blobs_deleted"] == 1


def test_content_types():
    assert deploy.content_type("311/data/requests.csv") == "text/csv; charset=utf-8"
    assert deploy.content_type("static/wards.geojson") == "application/geo+json; charset=utf-8"
    assert deploy.content_type("static/share/gloucester.png") == "image/png"
    assert deploy.content_type("meetings/agendas/a.pdf") == "application/pdf"
    assert deploy.content_type("static/favicon.svg") == "image/svg+xml; charset=utf-8"
    assert deploy.content_type("favicon.ico") == "image/x-icon"
    assert deploy.content_type("unknown.zzz") == "application/octet-stream"
    assert deploy.content_type(".well-known/example-verification") == "text/plain; charset=utf-8"
    assert deploy.content_type(".well-known/acme-challenge/abc") == "text/plain; charset=utf-8"
    assert deploy.content_type(".well-known/security.txt") == "text/plain; charset=utf-8"
    assert (deploy.content_type(".well-known/http-message-signatures-directory")
            == "application/http-message-signatures-directory+json")
    assert deploy.content_type(".well-known/apple-app-site-association") == "application/json"
    assert deploy.content_type("a/.well-known/x") == "application/octet-stream"
    assert deploy.content_type("downloads/README") == "application/octet-stream"


WORKER = Path(__file__).parent.parent / "worker" / "index.js"
SERVE_ALL = """
import { readFileSync, existsSync } from "node:fs";
import worker from "WORKER";
const root = process.argv[1], paths = JSON.parse(process.argv[2]);
const SITES = { async get(key) {
  const file = `${root}/${key}`;
  if (!existsSync(file)) return null;
  const bytes = readFileSync(file);
  return { body: bytes, json: async () => JSON.parse(bytes) };
} };
const out = {};
for (const path of paths) {
  const r = await worker.fetch(new Request(`https://gloucester-ma.publick.org${path}`), { SITES });
  out[path] = [r.status, r.headers.get("Content-Type"), (await r.arrayBuffer()).byteLength];
}
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node for the Worker")
@pytest.mark.parametrize("layout", deploy.LAYOUTS)
def test_worker_serves_every_published_page(bucket, site_dir, tmp_path, layout):
    from conftest import PAGE_PATHS

    deploy.publish(bucket, "b", site_dir, "gloucester-ma.publick.org", now=NOW, layout=layout)
    for key, obj in bucket.objects.items():
        (tmp_path / key).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / key).write_bytes(obj["body"])
    moved = json.loads((site_dir / deploy.REDIRECTS).read_text())
    paths = [*PAGE_PATHS, "/static/css/site.css", "/feed.xml", "/meetings", "/no-such-page/"]
    script = SERVE_ALL.replace("WORKER", WORKER.as_uri())
    run = subprocess.run(["node", "--input-type=module", "-e", script, str(tmp_path), json.dumps(paths)],
                         capture_output=True, text=True, check=True)
    served = json.loads(run.stdout)
    for path in PAGE_PATHS:
        rel = path.lstrip("/") + ("index.html" if path.endswith("/") else "")
        # A moved page's address is a redirect to the page it moved to (worker/sites.js).
        expected = [301, None, 0] if path in moved else [200, "text/html; charset=utf-8", (site_dir / rel).stat().st_size]
        assert served[path] == expected, path
    assert served["/static/css/site.css"][:2] == [200, "text/css; charset=utf-8"]
    assert served["/feed.xml"][0] == 200
    assert served["/meetings"][0] == 301
    assert served["/no-such-page/"][:2] == [404, "text/html; charset=utf-8"]


def test_each_site_keeps_its_own_files_when_asked(bucket, tmp_path):
    """SITES_BLOBS=site: a site's files under its own prefix, never another's, so it can be pruned alone."""
    for name in ("a", "b"):
        site = make_site(tmp_path / name, {"static/site.css": "body{}"})
        deploy.publish(bucket, "b", site, f"{name}.publick.org", now=NOW, layout="site")
    css = hashlib.sha256(b"body{}").hexdigest()
    assert f"sites/a.publick.org/blobs/{css}" in bucket.objects
    assert f"sites/b.publick.org/blobs/{css}" in bucket.objects
    assert not any(k.startswith("blobs/") for k in bucket.objects)
    # The manifest is the same either way.
    assert bucket.json("sites/a.publick.org/current.json")["files"]["static/site.css"]["blob"] == css
    # Publishing again uploads only what changed, as with shared files.
    bucket.puts.clear()
    site = make_site(tmp_path / "a", {"static/site.css": "body{}", "about/index.html": "<h1>About</h1>"})
    deploy.publish(bucket, "b", site, "a.publick.org", now=NOW + timedelta(days=1), layout="site")
    assert [k for k in bucket.puts if "/blobs/" in k] == [
        f"sites/a.publick.org/blobs/{hashlib.sha256(b'<h1>About</h1>').hexdigest()}"]


def test_rollback_checks_the_site_s_own_files(bucket, tmp_path):
    site = make_site(tmp_path, {})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW, layout="site")["build"]
    make_site(tmp_path, {"index.html": "<h1>New</h1>"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1), layout="site")
    assert deploy.rollback(bucket, "b", "t.publick.org")["build"] == first
    old = bucket.json(f"sites/t.publick.org/builds/{first}.json")["files"]["index.html"]["blob"]
    del bucket.objects[f"sites/t.publick.org/blobs/{old}"]
    with pytest.raises(SystemExit, match="missing 1 files"):
        deploy.rollback(bucket, "b", "t.publick.org", first)


def test_a_site_is_pruned_alone(bucket, tmp_path):
    site = make_site(tmp_path / "t", {"static/site.css": "body{}"})
    names = []
    for day in range(4):
        make_site(tmp_path / "t", {"index.html": f"<h1>Day {day}</h1>"})
        names.append(deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")["build"])
    other = make_site(tmp_path / "o", {"index.html": "<h1>Day 0</h1>"})
    deploy.publish(bucket, "b", other, "o.publick.org", now=NOW, layout="site")
    bucket.clock = NOW + timedelta(days=10)
    before = set(bucket.objects)
    dry = deploy.prune_site(bucket, "b", "t.publick.org", keep=2, dry_run=True, now=bucket.clock)
    assert (dry["builds_deleted"], dry["blobs_deleted"]) == (2, 2)
    assert set(bucket.objects) == before
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=2, now=bucket.clock)
    assert result == {**dry, "dry_run": False}
    assert deploy.builds(bucket, "b", "t.publick.org") == names[2:]
    for build in names[2:]:
        for entry in bucket.json(f"sites/t.publick.org/builds/{build}.json")["files"].values():
            assert f"sites/t.publick.org/blobs/{entry['blob']}" in bucket.objects
    # The other site is untouched, though its homepage is the same as a deleted day's.
    assert {k for k in before if k.startswith("sites/o.publick.org/")} <= set(bucket.objects)


def test_a_site_s_prune_spares_new_files_and_the_live_build(bucket, tmp_path):
    site = make_site(tmp_path, {})
    names = []
    for day in range(3):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        names.append(deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")["build"])
    deploy.rollback(bucket, "b", "t.publick.org", names[0])
    bucket.clock = NOW + timedelta(days=10)
    bucket.put_object(Bucket="b", Key="sites/t.publick.org/blobs/" + "0" * 64, Body=b"uploading")
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=bucket.clock)
    # The newest build and the live one (rolled back to) are kept; the file being uploaded is too new to go.
    assert deploy.builds(bucket, "b", "t.publick.org") == [names[0], names[2]]
    assert "sites/t.publick.org/blobs/" + "0" * 64 in bucket.objects
    assert result["builds_deleted"] == 1


def test_a_site_s_prune_leaves_shared_files_to_the_whole_bucket_s(bucket, tmp_path):
    site = make_site(tmp_path, {})
    publish_days(bucket, site, "t.publick.org", 3)
    blobs = {k for k in bucket.objects if k.startswith("blobs/")}
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=NOW + timedelta(days=10))
    assert result["builds_deleted"] == 2 and result["blobs_deleted"] == 0
    assert {k for k in bucket.objects if k.startswith("blobs/")} == blobs


def test_prune_of_the_whole_bucket_with_each_site_s_own_files(bucket, tmp_path):
    for name in ("a", "b"):
        site = make_site(tmp_path / name, {})
        for day in range(3):
            make_site(tmp_path / name, {"index.html": f"<h1>{name} {day}</h1>"})
            deploy.publish(bucket, "b", site, f"{name}.publick.org", now=NOW + timedelta(days=day), layout="site")
    result = deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=10))
    assert result == {"sites": 2, "builds_deleted": 4, "blobs_deleted": 4, "blobs_kept": 2, "failed": [],
                      "dry_run": False}


def test_an_unknown_layout_is_refused(bucket, tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="SITES_BLOBS"):
        deploy.publish(bucket, "b", make_site(tmp_path, {}), "t.publick.org", now=NOW, layout="mine")
    monkeypatch.setenv("SITES_BLOBS", "mine")
    with pytest.raises(SystemExit, match="SITES_BLOBS"):
        deploy.layout_from_env()
    monkeypatch.setenv("SITES_BLOBS", "site")
    assert deploy.layout_from_env() == "site"
    monkeypatch.delenv("SITES_BLOBS")
    assert deploy.layout_from_env() == "shared"


def test_publish_after_a_change_of_layout_puts_every_file_under_the_new_prefix(bucket, tmp_path):
    """A live build's blobs are reused only where the new build's are kept: after a change of layout every file
    is uploaded again, under the new prefix, and each manifest says where its own are."""
    site = make_site(tmp_path, {"static/site.css": "body{}"})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    assert bucket.json("sites/t.publick.org/current.json")["blobs"] == "blobs/"
    second = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1), layout="site")
    live = bucket.json("sites/t.publick.org/current.json")
    assert live["blobs"] == "sites/t.publick.org/blobs/" and second["uploaded"] == first["uploaded"] == 2
    for entry in live["files"].values():
        assert f"sites/t.publick.org/blobs/{entry['blob']}" in bucket.objects
    bucket.puts.clear()
    third = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=2))
    assert third["uploaded"] == 2 and bucket.json("sites/t.publick.org/current.json")["blobs"] == "blobs/"
    assert sorted(k for k in bucket.puts if "blobs/" in k) == sorted(
        f"blobs/{e['blob']}" for e in bucket.json("sites/t.publick.org/current.json")["files"].values())


def test_rollback_reads_each_build_s_own_prefix(bucket, tmp_path):
    site = make_site(tmp_path, {})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)["build"]
    make_site(tmp_path, {"index.html": "<h1>New</h1>"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1), layout="site")
    assert deploy.rollback(bucket, "b", "t.publick.org")["build"] == first
    # The site's own copy of the same file doesn't stand in for the shared one the build names.
    old = bucket.json(f"sites/t.publick.org/builds/{first}.json")["files"]["index.html"]["blob"]
    bucket.put_object(Bucket="b", Key=f"sites/t.publick.org/blobs/{old}", Body=b"<h1>Home</h1>")
    del bucket.objects[f"blobs/{old}"]
    with pytest.raises(SystemExit, match="missing 1 files"):
        deploy.rollback(bucket, "b", "t.publick.org", first)


def test_a_manifest_naming_another_prefix_is_refused(bucket, tmp_path):
    site = make_site(tmp_path, {})
    build = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)["build"]
    manifest = bucket.json("sites/t.publick.org/current.json")
    for prefix in ("sites/o.publick.org/blobs/", "", "files/"):
        bucket.put_object(Bucket="b", Key=f"sites/t.publick.org/builds/{build}.json",
                          Body=json.dumps({**manifest, "blobs": prefix}).encode())
        with pytest.raises(SystemExit, match="isn't one of this site's"):
            deploy.rollback(bucket, "b", "t.publick.org", build)


def test_prune_after_a_change_of_layout_deletes_the_old_prefix_s_files(bucket, tmp_path):
    """Builds of both layouts are kept, each with its own files; the files of builds pruned go, wherever they were."""
    site = make_site(tmp_path, {})
    layouts = ["site", "site", "shared", "shared"]
    for day, layout in enumerate(layouts):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout=layout)
    bucket.clock = NOW + timedelta(days=10)
    result = deploy.prune(bucket, "b", keep=1, now=bucket.clock)
    live = bucket.json("sites/t.publick.org/current.json")
    assert result["builds_deleted"] == 3
    assert {k for k in bucket.objects if "blobs/" in k} == {f"blobs/{e['blob']}" for e in live["files"].values()}
    # Pruned alone, the same: its own files no kept build uses.
    make_site(tmp_path, {"index.html": "<h1>Day 4</h1>"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=11), layout="site")
    make_site(tmp_path, {"index.html": "<h1>Day 5</h1>"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=12), layout="site")
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=NOW + timedelta(days=20))
    assert (result["builds_deleted"], result["blobs_deleted"], result["blobs_kept"]) == (2, 1, 1)


def test_a_site_s_prune_clears_a_site_without_builds(bucket, tmp_path):
    """A preview whose builds were deleted leaves its own files, which its prune then deletes."""
    deploy.publish(bucket, "b", make_site(tmp_path, {}), "p.publick.org", now=NOW, layout="site")
    for key in [k for k in bucket.objects if "/builds/" in k or k.endswith("current.json")]:
        del bucket.objects[key]
    result = deploy.prune_site(bucket, "b", "p.publick.org", keep=1, now=NOW + timedelta(days=10))
    assert result["blobs_deleted"] == 1 and not bucket.objects


def test_a_failed_manifest_deletion_stops_before_any_file_is_deleted(bucket, tmp_path):
    site = make_site(tmp_path, {})
    for day in range(3):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")
    before = {k for k in bucket.objects if "/blobs/" in k}
    bucket.delete_objects = lambda Bucket, Delete: {"Errors": [{"Key": Delete["Objects"][0]["Key"], "Message": "denied"}]}
    with pytest.raises(SystemExit, match="deletions failed"):
        deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=NOW + timedelta(days=10))
    assert {k for k in bucket.objects if "/blobs/" in k} == before


def test_prune_lists_the_sites_by_folder(bucket, tmp_path):
    """A whole-bucket prune finds its sites from their folders, not by listing every file of every site."""
    for name in ("a", "b", "c"):
        deploy.publish(bucket, "b", make_site(tmp_path / name, {"x.html": name}), f"{name}.publick.org",
                       now=NOW, layout="site")
    assert deploy.site_domains(bucket, "b") == ["a.publick.org", "b.publick.org", "c.publick.org"]
    bucket.listed.clear()
    deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=10), dry_run=True)
    # Two pages of the three folders, then each site's own keys: never every key under sites/.
    assert bucket.listed.count(("sites/", "/")) == 2 and ("sites/", None) not in bucket.listed


def test_main_prunes_one_site_with_domain(bucket, tmp_path, monkeypatch):
    site = make_site(tmp_path, {})
    for day in range(3):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")
    deploy.publish(bucket, "b", make_site(tmp_path / "o", {}), "o.publick.org", now=NOW)
    deploy.publish(bucket, "b", make_site(tmp_path / "o", {"index.html": "<h1>O</h1>"}), "o.publick.org",
                   now=NOW + timedelta(days=1))
    monkeypatch.setattr(deploy, "make_client", lambda: bucket)
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.setenv("SITES_BLOBS", "not used by prune")
    monkeypatch.setattr("sys.argv", ["deploy", "prune", "--domain", "t.publick.org", "--keep", "1"])
    assert deploy.main() == 0
    assert len(deploy.builds(bucket, "b", "t.publick.org")) == 1
    assert len(deploy.builds(bucket, "b", "o.publick.org")) == 2
    # A publish reads the layout, and refuses one it doesn't know before reaching the bucket.
    monkeypatch.setattr(deploy, "make_client", lambda: pytest.fail("reached the bucket"))
    monkeypatch.setattr("sys.argv", ["deploy", "publish", "--domain", "t.publick.org", "--site", str(site)])
    with pytest.raises(SystemExit, match="SITES_BLOBS"):
        deploy.main()


def test_prune_reports_failed_deletions(bucket, tmp_path):
    site = make_site(tmp_path, {})
    publish_days(bucket, site, "t.publick.org", 3)
    bucket.delete_objects = lambda Bucket, Delete: {"Errors": [{"Key": Delete["Objects"][0]["Key"], "Message": "denied"}]}
    with pytest.raises(SystemExit, match="1 deletions failed.*denied"):
        deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=NOW + timedelta(days=10))
    logged = []
    result = deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=10), log=logged.append)
    assert result["failed"] == ["t.publick.org"] and "denied" in logged[0]


def test_one_site_that_can_t_be_read_leaves_the_rest_pruned_and_the_shared_files_alone(bucket, tmp_path):
    for name in ("a", "z"):
        site = make_site(tmp_path / name, {})
        for day in range(3):
            make_site(tmp_path / name, {"index.html": f"<h1>{name} {day}</h1>"})
            deploy.publish(bucket, "b", site, f"{name}.publick.org", now=NOW + timedelta(days=day),
                           layout="site" if name == "a" else "shared")
    live = bucket.json("sites/z.publick.org/current.json")
    bucket.put_object(Bucket="b", Key="sites/z.publick.org/current.json",
                      Body=json.dumps({**live, "blobs": "elsewhere/"}).encode())
    shared = {k for k in bucket.objects if k.startswith("blobs/")}
    logged = []
    result = deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=10), log=logged.append)
    assert result["failed"] == ["z.publick.org"] and "isn't one of this site's" in logged[0]
    assert len(deploy.builds(bucket, "b", "a.publick.org")) == 1
    assert len(deploy.builds(bucket, "b", "z.publick.org")) == 3
    assert {k for k in bucket.objects if k.startswith("blobs/")} == shared


def test_a_publish_over_a_live_manifest_it_can_t_read_uploads_everything(bucket, tmp_path):
    site = make_site(tmp_path, {})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    live = bucket.json("sites/t.publick.org/current.json")
    bucket.put_object(Bucket="b", Key="sites/t.publick.org/current.json",
                      Body=json.dumps({**live, "blobs": "elsewhere/"}).encode())
    assert deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=1))["uploaded"] == 1
    assert bucket.json("sites/t.publick.org/current.json")["blobs"] == "blobs/"


def test_prune_of_a_bucket_of_both_layouts_keeps_each_build_s_files(bucket, tmp_path):
    """The same file, under the shared prefix for one site and its own for another: each kept where it's used."""
    for name, layout in (("a", "shared"), ("b", "site")):
        site = make_site(tmp_path / name, {"static/site.css": "body{}"})
        for day in range(3):
            make_site(tmp_path / name, {"index.html": f"<h1>{name} {day}</h1>"})
            deploy.publish(bucket, "b", site, f"{name}.publick.org", now=NOW + timedelta(days=day), layout=layout)
    deploy.prune(bucket, "b", keep=1, now=NOW + timedelta(days=10))
    css = hashlib.sha256(b"body{}").hexdigest()
    assert {f"blobs/{css}", f"sites/b.publick.org/blobs/{css}"} <= set(bucket.objects)
    for name in ("a", "b"):
        live = bucket.json(f"sites/{name}.publick.org/current.json")
        for e in live["files"].values():
            assert f"{live['blobs']}{e['blob']}" in bucket.objects


class FakeClient:
    def __init__(self, service="s3", endpoint_url=None, region_name=None, config=None, **keys):
        self.service = service
        self.kwargs = {"endpoint_url": endpoint_url, "region_name": region_name, **keys}
        self.config = config
        self.meta = type("Meta", (), {"endpoint_url": endpoint_url or f"https://s3.{region_name}.amazonaws.com"})()


@pytest.fixture
def clients(monkeypatch):
    import boto3

    made = []
    monkeypatch.setattr(boto3, "client",
                        lambda service, **kwargs: made.append(FakeClient(service=service, **kwargs)) or made[-1])
    for key in ("SITES_ENDPOINT", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY", "SITES_SESSION_TOKEN", "SITES_REGION",
                "SITES_CREDENTIALS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SITES_BUCKET", "sites")
    return made


def test_make_client_for_an_s3_compatible_store(clients, monkeypatch):
    """R2: its endpoint and its keys, in "auto" unless SITES_REGION names another region."""
    for key in ("SITES_ENDPOINT", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "x")
    deploy.make_client()
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    deploy.make_client()
    assert [c.kwargs["region_name"] for c in clients] == ["auto", "us-east-2"]
    # Its keys, never the job's own.
    monkeypatch.delenv("SITES_ACCESS_KEY_ID")
    monkeypatch.delenv("SITES_SECRET_ACCESS_KEY")
    with pytest.raises(SystemExit, match="SITES_ENDPOINT names an S3-compatible store"):
        deploy.make_client()


def test_make_client_for_amazon_s3(clients, monkeypatch, capsys):
    monkeypatch.delenv("SITES_BUCKET")
    with pytest.raises(SystemExit, match="SITES_BUCKET"):
        deploy.make_client()
    monkeypatch.setenv("SITES_BUCKET", "sites")
    # Nothing set isn't taken to mean whatever credentials the job has.
    with pytest.raises(SystemExit, match="SITES_CREDENTIALS=default"):
        deploy.make_client()
    monkeypatch.setenv("SITES_CREDENTIALS", "default")
    for region in (None, "auto"):
        if region:
            monkeypatch.setenv("SITES_REGION", region)
        with pytest.raises(SystemExit, match="SITES_REGION to the bucket's region"):
            deploy.make_client()
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    deploy.make_client()
    assert clients[-1].kwargs == {"endpoint_url": None, "region_name": "us-east-2"}
    assert "sites at https://s3.us-east-2.amazonaws.com, with the job" in capsys.readouterr().err
    monkeypatch.setenv("SITES_CREDENTIALS", "yes")
    with pytest.raises(SystemExit, match="may only be"):
        deploy.make_client()
    monkeypatch.delenv("SITES_CREDENTIALS")
    monkeypatch.setenv("SITES_ACCESS_KEY_ID", "id")
    with pytest.raises(SystemExit, match="set both keys"):
        deploy.make_client()
    monkeypatch.setenv("SITES_SECRET_ACCESS_KEY", "secret")
    deploy.make_client()
    assert clients[-1].kwargs == {"endpoint_url": None, "region_name": "us-east-2",
                                  "aws_access_key_id": "id", "aws_secret_access_key": "secret"}
    monkeypatch.setenv("SITES_CREDENTIALS", "default")
    with pytest.raises(SystemExit, match="not both"):
        deploy.make_client()


def test_make_client_names_the_endpoint_boto3_chose(clients, monkeypatch, capsys):
    """boto3 may take another endpoint from its own settings (AWS_ENDPOINT_URL_S3): the one it uses is named."""
    monkeypatch.setenv("SITES_CREDENTIALS", "default")
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    import boto3

    real = FakeClient

    class Elsewhere(real):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.meta.endpoint_url = "https://elsewhere.example"

    monkeypatch.setattr(boto3, "client", lambda service, **kwargs: Elsewhere(**kwargs))
    deploy.make_client()
    assert "at https://elsewhere.example" in capsys.readouterr().err


def test_main_refuses_a_prune_that_would_be_the_whole_bucket_s_by_mistake(bucket, monkeypatch):
    monkeypatch.setattr(deploy, "make_client", lambda: pytest.fail("reached the bucket"))
    monkeypatch.setenv("SITES_BUCKET", "b")
    for name in ("domain", "town"):
        monkeypatch.setattr("sys.argv", ["deploy", "prune", f"--{name}", ""])
        with pytest.raises(SystemExit, match=f"--{name} is empty"):
            deploy.main()


def test_main_prunes_a_named_town_s_site_alone_and_the_whole_bucket_otherwise(bucket, tmp_path, monkeypatch):
    """--town prunes that town's site; TOWN alone, as a network's jobs set it, doesn't narrow a whole prune."""
    seen = []
    monkeypatch.setattr(deploy, "make_client", lambda: bucket)
    monkeypatch.setattr(deploy, "prune_site", lambda client, b, domain, *a, slack=0: seen.append((domain, slack)) or {})
    monkeypatch.setattr(deploy, "prune", lambda *a: seen.append("all") or {"failed": []})
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.setattr("sys.argv", ["deploy", "prune", "--town", "gloucester", "--slack", "5"])
    deploy.main()
    monkeypatch.setattr(deploy, "DEFAULT_TOWN", "gloucester")
    monkeypatch.setattr("sys.argv", ["deploy", "prune"])
    deploy.main()
    assert seen == [(deploy.load_config("gloucester")["site"]["domain"], 5), "all"]
    monkeypatch.setattr("sys.argv", ["deploy", "prune", "--town", "gloucester", "--slack", "-1"])
    with pytest.raises(SystemExit, match="negative"):
        deploy.main()


def test_make_client_takes_a_role_s_session_token(clients, monkeypatch):
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    monkeypatch.setenv("SITES_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("SITES_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("SITES_SESSION_TOKEN", "token")
    deploy.make_client()
    assert clients[-1].kwargs["aws_session_token"] == "token"


def test_make_client_gives_up_on_a_bucket_that_doesn_t_answer_within_minutes(clients, monkeypatch):
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    monkeypatch.setenv("SITES_CREDENTIALS", "default")
    config = deploy.make_client().config
    assert (config.connect_timeout, config.read_timeout) == (10, 60)
    assert config.retries == {"max_attempts": 3, "mode": "standard"}


def test_a_failed_upload_stops_the_uploads_not_yet_started(bucket, tmp_path, monkeypatch):
    site = make_site(tmp_path, {f"page{i}.html": f"<p>{i}</p>" for i in range(50)})
    monkeypatch.setattr(deploy, "UPLOAD_THREADS", 1)
    tried = []

    def put_object(**kwargs):
        tried.append(kwargs["Key"])
        raise OSError("the bucket doesn't answer")

    bucket.put_object = put_object
    with pytest.raises(OSError):
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW, layout="site")
    assert len(tried) == 1 and not any(k.endswith("current.json") for k in bucket.objects)


def test_a_site_s_prune_with_slack_waits_for_that_many_more_builds(bucket, tmp_path):
    site = make_site(tmp_path, {})
    for day in range(4):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")
    later = NOW + timedelta(days=20)
    assert deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=later, slack=3)["builds_deleted"] == 0
    assert len(deploy.builds(bucket, "b", "t.publick.org")) == 4
    make_site(tmp_path, {"index.html": "<h1>Day 4</h1>"})
    deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=4), layout="site")
    assert deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=later, slack=3)["builds_deleted"] == 4


def test_main_fails_a_prune_that_left_a_site(bucket, tmp_path, monkeypatch, capsys):
    deploy.publish(bucket, "b", make_site(tmp_path, {}), "t.publick.org", now=NOW)
    live = bucket.json("sites/t.publick.org/current.json")
    bucket.put_object(Bucket="b", Key="sites/t.publick.org/current.json",
                      Body=json.dumps({**live, "blobs": "elsewhere/"}).encode())
    monkeypatch.setattr(deploy, "make_client", lambda: bucket)
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.setattr("sys.argv", ["deploy", "prune"])
    assert deploy.main() == 1
    assert "::error::prune left 1 sites" in capsys.readouterr().out


def test_a_site_s_prune_with_no_more_builds_than_it_keeps_reads_no_manifest(bucket, tmp_path):
    site = make_site(tmp_path, {})
    for day in range(3):
        make_site(tmp_path, {"index.html": f"<h1>Day {day}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(days=day), layout="site")
    reads = []
    get = bucket.get_object
    bucket.get_object = lambda Bucket, Key: reads.append(Key) or get(Bucket=Bucket, Key=Key)
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=3, now=NOW + timedelta(days=10))
    assert result["builds_deleted"] == 0 and reads == []
    assert deploy.prune_site(bucket, "b", "t.publick.org", keep=2, now=NOW + timedelta(days=10))["builds_deleted"] == 1



def test_prune_keeps_two_days_of_builds_and_the_newest_of_each_day_for_a_week(bucket, tmp_path):
    """A site published every six hours for ten days keeps all of the last two days' builds and one a day before
    them for a week, however many it has: a rollback reaches back a week, not a count of publishes."""
    site = make_site(tmp_path, {})
    names = []
    for n in range(40):
        make_site(tmp_path, {"index.html": f"<h1>{n}</h1>"})
        names.append(deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=6 * n),
                                    layout="site")["build"])
    now = NOW + timedelta(hours=6 * 39, minutes=30)
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=now)
    left = deploy.builds(bucket, "b", "t.publick.org")
    recent = [b for b in names if now - deploy.build_time(b) <= timedelta(days=2)]
    assert len(recent) == 8 and set(recent) <= set(left)
    # Besides those, the newest build of each of the last seven days (UTC, today's included), and nothing else.
    week = {(now - timedelta(days=i)).date() for i in range(7)}
    newest = {max(b for b in names if deploy.build_time(b).date() == day) for day in week}
    assert set(left) == set(recent) | newest and len(left) == 12
    assert result["builds_deleted"] == 40 - len(left)
    for build in left:
        for entry in bucket.json(f"sites/t.publick.org/builds/{build}.json")["files"].values():
            assert f"sites/t.publick.org/blobs/{entry['blob']}" in bucket.objects


def test_kept_builds_by_their_names():
    history = ["20260901T000000Z-a", "20260920T000000Z-b", "20260930T000000Z-c", "20260930T120000Z-d",
               "20261001T090000Z-e", "20261002T100000Z-f", "unnamed"]
    # The newest two whatever their age (one with no time among them), the last two days', the newest of each day.
    assert deploy.kept(history, 2, NOW) == {"20261002T100000Z-f", "unnamed", "20261001T090000Z-e",
                                            "20260930T120000Z-d"}
    # A seldom-published site keeps its newest --keep, however old; none with keep 0.
    assert deploy.kept(history, 3, NOW + timedelta(days=60)) == {"20261001T090000Z-e", "20261002T100000Z-f",
                                                                 "unnamed"}
    assert deploy.kept(history, 0, NOW + timedelta(days=60)) == set()
    assert deploy.build_time("unnamed") is None


def test_a_site_s_prune_with_only_recent_builds_reads_no_manifest(bucket, tmp_path):
    """Many publishes in a day, beyond --keep, are all kept, and a site's prune leaves them unread."""
    site = make_site(tmp_path, {})
    for n in range(12):
        make_site(tmp_path, {"index.html": f"<h1>{n}</h1>"})
        deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=n), layout="site")
    reads = []
    get = bucket.get_object
    bucket.get_object = lambda Bucket, Key: reads.append(Key) or get(Bucket=Bucket, Key=Key)
    result = deploy.prune_site(bucket, "b", "t.publick.org", keep=1, now=NOW + timedelta(hours=12))
    assert result["builds_deleted"] == 0 and reads == []
    assert len(deploy.builds(bucket, "b", "t.publick.org")) == 12

class FakeQueue:
    """SQS's send_message_batch: turns down the messages whose site is in refuse, that many times each."""

    def __init__(self, refuse=None):
        self.sent, self.requests, self.refuse = [], [], dict(refuse or {})

    def send_message_batch(self, QueueUrl, Entries):
        assert QueueUrl == "https://sqs.us-east-2.amazonaws.com/1/sites-current" and len(Entries) <= 10
        self.requests.append(len(Entries))
        failed = []
        for entry in Entries:
            key = json.loads(entry["MessageBody"])["Records"][0]["s3"]["object"]["key"]
            if self.refuse.get(key, 0) > 0:
                self.refuse[key] -= 1
                failed.append({"Id": entry["Id"], "SenderFault": False, "Code": "InternalError"})
            else:
                self.sent.append(key)
        return {"Successful": [], "Failed": failed}


QUEUE_URL = "https://sqs.us-east-2.amazonaws.com/1/sites-current"


def test_a_site_s_notice_is_the_bucket_s_own_for_its_current_json():
    # The shape worker/edge/edge.test.js gives changedSites() ("the engine's queue command's notice").
    assert json.loads(deploy.store_notice("b", "t.publick.org")) == {"Records": [{
        "eventSource": "aws:s3", "s3": {"bucket": {"name": "b"}, "object": {"key": "sites/t.publick.org/current.json"}}}]}


def test_queue_sends_every_site_in_the_bucket_ten_a_request(bucket, tmp_path):
    domains = [f"t{i:02}.publick.org" for i in range(23)]
    for domain in domains:
        deploy.publish(bucket, "b", make_site(tmp_path / domain, {}), domain, now=NOW)
    queue = FakeQueue()
    result = deploy.queue_sites(bucket, "b", queue, QUEUE_URL)
    assert queue.sent == [f"sites/{d}/current.json" for d in domains]
    assert queue.requests == [10, 10, 3]
    assert result == {"queue": QUEUE_URL, "sites": 23, "queued": 23, "failed": []}
    puts = len(bucket.puts)
    assert deploy.queue_sites(bucket, "b", FakeQueue(), QUEUE_URL, dry_run=True)["domains"] == domains
    assert len(bucket.puts) == puts


def test_queue_sends_a_turned_down_site_once_more_and_names_those_still_turned_down(bucket, tmp_path):
    for domain in ("a.publick.org", "b.publick.org", "c.publick.org"):
        deploy.publish(bucket, "b", make_site(tmp_path / domain, {}), domain, now=NOW)
    queue = FakeQueue({"sites/a.publick.org/current.json": 1, "sites/c.publick.org/current.json": 2})
    result = deploy.queue_sites(bucket, "b", queue, QUEUE_URL)
    assert sorted(queue.sent) == ["sites/a.publick.org/current.json", "sites/b.publick.org/current.json"]
    assert queue.requests == [3, 2]
    assert (result["queued"], result["failed"]) == (2, ["c.publick.org"])
    # Named sites alone, and none named is none.
    assert deploy.queue_sites(bucket, "b", FakeQueue(), QUEUE_URL, [])["sites"] == 0


def test_queue_stops_at_a_request_that_fails_and_names_every_site_not_sent(bucket, tmp_path):
    domains = [f"t{i:02}.publick.org" for i in range(25)]
    for domain in domains:
        deploy.publish(bucket, "b", make_site(tmp_path / domain, {}), domain, now=NOW)
    queue = FakeQueue()
    send = queue.send_message_batch

    def denied_after_one(**kwargs):
        if queue.requests:
            raise OSError("AccessDenied")
        return send(**kwargs)

    queue.send_message_batch = denied_after_one
    result = deploy.queue_sites(bucket, "b", queue, QUEUE_URL)
    assert (result["queued"], result["failed"], result["error"]) == (10, domains[10:], "AccessDenied")


def test_main_queues_a_named_town_s_site_alone_and_every_site_otherwise(bucket, tmp_path, monkeypatch, capsys):
    domain = deploy.load_config("gloucester")["site"]["domain"]
    for d in (domain, "o.publick.org"):
        deploy.publish(bucket, "b", make_site(tmp_path / d, {}), d, now=NOW)
    queue = FakeQueue()
    monkeypatch.setattr(deploy, "make_client", lambda service="s3": bucket if service == "s3" else queue)
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.delenv("SITES_QUEUE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["deploy", "queue", "--town", "gloucester"])
    with pytest.raises(SystemExit, match="SITES_QUEUE_URL"):
        deploy.main()
    monkeypatch.setenv("SITES_QUEUE_URL", QUEUE_URL)
    assert deploy.main() == 0
    assert queue.sent == [f"sites/{domain}/current.json"]
    # TOWN alone, as a network's jobs set it, doesn't narrow it.
    monkeypatch.setattr(deploy, "DEFAULT_TOWN", "gloucester")
    monkeypatch.setattr("sys.argv", ["deploy", "queue"])
    assert deploy.main() == 0
    assert sorted(queue.sent[1:]) == sorted([f"sites/{domain}/current.json", "sites/o.publick.org/current.json"])
    queue.refuse = {"sites/o.publick.org/current.json": 2}
    assert deploy.main() == 1
    assert "::error::1 sites weren't queued, e.g. o.publick.org" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["deploy", "queue", "--domain", "O.publick.org"])
    with pytest.raises(SystemExit, match="lowercase"):
        deploy.main()


def test_the_queue_s_client_is_amazon_s_in_the_bucket_s_region(clients, monkeypatch):
    monkeypatch.setenv("SITES_REGION", "us-east-2")
    monkeypatch.setenv("SITES_CREDENTIALS", "default")
    deploy.make_client("sqs")
    assert clients[-1].service == "sqs"
    assert clients[-1].kwargs == {"endpoint_url": None, "region_name": "us-east-2"}
    for key in ("SITES_ENDPOINT", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("SITES_CREDENTIALS")
    with pytest.raises(SystemExit, match="sqs is Amazon's"):
        deploy.make_client("sqs")



def publish_to(bucket, tmp_path, domain, pages, day=0):
    site = make_site(tmp_path / f"{id(bucket)}-{domain}-{day}", pages)
    return deploy.publish(bucket, "b", site, domain, now=NOW + timedelta(days=day), layout="site")


def test_compare_finds_each_site_s_live_build_the_same_whenever_it_was_published(tmp_path):
    first, second = FakeBucket(), FakeBucket()
    for domain in ("a.publick.org", "b.publick.org"):
        publish_to(first, tmp_path, domain, {"about.html": domain})
        publish_to(second, tmp_path, domain, {"about.html": domain}, day=1)
    result = deploy.compare_sites(first, "b", second, "b")
    assert result == {"sites": 2, "same": 2, "differ": [], "missing": [], "extra": [], "failed": {}}
    # Each manifest read from its start alone.
    assert all(r == f"bytes=0-{deploy.BUILD_HEAD_BYTES - 1}" for _, r in first.reads + second.reads)


def test_compare_names_the_sites_that_differ_or_are_missing_from_either(tmp_path):
    first, second = FakeBucket(), FakeBucket()
    publish_to(first, tmp_path, "same.publick.org", {})
    publish_to(second, tmp_path, "same.publick.org", {})
    publish_to(first, tmp_path, "new.publick.org", {"index.html": "<h1>New</h1>"}, day=1)
    publish_to(second, tmp_path, "new.publick.org", {"index.html": "<h1>Old</h1>"})
    publish_to(first, tmp_path, "only-first.publick.org", {})
    publish_to(second, tmp_path, "only-second.publick.org", {})
    # A site taken down from both, its folder left: not counted.
    publish_to(first, tmp_path, "gone.publick.org", {})
    publish_to(second, tmp_path, "gone.publick.org", {})
    for bucket in (first, second):
        del bucket.objects["sites/gone.publick.org/current.json"]
    assert deploy.compare_sites(first, "b", second, "b") == {
        "sites": 4, "same": 1, "differ": ["new.publick.org"], "missing": ["only-first.publick.org"],
        "extra": ["only-second.publick.org"], "failed": {}}


def test_compare_reads_a_manifest_whole_when_its_build_isn_t_at_its_start(tmp_path):
    first, second = FakeBucket(), FakeBucket()
    result = publish_to(first, tmp_path, "a.publick.org", {})
    manifest = first.json("sites/a.publick.org/current.json")
    # Written by something that didn't sort its keys: the build after a long list of files, past the part read.
    files = {f"p{i}.html": {} for i in range(200)}
    body = json.dumps({"files": files, **{k: v for k, v in manifest.items() if k != "files"}},
                      separators=(",", ":")).encode()
    assert body.index(b'"build":') > deploy.BUILD_HEAD_BYTES
    second.objects["sites/a.publick.org/current.json"] = {"body": body, "type": None, "modified": NOW}
    assert deploy.live_build(second, "b", "a.publick.org") == result["build"]
    assert second.reads[-1] == ("sites/a.publick.org/current.json", None)


def test_compare_names_a_site_it_couldn_t_read_and_goes_on(tmp_path):
    first, second = FakeBucket(), FakeBucket()
    for domain in ("a.publick.org", "b.publick.org"):
        publish_to(first, tmp_path, domain, {})
        publish_to(second, tmp_path, domain, {})
    read = second.get_object

    def get_object(Bucket, Key, Range=None):
        if Key.startswith("sites/a.publick.org/"):
            raise OSError("timed out")
        return read(Bucket=Bucket, Key=Key, Range=Range)

    second.get_object = get_object
    result = deploy.compare_sites(first, "b", second, "b")
    assert (result["same"], result["failed"]) == (1, {"a.publick.org": "OSError: timed out"})


def test_main_compares_the_two_buckets_and_fails_when_they_differ(tmp_path, monkeypatch, capsys):
    first, second = FakeBucket(), FakeBucket()
    publish_to(first, tmp_path, "a.publick.org", {})
    publish_to(second, tmp_path, "a.publick.org", {})
    monkeypatch.setattr(deploy, "make_client",
                        lambda service="s3", prefix="SITES_": second if prefix == "SITES_MIRROR_" else first)
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.delenv("SITES_MIRROR_BUCKET", raising=False)
    monkeypatch.setattr("sys.argv", ["deploy", "compare"])
    with pytest.raises(SystemExit, match="SITES_MIRROR_BUCKET"):
        deploy.main()
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "b")
    assert deploy.main() == 0
    publish_to(first, tmp_path, "a.publick.org", {"index.html": "<h1>New</h1>"}, day=1)
    assert deploy.main() == 1
    assert "::warning::The second sites bucket serves another build of 1 sites: a.publick.org" in capsys.readouterr().out


def test_make_client_reads_the_second_bucket_s_own_settings(clients, monkeypatch):
    monkeypatch.setenv("SITES_ENDPOINT", "https://r2.example")
    for key in ("SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "r2")
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "mirror")
    monkeypatch.setenv("SITES_MIRROR_REGION", "us-east-2")
    monkeypatch.setenv("SITES_MIRROR_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("SITES_MIRROR_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("SITES_MIRROR_SESSION_TOKEN", "token")
    deploy.make_client(prefix="SITES_MIRROR_")
    assert clients[-1].kwargs == {"endpoint_url": None, "region_name": "us-east-2", "aws_access_key_id": "id",
                                  "aws_secret_access_key": "secret", "aws_session_token": "token"}
    monkeypatch.delenv("SITES_MIRROR_REGION")
    with pytest.raises(SystemExit, match="SITES_MIRROR_REGION"):
        deploy.make_client(prefix="SITES_MIRROR_")



def test_compare_reads_a_manifest_whole_when_a_part_of_it_fails_its_checksum(tmp_path):
    first = FakeBucket()
    result = publish_to(first, tmp_path, "a.publick.org", {})
    read = first.get_object

    class FlexibleChecksumError(Exception):
        pass

    def get_object(Bucket, Key, Range=None):
        if Range:
            raise FlexibleChecksumError("expected checksum didn't match")
        return read(Bucket=Bucket, Key=Key)

    first.get_object = get_object
    assert deploy.live_build(first, "b", "a.publick.org") == result["build"]


def test_compare_leaves_out_the_sites_it_s_told_to(tmp_path, monkeypatch, capsys):
    first, second = FakeBucket(), FakeBucket()
    publish_to(first, tmp_path, "a.publick.org", {})
    publish_to(second, tmp_path, "a.publick.org", {})
    publish_to(first, tmp_path, "preview-a.publick.org", {})
    assert deploy.compare_sites(first, "b", second, "b", ignore=("preview-*",))["missing"] == []
    monkeypatch.setattr(deploy, "make_client",
                        lambda service="s3", prefix="SITES_": second if prefix == "SITES_MIRROR_" else first)
    monkeypatch.setenv("SITES_BUCKET", "b")
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "b")
    monkeypatch.setattr("sys.argv", ["deploy", "compare", "--ignore", "preview-*"])
    assert deploy.main() == 0
    monkeypatch.setattr("sys.argv", ["deploy", "compare"])
    assert deploy.main() == 1
    assert "has no live build of 1 sites: preview-a.publick.org" in capsys.readouterr().out


def test_publishing_the_live_build_s_files_writes_nothing(bucket, tmp_path):
    site = make_site(tmp_path, {"about/index.html": "About", "static/site.css": "body{}"})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    assert not first["unchanged"]
    objects, puts = dict(bucket.objects), list(bucket.puts)
    again = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=5))
    assert again["unchanged"] and again["build"] == first["build"] and again["uploaded"] == 0
    # No file, no manifest, no current.json: the bucket is as it was.
    assert bucket.puts == puts and bucket.objects == objects
    assert deploy.site_digest(site) == deploy.build_digest(first["build"])
    # A file changed, or redirects the live build doesn't have: published.
    (site / "about/index.html").write_text("About, updated")
    assert not deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=6))["unchanged"]


def test_the_same_files_under_another_layout_or_with_new_redirects_are_published(bucket, tmp_path):
    site = make_site(tmp_path, {"about/index.html": "About"})
    first = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW)
    moved = deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=1), layout="site")
    assert not moved["unchanged"] and moved["build"] != first["build"]
    (site / deploy.REDIRECTS).write_text(json.dumps({"/old/": "/about/"}))
    assert not deploy.publish(bucket, "b", site, "t.publick.org", now=NOW + timedelta(hours=2),
                              layout="site")["unchanged"]
