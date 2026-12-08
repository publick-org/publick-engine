"""Each decision of a recording's summary at its moment in the recording (pipeline/moments.py)."""

from jinja2 import Environment, FileSystemLoader

from pipeline import factcheck, moments
from pipeline.build_site import SITE_DIR, Decision

# Gloucester's City Council, 2026-10-27, as its recording's transcript has it (shortened).
TRANSCRIPT = """[0:00:03] Good evening. The council will come to order.
[1:12:30] Motion to adopt a residential factor of 1.45 for fiscal year 2027. Is there a second? Second.
[1:12:58] All those in favor? Aye. Opposed? The ayes have it, 8 to 0, 1 absent.
[1:20:00] Motion to adjourn.
"""
QUOTE = "Motion to adopt a residential factor of 1.45 for fiscal year 2027. ... The ayes have it, 8 to 0"


def summary(*times, quote=QUOTE):
    return {"decisions": ["Adopted a residential factor of 1.45, 8-0"] * len(times),
            "decision_evidence": [{"outcome": "approved", "quote": quote, "time": t} for t in times]}


def test_a_time_the_transcript_has_by_its_decisions_quote_is_kept():
    # As the transcript writes it, with its brackets, or without the hours: the motion's paragraph or the count's.
    assert moments.checked(summary("1:12:30", "[1:12:58]", "01:12:30"), TRANSCRIPT) == [[4350, 1], [4378, 1], [4350, 1]]


def test_a_time_the_transcript_doesnt_have_is_dropped():
    # No paragraph starts at 1:12:45, nor at 2:12:30; "soon" isn't a time.
    assert moments.checked(summary("1:12:45", "2:12:30", "soon", ""), TRANSCRIPT) == [None, None, None, None]


def test_a_time_away_from_its_decisions_quote_is_dropped():
    # The transcript has 0:00:03 and 1:20:00, but the vote isn't there, nor in the minute after.
    assert moments.checked(summary("0:00:03", "1:20:00"), TRANSCRIPT) == [None, None]
    # Nor is a quote the transcript doesn't have anywhere.
    assert moments.checked(summary("1:12:30", quote="The motion to buy a fire truck passed"), TRANSCRIPT) == [None]


def test_a_summary_made_before_times_were_asked_for_has_none():
    record = {"decisions": ["Adopted"], "decision_evidence": [{"outcome": "approved", "quote": QUOTE}]}
    assert moments.checked(record, TRANSCRIPT) is None


def test_a_meeting_in_parts_keeps_the_part_its_time_is_in():
    # summarize.document(): each part's transcript after a line naming it, its times from its own start.
    parts = ("Part 1: City Council - Part 1\n[0:00:03] Good evening.\n[0:10:00] Public comment.\n"
             "Part 2: City Council - Part 2\n[0:00:05] We're back.\n" + TRANSCRIPT.replace("1:12:", "0:10:"))
    assert moments.checked(summary("0:10:30"), parts) == [[630, 2]]
    assert moments.checked(summary("0:10:00"), parts) == [None]


def test_a_decision_not_shown_has_no_time_beside_the_others():
    record = {**summary("1:12:30", "1:12:58"), "kind": "recording", "headline": "", "summary": "",
              "fact_check": {"version": factcheck.VERSION, "source": "recording", "result": "failed", "times": [[4350, 1], None],
                             "problems": [{"field": "decisions", "entry": 1, "kind": "number", "what": "1.45"}]}}
    assert factcheck.shown(record, record, "recording")["decision_times"] == [None]


def test_a_youtube_link_starts_at_the_decisions_time():
    doc = {"platform": "youtube", "source_url": "https://www.youtube.com/watch?v=Kb0teFwRY1s&t=95s"}
    # The listing's own start (&t=) gives way to the decision's: the transcript's times are the video's own.
    assert moments.moment(doc, [4350, 1]) == {"at": "1:12:30", "part": None,
                                              "url": "https://www.youtube.com/watch?v=Kb0teFwRY1s&t=4350s"}
    # A platform with no address for a time: the time alone.
    assert moments.moment({**doc, "platform": "telvue"}, [630, 1]) == {"at": "0:10:30", "part": None, "url": None}
    parts = {**doc, "parts": [{"url": "https://www.youtube.com/watch?v=a"}, {"url": "https://www.youtube.com/watch?v=b"}]}
    assert moments.moment(parts, [630, 2]) == {"at": "0:10:30", "part": 2, "url": "https://www.youtube.com/watch?v=b&t=630s"}
    # A part is said by its recording's own number: a meeting whose Part 1 couldn't be read has its transcript from
    # Parts 2 and 3.
    later = {**doc, "parts": [{"url": "https://www.youtube.com/watch?v=b", "part": 2}, {"url": "https://www.youtube.com/watch?v=c", "part": 3}]}
    assert moments.moment(later, [630, 1])["part"] == 2
    # Nothing for a time not kept, or a part the meeting doesn't have.
    assert moments.moment(doc, None) is None and moments.moment(parts, [630, 3]) is None and moments.moment(None, [1, 1]) is None


def test_the_page_shows_the_time_where_minutes_show_the_page():
    env = Environment(loader=FileSystemLoader(SITE_DIR / "templates"), extensions=["jinja2.ext.i18n"], autoescape=True)
    env.install_null_translations(newstyle=True)
    env.globals["page_lang"] = "en"
    moment = env.get_template("moment.html").module.moment
    linked = Decision("Adopted", moment={"at": "1:12:30", "part": None, "url": "https://www.youtube.com/watch?v=x&t=4350s"})
    assert str(moment(linked)) == (' <a class="cite" href="https://www.youtube.com/watch?v=x&amp;t=4350s"><span aria-hidden="true">'
                                   'at 1:12:30</span><span class="visually-hidden">the vote at 1:12:30 in the recording</span></a>')
    part = Decision("Adopted", moment={"at": "0:10:30", "part": 2, "url": None})
    assert str(moment(part)) == (' <span class="cite"><span aria-hidden="true">at 0:10:30, part 2</span>'
                                 '<span class="visually-hidden">the vote at 0:10:30 in part 2 of the recording</span></span>')
    assert str(moment(Decision("Adopted"))) == ""
