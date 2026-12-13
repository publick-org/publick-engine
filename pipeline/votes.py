"""Roll call votes, read from a minutes PDF's own text, without AI.

Read from the minutes of a body listed in the town's [officials] table (its
"board", or its name, is the meeting's board), and kept with the minutes'
summary record. A vote is kept only as the minutes record it: each group ("Yea", "Nay",
"Recused", ...) with its stated count and the members it names, checked
against the body's members (the town's [officials] list). A roll call whose
counts don't match its names, or that names someone who isn't a member, or
the same member twice, is kept as unchecked and never shown. A member the
minutes don't name in a vote is "not recorded", never absent or yes. A voice
or "unanimous" vote names no one, so it isn't a roll call here.

The minutes' layout depends on the software that made them (pdftext.STYLES),
so a reader is written once per style and used for every town on it.
Legistar's (Malden's City Council) reads:

    A motion was made by Councillor Sica, seconded by Councillor Simonelli, to grant ...
    The motion carried by the following vote:
    Yea: 10 - Colon Hayes, Condon, Crowe, Linehan, McDonald, Sica, Simonelli,
    Taylor, Winslow and Luong
    Nay: 1 - O'Malley

A town shows its checked roll calls on its meeting pages once its config
says so ([votes] show = true; shown()). To check every vote read against its
minutes first:

    python -m pipeline.votes [--town malden]
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

from pipeline import pdftext
from pipeline.officials import slugify

# Bump when the reading rules change, so minutes are read again.
# 2: a numbered section heading ends the item before it (a consent agenda's or adjournment's vote has no paper).
# 3: each roll call's page in the minutes, and its item's description as the minutes give it; an item begins only
#    at a paper number alone on its line, not at an attachment named for a paper.
VERSION = 3
# Votes read by rules before this aren't shown: version 1 gave a vote under a section with no paper of its own
# the last paper's number.
SHOWN_FROM = 2
# The most of an item's description a vote is shown with, in characters.
SUBJECT_CHARS = 300

LABELS = ("Yea", "Nay", "Abstain", "Recused", "Absent", "Present", "Excused", "Non-Voting")
GROUP = re.compile(r"^(%s)\s*:\s*(\d+)\s*-\s*(.*)$" % "|".join(LABELS))
# A motion runs to the end of its sentence (not "Mr." or "St.").
MOTION = re.compile(r"A motion was made by\b.*?(?:(?<!\b(?:Mr|Ms|Dr|St|No))(?<!\bMrs|\bAve)\.(?=\s+[A-Z])|$)")
OUTCOME = re.compile(r"The motion (carried|failed|passed)\b[^.:]*?\bvote\s*[.:]?", re.I)
# An item's paper number, alone in its column ("224-26"): not an attachment's name that starts with one
# ("263-26 cottage bakery comment"), which may be another paper's.
ITEM = re.compile(r"^(\d{1,4}-\d{2})$")
# A numbered section of the meeting, in capitals: "6. CONSENT AGENDA", "12. ADJOURNMENT". Not a numbered
# list inside an item ("1. The elimination of ..."), which isn't in capitals.
SECTION = re.compile(r"^\d{1,2}\.\s+([A-Z][^a-z]*)$")
SENTENCE = re.compile(r"[^.]*\.")
# Where an item's description ends: its sponsors, attachments, a motion, or what was done with it.
SUBJECT_END = re.compile(r"^(?:Sponsors|Attachments|Indexes|Enactment No)\s*:|^A motion was made\b|^This \w+ (?:was|were)\b")


def members_for(config: dict, board: str) -> list[str]:
    """The members of the [officials] body whose meetings these are, or [] (no roll calls read)."""
    for body in config.get("officials", {}).get("bodies", []):
        if slugify(body.get("board", body.get("name", ""))) == slugify(board):
            return [m["name"] for m in body.get("members", []) if m.get("name")]
    return []


def show(config: dict) -> bool:
    """Whether the town's meeting pages show the roll calls read from its minutes ([votes] show, false unless set)."""
    value = config.get("votes", {}).get("show", False)
    if not isinstance(value, bool):
        raise SystemExit(f"[votes] show in config/{config.get('slug', '<town>')}.toml must be true or false, not {value!r}.")
    return value


def shown(record: dict | None, members: list[str]) -> tuple[list[dict], int] | None:
    """The roll calls a meeting page shows from its minutes' record, in the order the minutes give them, and how
    many it holds back (unchecked: their counts and names don't agree, or a name isn't one member); None where
    the record's votes aren't shown at all: not read, read by rules before SHOWN_FROM, or read against other
    members than the body's (they're read again on the next run). A vote by voice or "unanimous" names no one,
    so it's no roll call here; a recording's summary has none."""
    if (not record or record.get("kind") != "minutes" or record.get("is_minutes") is False or "votes" not in record
            or (record.get("votes_version") or 0) < SHOWN_FROM or not members or record.get("votes_members") != members):
        return None
    checked = [v for v in record["votes"] if v.get("checked")]
    return checked, len(record["votes"]) - len(checked)


def current(record: dict, members: list[str]) -> bool:
    """Whether the record's votes (minutes only) were read by these rules, against these members."""
    return record.get("kind") != "minutes" or not members or (record.get("votes_version") == VERSION and record.get("votes_members") == members)


def read(record: dict, pdf: bytes | pdftext.Pdf, members: list[str]) -> dict:
    """The minutes' record with its roll calls, read against the members (pdf: its bytes, or a pdftext.Pdf read once)."""
    if not members or record.get("kind") != "minutes":
        return record
    return {**record, "votes": roll_calls(pdf, members), "votes_version": VERSION, "votes_members": members}


def fold(text: str) -> str:
    """Compare names without accents, curly quotes, case, or spacing."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip().lower()


def split_names(text: str) -> list[str]:
    text = re.sub(r",?\s+and\s+", ", ", text.strip().rstrip(","))
    return [n.strip() for n in text.split(",") if n.strip()]


def member_for(name: str, members: list[str]) -> str | None:
    """The member a surname in the minutes names: the one whose full name ends with it."""
    found = [m for m in members if fold(m) == fold(name) or fold(m).endswith(" " + fold(name))]
    return found[0] if len(found) == 1 else None


def _names_x(row: dict) -> float | None:
    """Where a group line's names start: the word after "Yea: 10 -"."""
    words = row["text"].split()
    for k, w in enumerate(words[:-1]):
        if w == "-" or w.endswith("-") and w[:-1].isdigit():
            return row["xs"][k + 1]
    return None


def roll_calls(pdf: bytes | pdftext.Pdf, members: list[str]) -> list[dict]:
    """Every roll call in a supported style's minutes, each checked against the members (none for
    a PDF whose text can't be read, as pdftext.readable and page_texts treat it)."""
    pdf = pdftext.read(pdf)
    if pdftext.style(pdf) != "legistar":
        return []
    try:
        rows = pdftext.lines(pdf)
    except pdftext.Unreadable:  # noted in the Pdf's failures as it was raised
        return []
    rows, _ = pdftext._drop_running(rows)
    for r in rows:
        r["text"] = r["text"].strip()

    votes, item, subject, section, before, i = [], None, None, None, [], 0
    while i < len(rows):
        text = rows[i]["text"]
        # A vote belongs to the paper it follows, within its section: one under a section with no paper of
        # its own before it (the consent agenda, adjournment) has none, never the last section's.
        if SECTION.match(text):
            item, subject, section, before = None, None, SECTION.match(text).group(1).strip(), []
        if ITEM.match(text):
            item, subject, before = ITEM.match(text).group(1), _subject(rows, i), []
        if not GROUP.match(text):
            before.append(text)
            i += 1
            continue
        # A roll call: its groups, one after another. A group's names wrap onto lines that
        # start where its first name does; anything else (the next item, a note, a header)
        # ends it.
        groups, quote, j = [], [], i
        while j < len(rows) and GROUP.match(rows[j]["text"]):
            row = rows[j]
            label, count, names = GROUP.match(row["text"]).groups()
            quote.append(row["text"])
            x, last, j = _names_x(row), row, j + 1
            while j < len(rows) and x is not None:
                k = _skip_page_top(rows, j, last)
                nxt = rows[k] if k < len(rows) else None
                if not nxt or abs(nxt["x"] - x) > 3 or GROUP.match(nxt["text"]) \
                        or (nxt["page"] == last["page"] and last["y"] - nxt["y"] > 1.8 * nxt["size"]):
                    break
                names += " " + nxt["text"]
                quote.append(nxt["text"])
                last, j = nxt, k + 1
            groups.append({"label": label, "count": int(count), "names": split_names(names)})
            k = _skip_page_top(rows, j, last)
            if k < len(rows) and GROUP.match(rows[k]["text"]):
                j = k
        # What was voted on, and how it came out: the text since the item began (or since the
        # last roll call), as the minutes word it.
        context = " ".join(before)
        motions = list(MOTION.finditer(context))
        motion = motions[-1] if motions else None
        outcome = OUTCOME.search(context, motion.end() if motion else 0)
        notes = SENTENCE.findall(context[outcome.end():]) if outcome else []
        votes.append(check({
            "item": item,
            "subject": subject,
            "section": section,
            # The page of the minutes its first group is on, counted from 1.
            "page": rows[i]["page"] + 1,
            "motion": motion.group(0).strip() if motion else None,
            "outcome": outcome.group(0).strip() if outcome else None,
            "result": outcome.group(1).lower() if outcome else None,
            "notes": [n.strip() for n in notes if n.strip()],
            "groups": groups,
            "quote": "\n".join(quote),
        }, members))
        before, i = [], j
    return votes


def _subject(rows: list[dict], i: int) -> str | None:
    """The item's description as the minutes give it, beside its paper number (row i): its lines in one column,
    onto the next page past its running header, to its sponsors, attachments, motion, or what was done with it;
    cut at a word, with "…", past SUBJECT_CHARS. None where the paper number has nothing after it."""
    lines, j, x, last = [], i + 1, None, rows[i]
    while j < len(rows):
        j = _skip_page_top(rows, j, last)
        if j >= len(rows):
            break
        row = rows[j]
        if GROUP.match(row["text"]) or ITEM.match(row["text"]) or SECTION.match(row["text"]) \
                or SUBJECT_END.match(row["text"]):
            break
        if x is None:
            x = row["x"]
        elif abs(row["x"] - x) > 3:
            break
        lines.append(row["text"])
        last, j = row, j + 1
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(text) > SUBJECT_CHARS:
        text = text[:SUBJECT_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text or None


def _skip_page_top(rows: list[dict], j: int, last: dict) -> int:
    """j, or past the lines topping a new page that aren't at the vote's margins (a running
    header the cleanup kept because it's only on some pages)."""
    if j >= len(rows) or rows[j]["page"] == last["page"]:
        return j
    page, k = rows[j]["page"], j
    while k < len(rows) and rows[k]["page"] == page and k - j < 4 and not GROUP.match(rows[k]["text"]) \
            and all(abs(rows[k]["x"] - m) > 3 for m in (last["x"], _names_x(last) or -99)):
        k += 1
    return k if k < len(rows) and rows[k]["page"] == page and k - j < 4 else j


TALLY = re.compile(r"\b(\d{1,2})\s*-\s*(\d{1,2})\b")


def check(vote: dict, members: list[str]) -> dict:
    """Each group's count matches its names, every name is one member, no member is named
    twice, and a tally the outcome states ("by a 10-1 vote") matches the groups."""
    problems, seen = [], set()
    tally = TALLY.search(vote.get("outcome") or "")
    if tally:
        counts = {g["label"]: g["count"] for g in vote["groups"]}
        stated = (int(tally.group(1)), int(tally.group(2)))
        if stated != (counts.get("Yea", 0), counts.get("Nay", 0)):
            problems.append(f"the outcome says {stated[0]}-{stated[1]}, the groups "
                            f"{counts.get('Yea', 0)}-{counts.get('Nay', 0)}")
    for g in vote["groups"]:
        if g["count"] != len(g["names"]):
            problems.append(f"{g['label']}: {g['count']} stated, {len(g['names'])} named")
        g["members"] = []
        for name in g["names"]:
            member = member_for(name, members)
            if not member:
                problems.append(f"{name!r} isn't one of the members")
            elif member in seen:
                problems.append(f"{member} is named twice")
            else:
                seen.add(member)
                g["members"].append(member)
    return {**vote, "checked": not problems, "problems": problems,
            "not_recorded": [m for m in members if m not in seen]}


def report(config: dict, data_dir: Path) -> str:
    """Every roll call read, meeting by meeting, as plain text for a person to check
    against the minutes: unchecked ones say why."""
    from pipeline.summarize import summarized_documents
    out, total, checked = [], 0, 0
    for kind, meeting, doc, record in summarized_documents(data_dir):
        if kind != "minutes" or not record.get("votes"):
            continue
        out.append(f"\n{meeting['date']} {meeting['body']}  {doc['source_url']}")
        for v in record["votes"]:
            total += 1
            checked += v["checked"]
            out.append(f"  {v['item'] or v.get('section') or '(no item number)'}: {v['motion'] or '(motion not found)'}")
            out.append(f"    {v['outcome'] or '(outcome not found)'}")
            out.extend(f"    {line}" for line in v["quote"].splitlines())
            if v["checked"]:
                out.append("    checked" + (f"; not recorded: {', '.join(v['not_recorded'])}" if v["not_recorded"] else ""))
            else:
                out.append(f"    NOT CHECKED: {'; '.join(v['problems'])}")
    return f"{total} roll calls, {checked} checked" + "\n".join(out)


def main() -> int:
    from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
    parser = argparse.ArgumentParser(description="Roll call votes read from the saved minutes, for review.")
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    print(report(load_config(args.town), args.data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
