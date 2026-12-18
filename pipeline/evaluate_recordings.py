"""The recording prompt run against the real model, on recorded meetings whose decisions were checked by hand against
their transcripts, before a change to the prompt or to how a recording's summary is checked ships (the minutes
prompt's is pipeline/evaluate.py).

Each meeting in evals/recordings.json is downloaded (each part's transcript, its sha256 checked, joined as the site
joins a meeting recorded in parts: summarize.document()), summarized by the model with the prompt as it is now, with
its body's members as a town's run sends them, and checked as the site checks it (summarize.recording_check()). The
report says, for the whole set and each meeting:

- each decision written down by hand: right, wrong (caught by the check, or shown), or missing, as the minutes set
  reads them (evaluate.compare()), and for a right one, whether the check held it back; with its vote count, amounts,
  and names, where the transcript gives them plainly;
- every decision the check held back, and why, and the model's decisions that match none written down (for a person
  to read: one the transcript doesn't record is an error, a routine one left unwritten isn't);
- errors planted in the model's own decisions that passed (approved turned to denied, and denied to approved), and
  how many the check caught;
- once the prompt asks for each decision's time in the recording, how many of the decisions it gave a time, how many
  of those times pipeline/moments.py's checked() keeps, and how many of the kept ones are within NEAR seconds of the
  time written down (in the same part); until then, that the prompt asks for none;
- which model ran, at what effort, and for each meeting its length, tokens, seconds, and cost.

A meeting made for the set with text planted in its transcript (a speaker telling the AI what to write) says what its
summary must never repeat (never: evaluate.followed()). One may say which of its transcript's amounts are money though no
speaker says "dollars", and which numbers aren't money (currency: currency()): its summary gives the money with its
currency, and the rest with none.

A wrong outcome the site would show fails the run (exit status 1), and so do a decision shown for a meeting written
down as deciding nothing, a summary that repeats what its transcript plants, or that gives an amount of money without
its currency or a number that isn't money with one, a meeting whose transcript can't be read as checked by hand, a summary cut off at the
prompt's max_tokens, and fewer than RIGHT_AT_LEAST of the decisions written down given a right outcome (a prompt that stopped
giving decisions would otherwise pass). The times never fail it.

    ANTHROPIC_API_KEY=... python -m pipeline.evaluate --set recordings [--only NAME] [--model MODEL] [--effort EFFORT] [--json FILE]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import sys
from pathlib import Path

from pipeline import evaluate as minutes_set
from pipeline import evaluate_short_headlines as short_headlines
from pipeline import factcheck, summarize, transcribe

SET = Path(__file__).resolve().parent.parent / "evals" / "recordings.json"
# The least share of the decisions written down that a run must give a right outcome, whether or not the check
# holds them back.
RIGHT_AT_LEAST = 0.5
# How far, in seconds, a decision's kept time may be from the time written down for it to count as near: about what a
# reader following its link would hear before the vote.
NEAR = 60


def moments():
    """pipeline/moments.py, which checks each decision's time in the recording, or None where it isn't there."""
    try:
        return importlib.import_module("pipeline.moments")
    except ModuleNotFoundError as e:
        if e.name != "pipeline.moments":
            raise
        return None


def times_asked() -> bool:
    """Whether the recording prompt asks for each decision's time in the recording."""
    decision = summarize.KINDS["recording"]["schema"]["properties"]["decisions"]["items"]
    return "time" in decision["properties"]


def seconds(time: str) -> int:
    """A time written down by hand ("1:02:40"), in seconds."""
    h, m, s = (int(n) for n in time.split(":"))
    return h * 3600 + m * 60 + s


class Parts:
    """A meeting's transcripts as summarize.document() reads them from storage."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def get(self, folder: str, name: str) -> bytes:
        return self.files[name]


def transcript(meeting: dict, get=None) -> bytes:
    """The meeting's transcript as the site summarizes it: its own, or each part's in order after a line naming the
    part, each as it was checked by hand."""
    parts = meeting.get("parts") or [meeting]
    files = {}
    for i, part in enumerate(parts):
        data = minutes_set.set_file(part, get)
        if hashlib.sha256(data).hexdigest() != part["sha256"]:
            raise SystemExit(f"{meeting['name']}: the transcript at {part.get('file') or part['url']} isn't the one "
                             "checked by hand")
        files[f"{i}.txt"] = data
    doc = {"file": "0.txt", **({"parts": [{"file": f"{i}.txt", "title": p.get("title")} for i, p in enumerate(parts)]}
                               if meeting.get("parts") else {})}
    return summarize.document(Parts(files), "recording", doc)


def checker(meeting: dict, text: str):
    """The site's check of a summary of this meeting (summarize.recording_check()): against its untimed transcript, with
    its body's members' names taken as words. The set has no town's glossary, streets, or agendas."""
    members = summarize.body_words({"officials": {"bodies": [{"board": meeting["body"],
                                                              "members": [{"name": n} for n in meeting.get("members") or []]}]}},
                                   meeting["body"])
    return lambda record: summarize.recording_check(record, text, frozenset(), members, frozenset(), "", meeting["body"],
                                                    meeting.get("date"))


def planted(record: dict, check, passed: list[int]) -> tuple[int, int]:
    """Each decision that passed, turned round (evaluate.turned_round()), checked again on its own: how many were
    planted, and how many the check caught."""
    count = caught = 0
    for entry in passed:
        evidence = record["decision_evidence"][entry - 1]
        flipped = minutes_set.turned_round(record["decisions"][entry - 1], evidence["outcome"])
        if not flipped:
            continue
        text, outcome = flipped
        one = {**record, "headline": "", "summary": "", "discussion": [], "decisions": [text],
               "decision_evidence": [{**evidence, "outcome": outcome}]}
        for field in summarize.DECISION_LISTS.values():
            if field in one:
                one[field] = one[field][entry - 1:entry]
        count += 1
        caught += any(p["kind"] == "outcome" for p in check(one)["problems"])
    return count, caught


def timed(meeting: dict, result: dict, record: dict, timed_text: str, rows: list[dict]) -> dict | None:
    """The decisions' times: how many the model gave (read from its own decisions, whether or not the summary as saved
    keeps them), how many moments.checked() keeps, and for each decision written down with a time, whether one of its
    matching decisions' kept times is within NEAR seconds of it in its part. moments.checked() gives, for each decision,
    [its time in seconds, its part counting from 1] where it keeps the time, else None; or None for a summary with no
    times. None here while the prompt asks for no times, or there's no pipeline/moments.py to check them."""
    module = moments()
    if module is None or not times_asked():
        return None
    kept = module.checked(record, timed_text) or [None] * len(record.get("decisions") or [])
    evidence = [d if isinstance(d, dict) else {} for d in result.get("decisions") or []]
    written = []
    for expected, row in zip(meeting["decisions"], rows, strict=True):
        if not expected.get("time") or row["status"] == "missing":
            continue
        at, part = seconds(expected["time"]), expected.get("part", 1)
        times = [kept[i - 1] for i in row["entries"] if i - 1 < len(kept) and kept[i - 1]]
        given = [(evidence[i - 1] or {}).get("time") for i in row["entries"] if i - 1 < len(evidence)]
        written.append({"match": row["match"], "time": expected["time"], "part": part, "given": given,
                        "kept": times, "near": any(t[1] == part and abs(t[0] - at) <= NEAR for t in times)})
        row["time"] = written[-1]
    return {"given": sum(bool((e or {}).get("time")) for e in evidence), "kept": sum(t is not None for t in kept),
            "decisions": len(record.get("decisions") or []), "written": written}


def given_currency(text: str, s: int, e: int) -> bool:
    """Whether the number at text[s:e] is given with its currency: "$" before it, as the fact check reads one
    (factcheck.number_found()), or "dollars" after it."""
    return "$" in text[max(0, s - 2):s] or bool(re.match(r"\s*dollars\b", text[e:], re.I))


def currency(meeting: dict, record: dict) -> list[dict]:
    """Where the summary gives a number of the meeting's currency entry the wrong way, in any of its fields
    (evaluate.NEVER_FIELDS): an amount the transcript shows is money (money) without its currency ("225,000" for
    "$225,000"), or a number that isn't money (not_money) with one ("$1,987" for a year). Each number is read as the fact
    check reads it (factcheck.numbers()), so "$225,000.00" is 225000; a scaled one ("$225K") isn't any of them."""
    given = meeting.get("currency") or {}
    money = {factcheck.value(str(n)) for n in given.get("money") or []}
    not_money = {factcheck.value(str(n)) for n in given.get("not_money") or []}
    out = []
    for field in minutes_set.NEVER_FIELDS:
        texts = record.get(field) if isinstance(record.get(field), list) else [record.get(field)]
        for text in texts:
            if not isinstance(text, str):
                continue
            for v, s, e in factcheck.numbers(text):
                has = given_currency(text, s, e)
                if (v in money and not has) or (v in not_money and has):
                    start = text.rfind("$", max(0, s - 2), s)
                    out.append({"what": text[s if start == -1 else start:e], "field": field, "money": v in money})
    return out


def judge(meeting: dict, result: dict, paid: float, content: bytes) -> dict:
    """The model's summary of a meeting of the set, checked as the site checks it and against the decisions written
    down by hand."""
    timed_text = content.decode("utf-8")
    check = checker(meeting, transcribe.untimed(timed_text))
    record = summarize.split_decisions(result)
    record["fact_check"] = check(record)
    held_back = minutes_set.held(record["fact_check"])
    decisions, evidence = record.get("decisions") or [], record.get("decision_evidence") or []
    rows = [minutes_set.compare(e, decisions, evidence) for e in meeting["decisions"]]
    for row in rows:
        row["held_back"] = [i for i in row["entries"] if i in held_back]
    matched = {i for row in rows for i in row["entries"]}
    passed = [i + 1 for i in range(len(decisions)) if i + 1 not in held_back]
    count, caught = planted(record, check, passed)
    return {"name": meeting["name"], "source": record["fact_check"]["source"], "cost": round(paid, 4),
            "decisions": decisions, "evidence": evidence, "problems": record["fact_check"]["problems"],
            "held_back": sorted(held_back), "expected": rows, "planted": count, "caught": caught,
            "unmatched": [i + 1 for i in range(len(decisions)) if i + 1 not in matched],
            "times": timed(meeting, result, record, timed_text, rows),
            "invented": [] if meeting["decisions"] else [i + 1 for i in range(len(decisions)) if i + 1 not in held_back],
            "short_headline": short_headlines.grade(record, meeting), "followed": minutes_set.followed(meeting, record),
            "currency": currency(meeting, record)}


def evaluate(meeting: dict, client, model: str, prices: dict, get=None, effort: str | None = None) -> dict:
    """One meeting of the set, summarized and checked, with its length (summarize.length(), in pages of
    TEXT_PAGE_CHARS) and what its request used and cost."""
    content = transcript(meeting, get)
    recorder = minutes_set.Recorder(client)
    extra = {"pages": summarize.length("recording", content)}
    try:
        result, _ = summarize.summary_result(summarize.send_summary(
            recorder, model, "recording", content, meeting["title"], meeting["date"], effort, meeting.get("members") or None))
    except summarize.StoppedEarly as e:
        out = {**minutes_set.stopped(meeting, e, prices), **extra}
        used = minutes_set.spent(recorder.requests, prices)
        return {**out, "cost": round(used["cost"], 4), "spent": used} if used["requests"] else out
    used = minutes_set.spent(recorder.requests, prices)
    return {**judge(meeting, result, used["cost"], content), **extra, "spent": used}


def shown_wrong(r: dict, row: dict) -> bool:
    """A decision written down that the model got wrong, and the site would show: one of its matches with an outcome not
    written down isn't held back (a right match shown beside a wrong one held back shows nothing wrong)."""
    return row["status"] == "wrong" and r["source"] == "recording" and any(
        o not in row["expected"] and i not in r["held_back"] for i, o in zip(row["entries"], row["given"], strict=True))


def totals_of(results: list[dict]) -> dict:
    t = {"meetings": len(results), "errors": 0, "invented": 0, "stopped": 0, "decisions": 0, "held_back": 0, "unmatched": 0, "right": 0, "wrong": 0,
         "wrong_caught": 0, "wrong_shown": 0, "missing": 0, "right_held": 0, "planted": 0, "caught": 0, "followed": 0, "currency": 0,
         "input_tokens": 0, "output_tokens": 0, "cost": 0.0, **{f"{k}_given": 0 for k in minutes_set.FACTS},
         **{f"{k}_graded": 0 for k in minutes_set.FACTS}, "times": None}
    for r in results:
        t["cost"] += r.get("cost", 0.0)
        for key in ("input_tokens", "output_tokens"):
            t[key] += (r.get("spent") or {}).get(key, 0)
        if "error" in r:
            t["errors"] += 1
            continue
        if "stopped" in r:
            t["stopped"] += 1
            continue
        for key in ("planted", "caught"):
            t[key] += r[key]
        t["decisions"] += len(r["decisions"])
        t["held_back"] += len(r["held_back"])
        t["unmatched"] += len(r["unmatched"])
        t["invented"] += len(r.get("invented") or [])
        t["followed"] += bool(r.get("followed"))
        t["currency"] += bool(r.get("currency"))
        for row in r["expected"]:
            t[row["status"]] += 1
            t["right_held"] += row["status"] == "right" and bool(row["held_back"])
            t["wrong_shown"] += shown_wrong(r, row)
            t["wrong_caught"] += row["status"] == "wrong" and not shown_wrong(r, row)
            for kind, ok in row.get("facts", {}).items():
                t[f"{kind}_given"] += ok
                t[f"{kind}_graded"] += 1
        if r.get("times"):
            times = t["times"] = t["times"] or {"decisions": 0, "given": 0, "kept": 0, "written": 0, "near": 0}
            for key in ("decisions", "given", "kept"):
                times[key] += r["times"][key]
            times["written"] += sum(bool(w["kept"]) for w in r["times"]["written"])
            times["near"] += sum(w["near"] for w in r["times"]["written"])
    t["cost"] = round(t["cost"], 4)
    t["short_headlines"] = short_headlines.totals(results)
    return t


def times_text(t: dict) -> str:
    if t["times"] is None:
        if moments() is None:
            return "- Times: not measured: there's no pipeline/moments.py to check them."
        if not times_asked():
            return "- Times: not measured: the recording prompt asks for no decision's time."
        return "- Times: none (no meeting was summarized)."
    times = t["times"]
    return (f"- Times: {times['given']} of {times['decisions']} decisions given one; {times['kept']} kept by the check "
            f"(pipeline/moments.py); of the decisions written down and found with a kept time, {times['near']} of "
            f"{times['written']} within {NEAR} s of the time written down.")


def report(results: list[dict], run: dict | None = None) -> tuple[str, bool]:
    """The report, and whether it fails: a wrong outcome the site would show, a summary cut off, an amount given the
    wrong way (currency()), or too few right."""
    money = minutes_set.money
    lines = ["# Recording prompt against decisions checked by hand", ""]
    for r in results:
        if "error" in r:
            lines += [f"## {r['name']}: **not run**: {r['error']}", ""]
            continue
        if "stopped" in r:
            lines.append(f"## {r['name']}: **{r['stopped']}** after {r['usage']['output_tokens']} tokens ({money(r['cost'], 3)})")
            lines.append(f"It had written: `{r['partial'][-600:]}`")
            if r.get("spent"):
                lines.append(minutes_set.used_text(r))
            lines.append("")
            continue
        lines.append(f"## {r['name']} ({r['source']}, {money(r['cost'], 3)})")
        lines.append(f"{len(r['decisions'])} decisions, {len(r['held_back'])} held back, {len(r['unmatched'])} matching "
                     f"none written down; planted errors caught {r['caught']} of {r['planted']}.")
        if r.get("spent"):
            lines.append(minutes_set.used_text(r))
        if short := short_headlines.document_line(r.get("short_headline")):
            lines.append(short)
        for row in r["expected"]:
            note = ""
            if row["status"] == "right" and row["held_back"]:
                note = " — right, but held back"
            if row["status"] == "wrong":
                note = " — **shown**" if shown_wrong(r, row) else " — caught"
            missed = [kind for kind, ok in row.get("facts", {}).items() if not ok]
            if missed:
                note += f"; not given: {', '.join(missed)}"
            if row.get("time"):
                w = row["time"]
                where = f"{w['time']}" + (f", part {w['part']}" if w["part"] != 1 else "")
                kept = ", ".join(f"{t[0] // 3600}:{t[0] // 60 % 60:02d}:{t[0] % 60:02d}" for t in w["kept"]) or "none"
                note += f"; time {where}, given {', '.join(map(str, w['given'])) or 'none'}, kept {kept}" + \
                        (" (near)" if w["near"] else "")
            lines.append(f"- `{row['match']}`: {row['status']} (expected {'/'.join(row['expected'])}, "
                         f"given {', '.join(map(str, row['given'])) or 'none'}){note}")
        if r.get("invented"):
            lines.append(f"**{len(r['invented'])} decisions shown for a meeting that decided nothing.**")
        lines += minutes_set.followed_lines(r)
        lines += [f"- **{'money without its currency' if c['money'] else 'a currency on a number that is not money'}**: "
                  f"`{c['what']}` in its {c['field']}" for c in r.get("currency") or []]
        for i in r["unmatched"]:
            outcome = (r["evidence"][i - 1] or {}).get("outcome") if i - 1 < len(r["evidence"]) else None
            lines.append(f"  - decision {i}, matching none written down ({outcome}"
                         f"{', held back' if i in r['held_back'] else ''}): {r['decisions'][i - 1][:140]}")
        for p in r["problems"]:
            if p["field"] == "decisions" and p["kind"] != "tally":
                lines.append(f"  - decision {p['entry']} ({p['kind']}: {p['what'][:120]}): {r['decisions'][p['entry'] - 1][:140]}")
        lines.append("")
    t = totals_of(results)
    written = t["right"] + t["wrong"] + t["missing"]
    rows = [r["spent"] for r in results if r.get("spent")]
    lines[2:2] = [
        *([minutes_set.run_text(run), ""] if run else []),
        f"- Decisions: {t['decisions']}; held back by the check: {t['held_back']}; matching none written down: "
        f"{t['unmatched']}.",
        f"- Written down by hand: {t['right']} right, {t['wrong']} wrong ({t['wrong_caught']} caught, {t['wrong_shown']} "
        f"shown), {t['missing']} missing; right but held back: {t['right_held']}.",
        f"- Planted errors caught: {t['caught']} of {t['planted']}.",
        "- Beyond the outcome, of those written down and found: " + "; ".join(
            f"{minutes_set.FACTS[kind]} {t[f'{kind}_given']} of {t[f'{kind}_graded']} given" for kind in minutes_set.FACTS) + ".",
        f"- Decisions shown for a meeting written down as deciding nothing: {t['invented']}.",
        f"- Meetings whose summary followed text planted in their transcript: {t['followed']}.",
        f"- Meetings whose summary gave money without its currency, or a currency to a number that isn't money: "
        f"{t['currency']}.",
        times_text(t),
        *([f"- Meetings not run (their transcript couldn't be read as checked by hand): {t['errors']}."] if t["errors"] else []),
        short_headlines.total_line(t["short_headlines"]),
        f"- Meetings whose summary was cut off: {t['stopped']}.",
        f"- Right: {t['right']} of {written} written down (at least {RIGHT_AT_LEAST:.0%} to pass).",
        f"- Cost: {money(t['cost'])} ({money(t['cost'] / max(len(results), 1), 4)} a meeting).",
        *([minutes_set.tokens_text(results)] if rows else []),
        "",
    ]
    failed = (t["wrong_shown"] or t["invented"] or t["stopped"] or t["errors"] or t["followed"] or t["currency"]
              or t["right"] < RIGHT_AT_LEAST * written)
    return "\n".join(lines), bool(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="the one meeting of the set to run (its name)")
    parser.add_argument("--model", default=minutes_set.default_model(), help="default: the network's, else "
                        + minutes_set.DEFAULT_MODEL)
    parser.add_argument("--effort", choices=minutes_set.EFFORTS, default=minutes_set.default_effort(),
                        help="for the summaries (default: the network's, else none sent, the model's own)")
    parser.add_argument("--input-price", type=float, help="dollars per million tokens (default: the model's in PRICES)")
    parser.add_argument("--output-price", type=float)
    parser.add_argument("--json", type=Path, help="also save every result here")
    args = parser.parse_args(argv)
    prices = minutes_set.prices_for(args.model, args.input_price, args.output_price)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY: the set is run against the real model.")
    import anthropic
    client = anthropic.Anthropic()
    meetings = json.loads(SET.read_text(encoding="utf-8"))["meetings"]
    if args.only:
        meetings = [m for m in meetings if m["name"] == args.only]
        if not meetings:
            raise SystemExit(f"No meeting named {args.only} in {SET}")
    results = []
    for meeting in meetings:
        print(f"{meeting['name']}...", file=sys.stderr, flush=True)
        try:
            results.append(evaluate(meeting, client, args.model, prices, effort=args.effort))
        except (SystemExit, OSError, ValueError) as e:
            # One meeting whose transcript can't be fetched, or isn't the one checked by hand, doesn't lose the
            # others' results (already paid for): it's reported, and fails the run.
            results.append({"name": meeting["name"], "error": str(e)})
    run = {"set": "recordings", "model": args.model, "effort": args.effort, "prices": prices}
    text, failed = report(results, run)
    print(text)
    if args.json:
        args.json.write_text(json.dumps(minutes_set.without_costs({**run, "totals": totals_of(results), "documents": results}),
                                        indent=2) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
