"""A city council's roll call votes from the open feed on its Drupal website, placed at the meetings they were taken at.

boston.gov publishes the City Council's roll calls as a feed (/rest/rollcall/experiment/json), each a record with:
- "COB ID": the roll call's node id on the site ("16691006"), the same sequence of ids its meeting notices have;
- "Docket Number": the docket voted on ("2208");
- "Original Docket Text": the clerk's record of the action, ending with the tally and names: "... On motion of
  Councilor Santana, the order was passed: yeas 13 (Breadon, Coletta Zapata, ...)." Some record more than one vote
  on the docket (an amendment, then the order; a vote reconsidered); older ones give counts alone ("yeas 13").
- "AI Generated Title": the city's own short title, labeled beta: kept, never shown as the record.

A record has no date. Its meeting is found from the meetings the town's notices reader records
([drupal_meetings]): the board's meetings ([drupal_votes] board) whose agenda, typed into the notice as discussion
topics, lists the docket. agenda_items() reads a docket from the start of an agenda paragraph ("2208 Message and
order ..."), by [drupal_votes] agenda_item. A docket is listed when it's filed and again when it's taken up (a
committee's report), and numbers start again each year, so place() narrows it down:

- A meeting whose notice was posted after the roll call (a later node id) isn't its meeting: that keeps one year's
  roll calls off the next year's meetings, whose notices are all posted in January.
- Of the meetings left that had been held, the roll call's is the latest that lists the docket (a docket comes
  back to the agenda for its vote), or the usual meeting of the roll calls entered with it (below) where that lists
  it: a docket adopted the day it's filed can be listed again at the next meeting.
- The clerk enters each meeting's roll calls together, after it, in the order taken: a run of node ids (gaps of at
  most BATCH_GAP). A roll call whose latest listing is earlier than one before it in the run, or more than
  BATCH_DAYS from the run's usual meeting (the one most of its roll calls are placed at), is a docket taken up from somewhere the agenda doesn't list it (the
  council's legislative calendar), at a meeting the agenda can't say: it's left unplaced. So is one whose docket
  no listed meeting has.

Each vote's groups are kept as the clerk names them (Yea, Nay, Present, Not present, Absent), each with its count
and names; they're checked against the body's members on the meeting page, as the minutes' roll calls are
(pipeline/votes.py check()). This module has the parts that need no network or storage; the run is
pipeline/fetch_drupal_votes.py.
"""

from __future__ import annotations

import copy
import html
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

# Where a run keeps the roll calls it placed, by meeting, under data/meetings (pipeline/fetch_drupal_votes.py).
VOTES_FILE = "drupal_votes.json"
# The feed's fields.
ID, DOCKET, TEXT, TITLE = "COB ID", "Docket Number", "Original Docket Text", "AI Generated Title"
# Where one entry of the clerk's roll calls ends: the next roll call's id is at most this many ids after the last.
BATCH_GAP = 100
# How far from the usual meeting of a run of roll calls one of them may be placed: a run can hold two meetings'
# roll calls, a week apart.
BATCH_DAYS = 7
# A docket's number at the start of an agenda paragraph ("2208 Message and order ...").
AGENDA_ITEM = r"^(\d{4})\b"
# How much of the clerk's record a meeting page shows above its tallies, in characters.
TEXT_CHARS = 400

# A group of a tally ("yeas 12 (Breadon, ...)", "not present 1 (Pepén)", "nays 0"), and its label.
GROUP = re.compile(r"\b(not present|yeas?|nays?|present|absent)\s+(\d{1,2})\b(?:\s*\(([^()]*)\))?", re.I)
LABELS = {"yea": "Yea", "yeas": "Yea", "nay": "Nay", "nays": "Nay", "present": "Present",
          "not present": "Not present", "absent": "Absent"}
# Between one group and the next.
BETWEEN = re.compile(r"[\s,;]*(?:and\s+)?")
# Where the clause a tally follows begins ("The report was accepted; the order was passed: yeas ...").
CLAUSE_START = re.compile(r".*(?:[.;:](?=\s)|^)", re.S)
FAILED = re.compile(r"\bnot\s+(?:adopted|passed?|prevail(?:ed)?|accepted|confirmed|approved)\b|\bfailed\b|\bdid not\b"
                    r"|\brejected\b", re.I)
PASSED = re.compile(r"\b(?:passed|adopted|prevailed|confirmed|accepted|approved|granted|carried)\b", re.I)


def clean(text) -> str:
    """The feed's text, its entities read ("Pep&eacute;n") and its spacing made single."""
    return re.sub(r"\s+", " ", html.unescape(str(text or ""))).strip()


def split_names(text: str | None) -> list[str]:
    text = re.sub(r",?\s+and\s+", ", ", (text or "").strip().rstrip(","))
    return [n.strip() for n in text.split(",") if n.strip()]


def tallies(text: str) -> list[dict]:
    """Each vote the clerk's text records, in order: the clause it follows, as worded ("the order was passed"),
    whether that says it passed or failed (None where it says neither: "Councilors polled"), and its groups,
    each with its label, count and names (none where only a count is given). A vote begins at its yeas."""
    out, done = [], 0
    for start in GROUP.finditer(text):
        if start.start() < done or LABELS[start.group(1).lower()] != "Yea":
            continue
        groups, m = [], start
        while m:
            label = LABELS[m.group(1).lower()]
            if any(g["label"] == label for g in groups):
                break   # the next vote's yeas, with nothing between
            groups.append({"label": label, "count": int(m.group(2)), "names": split_names(m.group(3))})
            end = m.end()
            m = GROUP.match(text, BETWEEN.match(text, end).end())
        before = text[done:start.start()].rstrip(" :;,")
        clause = before[CLAUSE_START.match(before).end():].strip(" :;,")
        result = "failed" if FAILED.search(clause) else "passed" if PASSED.search(clause) else None
        out.append({"outcome": clause or None, "result": result, "groups": groups,
                    "quote": text[start.start():end]})
        done = end
    return out


def parse_feed(records, errors: list) -> list[dict]:
    """The feed's roll calls, each with its id (a number), docket (a number), the clerk's text, the city's title,
    and its votes (tallies()). A record that can't be read (no id or docket) is reported in `errors`."""
    if not isinstance(records, list):
        raise ValueError("the roll call feed isn't a list of records")
    out = []
    for record in records:
        if not isinstance(record, dict):
            errors.append(f"a roll call that isn't a record: {str(record)[:80]!r}")
            continue
        rid, docket = str(record.get(ID) or "").strip(), str(record.get(DOCKET) or "").strip()
        if not rid.isdigit() or not docket.isdigit():
            errors.append(f"a roll call without a {ID} and {DOCKET}: {str(record)[:120]!r}")
            continue
        text = clean(record.get(TEXT))
        out.append({"id": int(rid), "docket": docket, "text": text, "title": clean(record.get(TITLE)) or None,
                    "votes": tallies(text)})
    return out


def agenda_items(paragraphs: list[str] | None, pattern: str = AGENDA_ITEM) -> list[int]:
    """The dockets an agenda lists, by their number at the start of a paragraph, in order, each once."""
    found = re.compile(pattern)
    out = []
    for p in paragraphs or []:
        m = found.match(clean(p))
        if m and m.group(1).isdigit() and int(m.group(1)) not in out:
            out.append(int(m.group(1)))
    return out


def batches(roll_calls: list[dict], gap: int = BATCH_GAP) -> list[list[dict]]:
    """The roll calls in runs of ids, each run the clerk's entry of a meeting's (or two's), in order."""
    out = []
    for rc in sorted(roll_calls, key=lambda r: r["id"]):
        if out and rc["id"] - out[-1][-1]["id"] <= gap:
            out[-1].append(rc)
        else:
            out.append([rc])
    return out


def listed_at(rc: dict, meetings: list[dict], today: str) -> list[dict]:
    """The meetings held by today, their notices posted before the roll call, whose agendas list its docket."""
    docket = int(rc["docket"])
    return [m for m in meetings if docket in m["items"] and m["notice_id"] < rc["id"] and m["date"] <= today]


def latest(found: list[dict]) -> dict | None | bool:
    """The latest of these meetings; None for none, False where two are the same day."""
    if not found:
        return None
    day = max(m["date"] for m in found)
    on_day = [m for m in found if m["date"] == day]
    return on_day[0] if len(on_day) == 1 else False


def place(roll_calls: list[dict], meetings: list[dict], today: str, gap: int = BATCH_GAP,
          days: int = BATCH_DAYS) -> tuple[dict[str, list[dict]], Counter]:
    """Each roll call placed at its meeting (see the module's notes): the roll calls of each meeting by its id, in
    the order taken; and how many were placed, and why the others weren't ("not_listed": no listed meeting's agenda
    has the docket; "two_meetings": two the same day do; "out_of_order": its meeting doesn't fit the roll calls
    entered with it; "before": entered before the first meeting's notice was posted), for the run's status.
    meetings: each with its id, notice_id (a number), date and items (agenda_items())."""
    placed, counts = {}, Counter()
    first = min((m["notice_id"] for m in meetings), default=None)
    if first is not None:
        counts["before"] = sum(1 for rc in roll_calls if rc["id"] < first)
        roll_calls = [rc for rc in roll_calls if rc["id"] >= first]
    for run in batches(roll_calls, gap):
        found = [(rc, listed_at(rc, meetings, today)) for rc in run]
        dates = Counter(m["date"] for _, f in found if (m := latest(f)))
        usual = max(dates, key=lambda d: (dates[d], d)) if dates else None
        last = None
        for rc, f in found:
            # The run's usual meeting where it lists the docket: a docket voted then and listed again at a later
            # meeting (adopted on the day it was filed, then on the next agenda) is still that meeting's.
            m = latest([x for x in f if x["date"] == usual]) or latest(f)
            if m is None:
                counts["not_listed"] += 1
                continue
            if m is False:
                counts["two_meetings"] += 1
                continue
            near = abs((date.fromisoformat(m["date"]) - date.fromisoformat(usual)).days) <= days
            if not near or (last is not None and m["date"] < last):
                counts["out_of_order"] += 1
                continue
            last = m["date"]
            counts["placed"] += 1
            placed.setdefault(m["id"], []).append(rc)
    return placed, counts


def node_url(settings: dict, rid: int) -> str:
    """A roll call's page on the city's website."""
    return f"{settings['site_url'].rstrip('/')}/node/{rid}"


def shown_text(text: str, chars: int = TEXT_CHARS) -> str:
    """The clerk's record as a meeting page shows it above the tallies: up to the clause its first vote follows
    (which is shown with that vote), cut at a word with "…" past `chars`."""
    m = next((g for g in GROUP.finditer(text) if LABELS[g.group(1).lower()] == "Yea"), None)
    if m:
        before = text[:m.start()].rstrip(" :;,")
        text = before[:CLAUSE_START.match(before).end()]
    text = text.rstrip(" :;,")
    if len(text) > chars:
        text = text[:chars].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


def placed_votes(data_dir: Path) -> dict:
    """The roll calls the last run placed (VOTES_FILE): {"page_url": ..., "meetings": {record id: [roll call, ...]}},
    or none placed where there's no file."""
    path = data_dir / "meetings" / VOTES_FILE
    found = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"page_url": found.get("page_url"), "meetings": found.get("meetings") or {}}


def shown(roll_calls: list[dict], members: list[str]) -> tuple[list[dict], int]:
    """The roll calls a meeting page shows, each with only its checked votes (pipeline/votes.py check(): each
    group's count matches its names, every name is one member, and no member is named twice); and how many votes
    it holds back. One that gives counts alone ("yeas 13") names no one, so it's held back too."""
    from pipeline import votes
    out, held = [], 0
    for rc in roll_calls:
        checked = [votes.check(copy.deepcopy(v), members) for v in rc.get("votes") or []]
        held += sum(1 for v in checked if not v["checked"])
        if any(v["checked"] for v in checked):
            out.append({**rc, "votes": [v for v in checked if v["checked"]]})
    return out, held


def check(config: dict) -> None:
    """A town's [drupal_votes] table, checked when its config is loaded."""
    settings = config.get("drupal_votes")
    if settings is None:
        return
    where = f"[drupal_votes] in config/{config['slug']}.toml"
    if "drupal_meetings" not in config:
        raise SystemExit(f"{where} places roll calls at the meetings [drupal_meetings] records: the town needs it too.")
    missing = [key for key in ("feed_url", "page_url", "board") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the roll call feed's address, the page that links it, "
                         "and the board whose meetings they're taken at.")
    for key in ("feed_url", "page_url"):
        if not re.match(r"https?://[^/\s]+", str(settings[key])):
            raise SystemExit(f'{where}: {key} must be a web address, like "https://www.boston.gov/rest/rollcall/'
                             'experiment/json".')
    try:
        pattern = re.compile(str(settings.get("agenda_item", AGENDA_ITEM)))
    except re.error as e:
        raise SystemExit(f"{where}: agenda_item isn't a regular expression: {e}") from None
    if pattern.groups != 1:
        raise SystemExit(f"{where}: agenda_item must have one group, the docket's number, like {AGENDA_ITEM!r}.")
    for key in ("batch_gap", "batch_days"):
        if key in settings and (not isinstance(settings[key], int) or isinstance(settings[key], bool)
                                or settings[key] < 1):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")

