"""The recording set's runner (pipeline/evaluate_recordings.py), without the model: a summary of a transcript is judged
against the decisions written down by hand, as the site would show it, with its decisions' times once they're asked
for."""

import hashlib
import json
import re
import sys
import types

from fakes import FakeAnthropic

from pipeline import evaluate, evaluate_recordings, factcheck, summarize

TRANSCRIPT = """[0:00:05] Good evening. The council will come to order. Clerk, call the roll.
[0:42:10] Motion to approve the supplemental appropriation of $1.5 million for the fire department. Clerk, call the roll.
[0:43:02] Councilor Noone. Yes. Councilor Gichia. Yes. The motion passes 10 to 0.
[0:50:00] Motion to table the parking ordinance. All in favor? Opposed? The motion fails 3 to 7.
[1:10:00] Public comment. I'm here to ask you to keep the Flock camera pause in place.
"""
MEETING = {"name": "council", "body": "City Council", "title": "City Council", "date": "2026-10-27",
           "url": "https://files.publick.org/x/transcripts/youtube-1.txt",
           "sha256": hashlib.sha256(TRANSCRIPT.encode()).hexdigest(), "members": ["Ann Noone", "Ben Gichia"],
           "decisions": [{"match": "fire", "outcome": "approved", "vote": "10-0", "amounts": [1500000], "time": "0:43:02"},
                         {"match": "parking", "outcome": "denied", "vote": "3-7", "time": "0:50:00"},
                         {"match": "Flock", "outcome": "approved", "time": "1:10:00"}]}
FIRE = {"decision": "Approved a $1.5 million supplemental appropriation for the Fire Department, 10-0", "outcome": "approved",
        "quote": "the supplemental appropriation of $1.5 million for the fire department. Clerk, call the roll. "
                 "Councilor Noone. Yes. Councilor Gichia. Yes. The motion passes 10 to 0"}
PARKING = {"decision": "Failed a motion to table the parking ordinance, 3-7", "outcome": "denied",
           "quote": "Motion to table the parking ordinance. All in favor? Opposed? The motion fails 3 to 7."}


def summary(*decisions, **times):
    return {"headline": "Approved $1.5 million for the Fire Department, 10-0.", "summary": "", "discussion": [],
            "decisions": [{**d, **({"time": times[d["outcome"]]} if d["outcome"] in times else {})} for d in decisions]}


def judged(result, transcript=TRANSCRIPT):
    return evaluate_recordings.judge(MEETING, result, 0.01, transcript.encode())


def test_the_set_is_well_formed():
    meetings = json.loads(evaluate_recordings.SET.read_text(encoding="utf-8"))["meetings"]
    assert len(meetings) >= 8 and len({m["name"] for m in meetings}) == len(meetings)
    for m in meetings:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", m["date"]) and m["title"] and m["body"] and m["town"]
        assert m["transcriber"] in ("gemini", "whisper") and isinstance(m.get("members"), list)
        for part in m.get("parts") or [m]:
            assert part["url"].startswith(f"https://files.publick.org/{m['town']}/transcripts/")
            assert re.fullmatch(r"[0-9a-f]{64}", part["sha256"])
        for e in m["decisions"]:
            re.compile(e["match"])
            re.compile(e.get("unless") or "")
            outcomes = e["outcome"] if isinstance(e["outcome"], list) else [e["outcome"]]
            assert set(outcomes) <= set(factcheck.OUTCOMES), e
            assert re.fullmatch(r"\d+:\d{2}:\d{2}", e["time"]) and 1 <= e.get("part", 1) <= len(m.get("parts") or [m])
            assert e["transcript"] and re.fullmatch(r"\d+-\d+", e.get("vote", "0-0")), e
            assert all(isinstance(a, (int, float)) for a in e.get("amounts", [])) and all(e.get("names", ["x"]))
    # What the set is for: several states and both transcribers, a meeting in parts, a failed motion, and a meeting
    # that decided nothing.
    assert len({m["town"].rsplit("-", 1)[1] for m in meetings}) >= 4
    assert {m["transcriber"] for m in meetings} == {"gemini", "whisper"} and any(m.get("parts") for m in meetings)
    assert any(e["outcome"] == "denied" for m in meetings for e in m["decisions"])
    assert any(not m["decisions"] for m in meetings)


def test_a_meeting_in_parts_is_joined_as_the_site_joins_it():
    parts = [b"[0:00:01] Part one.\n", b"[0:00:02] Part two.\n"]
    meeting = {"name": "parts", "parts": [{"title": f"Meeting, part {i}", "url": f"https://files.publick.org/x/{i}.txt",
                                           "sha256": hashlib.sha256(p).hexdigest()} for i, p in enumerate(parts, 1)]}
    got = evaluate_recordings.transcript(meeting, get=lambda url: parts[int(url[-5]) - 1])
    assert got == b"Part 1: Meeting, part 1\n[0:00:01] Part one.\n\nPart 2: Meeting, part 2\n[0:00:02] Part two.\n"
    import pytest
    with pytest.raises(SystemExit, match="isn't the one checked by hand"):
        evaluate_recordings.transcript(meeting, get=lambda url: b"something else")


def test_right_wrong_and_missing_as_the_site_would_show_them():
    r = judged(summary(FIRE, PARKING))
    assert [row["status"] for row in r["expected"]] == ["right", "right", "missing"]
    assert r["expected"][0]["facts"] == {"vote": True, "amounts": True} and r["source"] == "recording"
    # Planted: each decision turned round, and caught by the check.
    assert r["planted"] == 2 and r["caught"] == 2 and r["unmatched"] == []
    text, failed = evaluate_recordings.report([r])
    assert not failed and "2 right, 0 wrong (0 caught, 0 shown), 1 missing" in text
    assert "Planted errors caught: 2 of 2." in text
    # A failed motion given as approved, its quote saying so: caught by the check, not shown.
    r = judged(summary(FIRE, {**PARKING, "decision": "Tabled the parking ordinance", "outcome": "approved"}))
    assert r["expected"][1]["status"] == "wrong" and r["expected"][1]["held_back"]
    text, _ = evaluate_recordings.report([r])
    assert evaluate_recordings.totals_of([r])["wrong_shown"] == 0 and "— caught" in text
    # A wrong outcome the check doesn't catch is shown, and fails the run.
    r = judged(summary({**FIRE, "outcome": "other"}, PARKING))
    text, failed = evaluate_recordings.report([r])
    assert r["expected"][0]["status"] == "wrong" and failed and "— **shown**" in text


def test_a_decision_matching_none_written_down_is_listed():
    flock = {"decision": "Approved keeping the Flock camera pause", "outcome": "approved",
             "quote": "keep the Flock camera pause in place"}
    extra = {"decision": "Approved the agenda", "outcome": "approved", "quote": "The council will come to order"}
    r = judged(summary(FIRE, PARKING, flock, extra))
    assert r["unmatched"] == [4]
    assert "decision 4, matching none written down (approved" in evaluate_recordings.report([r])[0]


def test_too_few_right_fails_and_a_summary_cut_off_fails():
    r = judged(summary())
    text, failed = evaluate_recordings.report([r])
    assert failed and "Right: 0 of 3" in text

    class CutOff:
        class messages:
            @staticmethod
            def stream(**kwargs):
                raise summarize.StoppedEarly("max_tokens", {"input_tokens": 1000, "output_tokens": 32000}, '{"decisions": [')
    result = evaluate_recordings.evaluate(MEETING, CutOff(), "claude-test", {"input_price": 2.0, "output_price": 10.0},
                                          get=lambda url: TRANSCRIPT.encode())
    assert result["stopped"] == "stopped early: max_tokens"
    text, failed = evaluate_recordings.report([result])
    assert failed and "cut off: 1" in text


def test_the_summary_is_asked_for_as_a_town_s_run_asks_for_it():
    client = FakeAnthropic()
    prices = evaluate.prices_for("claude-haiku-5-5")
    r = evaluate_recordings.evaluate(MEETING, client, "claude-haiku-5-5", prices, get=lambda url: TRANSCRIPT.encode(),
                                     effort="high")
    (call,) = client.calls
    assert call == summarize.summary_request("claude-haiku-5-5", "recording", TRANSCRIPT.encode(), "City Council",
                                             "2026-10-27", "high", ["Ann Noone", "Ben Gichia"])
    assert r["expected"][0]["status"] == "right" and r["spent"]["requests"] == 1 and r["pages"] == 1
    run = {"set": "recordings", "model": "claude-haiku-5-5", "effort": "high", "prices": prices}
    text, _ = evaluate_recordings.report([r], run)
    assert "Model: claude-haiku-5-5, effort: high" in text and "1 requests, 1,500 input and 400 output tokens" in text
    assert evaluate_recordings.totals_of([r])["input_tokens"] == 1500


def test_times_are_reported_once_asked_for_and_never_fail(monkeypatch):
    # Before the prompt asks for times, or without pipeline/moments.py, the report says so.
    monkeypatch.setattr(evaluate_recordings, "moments", lambda: None)
    r = judged(summary(FIRE, PARKING))
    assert r["times"] is None and "Times: not measured: there's no pipeline/moments.py" in evaluate_recordings.report([r])[0]
    fake = types.SimpleNamespace(checked=lambda record, transcript: [[2582, 1], None])
    monkeypatch.setattr(evaluate_recordings, "moments", lambda: fake)
    if not evaluate_recordings.times_asked():
        assert "the recording prompt asks for no decision's time" in evaluate_recordings.report([judged(summary(FIRE))])[0]
    monkeypatch.setattr(evaluate_recordings, "times_asked", lambda: True)
    # The fire vote's time kept, at 0:43:02; the parking vote's dropped.
    r = judged(summary(FIRE, PARKING, approved="0:43:02", denied="0:52:00"))
    assert r["times"]["given"] == 2 and r["times"]["kept"] == 1
    assert [(w["kept"], w["near"]) for w in r["times"]["written"]] == [([[2582, 1]], True), ([], False)]
    text, failed = evaluate_recordings.report([r])
    assert not failed and "2 of 2 decisions given one; 1 kept by the check" in text and "1 of 1 within 60 s" in text
    # A kept time over a minute from the one written down, or in another part, isn't near.
    fake.checked = lambda record, transcript: [[2582 + 61, 1], [3000, 2]]
    r = judged(summary(FIRE, PARKING, approved="0:44:03", denied="0:50:00"))
    assert [w["near"] for w in r["times"]["written"]] == [False, False] and not evaluate_recordings.report([r])[1]


def test_the_times_are_checked_by_pipeline_moments():
    # With the prompt asking for times and pipeline/moments.py checking them: the fire vote's 0:42:10, where its motion
    # starts, is kept and within a minute of the 0:43:02 written down; the parking vote's 0:52:00 isn't in the
    # transcript, and is dropped.
    assert evaluate_recordings.times_asked() and evaluate_recordings.moments() is not None
    r = judged(summary(FIRE, PARKING, approved="0:42:10", denied="0:52:00"))
    assert r["times"]["given"] == 2 and r["times"]["kept"] == 1
    assert [(w["kept"], w["near"]) for w in r["times"]["written"]] == [([[2530, 1]], True), ([], False)]


def test_without_moments_the_import_is_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "pipeline.moments", None)
    assert evaluate_recordings.moments() is None


def test_a_wrong_match_held_back_beside_a_right_one_shown_shows_nothing_wrong():
    wrong = {**PARKING, "decision": "Approved tabling the parking ordinance", "outcome": "approved"}
    r = judged(summary(FIRE, PARKING, wrong))
    row = r["expected"][1]
    assert row["status"] == "wrong" and row["held_back"] == [3]
    assert evaluate_recordings.totals_of([r])["wrong_shown"] == 0


def test_a_decision_shown_for_a_meeting_that_decided_nothing_fails():
    quiet = {**MEETING, "decisions": []}
    r = evaluate_recordings.judge(quiet, summary(FIRE), 0.01, TRANSCRIPT.encode())
    assert r["invented"] == [1]
    text, failed = evaluate_recordings.report([r])
    assert failed and "Decisions shown for a meeting written down as deciding nothing: 1." in text
    r = evaluate_recordings.judge(quiet, summary(), 0.01, TRANSCRIPT.encode())
    assert r["invented"] == [] and not evaluate_recordings.report([r])[1]


def test_a_meeting_that_can_t_be_read_is_reported_and_the_set_goes_on(monkeypatch):
    sets = {"meetings": [{**MEETING, "name": "changed", "sha256": "0" * 64}, MEETING]}
    monkeypatch.setattr(evaluate_recordings, "SET", types.SimpleNamespace(read_text=lambda **k: json.dumps(sets)))
    monkeypatch.setattr(evaluate, "fetch", lambda url: TRANSCRIPT.encode())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic))
    printed = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a))))
    assert evaluate_recordings.main(["--model", "claude-haiku-5-5"]) == 1
    text = "\n".join(printed)
    assert "## changed: **not run**: changed: the transcript at" in text and "## council (recording" in text
