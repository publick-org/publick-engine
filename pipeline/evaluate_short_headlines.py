"""Each evaluation set's summaries' short headlines (pipeline/row_line.py), in its report: whether each fits a list's
row (at most row_line.limit("en") characters: the sets are in English), whether the fact check would hold it back, and, for a document whose main
matter was written down by hand (its "short_headline": {"match": a pattern the short headline should find, "why":
what the document's main matter is}), whether it leads with that matter rather than dropping it. For a person to weigh
across runs: none of it fails a set's run, since a row whose short headline doesn't fit or isn't shown has another
line (row_line.line())."""

from __future__ import annotations

import re

from pipeline import factcheck, row_line


def grade(record: dict, expected: dict | None = None) -> dict:
    """A summary's short headline, checked (record["fact_check"], factcheck.check()), against the set's document
    (expected): {"text", "length", "fits", "held_back": the kinds of problem that keep it off the site, and "leads":
    whether it finds the main matter written down by hand, None where none was}."""
    text = " ".join((record.get("short_headline") or "").split())
    fc = record.get("fact_check") or {"result": "unchecked", "problems": []}
    held = sorted({p["kind"] for p in fc["problems"] if p["field"] == "short_headline" and factcheck.hides(fc, p)})
    hand = (expected or {}).get("short_headline")
    return {"text": text, "length": len(text), "fits": bool(text) and len(text) <= row_line.limit("en"), "held_back": held,
            "leads": bool(re.search(hand["match"], text, re.I)) if hand and text else (False if hand else None)}


def totals(results: list[dict]) -> dict:
    """The run's short headlines, of the results that have one graded ("short_headline")."""
    graded = [r["short_headline"] for r in results if r.get("short_headline")]
    led = [g for g in graded if g["leads"] is not None]
    lengths = sorted(g["length"] for g in graded if g["text"])
    return {"graded": len(graded), "given": len(lengths), "fit": sum(g["fits"] for g in graded),
            "held_back": sum(bool(g["held_back"]) for g in graded), "longest": lengths[-1] if lengths else None,
            "median": lengths[len(lengths) // 2] if lengths else None, "main_written": len(led),
            "main_led": sum(bool(g["leads"]) for g in led)}


def total_line(t: dict) -> str:
    """The report's line for the run's short headlines (totals())."""
    if not t["graded"]:
        return "- Short headlines: none graded."
    lengths = f"; median {t['median']} characters, longest {t['longest']}" if t["given"] else ""
    return (f"- Short headlines: {t['given']} of {t['graded']} given, {t['fit']} within {row_line.limit('en')} characters"
            f"{lengths}; held back by the check: {t['held_back']}; leading with the main matter written down by hand: "
            f"{t['main_led']} of {t['main_written']}.")


def document_line(g: dict | None) -> str | None:
    """A document's line in the report for its short headline, or None where it has none graded."""
    if not g:
        return None
    if not g["text"]:
        return "- Short headline: **none given**."
    notes = [] if g["fits"] else [f"**over {row_line.limit('en')}**"]
    if g["held_back"]:
        notes.append(f"held back ({', '.join(g['held_back'])})")
    if g["leads"] is False:
        notes.append("**drops the main matter**")
    return f"- Short headline ({g['length']} characters{'; ' if notes else ''}{'; '.join(notes)}): {g['text']}"
