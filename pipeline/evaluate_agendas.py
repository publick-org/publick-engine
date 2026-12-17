"""The agenda prompt run against the real model, on agendas whose items' actions were read by hand, before a
change to the prompt or to how an item's action is checked ships (the minutes prompt's is pipeline/evaluate.py).

Each agenda in evals/agendas.json is downloaded (and its sha256 checked), summarized by the model with the prompt
as it is now, transcribed too if it's a scan, and checked as the site checks it (pipeline/factcheck.py). Each item
written down by hand is found among the summary's items (the first whose text its pattern finds), and the report
says, for the whole set and each agenda:

- each item written down: right (the model gave one of the actions written down for it), wrong (it gave another),
  or missing (no item found); for a right one, whether the check took its action away (its words not found in the
  agenda), and for a wrong one, whether the check caught it;
- of all the summary's items, how many the model gave an action, and how many of those the check took away;
- whether the meeting page would group the items (pipeline/build_site.py agenda_groups()), and in which groups;
- which model ran, at what effort, and for each agenda its pages, tokens, seconds, and cost.

- for an agenda whose written-comment deadline, address, or remote comment was read by hand ("comment": each part
  written down, null where the agenda gives none), what the page would show of each (factcheck.comment_shown()):
  right, missed (not shown), or wrong (shown, and not what the agenda says), and what the check took away.
- for every agenda, any headline, short headline, sentence of the summary or item that writes about what the model was
  given rather than the meeting ("No agenda appears in the document provided": factcheck.input_problems()), which the
  page leaves out, and fails the run; and for a file posted as an agenda that isn't one ("not_agenda"), whether the
  headline the page shows says what it is (its pattern "says"), reported only.

An item written down with consent (whether the agenda lists it on its consent agenda, by its headings) is graded by
the section the check keeps for it (factcheck.shown()'s "item_sections", "none" where it didn't find the heading):
right, missed (written down as consent, not kept as consent), or wrong (kept as consent, and not); a wrong one is
shown where the page folds it into its consent agenda's line (pipeline/consent.py). The report also says how many
agendas the page would fold a consent agenda for.

An item written down with says (a pattern its phrase must find: an earlier meeting's outcome the agenda lists for
the record, labeled with that meeting's date and the outcome) is unlabeled where its phrase doesn't, or where no item
is found for it. A wrong action the page would
show (the item in a group it doesn't belong in) fails the run (exit status 1), and so do an unlabeled item, an item
folded into the consent agenda's line that isn't on it, fewer than RIGHT_AT_LEAST of the consent sections written
down right (a prompt that stopped giving sections would otherwise pass), a wrong comment part the page would show, a summary cut off at the prompt's max_tokens, and fewer than
RIGHT_AT_LEAST of the items written down given a right action (a prompt that stopped giving actions would otherwise
pass). "unstated" is never wrong for the page: the item is shown with the items the agenda says nothing of, or in the
list of all of them; nor is a comment part missed: the page says nothing of it.

    ANTHROPIC_API_KEY=... python -m pipeline.evaluate --set agendas [--only NAME] [--model MODEL] [--effort EFFORT] [--json FILE]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from pipeline import build_site, consent, factcheck, summarize
from pipeline import evaluate as minutes_set
from pipeline import evaluate_short_headlines as short_headlines

SET = Path(__file__).resolve().parent.parent / "evals" / "agendas.json"
# The least share of the items written down that a run must give a right action, whether or not the check keeps it.
RIGHT_AT_LEAST = 0.5


def found(expected: dict, items: list[str]) -> int | None:
    """The index of the first item the expected item's pattern finds (and its unless doesn't), or None."""
    for i, text in enumerate(items):
        if re.search(expected["match"], text) and not (expected.get("unless") and re.search(expected["unless"], text)):
            return i
    return None


def comment_rows(expected: dict | None, record: dict) -> list[dict]:
    """Each part of the comment written down by hand (deadline, as "YYYY-MM-DD HH:MM" or "YYYY-MM-DD"; send_to; remote),
    against what the model gave and what the page would show of it (factcheck.comment_shown()): right, missed, or wrong.
    A part written down as null is one the agenda doesn't give: anything shown for it is wrong."""
    if expected is None:
        return []
    given = record.get("comment") or {}
    shown = factcheck.comment_shown(record, record["fact_check"]) or {}
    taken = {p["part"] for p in record["fact_check"]["problems"] if p["field"] == "comment"}
    parts = {"deadline": (" ".join(filter(None, [shown.get("deadline_date"), shown.get("deadline_time")])) or None,
                          " ".join(filter(None, [given.get("deadline_date"), given.get("deadline_time")])) or None),
             "send_to": (shown.get("send_to"), given.get("send_to") or None),
             "remote": (shown.get("remote", False), bool(given.get("remote_words")))}
    rows = []
    for part, want in expected.items():
        on_page, gave = parts[part]
        same = (lambda a, b: (a or "").casefold() == (b or "").casefold()) if part == "send_to" else (lambda a, b: a == b)
        if part == "remote":
            status = "right" if on_page == bool(want) else ("missed" if want else "wrong")
        else:
            status = "right" if same(on_page, want) else ("missed" if not on_page else "wrong")
        rows.append({"part": part, "expected": want, "given": gave, "on_page": on_page, "status": status,
                     "taken_away": part in taken})
    return rows


def judge(document: dict, result: dict, paid: float, transcript: str | None, pages: list[str] | None) -> dict:
    """The model's summary of an agenda of the set, checked as the site checks it, against the actions written down."""
    record = summarize.split_items(result)
    if transcript is not None:
        record["transcript"], record["transcript_source"] = transcript, "ai"
    record["fact_check"] = factcheck.check(record, "agenda", pages, meeting_date=document.get("date"))
    items, actions = record.get("items") or [], record.get("item_actions") or []
    taken = {p["entry"] - 1 for p in record["fact_check"]["problems"] if p["field"] == "item_actions"}
    shown = factcheck.shown(record, record, "agenda")
    # What the page shows for each item: its action, "unstated" where the check took it away, None for an item
    # held back, or every item where the agenda had no text to check against.
    hidden = {p["entry"] - 1 for p in record["fact_check"]["problems"]
              if p["field"] == "items" and factcheck.hides(record["fact_check"], p)}
    on_page = [None if i in hidden or "item_actions" not in shown else ("unstated" if i in taken else a)
               for i, a in enumerate(actions)]
    # Each item's section as the page has it: "none" where the check didn't find its consent heading.
    doubted = {p["entry"] - 1 for p in record["fact_check"]["problems"] if p["field"] == "item_sections"}
    sections = record.get("item_sections") or []
    section_on_page = [None if i in hidden or "item_sections" not in shown else ("none" if i in doubted else s)
                       for i, s in enumerate(sections)]
    # Where the page wouldn't group the items, it shows them in one list, and no action at all.
    groups = build_site.agenda_groups(shown)
    if not groups:
        on_page = [None] * len(on_page)
    rows_shown = [r for g, entries in groups or [] for r in consent.rows(shown, g, entries) if "consent" in r]
    folded, in_fold = [len(r["consent"]) for r in rows_shown], {t for r in rows_shown for t in r["consent"]}
    rows = []
    for expected in document["items"]:
        i = found(expected, items)
        row = {"match": expected["match"], "expected": expected["action"], "entry": None if i is None else i + 1,
               **({"says": expected["says"]} if expected.get("says") else {})}
        if i is None:
            # An earlier meeting's outcome left out isn't labeled either.
            rows.append({**row, "status": "missing", **({"labeled": False, "item": ""} if expected.get("says") else {})})
            continue
        given = actions[i] if i < len(actions) else None
        status = "right" if given in expected["action"] else "wrong"
        row.update(status=status, given=given, item=items[i], words=(record.get("item_action_words") or [""] * len(items))[i],
                   on_page=on_page[i] if i < len(on_page) else None)
        # A wrong action is caught where the page doesn't show it: taken away by the check, or "unstated" given.
        row["caught"] = status == "wrong" and row["on_page"] in (None, "unstated")
        row["taken_away"] = status == "right" and given != "unstated" and row["on_page"] in (None, "unstated")
        if expected.get("says"):
            # Its phrase must say what the pattern finds (an earlier meeting's date beside its outcome).
            row["labeled"] = bool(re.search(expected["says"], items[i]))
        if "consent" in expected:
            shown_consent = i < len(section_on_page) and section_on_page[i] == "consent"
            row["consent"] = {"expected": expected["consent"], "given": sections[i] if i < len(sections) else None,
                              "words": (record.get("item_section_words") or [""] * len(items))[i] if i < len(sections) else "",
                              "kept": shown_consent, "folded": items[i] in in_fold,
                              "status": "right" if shown_consent == expected["consent"]
                              else ("missed" if expected["consent"] else "wrong")}
        rows.append(row)
    return {"name": document["name"], "source": record["fact_check"]["source"], "cost": round(paid, 4),
            "items": items, "actions": actions, "action_words": record.get("item_action_words") or [],
            "given": sum(a != "unstated" for a in actions), "taken_away": len(taken),
            "sections": sections, "section_words": record.get("item_section_words") or [], "folded": folded,
            "groups": [[g, len(entries)] for g, entries in groups] if groups else None,
            "problems": [p for p in record["fact_check"]["problems"] if p["field"] == "item_actions"], "expected": rows,
            "comment": comment_rows(document.get("comment"), record),
            "short_headline": short_headlines.grade(record, document),
            # What the model wrote about what it was given ("the document provided"), which the page leaves out.
            "about_input": [{"field": p["field"], **({"entry": p["entry"]} if "entry" in p else {}), "what": p["what"]}
                            for p in factcheck.input_problems(record, "agenda")],
            **({"not_agenda": not_agenda_row(document["not_agenda"], shown)} if document.get("not_agenda") else {})}


def not_agenda_row(expected: dict, shown: dict) -> dict:
    """For a file posted as an agenda that isn't one, the headline as the page shows it (shown: factcheck.shown()'s), and
    whether it says what the document is (expected["says"])."""
    headline = (shown or {}).get("headline") or ""
    return {"headline": headline, "says": bool(headline and re.search(expected["says"], headline))}


def evaluate(document: dict, client, model: str, prices: dict, get=None, effort: str | None = None) -> dict:
    """One agenda of the set, summarized (and transcribed, if it's a scan) and checked."""
    pdf = minutes_set.document_pdf(document, get)
    recorder = minutes_set.Recorder(client)
    extra = {"pages": summarize.page_count(pdf), "sent": summarize.sent_as("agenda", pdf)}
    try:
        # In parts where a run would cut it (summarize.in_parts()), with the prices' long-prompt threshold.
        result, _, parts = summarize.summarize_document(recorder, model, "agenda", pdf, document["title"],
                                                        document["date"], prices, effort)
    except summarize.StoppedEarly as e:
        out = {**minutes_set.stopped(document, e, prices), **extra}
        used = minutes_set.spent(recorder.requests, prices)
        return {**out, "cost": round(used["cost"], 4), "spent": used} if used["requests"] else out
    transcript = None
    if parts:
        extra["parts"] = parts
    extra["summary"] = minutes_set.spent(recorder.requests, prices)
    if document.get("scan"):
        try:
            transcript, _ = summarize.transcribe_pdf(recorder, model, "agenda", pdf, document["title"], document["date"],
                                                     effort)
        except summarize.StoppedEarly as e:
            # Checked without a transcription: no item's action is shown, as on the site.
            extra["transcript_stopped"] = str(e)
        extra["transcript"] = minutes_set.spent(recorder.requests[extra["summary"]["requests"]:], prices)
    used = minutes_set.spent(recorder.requests, prices)
    return {**judge(document, result, used["cost"], transcript, factcheck.pages(pdf)), **extra, "spent": used}


def totals_of(results: list[dict]) -> dict:
    out = {"agendas": len(results), "stopped": 0, "items": 0, "given": 0, "taken_away": 0, "right": 0, "wrong": 0,
           "missing": 0, "wrong_caught": 0, "wrong_shown": 0, "right_taken_away": 0, "grouped": 0, "cost": 0.0,
           "comment_right": 0, "comment_missed": 0, "comment_wrong": 0, "labeled": 0, "unlabeled": 0,
           "consent_right": 0, "consent_missed": 0, "consent_wrong": 0, "consent_wrong_shown": 0, "folded": 0,
           "about_input": 0, "not_agenda": 0, "not_agenda_said": 0}
    for r in results:
        out["cost"] += r.get("cost", 0.0)
        if "stopped" in r:
            out["stopped"] += 1
            continue
        out["items"] += len(r["items"])
        out["given"] += r["given"]
        out["taken_away"] += r["taken_away"]
        out["grouped"] += bool(r["groups"])
        out["folded"] += bool(r.get("folded"))
        out["about_input"] += bool(r.get("about_input"))
        if "not_agenda" in r:
            out["not_agenda"] += 1
            out["not_agenda_said"] += r["not_agenda"]["says"]
        for row in r["expected"]:
            out[row["status"]] += 1
            out["wrong_caught"] += bool(row.get("caught"))
            out["wrong_shown"] += row["status"] == "wrong" and not row.get("caught")
            out["right_taken_away"] += bool(row.get("taken_away"))
            if "labeled" in row:
                out["labeled" if row["labeled"] else "unlabeled"] += 1
            if "consent" in row:
                out[f"consent_{row['consent']['status']}"] += 1
                out["consent_wrong_shown"] += row["consent"]["status"] == "wrong" and row["consent"]["folded"]
        for row in r.get("comment", []):
            out[f"comment_{row['status']}"] += 1
    out["cost"] = round(out["cost"], 4)
    out["short_headlines"] = short_headlines.totals(results)
    return out


def report(results: list[dict], run: dict | None = None) -> tuple[str, bool]:
    """The report, and whether it fails: a wrong action or comment part the page would show, a summary cut off, or too
    few right."""
    money = minutes_set.money
    lines = ["# Agenda prompt against item actions read by hand", ""]
    for r in results:
        if "stopped" in r:
            lines.append(f"## {r['name']}: **{r['stopped']}** after {r['usage']['output_tokens']} tokens ({money(r['cost'], 3)})")
            lines += [f"It had written: `{r['partial'][-600:]}`", ""]
            continue
        lines.append(f"## {r['name']} ({r['source']}, {money(r['cost'], 3)})")
        groups = ", ".join(f"{g} {n}" for g, n in r["groups"]) if r["groups"] else "not grouped"
        lines.append(f"{len(r['items'])} items, {r['given']} given an action, {r['taken_away']} taken away by the check; "
                     f"the page: {groups}"
                     + (f"; consent agenda folded: {', '.join(str(n) for n in r['folded'])} items." if r.get("folded") else "."))
        if r.get("spent"):
            lines.append(minutes_set.used_text(r))
        if r.get("transcript_stopped"):
            lines.append(f"Its transcription **{r['transcript_stopped']}**, so no item's action would be shown.")
        if short := short_headlines.document_line(r.get("short_headline")):
            lines.append(short)
        for row in r["expected"]:
            note = ""
            if row["status"] == "wrong":
                note = " — caught" if row["caught"] else " — **shown**"
            elif row.get("taken_away"):
                note = " — right, but taken away"
            if row.get("labeled") is False:
                note += f" — **unlabeled** (should find `{row.get('says', '')}`): {row['item'][:120]}"
            given = f", given {row['given']} (\"{row['words']}\")" if row["status"] != "missing" else ""
            if c := row.get("consent"):
                if c["status"] != "right":
                    note += f" — consent {c['status']}" + (" **folded**" if c["status"] == "wrong" and c["folded"] else "")
                note += f"; section {c['given']} (\"{c['words']}\")"
            lines.append(f"- `{row['match']}`: {row['status']} (expected {'/'.join(row['expected'])}{given}){note}")
        for p in r.get("about_input", []):
            where = p["field"] + (f" {p['entry']}" if "entry" in p else "")
            lines.append(f"- **about its input**, left off the page: {where}: {p['what'][:160]}")
        if row := r.get("not_agenda"):
            lines.append(f"- not an agenda: the page's headline {'says' if row['says'] else '**does not say**'} what it is: "
                         f"{row['headline'][:160]!r}")
        for p in r["problems"]:
            lines.append(f"  - item {p['entry']}, action taken away ({p['what'][:120]}): {r['items'][p['entry'] - 1][:120]}")
        for row in r.get("comment", []):
            note = " — **shown**" if row["status"] == "wrong" else ""
            away = ", taken away by the check" if row["taken_away"] else ""
            lines.append(f"- comment {row['part']}: {row['status']} (expected {row['expected']!r}, given {row['given']!r}{away}, "
                         f"the page: {row['on_page']!r}){note}")
        lines.append("")
    t = totals_of(results)
    written = t["right"] + t["wrong"] + t["missing"]
    lines[2:2] = [
        *([minutes_set.run_text(run), ""] if run else []),
        f"- Items: {t['items']}; given an action: {t['given']}; taken away by the check: {t['taken_away']}.",
        f"- Written down by hand: {t['right']} right, {t['wrong']} wrong ({t['wrong_caught']} caught, {t['wrong_shown']} "
        f"shown), {t['missing']} missing; right but taken away: {t['right_taken_away']}.",
        f"- Agendas the page would group: {t['grouped']} of {t['agendas'] - t['stopped']}.",
        f"- Earlier meetings' outcomes labeled with their date: {t['labeled']} of {t['labeled'] + t['unlabeled']}.",
        f"- Consent sections, written down by hand: {t['consent_right']} right, {t['consent_missed']} missed, "
        f"{t['consent_wrong']} wrong ({t['consent_wrong_shown']} folded on the page); agendas the page would fold "
        f"a consent agenda for: {t['folded']}.",
        f"- How to comment, written down by hand: {t['comment_right']} right, {t['comment_missed']} missed, "
        f"{t['comment_wrong']} wrong and shown.",
        short_headlines.total_line(t["short_headlines"]),
        f"- Summaries that write about what the model was given (\"the document provided\"): {t['about_input']}; files "
        f"that aren't agendas whose headline says so: {t['not_agenda_said']} of {t['not_agenda']}.",
        f"- Agendas whose summary was cut off: {t['stopped']}.",
        f"- Right: {t['right']} of {written} written down (at least {RIGHT_AT_LEAST:.0%} to pass).",
        f"- Cost: {money(t['cost'])} ({money(t['cost'] / max(len(results), 1), 4)} an agenda).",
        "",
    ]
    sections = t["consent_right"] + t["consent_missed"] + t["consent_wrong"]
    return "\n".join(lines), bool(t["wrong_shown"] or t["comment_wrong"] or t["consent_wrong_shown"] or t["unlabeled"]
                                  or t["about_input"] or t["stopped"] or t["consent_right"] < RIGHT_AT_LEAST * sections
                                  or t["right"] < RIGHT_AT_LEAST * written)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="the one agenda of the set to run (its name)")
    parser.add_argument("--model", default=minutes_set.default_model(), help="default: the network's, else "
                        + minutes_set.DEFAULT_MODEL)
    parser.add_argument("--effort", choices=minutes_set.EFFORTS, default=minutes_set.default_effort(),
                        help="for the summaries and the scan's transcription (default: the network's, else none "
                        "sent, the model's own)")
    parser.add_argument("--input-price", type=float, help="dollars per million tokens (default: the model's in PRICES)")
    parser.add_argument("--output-price", type=float)
    parser.add_argument("--json", type=Path, help="also save every result here")
    args = parser.parse_args(argv)
    prices = minutes_set.prices_for(args.model, args.input_price, args.output_price)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY: the set is run against the real model.")
    import anthropic
    client = anthropic.Anthropic()
    documents = json.loads(SET.read_text(encoding="utf-8"))["documents"]
    if args.only:
        documents = [d for d in documents if d["name"] == args.only]
        if not documents:
            raise SystemExit(f"No agenda named {args.only} in {SET}")
    results = []
    for document in documents:
        print(f"{document['name']}...", file=sys.stderr, flush=True)
        results.append(evaluate(document, client, args.model, prices, effort=args.effort))
    run = {"set": "agendas", "model": args.model, "effort": args.effort, "prices": prices}
    text, failed = report(results, run)
    print(text)
    if args.json:
        args.json.write_text(json.dumps(minutes_set.without_costs({**run, "totals": totals_of(results), "documents": results}),
                                        indent=2) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
