"""How an agenda says to comment in writing or remotely (summarize.COMMENT_LABELS): checked against the agenda's text
(factcheck.comment_problems()), kept as the site shows it (factcheck.shown()), and said on the page without a deadline
already past (pipeline/written_comment.py). The page itself is tested in tests/test_speak_line.py."""
from datetime import datetime
from zoneinfo import ZoneInfo

from pipeline import factcheck, summarize, written_comment

# Hamden's Board of Education, 2026-12-08: the agenda's own words, as its text layer has them.
HAMDEN = ("We ask that public comments be limited to no more than 3 minutes in length. You may also submit your comment "
          "in writing. Public comments should be sent to PublicInput@ham-\nden.org, with the message's subject stating the "
          "meeting's name and date. Public comments will be accepted up to 1 p.m. the day of the meeting. Members of the "
          "public may join by Zoom and speak during public comment.")
# Portland's Planning Board, 2026-12-08: a deadline the day before the meeting.
PORTLAND = ("PUBLIC COMMENT INFORMATION: To submit written public comment on an agenda item, email "
            "planningboard@portlandmaine.gov. Submissions must be received by 12:00 pm the day before the Planning Board "
            "meeting to guarantee their inclusion in the agenda packet. The meeting will be streamed live on YouTube.")
HAMDEN_COMMENT = {"deadline_words": "Public comments will be accepted up to 1 p.m. the day of the meeting",
                  "deadline_date": "2026-12-08", "deadline_time": "13:00", "send_to": "PublicInput@hamden.org",
                  "remote_words": "Members of the public may join by Zoom and speak during public comment"}
NONE = {key: "" for key in summarize.COMMENT_PROPERTIES}


def parts(comment: dict, doc: str, meeting_date: str = "2026-12-08") -> set[str]:
    return {p["part"] for p in factcheck.comment_problems({"comment": comment}, doc, meeting_date)}


def test_the_prompt_asks_for_each_part():
    agenda = summarize.KINDS["agenda"]
    assert agenda["schema"]["properties"]["comment"]["required"] == list(summarize.COMMENT_PROPERTIES)
    assert "comment" in agenda["schema"]["required"]
    # The meeting's date is in the prompt, for a deadline named by it ("the day of the meeting").
    assert "(2026-12-08)" in agenda["prompt"].format(title="City Council", date="2026-12-08", members="")


def test_a_deadline_and_address_the_agenda_gives_are_kept():
    assert parts(HAMDEN_COMMENT, HAMDEN) == set()
    # The day before the meeting, at noon, read by the meeting's date.
    portland = {**NONE, "deadline_words": "Submissions must be received by 12:00 pm the day before the Planning Board meeting",
                "deadline_date": "2026-12-07", "deadline_time": "12:00", "send_to": "planningboard@portlandmaine.gov"}
    assert parts(portland, PORTLAND) == set()
    # A date written out, without a time, and "noon".
    doc = "Written comments may be sent to the City Clerk, 9 Dale Avenue, Gloucester, by noon on December 7, 2026."
    assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-07", "deadline_time": "12:00",
                  "send_to": "9 Dale Avenue, Gloucester"}, doc) == set()
    doc = "Written comments are due December 7, 2026."
    assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-07"}, doc) == set()
    # An agenda that says nothing of it has nothing to check.
    assert parts(NONE, PORTLAND) == set()


def test_a_deadline_the_agenda_does_not_give_is_dropped():
    # Its date isn't the one its words name (the day of the meeting, not the day before).
    assert parts({**HAMDEN_COMMENT, "deadline_date": "2026-12-07"}, HAMDEN) == {"deadline"}
    # Its time isn't in its words.
    assert parts({**HAMDEN_COMMENT, "deadline_time": "12:00"}, HAMDEN) == {"deadline"}
    # Its words aren't the agenda's.
    assert parts({**HAMDEN_COMMENT, "deadline_words": "Written comments are due by noon on December 7"}, HAMDEN) == {"deadline"}
    # A date given with no words for it, or words that don't name a day ("2 business days"), or a date after the meeting.
    assert parts({**NONE, "deadline_date": "2026-12-08"}, HAMDEN) == {"deadline"}
    doc = "Please send written comments 2 business days or more in advance of the meeting."
    assert parts({**NONE, "deadline_words": "2 business days or more in advance of the meeting",
                  "deadline_date": "2026-12-04"}, doc) == {"deadline"}
    assert parts({**NONE, "deadline_words": "by noon on December 9, 2026", "deadline_date": "2026-12-09"},
                 "Comments by noon on December 9, 2026.") == {"deadline"}
    # A date that isn't one.
    assert parts({**HAMDEN_COMMENT, "deadline_date": "December 8"}, HAMDEN) == {"deadline"}


def test_a_deadline_must_be_about_comment_and_say_one_day_and_time():
    # An interpreter's deadline isn't written comment's.
    doc = "Requests for interpreters must be made by noon the day before the meeting."
    assert parts({**NONE, "deadline_words": doc[:-1], "deadline_date": "2026-12-07", "deadline_time": "12:00"}, doc) == {"deadline"}
    # Words with two times, or two days, don't say which is the deadline's.
    doc = "Comments by 5 p.m. The meeting begins at 7 p.m. on the day of the meeting"
    for time in ("17:00", "19:00"):
        assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-08", "deadline_time": time}, doc) == {"deadline"}
    doc = "Written comments by noon on December 7, after the hearing notice of December 1"
    assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-07", "deadline_time": "12:00"}, doc) == {"deadline"}
    # A time its words give and it leaves out would make the deadline last the whole day.
    doc = "Written comments by 1 p.m. on December 8, 2026."
    assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-08"}, doc) == {"deadline"}
    # A bare "4:30" could be morning or afternoon; "midnight" the day's start or its end.
    doc = "Written comments accepted until 4:30 on Monday, December 7."
    for time in ("04:30", "16:30"):
        assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-07", "deadline_time": time}, doc) == {"deadline"}
    doc = "Written comments accepted until midnight on December 7."
    assert parts({**NONE, "deadline_words": doc, "deadline_date": "2026-12-07", "deadline_time": "00:00"}, doc) == {"deadline"}


def test_a_part_that_is_not_text_is_dropped():
    assert parts({**NONE, "deadline_date": 20261208}, HAMDEN) == {"deadline"}
    assert parts({**NONE, "send_to": ["PublicInput@hamden.org"]}, HAMDEN) == {"send_to"}
    assert {p["part"] for p in factcheck.comment_problems({"comment": "PublicInput@hamden.org"}, HAMDEN)} == {
        "deadline", "send_to", "remote"}


def test_an_address_the_agenda_does_not_give_is_dropped():
    assert parts({**NONE, "send_to": "clerk@hamden.org"}, HAMDEN) == {"send_to"}
    # An address found only inside a longer one is another inbox.
    assert parts({**NONE, "send_to": "clerk@town.gov"}, "Write to deputyclerk@town.gov.") == {"send_to"}
    assert parts({**NONE, "send_to": "info@hamden.or"}, "Write to info@hamden.org now.") == {"send_to"}
    # A phone number or a room isn't a postal address.
    assert parts({**NONE, "send_to": "978-281-9720"}, "Call 978-281-9720.") == {"send_to"}
    assert parts({**NONE, "send_to": "Room 201, City Hall"}, "Room 201, City Hall") == {"send_to"}
    # An office named without its address isn't one to send to.
    assert parts({**NONE, "send_to": "the City Clerk's office"}, "Send comments to the City Clerk's office.") == {"send_to"}
    assert parts({**NONE, "send_to": "10 Main Street"}, HAMDEN) == {"send_to"}


def test_remote_comment_needs_the_agendas_words_for_it():
    # Words that only say how to watch aren't remote comment.
    assert parts({**NONE, "remote_words": "The meeting will be streamed live on YouTube"}, PORTLAND) == {"remote"}
    assert parts({**NONE, "remote_words": "Members of the public may join by Zoom and speak"}, PORTLAND) == {"remote"}
    # A way to watch and a way to comment in writing aren't remote comment.
    doc = "The meeting will be streamed online. Comments may be submitted in writing."
    assert parts({**NONE, "remote_words": doc}, doc) == {"remote"}


def checked(comment: dict, doc: str, source: str = "pdf") -> dict:
    record = {"headline": "", "summary": "", "items": [], "comment": comment}
    record["fact_check"] = factcheck.check(record, "agenda", [doc], meeting_date="2026-12-08")
    if source != "pdf":
        record["fact_check"]["source"] = source
    return record


def test_shown_keeps_only_what_the_check_found():
    record = checked({**HAMDEN_COMMENT, "deadline_time": "12:00", "send_to": "clerk@hamden.org"}, HAMDEN)
    # Noted, never failed: the summary is shown, without the parts not found.
    assert record["fact_check"]["result"] == "ok" and record["fact_check"]["comment_version"] == factcheck.COMMENT_VERSION
    assert factcheck.shown(record, record, "agenda")["comment"] == {"remote": True}
    record = checked(HAMDEN_COMMENT, HAMDEN)
    assert factcheck.shown(record, record, "agenda")["comment"] == {
        "deadline_date": "2026-12-08", "deadline_time": "13:00", "send_to": "PublicInput@hamden.org", "remote": True}
    # Nothing left, or nothing said: none.
    assert "comment" not in factcheck.shown(checked(NONE, HAMDEN), checked(NONE, HAMDEN), "agenda")
    # Unchecked (no text to look in, a scan's transcription, or a check from before comments were checked): none.
    for source in ("none", "ai"):
        unchecked = checked(HAMDEN_COMMENT, HAMDEN, source=source)
        assert "comment" not in factcheck.shown(unchecked, unchecked, "agenda")
    old = {**record, "fact_check": {k: v for k, v in record["fact_check"].items() if k != "comment_version"}}
    assert "comment" not in factcheck.shown(old, old, "agenda") and not factcheck.current(old)
    assert factcheck.current(record)
    no_check = {k: v for k, v in record.items() if k != "fact_check"}
    assert "comment" not in factcheck.shown(no_check, no_check, "agenda")
    # A translation shows the English record's checked comment.
    spanish = {**record, "headline": "Audiencias.", "comment": {**HAMDEN_COMMENT, "send_to": "x@y.org"}}
    assert factcheck.shown(spanish, record, "agenda", "es")["comment"]["send_to"] == "PublicInput@hamden.org"


def test_a_past_deadline_is_not_shown():
    zone = "America/New_York"
    comment = {"deadline_date": "2026-12-08", "deadline_time": "13:00", "send_to": "PublicInput@hamden.org", "remote": True}
    before = datetime(2026, 12, 8, 6, 0, tzinfo=ZoneInfo(zone))
    assert written_comment.for_page(comment, before, zone) == {
        "due": "2026-12-08", "at": "13:00", "send_to": "PublicInput@hamden.org", "email": True, "remote": True}
    # 1 p.m. in the town is 18:00 UTC: a build at 17:30 UTC is before it, one at 18:00 after.
    assert written_comment.for_page(comment, datetime(2026, 12, 8, 17, 30, tzinfo=ZoneInfo("UTC")), zone)["due"]
    after = written_comment.for_page(comment, datetime(2026, 12, 8, 18, 0, tzinfo=ZoneInfo("UTC")), zone)
    assert after == {"due": None, "at": None, "send_to": None, "email": False, "remote": True}
    assert written_comment.for_page({**comment, "remote": False}, datetime(2026, 12, 9, tzinfo=ZoneInfo(zone)), zone) is None
    # A deadline without a time lasts its whole day.
    day_only = {"deadline_date": "2026-12-08", "deadline_time": None}
    assert written_comment.for_page(day_only, datetime(2026, 12, 8, 23, 0, tzinfo=ZoneInfo(zone)), zone)["due"]
    # An address alone, never past; a postal address isn't a link.
    assert written_comment.for_page({"send_to": "9 Dale Avenue"}, before, zone)["email"] is False
    assert written_comment.for_page(None, before, zone) is None
