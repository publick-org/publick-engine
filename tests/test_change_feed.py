"""/data/changes.json (pipeline/change_feed.py): a town's recent changes, read from the meetings' own record."""

import json
from zoneinfo import ZoneInfo

from pipeline.build_site import export_changes
from pipeline.change_feed import CHANGES_FORMAT, CHANGES_VERSION, changes_feed

ZONE = ZoneInfo("America/New_York")
SITE = "https://gloucester-ma.publick.org"


def summary(at, decisions=None):
    out = {"headline": "Board approves", "summary": "...", "generated_at": at, "model": "m", "ai_generated": True}
    if decisions is not None:
        out["decisions"] = [{"kind": "decided", "text": d} for d in decisions]
    else:
        out["items"] = ["An item"]
    return out


def meeting(mid, first_seen, history=(), agendas=(), minutes=(), date="2026-12-16", row_extra=None):
    """A meeting as the site builds it, and its line in the export."""
    m = {"id": mid, "first_seen": first_seen, "history": list(history),
         "agendas": [{"sha256": s, "fetched_at": at} for s, at in agendas],
         "minutes": [{"sha256": s, "fetched_at": at} for s, at in minutes]}
    def doc(versions, kind):
        if not versions:
            return None
        sha, at = versions[-1]
        return {"url": f"https://city.example/{sha}.pdf", "saved_copy_url": f"https://files.publick.org/x/{sha}.pdf",
                "saved_at": at, "sha256": sha,
                "summary": summary(at, ["Approved the plan"] if kind == "minutes" else None)}
    row = {"id": mid, "url": f"{SITE}/meetings/{date}-conservation-commission/", "board": "Conservation Commission",
           "title": "Conservation Commission", "date": date, "status": "scheduled",
           "changes": export_changes(m),
           "agenda": doc(list(agendas), "agenda"), "minutes": doc(list(minutes), "minutes"), "recording": None,
           **(row_extra or {})}
    return m, row


def export(rows, built_at):
    return {"format": "publick-meetings", "version": 1, "built_at": built_at,
            "town": {"name": "Gloucester", "state": "Massachusetts", "state_abbr": "MA", "site": SITE + "/"},
            "meetings": rows}


def feed(pairs, built_at, **kw):
    return changes_feed([m for m, _ in pairs], export([r for _, r in pairs], built_at), ZONE, **kw)


def test_a_meetings_changes_newest_first():
    """A meeting listed, moved, its agenda posted and revised, its minutes posted and summarized: each a change, newest
    first, with its meeting; the revised agenda names the version it replaces."""
    pair = meeting("cc-1", "2026-12-01T06:00:00-05:00",
                   history=[{"at": "2026-12-05T06:00:00-05:00", "field": "start_time", "old": "18:00", "new": "19:00"},
                            {"at": "2026-12-05T06:00:00-05:00", "field": "listed", "old": True, "new": False}],
                   agendas=[("a1", "2026-12-10T06:00:00-05:00"), ("a2", "2026-12-12T06:00:00-05:00")],
                   minutes=[("m1", "2026-12-18T06:00:00-05:00")])
    out = feed([pair], "2026-12-18T06:00:00-05:00")
    assert out["format"] == CHANGES_FORMAT and out["version"] == CHANGES_VERSION
    assert out["documentation"] == SITE + "/data/#changes" and out["meetings_export"] == SITE + "/data/meetings.json"
    assert out["updated"] == "2026-12-18T06:00:00-05:00"
    assert out["complete_after"] == "2026-11-18T06:00:00-05:00"
    got = [(c["at"][:10], c["kind"], c.get("document_kind") or c.get("field") or "") for c in out["changes"]]
    assert got == [("2026-12-18", "summary", "minutes"), ("2026-12-18", "document", "minutes"),
                   ("2026-12-12", "summary", "agenda"), ("2026-12-12", "document", "agenda"),
                   ("2026-12-10", "document", "agenda"), ("2026-12-05", "changed", "start_time"),
                   ("2026-12-01", "listed", "")]
    agenda = out["changes"][3]
    assert agenda["document"] == "a2" and agenda["replaces"] == "a1"
    assert agenda["url"] == "https://city.example/a2.pdf" and agenda["saved_copy_url"].endswith("/a2.pdf")
    assert out["changes"][4]["document"] == "a1" and "replaces" not in out["changes"][4]
    assert "replaces" not in out["changes"][1]
    assert out["changes"][0]["decisions"] == [{"kind": "decided", "text": "Approved the plan"}]
    assert "decisions" not in out["changes"][2]
    for c in out["changes"]:
        assert c["meeting"] == "cc-1" and c["board"] == "Conservation Commission" and c["date"] == "2026-12-16"
        assert c["meeting_url"] == f"{SITE}/meetings/2026-12-16-conservation-commission/"


def test_only_the_days_before_the_newest_data():
    """Changes older than the window are left out; the window ends at the export's built_at, the newest data's time,
    not the clock's, so the same record always gives the same file."""
    old = meeting("old", "2026-10-01T06:00:00-04:00", agendas=[("a", "2026-10-02T06:00:00-04:00")])
    new = meeting("new", "2026-12-17T06:00:00-05:00")
    out = feed([old, new], "2026-12-17T06:00:00-05:00")
    assert [c["meeting"] for c in out["changes"]] == ["new"]
    assert feed([old, new], "2026-12-17T06:00:00-05:00") == out
    assert json.dumps(out) == json.dumps(feed([old, new], "2026-12-17T06:00:00-05:00"))
    assert [c["meeting"] for c in feed([old, new], "2026-12-17T06:00:00-05:00", days=90)["changes"]] == ["new", "old", "old",
                                                                                                         "old"]


def test_times_in_the_towns_zone():
    """A time recorded in UTC or without an offset is given in the town's zone, so the list sorts as the times fall."""
    a = meeting("a", "2026-12-10T12:00:00+00:00")
    b = meeting("b", "2026-12-10T06:30:00")
    out = feed([a, b], "2026-12-10T07:00:00-05:00")
    assert [(c["meeting"], c["at"]) for c in out["changes"]] == [("a", "2026-12-10T07:00:00-05:00"),
                                                                 ("b", "2026-12-10T06:30:00-05:00")]


def test_a_long_list_is_cut_at_a_whole_moment():
    """Past the limit, the oldest changes are left out, every one at the moment of the first left out, and
    complete_after says from when the list is whole."""
    pairs = [meeting(f"m{i}", f"2026-12-{10 + i // 2:02d}T06:00:00-05:00") for i in range(6)]
    out = feed(pairs, "2026-12-13T06:00:00-05:00", limit=3)
    # Two meetings a day, 10th to 12th: the 3rd change kept would be one of the 11th's, so both are left out.
    assert [c["meeting"] for c in out["changes"]] == ["m5", "m4"]
    assert out["complete_after"] == "2026-12-11T06:00:00-05:00"
    assert all(c["at"] > out["complete_after"] for c in out["changes"])


def test_a_recordings_transcript_and_a_withheld_summary():
    """A recording's document is its transcript's id, and its saved copy the transcript; a summary taken down (none in
    the export) isn't listed."""
    m, row = meeting("r", "2026-11-30T06:00:00-05:00", minutes=[("m1", "2026-12-15T06:00:00-05:00")])
    row["minutes"]["summary"] = None
    row["recording"] = {"url": "https://youtube.example/v", "transcript_url": f"{SITE}/meetings/transcripts/t.txt",
                        "saved_at": "2026-12-14T06:00:00-05:00", "sha256": "audio", "transcript_sha256": "t1",
                        "summary": summary("2026-12-14T07:00:00-05:00", ["Voted 5-0"])}
    out = feed([(m, row)], "2026-12-15T06:00:00-05:00")
    got = [(c["kind"], c.get("document_kind"), c.get("document")) for c in out["changes"]]
    assert got == [("document", "minutes", "m1"), ("summary", "recording", "t1"), ("document", "recording", "t1"),
                   ("listed", None, None)]
    assert out["changes"][2]["saved_copy_url"] == f"{SITE}/meetings/transcripts/t.txt"
    assert out["changes"][1]["decisions"] == [{"kind": "decided", "text": "Voted 5-0"}]


def test_an_old_version_back_is_not_said_to_replace_itself():
    """An agenda put back as it was first posted, which the record moves to the end with its fetched_at reset
    (pipeline/fetch_meetings.py), replaces the version it took the place of."""
    pair = meeting("x", "2026-12-01T06:00:00-05:00",
                   agendas=[("a2", "2026-12-03T06:00:00-05:00"), ("a1", "2026-12-04T06:00:00-05:00")])
    doc = next(c for c in feed([pair], "2026-12-04T06:00:00-05:00")["changes"] if c["kind"] == "document")
    assert doc["document"] == "a1" and doc["replaces"] == "a2"


def test_each_version_of_a_revised_document():
    """An agenda revised and then put back: each version at the time it was saved, the one put back replacing the
    revision, an earlier version with its own copy's address."""
    m, row = meeting("cc-1", "2026-12-01T06:00:00-05:00",
                     agendas=[("v1", "2026-12-02T06:00:00-05:00"), ("v2", "2026-12-04T06:00:00-05:00"),
                              ("v1", "2026-12-06T06:00:00-05:00")])
    m["agendas"][1].update(file="v2.pdf", source_url="https://city.example/v2.pdf")
    out = feed([(m, row)], "2026-12-06T06:00:00-05:00",
               saved_copy=lambda folder, name: f"https://files.publick.org/x/{folder}/{name}")
    docs = [(c["at"][:10], c["document"], c.get("replaces"), c["saved_copy_url"])
            for c in out["changes"] if c["kind"] == "document"]
    assert docs == [("2026-12-06", "v1", "v2", "https://files.publick.org/x/v1.pdf"),
                    ("2026-12-04", "v2", "v1", "https://files.publick.org/x/agendas/v2.pdf"),
                    ("2026-12-02", "v1", None, None)]


def test_a_change_at_the_window_edge_is_left_out():
    """complete_after is exclusive: a change exactly then is before the window, so every change listed is after it."""
    edge = meeting("edge", "2026-11-17T06:00:00-05:00")
    out = feed([edge], "2026-12-17T06:00:00-05:00")
    assert out["complete_after"] == "2026-11-17T06:00:00-05:00" and out["changes"] == []
