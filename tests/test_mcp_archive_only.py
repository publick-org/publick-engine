"""The meetings server's archive-only towns (pipeline/meetings_query.py, archive_query.py): listed from each state's
public coverage file when SiteReader's archive_only is on, read through the archive tools, with no site."""

import json
from datetime import date

import pytest

from pipeline import archive_query as aq
from pipeline import meetings_lambda
from pipeline import meetings_query as mq
from tests.test_archive_query import ArchiveReader, archived, entry

ARCHIVE = "https://files.example.org/archive-only/ma/2507000/archive/"
SHA = "f" * 64


def coverage(*towns):
    return json.dumps({"format": "publick-coverage", "version": 1, "state": "MA", "generated": "2026-12-15",
                       "counts": {}, "towns": list(towns)}).encode()


def town(geoid, slug, status="held", site=None, archive=ARCHIVE):
    held = status.startswith("held")
    return {"geoid": geoid, "geo_type": "cousub", "name": slug, "kind": "town", "population": 1000, "status": status,
            "site": site, "archive": archive if held else None, "sources": [],
            **({"slug": slug} if held and not site else {})}


def test_the_coverage_file_gives_held_towns_with_no_site_by_the_name_it_gives():
    other = "https://files.example.org/archive-only/ma/2540000/archive/"
    body = coverage(town("2507000", "rockport-ma"),
                    town("2525000", "gloucester-ma", site="https://gloucester-ma.publick.org"),
                    town("2530000", "essex-ma", status="not_in_archive"),
                    town("2540000", "manchester-by-the-sea-ma", status="held_scanned", archive=other),
                    town("2550000", "hamilton-ma", archive="http://files.example.org/x/archive/"),
                    town("2560000", "Not A Slug"), town("2570000", "ipswich-nh"))
    found = mq.archive_only_towns(body, "ma")
    assert [(t.slug, t.site, t.archive) for t in found] == [("rockport-ma", "", ARCHIVE),
                                                            ("manchester-by-the-sea-ma", "", other)]
    for bad in (b"not json", b"[]", json.dumps({"format": "other"}).encode()):
        assert mq.archive_only_towns(bad, "ma") == []


class Response:
    def __init__(self, body, status=200):
        self.content, self.status_code = body, status


class Session:
    headers: dict = {}

    def __init__(self, files):
        self.files, self.calls = files, []

    def get(self, url, timeout):
        self.calls.append(url)
        body = self.files.get(url)
        return Response(body) if body is not None else Response(b"", 404)


SITEMAP = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://gloucester-ma.publick.org/sitemap.xml</loc></sitemap>
  <sitemap><loc>https://bristol-ct.publick.org/sitemap.xml</loc></sitemap></sitemapindex>"""


def session():
    return Session({"https://publick.org/sitemap.xml": SITEMAP,
                    "https://files.example.org/coverage/ma.json": coverage(town("2507000", "rockport-ma"))})


def test_off_the_town_list_is_the_sitemaps_alone(monkeypatch):
    monkeypatch.delenv(mq.ARCHIVE_ONLY_ENV, raising=False)
    s = session()
    reader = mq.SiteReader(session=s, files="https://files.example.org")
    assert [t.slug for t in reader.towns()] == ["bristol-ct", "gloucester-ma"]
    assert s.calls == ["https://publick.org/sitemap.xml"]


def test_on_the_states_coverage_files_add_their_archive_only_towns(monkeypatch):
    monkeypatch.setenv(mq.ARCHIVE_ONLY_ENV, "on")
    monkeypatch.setenv(mq.FILES_ENV, "https://files.example.org")
    s = session()
    reader = mq.SiteReader(session=s)
    assert [(t.slug, t.site) for t in reader.towns()] == [
        ("bristol-ct", "https://bristol-ct.publick.org/"), ("gloucester-ma", "https://gloucester-ma.publick.org/"),
        ("rockport-ma", "")]
    # A state with no coverage file (ct here) has none; the files are kept, not read for each question; and a
    # town's own server needs only the sitemap.
    reader.towns()
    assert reader.sites() == [t for t in reader.towns() if t.site]
    assert sorted(s.calls) == ["https://files.example.org/archive-only/ct/listed.json",
                               "https://files.example.org/archive-only/ma/listed.json",
                               "https://files.example.org/coverage/ct.json",
                               "https://files.example.org/coverage/ma.json", "https://publick.org/sitemap.xml"]
    listed = mq.Meetings(reader).list_towns("ma")
    assert listed["towns"][1] == {"town": "rockport-ma", "state": "MA", "site": None, "archive": ARCHIVE}


def test_a_coverage_file_that_cant_be_read_leaves_the_sites_listed_and_isnt_asked_again_at_once():
    s = session()
    calls = []

    def failing(url, timeout):
        calls.append(url)
        if "coverage" in url:
            return Response(b"", 503)
        return Session.get(s, url, timeout)

    s.get = failing
    reader = mq.SiteReader(session=s, files="https://files.example.org", archive_only=True)
    assert [t.slug for t in reader.towns()] == ["bristol-ct", "gloucester-ma"]
    reader.towns()
    assert sum("coverage" in c for c in calls) == 2


def listed(state, *towns, **fields):
    return json.dumps({"format": "publick-archive-listed", "version": 1, "state": state,
                       "towns": [{"slug": slug, "archive": archive} for slug, archive in towns], **fields}).encode()


def test_a_town_listed_since_the_coverage_file_was_written_is_added_from_the_states_listed_file():
    essex = "https://files.example.org/archive-only/ma/2521000/archive/"
    other = "https://files.example.org/archive-only/ma/9999999/archive/"
    s = session()
    s.files["https://files.example.org/archive-only/ma/listed.json"] = listed(
        "ma", ("essex-ma", essex), ("rockport-ma", other), ("gloucester-ma", essex), ("ipswich-nh", essex),
        ("hamilton-ma", "http://files.example.org/x/archive/"))
    reader = mq.SiteReader(session=s, files="https://files.example.org", archive_only=True)
    # The coverage file's entry wins for a town both name, a site's name is never listed, and an entry the coverage
    # file's rules refuse is left out.
    assert [(t.slug, t.site, t.archive) for t in reader.towns()] == [
        ("bristol-ct", "https://bristol-ct.publick.org/", None), ("essex-ma", "", essex),
        ("gloucester-ma", "https://gloucester-ma.publick.org/", None), ("rockport-ma", "", ARCHIVE)]
    reader.towns()
    assert s.calls.count("https://files.example.org/archive-only/ma/listed.json") == 1
    # A file that isn't one, or is another state's, adds nothing.
    for bad in (b"not json", b"[]", listed("ct", ("essex-ma", essex)), listed("ma", ("essex-ma", essex), version=2),
                json.dumps({"format": "publick-archive-listed", "version": 1, "state": "ma", "towns": {}}).encode()):
        assert mq.archive_listed_towns(bad, "ma") == []
    # Off, it isn't read.
    s = session()
    mq.SiteReader(session=s, files="https://files.example.org", archive_only=False).towns()
    assert not any("listed" in c for c in s.calls)


def test_a_listed_file_that_cant_be_read_adds_nothing_and_isnt_asked_again_at_once():
    s = session()
    calls = []

    def failing(url, timeout):
        calls.append(url)
        if "listed" in url:
            return Response(b"", 503)
        return Session.get(s, url, timeout)

    s.get = failing
    reader = mq.SiteReader(session=s, files="https://files.example.org", archive_only=True)
    assert [t.slug for t in reader.towns()] == ["bristol-ct", "gloucester-ma", "rockport-ma"]
    reader.towns()
    assert sum("listed" in c for c in calls) == 2


def test_a_site_that_went_live_since_the_file_was_written_is_the_sites():
    s = session()
    s.files["https://publick.org/sitemap.xml"] = SITEMAP.replace(
        b"</sitemapindex>", b"<sitemap><loc>https://rockport-ma.publick.org/sitemap.xml</loc></sitemap></sitemapindex>")
    reader = mq.SiteReader(session=s, files="https://files.example.org", archive_only=True)
    assert [(t.slug, t.site) for t in reader.towns()] == [
        ("bristol-ct", "https://bristol-ct.publick.org/"), ("gloucester-ma", "https://gloucester-ma.publick.org/"),
        ("rockport-ma", "https://rockport-ma.publick.org/")]


@pytest.mark.parametrize("value,on", [("on", True), (" TRUE ", True), ("1", True), ("", False), ("off", False)])
def test_the_setting(monkeypatch, value, on):
    monkeypatch.setenv(mq.ARCHIVE_ONLY_ENV, value)
    assert mq.SiteReader().archive_only is on


class ArchiveOnlyReader(ArchiveReader):
    """ArchiveReader, with an archive-only town beside the sites."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.urls[ARCHIVE + "manifests/2026.json"] = json.dumps({
            "format": "publick-archive", "version": 1, "town": "rockport-ma", "year": "2026", "failed": {},
            "documents": {"m-2026-04-07|minutes|a": entry(SHA, "2026-04-07", "Select Board", "minutes",
                                                          **archived(SHA, "layout"))}})
        self.urls[ARCHIVE + f"text/{SHA}.txt"] = "The Select Board voted to accept the harbor grant."

    def towns(self):
        return [*super().towns(), mq.Town("rockport-ma", "", ARCHIVE)]


def make():
    return aq.Archive(mq.Meetings(ArchiveOnlyReader(), today=date(2026, 12, 14)))


def test_the_archive_tools_read_an_archive_only_towns_archive():
    archive = make()
    found = archive.search("rockport-ma", "harbor grant")
    assert found["archive"] == ARCHIVE and [d["document"] for d in found["documents"]] == [SHA]
    assert found["documents"][0]["archive_copy"] == ARCHIVE + f"pdf/{SHA}.pdf"
    assert found["documents"][0]["meeting_page"] is None
    text = archive.text("rockport-ma", SHA)
    assert "harbor grant" in text["text"] and text["record"].startswith("https://town.example/")
    # Its site files aren't asked for: it has none.
    assert not [r for r in archive.reader.reads if r[0] == "rockport-ma"]
    with pytest.raises(FileNotFoundError):
        mq.SiteReader().read(mq.Town("rockport-ma", "", ARCHIVE), mq.MEETINGS_PATH)


def test_the_site_tools_say_an_archive_only_town_has_no_site():
    meetings = make().meetings
    for ask in (lambda: meetings.upcoming("rockport-ma"), lambda: meetings.search_meetings("rockport-ma", "x"),
                lambda: meetings.get_meeting("rockport-ma", "m-1"),
                lambda: meetings.search_decisions("x", town="rockport-ma")):
        with pytest.raises(mq.QueryError, match="has no site"):
            ask()
    # A state's decisions leave it out, rather than naming it as unread.
    found = meetings.search_decisions("PFAS", state="ma")
    assert "not_searched" not in found and found["towns_searched"] == 2


def test_a_town_server_run_by_hand_for_an_archive_only_town_reads_its_archive():
    reader = ArchiveOnlyReader()
    reader.archive_only = True
    archive = aq.Archive(mq.Meetings(reader, mq.Scope(town="rockport-ma"), today=date(2026, 12, 14)))
    assert [d["document"] for d in archive.search(None, "harbor grant")["documents"]] == [SHA]


def test_an_archive_only_town_has_no_server_of_its_own():
    handler = meetings_lambda.Handler(reader=ArchiveOnlyReader(), network="https://publick.org", secret="s")
    with pytest.raises(meetings_lambda.NotServed):
        handler.scope("rockport-ma.publick.org", "/mcp")
    assert handler.scope("gloucester-ma.publick.org", "/mcp") == mq.Scope(town="gloucester-ma")
