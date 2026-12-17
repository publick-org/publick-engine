"""A meeting's packet: the papers that go with its agenda (reports, memos, plans, applications), posted as a file of
its own beside the agenda.

A packet is kept for reading and searching, never summarized. The daily run doesn't download it: a reader records
its address on the meeting as packet_url (FIELD), and the document archive (pipeline/document_archive.py) downloads
it after the meeting, within its own limits, keeps its text (by text extraction, or OCR for a scan), and lists it
as a document of kind "packet", so the town's search file (pipeline/fulltext_index.py) holds it and the meetings
server's search_documents and get_document_text serve it. A meeting's agenda, minutes and summary are as they were:
where a town posts only a packet, and a reader takes it for the agenda (as it did before packets were kept), it's
still the agenda, and isn't kept again as a packet (wanted_url()).

A reader sees a packet in one of two ways:

- in the meeting's own listing: a CivicClerk event's "Agenda Packet" file, a PrimeGov meeting's "Packet", an IQM2
  row's "Agenda Packet", the "Packet" in an Agenda Center row's Download menu, a Revize row's packet cell, a link
  page's "Packet" link. The reader sets packet_url on the meeting it records.
- in a listing of its own, apart from the meetings: an Archive Center collection of a board's packets, or packets
  filed among its agendas ("December 3, 2026 Packet"), a district's library of files. Each gives its board and date,
  and attach() records it on the town's meeting of that board that day. One that no recorded meeting matches, or
  that two meetings of the board that day could be (at two times, or one special and one not), is skipped and
  counted, not guessed at.
"""

from __future__ import annotations

import re

from pipeline import identity

FIELD = "packet_url"
# The packet attach() recorded on a meeting, from a listing of packets apart from its meetings': while it's still the
# meeting's packet, a packet that listing gives for the meeting later replaces it.
LISTED = "listed_packet_url"
# A label or file name that says it's a packet ("Agenda Packet", "Board Packet", "December 3, 2026 Packet").
PACKET = re.compile(r"\bpackets?\b", re.I)
# Statuses that say a meeting won't take place on its date (pipeline/meeting_status.py CALLED_OFF).
CALLED_OFF = ("cancelled", "postponed")
# How many skipped packets a reader's status names, as examples: the counts are whole.
EXAMPLES = 10


def is_packet(label: str | None) -> bool:
    """Whether a label or file name says it's a packet."""
    return bool(label and PACKET.search(label))


def agenda_urls(meeting: dict) -> set[str]:
    """The addresses a meeting's agenda is at: its link, and each saved agenda's (source_url)."""
    found = {meeting.get("agenda_url")} | {a.get("source_url") for a in meeting.get("agendas") or []}
    return {u for u in found if u}


def wanted_url(meeting: dict) -> str | None:
    """The meeting's packet to keep, or None: its packet_url, unless that's the meeting's agenda (a town that posts
    one file, which a reader saved or linked as the agenda)."""
    url = meeting.get(FIELD)
    return url if url and url not in agenda_urls(meeting) else None


def with_packet(fields: dict, url: str | None) -> dict:
    """A reader's fields for a meeting, with the packet's address, where there is one and it isn't the agenda's
    (fields' agenda_url)."""
    if url and url != fields.get("agenda_url"):
        fields[FIELD] = url
    return fields


def candidates(store: dict, board: str, day: str, town: str = "", special: bool | None = None) -> list[dict]:
    """The recorded meetings a packet of board on day could be: that board's (compared as identity.board_key does)
    that day, not called off; with special given, only those that are (or aren't) a special meeting, where any is."""
    key = identity.board_key(board, town)
    found = [m for m in store.values() if m.get("date") == day and m.get("status", "scheduled") not in CALLED_OFF
             and identity.board_key(m.get("body") or "", town) == key]
    if special is not None:
        found = [m for m in found if bool(m.get("special")) == special] or found
    return found


def one_meeting(found: list[dict]) -> bool:
    """Whether the recorded listings are all of one meeting, as far as a packet's board and date can tell: at most
    one start time among them, and all special or none. Two times, or a special and a regular meeting, are two
    meetings a packet could be."""
    times = {m.get("start_time") for m in found if m.get("start_time")}
    return len(times) <= 1 and len({bool(m.get("special")) for m in found}) == 1


def attach(store: dict, packets: list[dict], town: str = "") -> dict:
    """Record each packet ({"board", "date", "url"}, with "special" where its listing says) on the town's recorded
    meeting of its board that day: the first recorded of that meeting's listings (identity.first_recorded, the one
    its page is made from). A packet is skipped, and counted, where its date can't be read ("undated"), no meeting
    matches ("unmatched"), more than one meeting could be its ("ambiguous"), or the meeting already has another
    packet: from its own listing, or from this one this time ("has_own"). One this function recorded before (LISTED)
    is replaced: the packet posted again, under a new address. One already recorded is counted as such ("known"). Returns the counts,
    with up to EXAMPLES of the skipped, by why, for the reader's status."""
    counts = {"attached": 0, "known": 0, "undated": 0, "unmatched": 0, "ambiguous": 0, "has_own": 0}
    skipped: dict[str, list[str]] = {}
    attached: set[str] = set()
    for packet in packets:
        url, day = packet.get("url"), packet.get("date")
        why = None
        if not url:
            continue
        if not day:
            why = "undated"
        else:
            found = candidates(store, packet.get("board") or "", day, town, packet.get("special"))
            if not found:
                why = "unmatched"
            elif any(m.get(FIELD) == url for m in found):
                # Recorded from this listing: a second packet for the meeting in it doesn't replace it.
                attached.update(m["id"] for m in found if m.get(FIELD) == url == m.get(LISTED))
                counts["known"] += 1
                continue
            elif any(url in agenda_urls(m) for m in found):
                continue  # the meeting's agenda, posted where its packets are: not a packet of its own
            elif not one_meeting(found):
                why = "ambiguous"
            else:
                meeting = min(found, key=identity.first_recorded)
                if meeting.get(FIELD) and (meeting.get(LISTED) != meeting[FIELD] or meeting["id"] in attached):
                    why = "has_own"
                else:
                    # A packet this listing gave before, posted again under a new address, is replaced.
                    meeting[FIELD] = meeting[LISTED] = url
                    attached.add(meeting["id"])
                    counts["attached"] += 1
                    continue
        counts[why] += 1
        names = skipped.setdefault(why, [])
        if len(names) < EXAMPLES:
            names.append(f"{packet.get('board') or '?'} {day or '(no date)'}: {packet.get('title') or url}")
    return {**counts, **({"skipped": skipped} if skipped else {})}
