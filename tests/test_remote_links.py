"""pipeline/remote_links.py: a meeting's link to join it online, as it's read from its listings."""

import pytest

from pipeline import listings
from pipeline.remote_links import cleaned


@pytest.mark.parametrize("given, expected", [
    # A space pasted into the host, written %20 (Gloucester's Shellfish Advisory Commission), as typed, or a no-break one.
    ("https://gloucester-ma-%20gov.zoom.us/j/88302164094", "https://gloucester-ma-gov.zoom.us/j/88302164094"),
    ("https://gloucester-ma- gov.zoom.us/j/88302164094", "https://gloucester-ma-gov.zoom.us/j/88302164094"),
    ("https://us02web.zoom.us /j/89392321287?pwd=abc", "https://us02web.zoom.us/j/89392321287?pwd=abc"),
    # A good link is kept as it is, its path and query too, a space in them included.
    ("https://us02web.zoom.us/j/89392321287?pwd=a%20b", "https://us02web.zoom.us/j/89392321287?pwd=a%20b"),
    ("  https://teams.microsoft.com/l/meetup-join/19%3ameeting  ", "https://teams.microsoft.com/l/meetup-join/19%3ameeting"),
    ("HTTPS://meet.google.com:443/abc-defg-hij", "https://meet.google.com:443/abc-defg-hij"),
    # Typed without its scheme, or with a zero-width space in the host.
    ("us02web.zoom.us/j/89392321287", "https://us02web.zoom.us/j/89392321287"),
    ("https://us02web\u200b.zoom.us/j/1", "https://us02web.zoom.us/j/1"),
    # A host that still can't be one: another character, a hyphen at a label's end, no top-level domain, a number.
    ("https://gloucester_ma.zoom.us/j/1", None),
    ("https://gloucester-ma-.zoom.us/j/1", None),
    ("https://zoom/j/1", None),
    ("https://10.0.0.1/j/1", None),
    ("https://zoom.us:99999/j/1", None),
    # Not a web address, credentials in it, or nothing.
    ("zoommtg://zoom.us/join?confno=1", None),
    ("https://user:pass@zoom.us/j/1", None),
    ("Meeting ID 883 0216 4094", None),
    ("", None),
    (None, None),
])
def test_a_link_is_cleaned_or_left_out(given, expected):
    assert cleaned(given) == expected


def test_a_name_in_another_script_is_a_host():
    assert cleaned("https://bücher.example/j/1") == "https://bücher.example/j/1"


def test_one_listings_mistyped_link_doesnt_hide_anothers():
    """Put together, a meeting's link is the first of its listings' that's an address; alone, its own cleaned."""
    first = {"id": "1", "first_seen": "2026-12-01", "start_time": "18:00", "remote_url": "https://bad_host.zoom.us/j/1"}
    second = {"id": "2", "first_seen": "2026-12-02", "remote_url": "https://city.zoom.us/j/2"}
    for m in (first, second):
        m.update(date="2026-12-15", body="Shellfish Advisory Commission", title="Shellfish Advisory Commission",
                 last_seen="2026-12-10", agendas=[], minutes=[], history=[], slug=f"2026-12-15-shellfish-{m['id']}")
    assert listings.combine([first, second], "same_time")["remote_url"] == "https://city.zoom.us/j/2"
    assert listings.combine([first], "same_time")["remote_url"] is None
    store = {"13101": {**second, "id": "13101", "remote_url": "https://gloucester-ma-%20gov.zoom.us/j/88302164094"}}
    meetings, _ = listings.combined(store, ledger=None, town="Gloucester")
    assert meetings["13101"]["remote_url"] == "https://gloucester-ma-gov.zoom.us/j/88302164094"
