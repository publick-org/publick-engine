"""Whether a meeting is still on (pipeline/meeting_status.py), and the site never naming one as on that its page
says is off: a board's next meeting, and the built site's check of it and of the calendar file
(site_checks/still_on.py)."""

import re
import shutil
from datetime import date

from conftest import DATA_DIR
from jinja2 import Environment, FileSystemLoader

from pipeline import build_site, i18n, meeting_status
from pipeline.config import load_config
from site_checks import still_on


def meeting(**kw):
    return {"status": "scheduled", "listed": True, "correction": None, **kw}


def test_still_on():
    assert meeting_status.still_on(meeting())
    assert meeting_status.still_on({"status": "scheduled"}) and meeting_status.still_on({})
    assert meeting_status.still_on(meeting(correction={"doubtful": False, "start_time": "18:00"}))
    # "Rescheduled" can be the day a meeting moved to (pipeline/civicplus.py).
    assert meeting_status.still_on(meeting(status="rescheduled"))
    for off in (meeting(status="cancelled"), meeting(status="postponed"), meeting(listed=False),
                meeting(correction={"doubtful": True})):
        assert not meeting_status.still_on(off), off


def flags_on_the_page(m: dict) -> list[str]:
    """The words the meeting page's flags give (macros.html meeting_flags), in English."""
    e = Environment(loader=FileSystemLoader(str(build_site.ENGINE_DIR / "site" / "templates")), extensions=["jinja2.ext.i18n"])
    e.install_null_translations(newstyle=True)
    html = e.from_string('{% from "macros.html" import meeting_flags %}{{ meeting_flags(m) }}').render(m=m)
    return re.findall(r'<span class="flag">(.*?)</span>', html)


def test_flags_say_what_the_meeting_page_says():
    for m in (meeting(), meeting(status="cancelled"), meeting(status="postponed"), meeting(status="rescheduled"),
              meeting(correction={"doubtful": True}), meeting(listed=False, listing="city's meeting portal"),
              meeting(listed=False, listing="city calendar", correction={"doubtful": True}),
              meeting(status="cancelled", listed=False, listing="city calendar"),
              meeting(listed=False, source="drive", source_name="Gloucester Public Schools")):
        assert meeting_status.flags(m) == flags_on_the_page(m), m
    with i18n.use("es"):
        assert meeting_status.flags(meeting(status="cancelled")) == ["Cancelada"]
        assert meeting_status.flags(meeting(correction={"doubtful": True})) == ["Puede que no se realice"]


def test_a_boards_next_meeting_is_one_still_on():
    """A board's next meeting is never one cancelled or taken off the town's listing: on the day before the fixture's
    cancelled Licensing Board meeting, and its removed Committee for the Arts meeting, neither board has one."""
    config = load_config("gloucester")
    for lang in ("en", "es"):
        with i18n.use(lang):
            meetings = build_site.load_meetings(DATA_DIR, date(2026, 9, 27), config["summaries"]["model"])
        boards = {b["slug"]: b for b in meetings["boards"]}
        assert boards["licensing-board"]["meetings"][0]["status"] == "cancelled"
        assert not boards["committee-for-the-arts"]["meetings"][0]["listed"]
        assert boards["licensing-board"]["next"] is None and boards["committee-for-the-arts"]["next"] is None
        # Each says it has meetings to come, none of them still on, rather than that none are listed.
        assert boards["licensing-board"]["none_on"] and boards["committee-for-the-arts"]["none_on"]
        assert not any(b["none_on"] for b in meetings["boards"] if b["next"])
        assert all(meeting_status.still_on(b["next"]) for b in meetings["boards"] if b["next"])
        assert any(b["next"] for b in meetings["boards"])


EXPORT = {"a": meeting(url="https://x.publick.org/meetings/a/"),
          "b": meeting(url="https://x.publick.org/meetings/b/", status="cancelled"),
          "c": meeting(url="https://x.publick.org/meetings/c/", listed=False),
          "d": meeting(url="https://x.publick.org/meetings/d/", correction={"doubtful": True})}


def calendar(*events) -> str:
    lines = ["BEGIN:VCALENDAR"]
    for slug, status in events:
        url = f"https://x.publick.org/es/meetings/{slug}/"
        # Folded, as a long URL is in the file.
        lines += ["BEGIN:VEVENT", f"URL:{url[:20]}\r\n {url[20:]}", "DTSTART;VALUE=DATE:20261103", f"STATUS:{status}",
                  "END:VEVENT"]
    return "\r\n".join(lines + ["END:VCALENDAR", ""])


def test_the_check_finds_a_confirmed_event_for_a_meeting_that_is_off():
    assert still_on.calendar_problems(calendar(("a", "CONFIRMED"), ("b", "CANCELLED"), ("c", "CANCELLED"),
                                               ("d", "TENTATIVE"), ("gone", "CONFIRMED")), EXPORT) == []
    problems = still_on.calendar_problems(calendar(("b", "CONFIRMED"), ("c", "CONFIRMED"), ("d", "CONFIRMED")), EXPORT)
    assert len(problems) == 3
    assert "status cancelled" in problems[0] and "not listed" in problems[1] and "doubtful" in problems[2]


def test_the_check_finds_a_next_meeting_that_is_off():
    page = '<p class="lede" data-next-meeting="/meetings/{}/"><a href="/es/meetings/{}/">Next</a></p>'
    assert still_on.next_meeting_problems(page.format("a", "a"), EXPORT) == []
    assert still_on.next_meeting_problems("<p>No upcoming meeting listed</p>", EXPORT) == []
    for slug in ("b", "c", "d", "missing"):
        [problem] = still_on.next_meeting_problems(page.format(slug, slug), EXPORT)
        assert f"/meetings/{slug}/" in problem


def test_the_check_passes_the_built_site_and_fails_one_that_names_a_meeting_off(site_dir, tmp_path):
    assert still_on.site_problems(site_dir, ["", "/es"]) == []
    site = tmp_path / "site"
    for rel in ("data/meetings.json", "meetings/calendar.ics", "meetings/boards/licensing-board/index.html"):
        (site / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(site_dir / rel, site / rel)
    assert still_on.site_problems(site, [""]) == []
    ics = site / "meetings" / "calendar.ics"
    text = ics.read_bytes().decode()
    cancelled = text.index("UID:2026-09-28-licensing-board.")
    end = text.index("END:VEVENT", cancelled)
    ics.write_bytes((text[:cancelled] + text[cancelled:end].replace("STATUS:CANCELLED", "STATUS:CONFIRMED")
                     + text[end:]).encode())
    board = site / "meetings" / "boards" / "licensing-board" / "index.html"
    board.write_text(board.read_text(encoding="utf-8").replace(
        "<h1>", '<p data-next-meeting="/meetings/2026-09-28-licensing-board/"></p><h1>', 1), encoding="utf-8")
    problems = still_on.site_problems(site, [""])
    assert len(problems) == 2
    assert problems[0].startswith("/meetings/calendar.ics: ") and "2026-09-28-licensing-board" in problems[0]
    assert problems[1].startswith("/meetings/boards/licensing-board/: ") and "status cancelled" in problems[1]
