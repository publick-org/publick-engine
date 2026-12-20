"""pipeline/meetings_query.py and pipeline/meetings_mcp.py, over a reader that serves made-up towns' files."""

import asyncio
import json
import re
from datetime import UTC, date, datetime

import pytest

from pipeline import meetings_query as mq


def export(name, state, abbr, meetings):
    slug = f"{name.lower()}-{abbr}"
    return {"format": "publick-meetings", "version": 1, "documentation": f"https://{slug}.publick.org/data/",
            "town": {"name": name, "state": state, "state_abbr": abbr.upper(), "site": f"https://{slug}.publick.org/"},
            "built_at": "2026-12-09T07:00:00-05:00", "license": {"name": "CC BY 4.0"}, "meetings": meetings}


def meeting(id, day, board, headline=None, decisions=(), status="scheduled", listed=True):
    minutes = None
    if headline:
        minutes = {"url": f"https://town.example/minutes/{id}.pdf", "saved_copy_url": f"https://files.example/{id}.pdf",
                   "summary": {"headline": headline, "summary": headline,
                               "decisions": [{"kind": k, "text": t} for k, t in decisions], "ai_generated": True}}
    return {"id": id, "url": f"https://x.publick.org/meetings/{day}-{board.lower().replace(' ', '-')}/",
            "board": board, "title": board, "date": day, "start_time": "19:00", "status": status, "special": False,
            "listed": listed,
            "location": {"name": "City Hall", "address": None, "description": None}, "remote_url": None,
            "correction": None, "agenda": None, "minutes": minutes}


def recorded(id, day, board, decision):
    """A meeting known from its recording, with no agenda or minutes, moved to its day from the week before."""
    m = meeting(id, day, board)
    m["recording_url"] = "https://www.youtube.com/watch?v=abc"
    m["changes"] = [{"at": "2026-11-01T05:00:00-04:00", "field": "date", "old": "2026-11-09", "new": day}]
    m["recording"] = {"url": "https://www.youtube.com/watch?v=abc", "transcript_url": "https://x.publick.org/t/abc.txt",
                      "seconds": 9000,
                      "summary": {"headline": "Town Meeting passed every article.", "summary": None,
                                  "decisions": [{"kind": "decided", "text": decision,
                                                 "moment": {"at": "1:02:03", "part": 2,
                                                            "url": "https://www.youtube.com/watch?v=def&t=3723s"}}],
                                  "ai_generated": True}}
    # Recorded in two parts.
    m["recordings"] = [
        {"url": "https://www.youtube.com/watch?v=abc", "title": "Fall Town Meeting, Part 1", "platform": "youtube",
         "seconds": 5400, "part": 1},
        {"url": "https://www.youtube.com/watch?v=def", "title": "Fall Town Meeting, Part 2", "platform": "youtube",
         "seconds": 3600, "part": 2}]
    return m


CSV_HEAD = "meeting_date,board,kind,decision,meeting_url,minutes_url,source,recording_url\n"


class FakeReader(mq.SiteReader):
    """SiteReader, with the sites' files made up here and the town list given."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.reads = []
        self.files = {
            ("gloucester-ma", mq.MEETINGS_PATH): json.dumps(export("Gloucester", "Massachusetts", "ma", [
                meeting("1", "2026-12-08", "Planning Board", "Discussed short-term rentals.",
                        [("decided", "Approved the short-term rental ordinance, 5-2.")]),
                meeting("2", "2026-12-10", "City Council"),
                meeting("3", "2026-12-12", "Licensing Board", status="cancelled"),
                meeting("5", "2026-12-11", "Harbor Plan Committee", listed=False),
                meeting("4", "2027-02-01", "City Council"),
                recorded("recording-town-meeting-2026-11-16", "2026-11-16", "Town Meeting",
                         "Approved $175,000 from the PFAS Settlement Fund for the water plant's filters."),
            ])),
            ("gloucester-ma", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-12-08,Planning Board,decided,\"Approved the short-term rental ordinance, 5-2.\",https://g/m/1/,https://town/1.pdf,minutes,\n",
            ("salem-ma", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-11-02,City Council,decided,Accepted the PFAS settlement.,https://s/m/1/,https://town/s.pdf,minutes,\n",
            ("bristol-ct", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-10-02,City Council,decided,Joined the PFAS settlement.,https://b/m/1/,,agenda,\n",
        }

    def towns(self):
        self.reads.append(("network", "/sitemap.xml"))
        return [mq.Town(s, f"https://{s}.publick.org/") for s in ("bristol-ct", "gloucester-ma", "salem-ma")]

    def sites(self):
        return [t for t in self.towns() if t.site]

    def _get(self, url, cache=None, keep_missing=False):
        slug, path = url.removeprefix("https://").split(".publick.org", 1)
        self.reads.append((slug, path))
        body = self.files.get((slug, path))
        if body is None:
            raise FileNotFoundError(url)
        if isinstance(body, Exception):
            raise body
        return body.encode()


def make(scope=mq.Scope()):
    return mq.Meetings(FakeReader(), scope, today=date(2026, 12, 9))


def test_upcoming_is_from_today_and_keeps_cancelled_marked():
    got = make().upcoming("gloucester-ma", days=7)
    assert [(m["id"], m["status"]) for m in got["meetings"]] == [("2", "scheduled"), ("5", "scheduled"), ("3", "cancelled")]
    assert [m["id"] for m in got["meetings"] if m.get("removed_from_town_listing")] == ["5"]
    assert got["town"]["name"] == "Gloucester"
    # A meeting with no agenda posted says so, rather than leaving the field out.
    assert all("agenda" in m and m["agenda"] is None for m in got["meetings"])


def test_a_past_meeting_says_whether_the_record_shows_it_was_held():
    """A "scheduled" meeting whose day has passed is "held" where its minutes or a recording are posted, and "past"
    where nothing shows it took place; an agenda alone doesn't."""
    reader = FakeReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    linked = meeting("6", "2026-12-01", "Board of Health")
    linked["minutes_url"] = "https://town.example/minutes/6.pdf"  # linked by the town, no copy saved
    agenda_only = meeting("7", "2026-12-02", "Conservation Commission")
    agenda_only["agenda"] = {"url": "https://town.example/agenda/7.pdf", "summary": None}
    matched = meeting("8", "2026-12-03", "School Committee")
    matched["recordings"] = [{"url": "https://www.youtube.com/watch?v=sc", "title": "School Committee", "seconds": 3600}]
    data["meetings"] += [linked, agenda_only, matched, meeting("9", "2026-12-04", "Zoning Board", status="postponed"),
                         meeting("10", "2026-12-05", "Library Trustees", listed=False)]
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    m = mq.Meetings(reader, today=date(2026, 12, 9))
    got = {x["id"]: x for x in m.search_meetings("gloucester-ma", date_to="2027-12-31")["meetings"]}
    assert got["1"]["status"] == "held"  # its minutes are saved and summarized
    assert got["6"]["status"] == "held"
    assert got["recording-town-meeting-2026-11-16"]["status"] == "held"  # transcribed recording
    assert got["8"]["status"] == "held"  # a recording matched to it
    assert got["7"]["status"] == "past"
    # The export's other statuses are given as they are, past or not.
    assert got["3"]["status"] == "cancelled" and got["9"]["status"] == "postponed"
    # One the town took off its listing is still marked so.
    assert got["10"]["status"] == "past" and got["10"]["removed_from_town_listing"] is True
    # Today's and later meetings are still scheduled.
    assert got["2"]["status"] == got["4"]["status"] == "scheduled"
    # get_meeting gives the same status; the export's own is read from the export.
    assert m.get_meeting("gloucester-ma", "1")["meeting"]["status"] == "held"
    assert m.get_meeting("gloucester-ma", "7")["meeting"]["status"] == "past"
    assert m.get_meeting("gloucester-ma", "2")["meeting"]["status"] == "scheduled"


def test_a_meeting_today_is_scheduled_until_its_day_ends_unless_its_record_is_posted():
    today = date(2026, 12, 9)
    assert mq._status(meeting("a", "2026-12-09", "City Council"), today) == "scheduled"
    assert mq._status(meeting("b", "2026-12-09", "City Council", "Met."), today) == "held"
    assert mq._status(meeting("c", "2026-12-08", "City Council"), today) == "past"
    # Minutes dated after today (a listing's mistake) don't make a meeting held before its day.
    assert mq._status(meeting("d", "2026-12-10", "City Council", "Met."), today) == "scheduled"
    assert mq._status(meeting("e", "2026-12-08", "City Council", "Met.", status="cancelled"), today) == "cancelled"
    # Odd data is given as it stands rather than failing.
    assert mq._status({"status": "scheduled", "date": None}, today) == "scheduled"
    assert mq._status({"status": "scheduled", "date": 20261208}, today) == "scheduled"
    assert mq._status({"date": "2026-12-08"}, today) is None


def test_held_needs_evidence_the_meeting_took_place():
    today = date(2026, 12, 9)
    # A file filed as minutes that the summary found isn't (a cancellation notice) doesn't show it was held.
    notice = meeting("n", "2026-12-08", "City Council", "Meeting cancelled.")
    notice["minutes"]["is_minutes"] = False
    notice["minutes_url"] = notice["minutes"]["url"]
    assert mq._status(notice, today) == "past"
    notice["minutes"]["is_minutes"] = True
    assert mq._status(notice, today) == "held"
    # A matched stream with no length (yet to run, or never ran) doesn't either; one with a length does.
    stream = meeting("s", "2026-12-08", "City Council")
    stream["recordings"] = [{"url": "https://www.youtube.com/watch?v=live", "title": "City Council", "seconds": None}]
    assert mq._status(stream, today) == "past"
    stream["recordings"][0]["seconds"] = 5400
    assert mq._status(stream, today) == "held"
    # A meeting the town took off its listing whose minutes are posted was held, and is still marked removed.
    removed = meeting("r", "2026-12-08", "City Council", "Met.", listed=False)
    assert mq._brief(removed, today)["status"] == "held" and mq._brief(removed, today)["removed_from_town_listing"]


def test_upcoming_gives_todays_meeting_held_once_its_record_is_posted():
    reader = FakeReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"].append(meeting("12", "2026-12-09", "Board of Assessors", "Met and adjourned."))
    data["meetings"].append(meeting("13", "2026-12-09", "Cable Advisory Committee"))
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    got = {x["id"]: x["status"] for x in mq.Meetings(reader, today=date(2026, 12, 9)).upcoming("gloucester-ma")["meetings"]}
    assert got["12"] == "held" and got["13"] == "scheduled" and got["2"] == "scheduled"


def test_past_is_by_the_towns_date_not_utc(monkeypatch):
    """At 03:00 UTC on 2026-12-10 it is still 2026-12-09 in a town at UTC-5 (its export's built_at), so a meeting that
    day is still scheduled there."""
    from datetime import datetime, timezone

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(mq, "datetime", Clock)
    reader = FakeReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"].append(meeting("11", "2026-12-09", "Finance Committee"))
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    m = mq.Meetings(reader)
    assert m.get_meeting("gloucester-ma", "11")["meeting"]["status"] == "scheduled"
    assert m.get_meeting("gloucester-ma", "1")["meeting"]["status"] == "held"
    data["built_at"] = "2026-12-09T09:00:00+00:00"  # a town at UTC: its day has ended
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    assert mq.Meetings(reader).get_meeting("gloucester-ma", "11")["meeting"]["status"] == "past"


def test_search_meetings_by_words_board_and_dates():
    m = make()
    assert [x["id"] for x in m.search_meetings("gloucester-ma", text="short-term rental")["meetings"]] == ["1"]
    assert [x["id"] for x in m.search_meetings("gloucester-ma", board="council", date_to="2027-12-31")["meetings"]] == ["4", "2"]
    assert [x["id"] for x in m.search_meetings("gloucester-ma", text="rentals")["meetings"]] == ["1"]
    assert m.search_meetings("gloucester-ma", text="ental")["count"] == 0
    assert [x["id"] for x in m.search_meetings("gloucester-ma", date_from="2027-01-01")["meetings"]] == ["4"]
    with pytest.raises(mq.QueryError):
        m.search_meetings("gloucester-ma", date_from="December")


def test_search_meetings_refuses_more_words_than_it_takes_before_reading_anything():
    m = make()
    sixteen = "short term rental " + " ".join(f"w{n}" for n in range(13))
    assert m.search_meetings("gloucester-ma", text=sixteen)["count"] == 0
    # A word given twice is looked for once.
    assert [x["id"] for x in m.search_meetings("gloucester-ma", text="rental " * 16)["meetings"]] == ["1"]
    reads = len(m.reader.reads)
    for ask, said in [(dict(text=sixteen + " more"), "text takes at most 16 words; this has 17"),
                      (dict(board="planning " * 17), "board takes at most 16 words"),
                      (dict(text="the " * 1000), "text takes at most 200 characters; this has 4,000"),
                      # OR isn't read here, so it's one of the words.
                      (dict(text=" OR ".join("abcdefghi")), "this has 17")]:
        with pytest.raises(mq.QueryError, match=said):
            m.search_meetings("gloucester-ma", **ask)
    assert len(m.reader.reads) == reads


def test_search_decisions_refuses_more_words_than_it_takes():
    m = make()
    eight = " OR ".join(f"pfas w{n}" for n in range(8))
    assert [d["town"] for d in m.search_decisions(eight)["decisions"]] == []
    with pytest.raises(mq.QueryError, match="at most 16 words, its alternatives' \\(OR\\) together; this has 17"):
        m.search_decisions(eight + " more")
    with pytest.raises(mq.QueryError, match="at most 200 characters"):
        m.search_decisions("pfas " * 41)


def test_search_meetings_without_date_to_leaves_out_later_meetings_with_nothing_posted():
    reader = FakeReader()
    later_agenda = meeting("6", "2026-12-14", "City Council")
    later_agenda["agenda"] = {"url": "https://town.example/agenda/6.pdf", "saved_copy_url": None,
                              "summary": {"headline": "Vote on the harbor plan.", "summary": None, "items": []}}
    later_linked = meeting("7", "2026-12-21", "City Council")
    later_linked["agenda_url"] = "https://town.example/agenda/7.pdf"
    past = meeting("8", "2026-11-10", "City Council", "Neighbors asked the council to stop blasting.")
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"] += [later_agenda, later_linked, past]
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    m = mq.Meetings(reader, today=date(2026, 12, 9))

    # Meetings 2 (Dec 10) and 4 (Feb 1) are after today with nothing posted; 6 and 7 have an agenda, saved or linked.
    got = m.search_meetings("gloucester-ma", board="City Council", date_from="2026-10-01")
    assert [x["id"] for x in got["meetings"]] == ["7", "6", "8"]
    assert got["count"] == 3
    assert got["later_scheduled"]["count"] == 2 and "upcoming_meetings" in got["later_scheduled"]["note"]
    # Today's meetings and earlier ones stay, posted or not.
    assert [x["id"] for x in m.search_meetings("gloucester-ma", board="Licensing")["meetings"]] == []
    assert [x["id"] for x in mq.Meetings(reader, today=date(2026, 12, 12)).search_meetings(
        "gloucester-ma", board="Licensing")["meetings"]] == ["3"]
    # An end date gives every meeting in range, and so do dates that start after today.
    got = m.search_meetings("gloucester-ma", board="City Council", date_from="2026-10-01", date_to="2027-03-01")
    assert [x["id"] for x in got["meetings"]] == ["4", "7", "6", "2", "8"] and "later_scheduled" not in got
    assert [x["id"] for x in m.search_meetings("gloucester-ma", board="City Council",
                                               date_from="2026-12-10")["meetings"]] == ["4", "7", "6", "2"]
    assert [x["id"] for x in m.search_meetings("gloucester-ma", board="City Council",
                                               date_from="2026-12-09")["meetings"]] == ["4", "7", "6", "2"]
    # A search by words keeps a later meeting whose agenda matches.
    assert [x["id"] for x in m.search_meetings("gloucester-ma", text="harbor plan")["meetings"]] == ["6"]
    # Nothing left out: no later_scheduled.
    assert "later_scheduled" not in m.search_meetings("gloucester-ma", text="blasting")


def test_a_search_by_words_names_the_fields_they_were_found_in():
    m = make()
    got = m.search_meetings("gloucester-ma", text="short-term rental ordinance")["meetings"]
    # Only a decision holds every word.
    assert got[0]["matched"] == ["minutes.decisions"]
    # No one field holds both words: the fields that hold either.
    got = m.search_meetings("gloucester-ma", text="discussed ordinance")["meetings"]
    assert got[0]["matched"] == ["minutes.headline", "minutes.summary", "minutes.decisions"]
    assert m.search_meetings("gloucester-ma", text="planning")["meetings"][0]["matched"] == ["board", "title"]
    assert m.search_meetings("gloucester-ma", text="PFAS")["meetings"][0]["matched"] == ["recording.decisions"]
    # Without words, nothing was matched.
    assert all("matched" not in x for x in m.search_meetings("gloucester-ma", board="planning")["meetings"])


def test_get_meeting_by_id_or_address_labels_the_summary():
    m = make()
    got = m.get_meeting("gloucester-ma", "1")["meeting"]
    assert got["minutes"]["summary"]["note"] == mq.SUMMARY_NOTE
    assert m.get_meeting("gloucester-ma", got["url"])["meeting"]["id"] == "1"
    with pytest.raises(mq.QueryError):
        m.get_meeting("gloucester-ma", "nope")


def test_a_failed_fact_check_says_what_was_left_out():
    """A summary whose fact check failed says what that means, as the site's /data/ page does: what failed is left out."""
    reader = FakeReader()
    m1 = meeting("1", "2026-12-08", "Planning Board", "Discussed short-term rentals.",
                 [("decided", "Approved the short-term rental ordinance, 5-2.")])
    m1["minutes"]["summary"].update(fact_check="failed", not_shown=1, checked="pdf")
    m7 = meeting("7", "2026-11-24", "City Council", "Approved the minutes.")
    m7["minutes"]["summary"].update(fact_check="ok", not_shown=0, checked="pdf")
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(export("Gloucester", "Massachusetts", "ma", [m1, m7]))
    m = mq.Meetings(reader, mq.Scope(), today=date(2026, 12, 9))
    assert m.get_meeting("gloucester-ma", "1")["meeting"]["minutes"]["summary"]["note"] == mq.SUMMARY_NOTE + " " + mq.FAILED_NOTE
    assert m.get_meeting("gloucester-ma", "7")["meeting"]["minutes"]["summary"]["note"] == mq.SUMMARY_NOTE


def test_a_meeting_known_from_its_recording_has_its_decisions_and_its_move():
    """A meeting with no agenda or minutes, whose decisions were heard in its recording, is found by them, and gives its
    recording and the day it was first listed for."""
    m = make()
    found = m.search_meetings("gloucester-ma", text="PFAS settlement")["meetings"]
    assert [x["id"] for x in found] == ["recording-town-meeting-2026-11-16"]
    assert found[0]["recording"] == {"record": "https://www.youtube.com/watch?v=abc",
                                     "saved_copy": "https://x.publick.org/t/abc.txt",
                                     "headline": "Town Meeting passed every article."}
    assert found[0]["moved_from"] == "2026-11-09"
    got = m.get_meeting("gloucester-ma", "recording-town-meeting-2026-11-16")["meeting"]
    assert got["recording"]["summary"]["note"] == mq.RECORDING_NOTE
    assert got["recording"]["summary"]["decisions"][0]["text"].startswith("Approved $175,000")
    assert got["moved_from"] == "2026-11-09"
    # A meeting that hasn't moved says nothing of it.
    assert "moved_from" not in m.get_meeting("gloucester-ma", "1")["meeting"]


def test_a_recorded_meetings_recordings_and_the_moments_of_its_decisions():
    """get_meeting gives every recording of a meeting, the transcribed one's length, and each decision heard in it with
    its moment; a list gives each recording briefly."""
    m = make()
    got = m.get_meeting("gloucester-ma", "recording-town-meeting-2026-11-16")["meeting"]
    assert [(r["part"], r["seconds"]) for r in got["recordings"]] == [(1, 5400), (2, 3600)]
    assert got["recording"]["seconds"] == 9000
    assert got["recording"]["summary"]["decisions"][0]["moment"] == {
        "at": "1:02:03", "part": 2, "url": "https://www.youtube.com/watch?v=def&t=3723s"}
    found = m.search_meetings("gloucester-ma", text="PFAS settlement")["meetings"]
    assert [x["id"] for x in found] == ["recording-town-meeting-2026-11-16"]
    # Recordings' titles aren't searched: they often name the town and the day, which every recorded meeting would match.
    assert m.search_meetings("gloucester-ma", text="fall town meeting part")["meetings"] == []
    assert found[0]["recordings"] == [
        {"url": "https://www.youtube.com/watch?v=abc", "title": "Fall Town Meeting, Part 1", "seconds": 5400, "part": 1},
        {"url": "https://www.youtube.com/watch?v=def", "title": "Fall Town Meeting, Part 2", "seconds": 3600, "part": 2}]
    # A meeting with no recordings lists none.
    assert "recordings" not in m.search_meetings("gloucester-ma", board="planning")["meetings"][0]


def test_a_recording_known_only_by_its_address_is_still_given():
    """An export written before a meeting's recording was in it gives only recording_url: a list still links it."""
    reader = FakeReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    old = data["meetings"][0]
    old["recording_url"] = "https://www.youtube.com/watch?v=old"
    old.pop("recording", None)
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    cancelled = data["meetings"][2]
    assert cancelled["status"] == "cancelled"
    cancelled["recording_url"] = "https://www.youtube.com/watch?v=never"
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    got = {x["id"]: x for x in mq.Meetings(reader, today=date(2026, 12, 9)).search_meetings(
        "gloucester-ma", date_to="2027-12-31")["meetings"]}
    assert got[old["id"]]["recording"] == {"record": "https://www.youtube.com/watch?v=old"}
    # A cancelled meeting shows no recording, as its page doesn't.
    assert got[cancelled["id"]]["recording"] is None


def test_search_decisions_across_a_state_reads_only_its_towns():
    m = make()
    got = m.search_decisions("pfas", state="ma")
    assert [d["town"] for d in got["decisions"]] == ["salem-ma"]
    assert all(slug.endswith("-ma") for slug, _ in m.reader.reads if slug != "network")
    assert [d["town"] for d in m.search_decisions("PFAS settlement")["decisions"]] == ["salem-ma", "bristol-ct"]
    with pytest.raises(mq.QueryError):
        m.search_decisions("  ")


def test_search_decisions_across_towns_counts_the_archive_only_towns_it_left_out():
    class WithArchiveOnly(FakeReader):
        def towns(self):
            return super().towns() + [mq.Town("lynn-ma", ""), mq.Town("hartford-ct", "")]

    m = mq.Meetings(WithArchiveOnly(), today=date(2026, 12, 9))
    got = m.search_decisions("pfas", state="ma")
    assert got["towns_searched"] == 2
    assert got["no_decisions"] == {"towns": 1, "why": mq.NO_DECISIONS_NOTE}
    assert "search_documents" in got["no_decisions"]["why"]
    assert m.search_decisions("pfas")["no_decisions"]["towns"] == 2
    assert not any(slug in ("lynn-ma", "hartford-ct") for slug, _ in m.reader.reads)
    # A server for one state counts only that state's.
    scoped = mq.Meetings(WithArchiveOnly(), mq.Scope(state="ma"), today=date(2026, 12, 9))
    assert scoped.search_decisions("pfas")["no_decisions"]["towns"] == 1
    # A state or a town with no archive-only towns has no such count.
    assert "no_decisions" not in make().search_decisions("pfas", state="ma")
    assert "no_decisions" not in m.search_decisions("rental", town="gloucester-ma")


def test_search_decisions_takes_or_in_capitals_between_alternatives():
    m = make()
    assert m.search_decisions("PFAS accepted joined")["count"] == 0
    got = m.search_decisions("PFAS accepted OR PFAS joined")["decisions"]
    assert [d["town"] for d in got] == ["salem-ma", "bristol-ct"]
    assert m.search_decisions("pfas or joined")["count"] == 0  # or in lowercase is a word
    with pytest.raises(mq.QueryError):
        m.search_decisions(" OR ")
    with pytest.raises(mq.QueryError, match="at most 8"):
        m.search_decisions(" OR ".join(f"w{n}x" for n in range(9)))


def test_search_decisions_refuses_too_many_towns_for_one_reading_files():
    m = mq.Meetings(FakeReader(max_towns=2), today=date(2026, 12, 9))
    with pytest.raises(mq.QueryError, match="name a town"):
        m.search_decisions("pfas")
    assert m.search_decisions("pfas", state="ma")["count"] == 1


def test_an_unknown_state_or_kind_is_an_error_naming_the_accepted_values():
    m = make()
    for ask in (lambda: m.search_decisions("pfas", state="zz"), lambda: m.list_towns("zz")):
        with pytest.raises(mq.QueryError, match="No towns in ZZ. The states covered are CT, MA"):
            ask()
    with pytest.raises(mq.QueryError, match="decided, recommended or procedural, not 'nonsense'"):
        m.search_decisions("pfas", kind="nonsense")
    assert m.search_decisions("pfas", kind="Decided", state="MA")["count"] == 1
    # A town's server checks a state against its town, without reading the town list.
    town = make(mq.Scope(town="gloucester-ma"))
    with pytest.raises(mq.QueryError, match="only about"):
        town.search_decisions("rental", town="bristol-ct", state="ma")
    with pytest.raises(mq.QueryError, match="isn't in ZZ"):
        town.search_decisions("rental", state="zz")
    with pytest.raises(mq.QueryError, match="two-letter code"):
        town.search_decisions("rental", state="Massachusetts")
    assert ("network", "/sitemap.xml") not in town.reader.reads
    # A blank town is no town: the state's towns are searched.
    assert m.search_decisions("pfas", town="  ", state="ma")["count"] == 1


def test_a_date_from_after_date_to_is_an_error():
    m = make()
    for ask in (lambda: m.search_meetings("gloucester-ma", date_from="2026-12-31", date_to="2026-01-01"),
                lambda: m.search_decisions("pfas", date_from="2026-12-31", date_to="2026-01-01")):
        with pytest.raises(mq.QueryError, match="after date_to"):
            ask()
    # The same day for both is one day.
    assert m.search_meetings("gloucester-ma", date_from="2026-12-08", date_to="2026-12-08")["count"] == 1


def test_a_town_that_cant_be_read_is_left_out_and_named():
    m = make()
    m.reader.files[("bristol-ct", mq.DECISIONS_PATH)] = mq.ReadError("down")
    got = m.search_decisions("pfas")
    assert [d["town"] for d in got["decisions"]] == ["salem-ma"]
    assert got["not_searched"]["towns"] == ["bristol-ct"] and got["towns_searched"] == 2


def test_meetings_data_that_isnt_the_export_is_a_clear_error():
    m = make()
    for body in ("<html>", "[]", json.dumps({"format": "other", "version": 1})):
        m.reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = body
        with pytest.raises(mq.QueryError):
            m.upcoming("gloucester-ma")


def test_a_town_and_another_state_is_refused():
    with pytest.raises(mq.QueryError, match="isn't in CT"):
        make().search_decisions("pfas", town="salem-ma", state="ct")


def test_list_towns_by_the_page():
    m = make()
    first = m.list_towns(limit=2)
    assert first["total"] == 3 and first["next_offset"] == 2 and len(first["towns"]) == 2
    assert m.list_towns(offset=2, limit=2)["next_offset"] is None
    assert [t["town"] for t in m.list_towns("ct")["towns"]] == ["bristol-ct"]


def test_a_town_scope_answers_only_about_that_town():
    m = make(mq.Scope(town="gloucester-ma"))
    assert [t["town"] for t in m.list_towns()["towns"]] == ["gloucester-ma"]
    assert m.upcoming(None)["town"]["name"] == "Gloucester"
    assert [d["town"] for d in m.search_decisions("rental")["decisions"]] == ["gloucester-ma"]
    assert [d["town"] for d in m.search_decisions("rental", state="ma")["decisions"]] == ["gloucester-ma"]
    assert ("network", "/sitemap.xml") not in m.reader.reads
    for ask in (lambda: m.upcoming("salem-ma"), lambda: m.towns("ct"), lambda: m.list_towns("ct"),
                lambda: m.search_decisions("x", town="salem-ma")):
        with pytest.raises(mq.QueryError, match="only about"):
            ask()


def test_a_state_scope_answers_only_about_its_towns():
    m = make(mq.Scope(state="ma"))
    assert [t.slug for t in m.towns()] == ["gloucester-ma", "salem-ma"]
    assert [d["town"] for d in m.search_decisions("pfas")["decisions"]] == ["salem-ma"]
    with pytest.raises(mq.QueryError, match="only about"):
        m.towns("ct")


def test_unknown_town_and_unpublished_data():
    m = make()
    with pytest.raises(mq.QueryError, match="No town"):
        m.upcoming("nowhere-ma")
    with pytest.raises(mq.QueryError, match="doesn't publish"):
        m.upcoming("salem-ma")


def test_today_is_the_towns_own_date():
    m = mq.Meetings(FakeReader())
    assert m.today({"built_at": "2026-12-09T07:00:00-05:00"}) is not None
    assert m.today({}) is not None


def test_a_scope_must_name_something():
    # A name with a trailing newline is no name ($ alone would match before it).
    for scope in (dict(town=""), dict(state=""), dict(town="Gloucester"), dict(state="mass"),
                  dict(town="gloucester-ma", state="ct"), dict(town="gloucester-ma\n"), dict(state="ma\n")):
        with pytest.raises(mq.QueryError):
            mq.Scope(**scope)


def test_town_from_sitemap_addresses():
    assert mq.town_from_site("https://bristol-ct.publick.org/sitemap.xml", "publick.org").slug == "bristol-ct"
    assert mq.town_from_site("https://publick.org/sitemap-home.xml", "publick.org") is None
    assert mq.town_from_site("https://evil.org/x", "publick.org") is None
    assert mq.town_from_site("https://x.publick.org.evil.org/", "publick.org") is None


def test_site_reader_lists_towns_from_the_sitemap_index_and_caches():
    class Response:
        def __init__(self, body, status=200):
            self.content, self.status_code = body, status

    class Session:
        headers = {}
        calls = []

        def get(self, url, timeout):
            self.calls.append(url)
            return Response(b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <sitemap><loc>https://publick.org/sitemap-home.xml</loc></sitemap>
              <sitemap><loc>https://salem-ma.publick.org/sitemap.xml</loc></sitemap>
              <sitemap><loc>https://bristol-ct.publick.org/sitemap.xml</loc></sitemap></sitemapindex>""")

    session = Session()
    reader = mq.SiteReader(session=session)
    assert [t.slug for t in reader.towns()] == ["bristol-ct", "salem-ma"]
    reader.towns()
    assert session.calls == ["https://publick.org/sitemap.xml"]


def test_site_reader_turns_a_failed_read_into_a_clear_error():
    import requests

    class Session:
        headers = {}

        def __init__(self, answer):
            self.answer = answer

        def get(self, url, timeout):
            if isinstance(self.answer, Exception):
                raise self.answer
            return type("Response", (), {"status_code": self.answer, "content": b""})()

    for answer in (requests.ConnectionError("no"), 503):
        with pytest.raises(mq.ReadError, match="Try again"):
            mq.SiteReader(session=Session(answer)).towns()
    with pytest.raises(FileNotFoundError):
        mq.SiteReader(session=Session(404)).read(mq.Town("salem-ma", "https://salem-ma.publick.org/"), "/x")


def test_server_tools_are_read_only_and_scoped():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), mq.Scope(state="ma"))) as client:
            # The instructions name the scope, and say the record is all these tools hold, without sending the
            # client to other tools.
            assert client.instructions.startswith("Answers about the public meetings of the towns Publick covers in MA,")
            assert "not every town in that state:" in client.instructions and "list_towns says whether" in client.instructions
            assert "official record only" in client.instructions and "nothing more on it" in client.instructions
            assert not re.search(r"\b(web|news)\b", client.instructions, re.IGNORECASE)
            assert "For what was decided" in client.instructions and "search_decisions" in client.instructions
            tools = (await client.list_tools()).tools
            assert {t.name for t in tools} == {"list_towns", "upcoming_meetings", "search_meetings",
                                               "get_meeting", "search_decisions", "search_documents",
                                               "get_document_text", "archive_coverage", "list_changes"}
            assert all(t.title and t.annotations.title == t.title and t.annotations.read_only_hint
                       and t.annotations.destructive_hint is False for t in tools)
            assert all(len(t.name) <= 64 for t in tools)
            listed = await client.call_tool("list_towns", {})
            assert [t["town"] for t in listed.structured_content["towns"]] == ["gloucester-ma", "salem-ma"]
            found = await client.call_tool("search_decisions", {"text": "pfas"})
            assert [d["town"] for d in found.structured_content["decisions"]] == ["salem-ma"]
            refused = await client.call_tool("upcoming_meetings", {"town": "bristol-ct"})
            assert refused.is_error and "only about" in refused.content[0].text

    asyncio.run(run())


def test_server_names_its_states_from_the_town_list():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    class Unreadable(FakeReader):
        def towns(self):
            raise mq.ReadError("The network's sitemap index can't be read. Try again.")

    class Missing(FakeReader):
        def towns(self):
            raise FileNotFoundError("https://publick.org/sitemap.xml")

    class Many(FakeReader):
        def towns(self):
            return [mq.Town(f"t-{a}{b}", f"https://t-{a}{b}.publick.org/") for a in "abcde" for b in "abcde"]

    async def opening(reader, scope):
        async with Client(build_server(reader, scope)) as client:
            # The coverage is said before the first 512 characters run out, where a client may cut them.
            head = client.instructions[:512]
            assert not re.search(r"\b(web|news)\b", client.instructions, re.IGNORECASE)
            return head

    async def run():
        head = await opening(FakeReader(), mq.Scope())
        assert head.startswith("Answers about the public meetings of the towns Publick covers in CT and MA,")
        assert "not every town in those states" in head and "list_towns says whether a town is covered" in head
        # The list unreadable or missing, the server still starts, with its scope alone, naming no states.
        for reader in (Unreadable(), Missing()):
            head = await opening(reader, mq.Scope())
            assert head.startswith("Answers about the public meetings of the towns Publick covers (every town "
                                   "Publick covers),")
            assert "It covers those towns only: list_towns" in head
        head = await opening(Missing(), mq.Scope(state="ma"))
        assert "not every town in that state:" in head
        # Past MAX_STATES_NAMED states, how many, not each.
        head = await opening(Many(), mq.Scope())
        assert head.startswith("Answers about the public meetings of the towns Publick covers in 25 states,")
        head = await opening(FakeReader(), mq.Scope(town="salem-ma"))
        assert head.startswith("Answers about the public meetings of the town salem-ma,")
        assert "list_towns says whether" not in head

    asyncio.run(run())


@pytest.mark.parametrize("scope", [mq.Scope(), mq.Scope(state="ma"), mq.Scope(town="salem-ma")])
def test_server_describes_every_argument_and_gives_its_icons(scope):
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), scope)) as client:
            assert client.server_info.website_url == mq.NETWORK
            assert [i.src for i in client.server_info.icons] == [mq.NETWORK + "/favicon.svg",
                                                                  mq.NETWORK + "/apple-touch-icon.png"]
            tools = {t.name: t for t in (await client.list_tools()).tools}
            for tool in tools.values():
                for name, arg in tool.input_schema["properties"].items():
                    assert arg.get("description"), f"{tool.name}'s {name} has no description"
            # The arguments a tool can't do without are still required, and only those.
            assert {n: t.input_schema.get("required", []) for n, t in tools.items()
                    if t.input_schema.get("required")} == {"get_meeting": ["meeting"], "search_decisions": ["text"],
                                                           "get_document_text": ["document"],
                                                           "list_changes": ["since"]}
            town = tools["upcoming_meetings"].input_schema["properties"]["town"]["description"]
            assert ("Always salem-ma" in town) == (scope.town == "salem-ma")

    asyncio.run(run())


def test_site_reader_parses_the_town_list_once_while_its_file_is_kept():
    class Session:
        headers = {}

        def __init__(self):
            self.gets = 0

        def get(self, url, timeout):
            self.gets += 1
            return type("R", (), {"status_code": 200, "content":
                b"<sitemapindex><sitemap><loc>https://salem-ma.publick.org/sitemap.xml</loc></sitemap></sitemapindex>"})()

    reader = mq.SiteReader(session=Session())
    calls = []
    real = mq.ET.fromstring
    mq.ET.fromstring = lambda body: calls.append(1) or real(body)
    try:
        first, second = reader.towns(), reader.towns()
    finally:
        mq.ET.fromstring = real
    assert first == second == [mq.Town("salem-ma", "https://salem-ma.publick.org/")]
    assert len(calls) == 1 and reader.session.gets == 1
    first.clear()
    assert reader.towns() != []


def test_minutes_linked_with_no_copy_saved_are_given_as_posted():
    """Minutes the city links where no copy can be saved (a records portal that answers a download with a browser
    check) are the meeting's, labeled as having no saved copy and no summary, rather than null, which says none are
    posted. A saved document is given as it was, and a meeting with neither, or an export from before the links were
    in it, as null."""
    reader = FakeReader()
    linked = meeting("6", "2026-12-01", "Select Board")
    linked["minutes_url"] = "https://portal.example/Portal/DocView.aspx?id=369129&repo=r-1"
    linked["agenda_url"] = "https://town.example/agendas/6.pdf"
    saved = meeting("7", "2026-12-02", "Planning Board", "Discussed short-term rentals.")
    saved["minutes_url"] = "https://town.example/other-link/7"
    neither = meeting("8", "2026-12-03", "Board of Health")
    neither.update(agenda_url=None, minutes_url=None)
    older = meeting("9", "2026-12-04", "Library Trustees")
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(export("Gloucester", "Massachusetts", "ma",
                                                                          [linked, saved, neither, older]))
    m = mq.Meetings(reader, mq.Scope(), today=date(2026, 12, 9))
    got = {x["id"]: x for x in m.search_meetings("gloucester-ma")["meetings"]}
    assert got["6"]["minutes"] == {"record": linked["minutes_url"], "saved_copy": None, "headline": None,
                                   "note": mq.LINKED_NOTE}
    assert got["6"]["agenda"]["record"] == linked["agenda_url"] and got["6"]["agenda"]["saved_copy"] is None
    assert got["7"]["minutes"] == {"record": "https://town.example/minutes/7.pdf", "saved_copy": "https://files.example/7.pdf",
                                   "headline": "Discussed short-term rentals."}
    assert got["8"]["agenda"] is None and got["8"]["minutes"] is None
    assert got["9"]["agenda"] is None and got["9"]["minutes"] is None
    whole = m.get_meeting("gloucester-ma", "6")["meeting"]
    assert whole["minutes"] == {"url": linked["minutes_url"], "saved_copy_url": None, "summary": None,
                                "note": mq.LINKED_NOTE}
    assert m.get_meeting("gloucester-ma", "8")["meeting"]["minutes"] is None
    assert m.get_meeting("gloucester-ma", "7")["meeting"]["minutes"]["summary"]["note"] == mq.SUMMARY_NOTE


def test_a_decision_names_its_documents_id_where_decisions_csv_gives_it():
    reader = FakeReader()
    reader.files[("gloucester-ma", mq.DECISIONS_PATH)] = CSV_HEAD.rstrip("\n") + ",document_sha256\n" \
        + "2026-12-08,Planning Board,decided,Approved the plan.,https://g/m/1/,https://town/1.pdf,minutes,," + "a" * 64 + "\n"
    found = mq.Meetings(reader, mq.Scope(town="gloucester-ma")).search_decisions("plan")
    assert found["decisions"][0]["document"] == "a" * 64
    # One from before the column has none.
    assert make().search_decisions("rental", town="gloucester-ma")["decisions"][0]["document"] is None


def test_a_recording_in_parts_has_no_one_document():
    m = recorded("r", "2026-11-16", "Town Meeting", "Approved the budget.")
    m["recording"].update(sha256="b" * 64, transcript_sha256="c" * 64)
    # The transcript file's own sha256, as the archive lists it, not the summary's.
    day = date(2026, 12, 9)
    assert mq._brief(m, day)["recording"]["document"] == "c" * 64 and mq._whole(m, day)["recording"]["document"] == "c" * 64
    del m["recording"]["transcript_sha256"]  # in parts, or an export from before it
    assert "document" not in mq._brief(m, day)["recording"] and "document" not in mq._whole(m, day)["recording"]


@pytest.mark.parametrize("scope", [mq.Scope(), mq.Scope(state="ma"), mq.Scope(town="salem-ma")])
def test_server_offers_the_staff_memo_prompt(scope):
    pytest.importorskip("mcp")
    from mcp import Client
    from mcp.shared.exceptions import MCPError

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), scope)) as client:
            assert client.server_capabilities.prompts is not None
            prompts = {p.name: p for p in (await client.list_prompts()).prompts}
            assert set(prompts) == {"staff_memo", "board_prep", "follow_matter"}
            prompt = prompts["staff_memo"]
            assert prompt.description
            args = {a.name: a for a in prompt.arguments}
            # A server for one town writes for its own town, which may be left out; every other needs the town.
            assert set(args) == {"town", "matter", "web"} and all(a.description for a in args.values())
            assert args["town"].required == (scope.town is None) and args["matter"].required
            assert not args["web"].required

            matter = "Order {CC#2026-025} amending Sec. 2.3.8 to prohibit data centers"
            sent = {"matter": matter} if scope.town else {"town": "Gloucester, MA", "matter": matter}
            [message] = (await client.get_prompt("staff_memo", sent)).messages
            text = message.content.text
            assert message.role == "user"
            # The reader's words as they are, braces and all.
            assert matter in text and ("salem-ma" if scope.town else "Gloucester, MA") in text
            # The method: the banner, the search before a silence claim, the board's options, citations.
            assert "Written by an AI model from the towns' public records" in text
            assert "a search of Publick found no" in text
            assert "**Issues for the board:**" in text and "**Next steps:**" in text
            assert "a link to the town's document" in text and "Dec. 8" in text
            # Other towns by statewide search, unless the server answers about one town only.
            assert ("state, no town" in text) == (scope.town is None)
            assert (f"{mq.NETWORK}/mcp" in text) == (scope.town is not None)
            assert "{" + "other_towns}" not in text and "{" + "silence_where}" not in text
            assert "{" + "other_towns_section}" not in text
            assert "{" not in text.replace(matter, "")
            # Other towns: each that took a step kept, with its outcome, on a server that can search them; a town's
            # own server says it can't, and asks for none of it.
            statewide = scope.town is None
            assert ("keep every town that took a step" in text) == statewide
            assert ("the figure it started at" in text) == statewide
            assert ("first a count of the towns" in text) == statewide
            assert ("outcomes in other towns" in text) == statewide
            assert ("can't search other towns' records, and that Publick's server" in text) == (not statewide)

            # The instructions carry a short recipe, for clients that don't show prompts.
            recipe = client.instructions.split("staff_memo prompt", 1)[1]
            assert "a search of Publick found no" in recipe and "issues for the board" in recipe
            assert ("refused as too large" in recipe) == (scope.town is None)

            # A statewide search refused as too large is said, not taken for silence.
            assert ("refused as too large" in text) == (scope.town is None)

            # The record only, unless the reader asks for the web too.
            assert "Use only the Publick meetings tools" in text and "web search" not in text
            [message] = (await client.get_prompt("staff_memo", {**sent, "web": "Yes"})).messages
            web = message.content.text
            assert "Use only the Publick meetings tools" not in web
            assert "your own web search tool" in web and "public records in Publick and web sources" in web
            assert "a search of Publick and the web found no" in web and "[Providence Journal, Dec. 9](link)" in web
            assert "{" not in web.replace(matter, "")

            # Refused with the reason, as invalid params.
            town = {} if scope.town else {"town": "salem-ma"}
            bad = [({**town, "matter": "x" * 2001}, "up to 2000 characters"), ({**town, "matter": "  "}, "matter:"),
                   ({**town, "matter": matter, "web": "maybe"}, "web: yes")]
            if not scope.town:
                bad += [({"town": "x" * 62 + "-ma", "matter": matter}, "town:"),
                        ({"town": "salem", "matter": matter}, "town:"), ({"town": "  ", "matter": matter}, "town:")]
            if scope.town:
                bad += [({"town": "gloucester-ma", "matter": matter}, "salem-ma only")]
                await client.get_prompt("staff_memo", {"town": "Salem-MA", "matter": matter})
            if scope.state:
                bad += [({"town": "Hartford, CT", "matter": matter}, "MA's towns only"),
                        ({"town": "bristol-ct", "matter": matter}, "MA's towns only")]
            for sent, why in bad:
                with pytest.raises(MCPError) as refused:
                    await client.get_prompt("staff_memo", sent)
                assert refused.value.error.code == -32602 and why in refused.value.error.message, sent
            if not scope.town:
                for name in ("salem-ma", "SALEM-MA", "Manchester-by-the-Sea, MA", "Gloucester,ma", "St. Johnsbury, VT"
                             if not scope.state else "Martha\u2019s Vineyard, MA"):
                    await client.get_prompt("staff_memo", {"town": name, "matter": matter})

    asyncio.run(run())


@pytest.mark.parametrize("web", [None, "", "no", "No", " off ", "false", "0"])
def test_staff_memo_uses_the_record_only_unless_asked(web):
    from pipeline import meetings_mcp as mm

    text = mm.staff_memo_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Data center ban", web)
    assert mm.TOOLS_ONLY in text and mm.WEB_SOURCES not in text and mm.WEB_CITE not in text
    assert "web search" not in text and "{" not in text and "\n\n\n" not in text


@pytest.mark.parametrize("web", ["yes", "YES", "y", "true", "on", "1"])
def test_staff_memo_adds_web_sources_when_asked(web):
    from pipeline import meetings_mcp as mm

    text = mm.staff_memo_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Data center ban", web)
    assert mm.TOOLS_ONLY not in text
    assert all(rule in text for rule in (mm.WEB_SOURCES, mm.WEB_SILENCE, mm.WEB_CITE, mm.STATUS_RULE, mm.CITE_RULE))
    assert "{" not in text and "\n\n\n" not in text
    assert "point: \"a search of Publick and the web found no …\"" in text
    # The banner still names the towns' documents as the record.
    assert "The towns' own documents are the record" in text


@pytest.mark.parametrize("scope", [mq.Scope(), mq.Scope(state="ma"), mq.Scope(town="salem-ma")])
def test_server_offers_the_board_prep_prompt(scope):
    pytest.importorskip("mcp")
    from mcp import Client
    from mcp.shared.exceptions import MCPError

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), scope)) as client:
            prompt = {p.name: p for p in (await client.list_prompts()).prompts}["board_prep"]
            assert prompt.description and prompt.title
            args = {a.name: a for a in prompt.arguments}
            # A server for one town writes for its own town, which may be left out; every other needs the town. The
            # meeting is the board's next with an agenda, if left out.
            assert set(args) == {"town", "board", "meeting", "web"} and all(a.description for a in args.values())
            assert args["town"].required == (scope.town is None) and args["board"].required
            assert not args["meeting"].required and not args["web"].required
            statewide = scope.town is None
            assert ("other towns' boards decided" in prompt.description) == statewide

            board = "Conservation  {Commission}"
            town = {} if scope.town else {"town": "Gloucester, MA"}
            [message] = (await client.get_prompt("board_prep", {**town, "board": board})).messages
            text = message.content.text
            assert message.role == "user"
            # The reader's words as they are, braces and all, with their spaces made single.
            assert "Board: Conservation {Commission}\n" in text
            assert ("salem-ma" if scope.town else "Gloucester, MA") in text
            # No meeting named: the next with an agenda, from upcoming_meetings.
            assert "Meeting: the board's next meeting with an agenda posted\n" in text
            assert "upcoming_meetings for the town, with days=90" in text and "Find the meeting named" not in text
            # The method: the banner, the agenda read to the end, each item's history, the search before a silence
            # claim, questions, citations.
            assert "check them before relying on this briefing" in text
            assert "read its agenda to the" in text and "kind packet" in text
            assert "with no date limit" in text and "a search of Publick found no" in text
            assert "questions a member could ask" in text and "Also on the agenda" in text
            assert "a link to the town's document" in text and "Dec. 8" in text
            # Other towns for a rule or a policy, by statewide search, unless the server answers about one town only;
            # a silence claim about the town is searched in the town.
            assert ("state, no town" in text) == statewide
            assert ("refused as too large" in text) == statewide
            assert ("what up to three other towns' boards decided" in text) == statewide
            assert (f"{mq.NETWORK}/mcp" in text) == (not statewide)
            assert "search_documents for the town with the point's key words" in text
            assert "{" not in text.replace("{Commission}", "")
            # The record only, unless the reader asks for the web too.
            assert "Use only the Publick meetings tools" in text and "web search" not in text
            [message] = (await client.get_prompt("board_prep", {**town, "board": board, "web": "yes"})).messages
            web = message.content.text
            assert "Use only the Publick meetings tools" not in web and "your own web search tool" in web
            assert "public records in Publick and web sources" in web
            assert "in its entry: \"a search of Publick and the web found no …\"" in web
            assert "[Providence Journal, Dec. 9](link)" in web and "{" not in web.replace("{Commission}", "")

            # A meeting named by its date or id.
            for meeting in ("2026-12-16", "12498", "https://gloucester-ma.publick.org/meetings/2026-12-16-x/"):
                [message] = (await client.get_prompt(
                    "board_prep", {**town, "board": board, "meeting": meeting})).messages
                text = message.content.text
                assert f"Meeting: {meeting}\n" in text and "Find the meeting named above" in text
                assert "upcoming_meetings for the town" not in text

            # Refused with the reason, as invalid params.
            bad = [({**town, "board": "  "}, "board:"), ({**town, "board": "x" * 101}, "up to 100 characters"),
                   ({**town, "board": board, "meeting": "x" * 201}, "meeting: up to 200"),
                   ({**town, "board": board, "web": "maybe"}, "web: yes")]
            if not scope.town:
                bad += [({"town": "salem", "board": board}, "town:")]
            if scope.town:
                bad += [({"town": "gloucester-ma", "board": board}, "salem-ma only")]
            if scope.state:
                bad += [({"town": "bristol-ct", "board": board}, "MA's towns only")]
            for sent, why in bad:
                with pytest.raises(MCPError) as refused:
                    await client.get_prompt("board_prep", sent)
                assert refused.value.error.code == -32602 and why in refused.value.error.message, sent

    asyncio.run(run())


@pytest.mark.parametrize("scope", [mq.Scope(), mq.Scope(state="ma"), mq.Scope(town="salem-ma")])
def test_server_offers_the_follow_matter_prompt(scope, monkeypatch):
    pytest.importorskip("mcp")
    from mcp import Client
    from mcp.shared.exceptions import MCPError

    from pipeline import meetings_mcp as mm

    class Today(mm.datetime):
        @classmethod
        def now(cls, tz=None):
            return mm.datetime(2026, 12, 19, 15, 0, tzinfo=tz)

    monkeypatch.setattr(mm, "datetime", Today)

    async def run():
        async with Client(mm.build_server(FakeReader(), scope)) as client:
            prompt = {p.name: p for p in (await client.list_prompts()).prompts}["follow_matter"]
            assert prompt.description and prompt.title
            args = {a.name: a for a in prompt.arguments}
            # A server for one town follows its own town's matters, and the town may be left out; every other needs
            # the town. The moment is the last week, if left out.
            assert set(args) == {"town", "matter", "since", "web"} and all(a.description for a in args.values())
            assert args["town"].required == (scope.town is None) and args["matter"].required
            assert not args["since"].required and not args["web"].required

            matter = "12  Main {St.}"
            town = {} if scope.town else {"town": "Gloucester, MA"}
            [message] = (await client.get_prompt("follow_matter", {**town, "matter": matter})).messages
            text = message.content.text
            assert message.role == "user"
            # The reader's words as they are, braces and all, with their spaces made single; the last week.
            assert "Matter: 12 Main {St.}\n" in text and "Since: 2026-12-12\n" in text
            assert ("salem-ma" if scope.town else "Gloucester, MA") in text
            # The method: the names it goes by, the changes from list_changes and its next_since, searches by each
            # name, a result kept only once read, the next date, the search before a silence claim, the next run.
            assert "list the names it goes by" in text
            assert "list_changes for the town since the moment above" in text and "next_since while more" in text
            assert "complete_after" in text and "kind packet" in text
            assert "keep it only if it is about this matter" in text
            # New means posted after the moment, so a later report doesn't give an older agenda again.
            assert "is one of the changes from step 2; the others are older" in text
            assert "or its meeting is on or after" not in text
            assert "a search of Publick found no" in text and "A search of Publick found nothing new" in text
            assert "with no date limit" in text and "**Next run:**" in text and "**Next:**" in text
            assert "check them before relying on this report" in text
            assert "a link to the town's document" in text and "Dec. 8" in text
            # The town's own record only: no statewide search.
            assert "state, no town" not in text and "{" not in text.replace("{St.}", "")
            assert "Use only the Publick meetings tools" in text and "web search" not in text

            # With web: the web rules, the web as a step of its own since the moment, and the lead and note say so.
            [message] = (await client.get_prompt("follow_matter", {**town, "matter": matter, "web": "yes"})).messages
            text = message.content.text
            assert mm.WEB_SOURCES in text and mm.WEB_SILENCE in text and mm.WEB_CITE in text
            assert mm.FOLLOW_MATTER_WEB in text and "Use only the Publick meetings tools" not in text
            assert "public records in Publick and web sources." in text
            assert "A search of Publick and the web found nothing new" in text
            assert "{" not in text.replace("{St.}", "") and "\n\n\n" not in text

            # A moment given, as a date or a time with its offset; a time in the past is taken whatever its offset,
            # even where its own calendar day is already tomorrow (11:00 UTC on Dec. 19).
            for since in ("2026-12-01", "2026-12-18T14:00:00-05:00", "2026-12-20T01:00:00+14:00"):
                [message] = (await client.get_prompt(
                    "follow_matter", {**town, "matter": matter, "since": since})).messages
                assert f"Since: {since}\n" in message.content.text

            # Refused with the reason, as invalid params.
            bad = [({**town, "matter": "  "}, "matter:"), ({**town, "matter": "x" * 301}, "up to 300 characters"),
                   ({**town, "matter": matter, "since": "last week"}, "since:"),
                   ({**town, "matter": matter, "since": "2026-12-18T14:00:00"}, "no offset"),
                   ({**town, "matter": matter, "since": "2026-12-21"}, "after now"),
                   ({**town, "matter": matter, "since": "2026-12-19T16:00:00Z"}, "after now"),
                   ({**town, "matter": matter, "web": "maybe"}, "web: yes")]
            if not scope.town:
                bad += [({"town": "salem", "matter": matter}, "town:")]
            if scope.town:
                bad += [({"town": "gloucester-ma", "matter": matter}, "salem-ma only")]
            if scope.state:
                bad += [({"town": "bristol-ct", "matter": matter}, "MA's towns only")]
            for sent, why in bad:
                with pytest.raises(MCPError) as refused:
                    await client.get_prompt("follow_matter", sent)
                assert refused.value.error.code == -32602 and why in refused.value.error.message, sent

            # The instructions name it, beside list_changes.
            assert "follow_matter prompt" in client.instructions.split("list_changes", 1)[1]

    asyncio.run(run())


def test_staff_memo_and_board_prep_share_their_rules():
    from pipeline import meetings_mcp as mm

    memo = mm.staff_memo_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Data center ban")
    prep = mm.board_prep_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Planning Board")
    follow = mm.follow_matter_text(mq.Scope(), "gloucester-ma", "12 Main St.", None, datetime(2026, 12, 19, 15, tzinfo=UTC))
    for rule in (mm.TOOLS_ONLY, mm.STATUS_RULE, mm.CITE_RULE):
        assert rule in memo and rule in prep and rule in follow
    silence = mm.SILENCE_RULE.split("{silence_where}")
    assert all(part in memo and part in prep and part in follow for part in silence)

    memo = mm.staff_memo_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Data center ban", "yes")
    prep = mm.board_prep_text(mq.Scope(), mq.NETWORK, "gloucester-ma", "Planning Board", web="yes")
    follow = mm.follow_matter_text(mq.Scope(), "gloucester-ma", "12 Main St.", None,
                                   datetime(2026, 12, 19, 15, tzinfo=UTC), "yes")
    for rule in (mm.WEB_SOURCES, mm.WEB_SILENCE, mm.WEB_CITE, mm.STATUS_RULE, mm.CITE_RULE):
        assert rule in memo and rule in prep and rule in follow
    assert mm.TOOLS_ONLY not in memo and mm.TOOLS_ONLY not in prep and mm.TOOLS_ONLY not in follow


@pytest.mark.parametrize("scope", [mq.Scope(), mq.Scope(town="salem-ma")])
def test_every_prompt_takes_web(scope):
    """Each prompt lets the reader ask for web sources as well as the record, and none uses them unasked."""
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), scope)) as client:
            prompts = (await client.list_prompts()).prompts
            assert prompts
            for prompt in prompts:
                web = {a.name: a for a in prompt.arguments}.get("web")
                assert web is not None and not web.required and web.description, prompt.name
            assert "web search" not in client.instructions and "web sources" not in client.instructions

    asyncio.run(run())


def test_web_parts_takes_yes_or_no():
    from pipeline import meetings_mcp as mm

    for word in (None, "", " No ", "off", "false", "0", "n"):
        assert mm.web_parts(word)["sources_rule"] == mm.TOOLS_ONLY
    for word in ("yes", " YES ", "y", "true", "on", "1"):
        assert mm.web_parts(word)["sources_rule"] == mm.WEB_SOURCES
    with pytest.raises(ValueError, match="web: yes"):
        mm.web_parts("sometimes")


ARCHIVE_HEAD = CSV_HEAD.rstrip("\n") + ",document_sha256\n"


def test_a_towns_decisions_include_those_read_from_its_archives_minutes():
    reader = FakeReader()
    reader.files[("gloucester-ma", mq.ARCHIVE_DECISIONS_PATH)] = ARCHIVE_HEAD \
        + "2025-03-04,Planning Board,decided,Approved the harbor rental plan.,,https://town/a.pdf,archive,," + "d" * 64 + "\n"
    got = mq.Meetings(reader, mq.Scope(town="gloucester-ma"), today=date(2026, 12, 9)).search_decisions("rental")
    assert [(d["date"], d["from"]) for d in got["decisions"]] == [("2026-12-08", "minutes"), ("2025-03-04", "archive")]
    old = got["decisions"][1]
    assert old["meeting_page"] is None and old["record"] == "https://town/a.pdf" and old["document"] == "d" * 64
    assert "archive" in got["note"]
    # A state's search reads both files of each town too.
    assert make().search_decisions("harbor rental", state="ma")["count"] == 0
    m = mq.Meetings(reader, today=date(2026, 12, 9))
    assert [d["date"] for d in m.search_decisions("harbor rental", state="ma")["decisions"]] == ["2025-03-04"]


def test_a_search_before_a_towns_first_decision_points_to_its_minutes():
    m = make(mq.Scope(town="gloucester-ma"))
    got = m.search_decisions("rental", date_from="2025-01-01")
    assert got["earlier"] == {"decisions_from": "2026-12-08", "why": mq.EARLIER_NOTE}
    # From the first decision on, or with no start, there's nothing to point to.
    assert "earlier" not in m.search_decisions("rental", date_from="2026-12-08")
    assert "earlier" not in m.search_decisions("rental")
    # A search that ends before it, too.
    assert m.search_decisions("rental", date_to="2026-01-01")["earlier"]["decisions_from"] == "2026-12-08"
    # A town with no decisions at all says so.
    reader = FakeReader()
    del reader.files[("gloucester-ma", mq.DECISIONS_PATH)]
    none = mq.Meetings(reader, mq.Scope(town="gloucester-ma"), today=date(2026, 12, 9)).search_decisions("rental")
    assert none["count"] == 0 and none["earlier"] == {"decisions_from": None, "why": mq.NONE_YET_NOTE}
    # Unread decisions say nothing of where they begin, and a state's search has no one town to point to.
    reader = FakeReader()
    reader.files[("gloucester-ma", mq.DECISIONS_PATH)] = mq.QueryError("unreadable")
    assert "earlier" not in mq.Meetings(reader, mq.Scope(town="gloucester-ma")).search_decisions("rental", date_from="2020-01-01")
    assert "earlier" not in make().search_decisions("pfas", state="ma", date_from="2020-01-01")
