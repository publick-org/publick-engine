"""A meeting's summary from its recording, where the minutes' would be: before the minutes, what it decided and what
was discussed; after, what was discussed, under the minutes'. And a link to the recording, always."""

import copy
import csv
import hashlib
import json
import re
import shutil

import pytest
from conftest import BUILT_AT
from fakes import FakeAnthropic
from test_recording_summaries import TRANSCRIPT

from pipeline import build_site, factcheck, recordings, summarize


def recording(m: dict, n: int) -> dict:
    return {"id": f"telvue-{n}", "platform": "telvue", "board": m["body"], "date": m["date"], "meeting": m["id"],
            "title": f"{m['body']} - recording {n}", "url": f"https://videoplayer.telvue.com/player/x/media/{n}",
            "seconds": 4400, "found_at": "2026-09-30T06:00:00-04:00", "source": 0,
            "transcript": {"file": f"telvue-{n}.txt", "sha256": hashlib.sha256(f"{TRANSCRIPT}{n}".encode()).hexdigest(),
                           "bytes": len(TRANSCRIPT), "seconds": 4400, "transcribed_at": "2026-09-30T06:50:00-04:00"}}


# The built fixture's data and model, for a test that loads its meetings again.
BUILT = {}


@pytest.fixture(scope="module")
def built(config, data_dir, tmp_path_factory):
    """The fixture town with two meetings recorded: one with no minutes, and one whose minutes are summarized."""
    tmp = tmp_path_factory.mktemp("recordings")
    data = tmp / "data"
    shutil.copytree(data_dir, data)
    config = copy.deepcopy(config)
    config["site"]["languages"] = ["en", "es"]
    config["summaries"].pop("since", None)
    model = config["summaries"]["model"]
    meetings = build_site.load_meetings(data, BUILT_AT.date(), model)["all"]
    before = next(m for m in meetings if m["date"] < BUILT_AT.date().isoformat() and not m["minutes"]
                  and m["status"] == "scheduled")
    after = next(m for m in meetings if m["decisions"]["decided"] and m["status"] == "scheduled")
    (data / "meetings" / "transcripts").mkdir(parents=True, exist_ok=True)
    store = {}
    for n, m in ((1, before), (2, after)):
        (data / "meetings" / "transcripts" / f"telvue-{n}.txt").write_text(f"{TRANSCRIPT}{n}")
        store[f"telvue-{n}"] = recording(m, n)
    recordings.save(data, store)
    summarize.run(config, FakeAnthropic(), data, limit=50, now=BUILT_AT)
    # The meeting whose minutes came is summarized from its recording no more: its summary made before they came.
    made = summarize.cached(data, store["telvue-1"]["transcript"]["sha256"], "recording")
    summarize.save_record(data, store["telvue-2"]["transcript"]["sha256"], made)
    BUILT["data"], BUILT["model"] = data, model
    import pipeline.build_site as site
    original = site.load_config
    site.load_config = lambda slug: config
    try:
        out = tmp / "site"
        build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    finally:
        site.load_config = original
    return out, before, after


def section(page: str, start: str, end: str = '<h2 id="agenda">') -> str:
    return page[page.index(start):page.index(end, page.index(start))]


def test_before_the_minutes_the_recording_is_what_was_decided(built):
    out, before, _ = built
    page = (out / "meetings" / before["slug"] / "index.html").read_text()
    decided = section(page, '<h2 id="minutes">')
    # Nothing between the date and what was decided: how it was made is at the end.
    assert '<p class="source-line">' not in page
    # How it was made, what isn't shown, and why there are no minutes: together, under "About this page", after it.
    about = page[page.index('<h2 id="about">'):]
    assert "machine transcript of the meeting's" in about and "and checked against them." in about and 'data-gap="not_posted"' in about
    assert "checked against" not in decided and page.count('class="report-link"') == 1
    # Each decision a row: its outcome and the vote count it ends with beside it, then the decision without the count.
    assert re.search(r'<span class="outcome">Approved <span class="tally">10–0</span></span>\s*'
                     r'<span class="decision-text">A \$1.5 million supplemental appropriation for the Fire Department\. '
                     # Its moment in the recording, where its page in the minutes would be: the time alone, since this
                     # platform's links can't start at a time (pipeline/moments.py).
                     r'<span class="cite"><span aria-hidden="true">at 0:42:10</span>'
                     r'<span class="visually-hidden">the vote at 0:42:10 in the recording</span></span><', decided)
    assert "Residents asked the council to keep the Flock camera pause in place." in decided
    # The recording, its length, and its machine transcript, in the line of links under the date.
    links = section(page, '<p class="doc-links">', "</p>")
    assert 'href="https://videoplayer.telvue.com/player/x/media/1"' in links and "Recording" in links
    assert '<span class="runtime">(1 h 13 min)</span>' in links
    assert ">Machine transcript</a>" in links and "telvue-1.txt" in links
    assert (out / "meetings" / "transcripts" / "telvue-1.txt").read_text() == f"{TRANSCRIPT}1"
    # Where it met comes after what it decided; with nothing to say, no heading.
    assert '<h2 id="details">' not in page and '<dl class="facts">' not in page
    es = (out / "es" / "meetings" / before["slug"] / "index.html").read_text()
    assert '<span class="cite" lang="es"><span aria-hidden="true">en 0:42:10</span>' in es
    assert "Sobre esta página" in es and "Grabación" in es[es.index('<p class="doc-links">'):] and ">Aprobado <span" in es


def test_after_the_minutes_the_recordings_summary_stays_under_them(built):
    out, _, after = built
    page = (out / "meetings" / after["slug"] / "index.html").read_text()
    decided = section(page, '<h2 id="minutes">')
    assert 'class="decision-rows"' in decided and "Summary written by AI" in page[page.index('<h2 id="about">'):]
    # The recording's summary, then what was discussed, after the minutes'; its decisions aren't repeated, the
    # minutes' being the record of the votes.
    rows, recording = decided.index('class="decision-rows"'), decided.index('<h3 id="recording">From the recording</h3>')
    assert rows < recording < decided.index('<h3 id="discussed">What was discussed</h3>')
    assert "supplemental appropriation" in decided[recording:] and 'class="decision-rows"' not in decided[recording:]
    assert "Residents asked the council to keep the Flock camera pause in place." in decided
    links = section(page, '<p class="doc-links">', "</p>")
    assert 'href="https://videoplayer.telvue.com/player/x/media/2"' in links and "Recording" in links


def test_the_decisions_page_lists_a_recordings_decisions_until_the_minutes(built):
    out, before, after = built
    page = (out / "meetings" / "past" / "index.html").read_text()
    entry = page[page.index(f'<a href="{before["url"]}#minutes">'):]
    entry = entry[:entry.index("</li>\n  \n  <li") if "</li>\n  \n  <li" in entry else len(entry)]
    assert 'href="https://videoplayer.telvue.com/player/x/media/1"' in entry and "From the recording" in entry
    assert "Checked against the recording&#39;s transcript" in entry or "Checked against the recording's transcript" in entry
    assert "supplemental appropriation for the Fire Department." in entry and '<span class="tally">10–0</span>' in entry
    rows = (out / "meetings" / "data" / "decisions.csv").read_text().splitlines()
    assert rows[0] == "meeting_date,board,kind,decision,meeting_url,minutes_url,source,recording_url,document_sha256"
    # Each names the transcript it was heard in, by the sha256 the open data export gives the recording.
    export = {m["id"]: m for m in json.loads((out / "data" / "meetings.json").read_text())["meetings"]}
    heard_in = export[before["id"]]["recording"]["transcript_sha256"]
    assert any("Fire Department" in r and r.endswith(f",recording,https://videoplayer.telvue.com/player/x/media/1,{heard_in}")
               for r in rows)
    assert all("Fire Department" not in r for r in rows if after["url"] in r)


def test_the_export_gives_a_recordings_summary_and_its_decisions(built):
    """/data/meetings.json gives each recorded meeting its recording, its transcript and the recording's summary, with
    the decisions heard in it: those decisions.csv gives for a meeting with no minutes yet."""
    out, before, after = built
    export = {m["id"]: m for m in json.loads((out / "data" / "meetings.json").read_text())["meetings"]}
    for m, n in ((before, 1), (after, 2)):
        row = export[m["id"]]
        assert row["recording_url"] == f"https://videoplayer.telvue.com/player/x/media/{n}"
        rec = row["recording"]
        assert rec["url"] == row["recording_url"] and rec["transcript_url"].endswith(f"/meetings/transcripts/telvue-{n}.txt")
        assert rec["summary"]["ai_generated"] and rec["summary"]["checked"] == "recording" and not rec["summary_withheld"]
    heard = {d["text"] for d in export[before["id"]]["recording"]["summary"]["decisions"]}
    assert any("Fire Department" in d for d in heard)
    # Each decision with its moment in the recording, as the page links it: the time alone on a platform whose links
    # can't start at one.
    fire = next(d for d in export[before["id"]]["recording"]["summary"]["decisions"] if "Fire Department" in d["text"])
    assert fire["moment"] == {"at": "0:42:10", "part": None, "url": None}
    # The recording's length, and every recording of the meeting, as its page lists them.
    for m, n in ((before, 1), (after, 2)):
        row = export[m["id"]]
        assert row["recording"]["seconds"] == 4400
        assert row["recordings"] == [{"url": f"https://videoplayer.telvue.com/player/x/media/{n}",
                                      "title": f"{m['body']} - recording {n}", "platform": "telvue", "seconds": 4400,
                                      "part": None}]
    rows = list(csv.reader((out / "meetings" / "data" / "decisions.csv").open()))[1:]
    assert {r[3] for r in rows if r[6] == "recording"} <= heard
    # Meetings with no recording have none.
    assert all(r["recording"] is None and r["recordings"] == []
               for i, r in export.items() if i not in (before["id"], after["id"]))


def test_the_feed_says_a_summary_is_from_the_recording(built):
    out, _, _ = built
    feed = (out / "feed.xml").read_text()
    assert "AI summary of the meeting" in feed and "The minutes will follow." in feed


def test_the_digest_lists_meetings_summarized_from_their_recordings():
    from datetime import date
    from zoneinfo import ZoneInfo

    from pipeline import digest
    tz = ZoneInfo("America/New_York")
    m = {"date": "2026-09-28", "minutes": [], "recording_summary": {"headline": "x"},
         "transcript_doc": {"fetched_at": "2026-09-30T06:50:00-04:00"}}
    later = {**m, "minutes": [{"fetched_at": "2026-10-01T08:00:00-04:00"}], "minutes_summary": {}}
    issues = digest.issues([m, later], "2026-09-01T00:00:00-04:00", date(2026, 10, 6), tz)
    issue = next(i for i in issues if i["sunday"] == "2026-10-04")
    # The second's minutes came the same week: it's listed with them, not here.
    assert issue["recorded"] == [m]
    assert json.dumps(issue["minutes"], default=str).count("2026-10-01") == 1


def test_a_recording_with_no_length_or_transcript_is_still_linked(config, data_dir, tmp_path):
    """A recording found but not read yet (an Internet Archive upload still being processed) has no length or
    transcript: its meeting's page links it, without a length."""
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    model = config["summaries"]["model"]
    meetings = build_site.load_meetings(data, BUILT_AT.date(), model)["all"]
    m = next(m for m in meetings if m["date"] < BUILT_AT.date().isoformat() and m["status"] == "scheduled")
    entry = recording(m, 3)
    del entry["seconds"], entry["transcript"]
    recordings.save(data, {"telvue-3": entry})
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    page = (out / "meetings" / m["slug"] / "index.html").read_text()
    links = section(page, '<p class="doc-links">', "</p>")
    assert 'href="https://videoplayer.telvue.com/player/x/media/3"' in links and "Recording" in links
    assert 'class="runtime"' not in links and "Machine transcript" not in links


def test_after_the_minutes_what_they_contradict_isnt_shown(built, monkeypatch):
    _, _, after = built
    # As if the minutes said the item the recording's first entry of what was discussed calls approved was referred.
    contradicted = [{"field": "discussion", "entry": 1, "kind": "minutes", "what": "x", "minutes": "Referred ..."}]
    monkeypatch.setattr(factcheck, "against_minutes", lambda recording, minutes: contradicted)
    meetings = build_site.load_meetings(BUILT["data"], BUILT_AT.date(), BUILT["model"])["all"]
    m = next(x for x in meetings if x["id"] == after["id"])
    raw = summarize.cached(BUILT["data"], m["transcript_doc"]["sha256"], "recording", current=False)
    assert raw["discussion"] and m["recording_summary"]["discussion"] == raw["discussion"][1:]


def test_a_town_meeting_made_from_its_recording(config, data_dir, tmp_path, monkeypatch):
    """A meeting the town's calendars don't list, made from its recording ([recording_meetings]): its page says it's
    known from the recording, and gives no place or time, which a recording doesn't."""
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    store = json.loads((data / "meetings" / "meetings.json").read_text())
    made = "recording-town-meeting-2026-09-28"
    store[made] = {"id": made, "source": "recording", "source_url": "https://www.youtube.com/watch?v=tm0928",
                   "source_name": "1623 Studios", "date": "2026-09-28", "start_time": None, "end_time": None,
                   "body": "Town Meeting", "title": "Town Meeting", "posted_title": "Gloucester Fall Town Meeting",
                   "status": "scheduled", "special": False, "listed": True, "slug": "2026-09-28-town-meeting",
                   "first_seen": "2026-09-30T06:00:00-04:00", "last_seen": "2026-09-30T06:00:00-04:00",
                   "history": [], "agendas": [], "minutes": []}
    (data / "meetings" / "meetings.json").write_text(json.dumps(store))
    recordings.save(data, {"youtube-tm0928": {
        "id": "youtube-tm0928", "platform": "youtube", "board": "Town Meeting", "date": "2026-09-28", "meeting": made,
        "title": "Gloucester Fall Town Meeting | September 28, 2026", "url": "https://www.youtube.com/watch?v=tm0928",
        "seconds": 6400, "found_at": "2026-09-29T06:00:00-04:00", "source": 0, "makes_meeting": True}})
    town = copy.deepcopy(config)
    town["recording_meetings"] = {"source_name": "1623 Studios"}
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    page = (out / "meetings" / "2026-09-28-town-meeting" / "index.html").read_text()
    about = section(page, '<h2 id="about">', "</div>")
    assert 'This meeting is known from <a href="https://www.youtube.com/watch?v=tm0928"' in about
    assert "its recording<" in about and "posted by 1623 Studios. It isn't listed on the city's calendars." in about
    assert "Not listed on the video channel" not in page and "<dt>Where</dt>" not in page
    assert "This meeting on the City of Gloucester calendar" not in page
    links = section(page, '<p class="doc-links">', "</p>")
    assert 'href="https://www.youtube.com/watch?v=tm0928"' in links
    # The export gives its recording, which its listing (the recording itself) doesn't as a video of its own.
    row = next(m for m in json.loads((out / "data" / "meetings.json").read_text())["meetings"] if m["id"] == made)
    assert row["recording_url"] == "https://www.youtube.com/watch?v=tm0928"
    assert row["recordings"] == [{"url": "https://www.youtube.com/watch?v=tm0928", "platform": "youtube", "seconds": 6400,
                                  "title": "Gloucester Fall Town Meeting | September 28, 2026", "part": None}]
    # It isn't named among who posts the town's meetings (a school board's website).
    index = (out / "meetings" / "index.html").read_text()
    assert "1623 Studios" not in index


def test_the_exports_recordings_and_length_follow_the_page():
    """A cancelled meeting lists no recordings, as its page doesn't; a recording in parts has its length only when every
    part's is known, never one part's given as the whole."""
    from pipeline import build_site
    parts = [{"url": "https://www.youtube.com/watch?v=p1", "file": "p1.txt"},
             {"url": "https://www.youtube.com/watch?v=p2", "file": "p2.txt"}]
    m = {"status": "scheduled", "recordings": [
        {"url": "https://www.youtube.com/watch?v=p1", "title": "Part 1", "platform": "youtube", "seconds": 5400, "part": 1},
        {"url": "https://www.youtube.com/watch?v=p2", "title": "Part 2", "platform": "youtube", "seconds": 3600, "part": 2}]}
    doc = {"parts": parts, "seconds": 5400}
    assert build_site.recording_seconds(m, doc) == 9000
    m["recordings"][1]["seconds"] = None
    assert build_site.recording_seconds(m, doc) is None
    assert build_site.recording_seconds(m, {"seconds": 4400}) == 4400
    assert len(build_site.export_recordings(m)) == 2
    assert build_site.export_recordings({**m, "status": "cancelled"}) == []
