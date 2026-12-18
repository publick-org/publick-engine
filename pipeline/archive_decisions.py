"""The decisions read from the minutes in a town's document archive (pipeline/document_archive.py), for search.

The archive keeps a town's past agendas and minutes, from [document_archive] since on, beyond the meetings its site
summarizes ([summaries] since). Its documents have no summary, so search_decisions (pipeline/meetings_query.py), which
reads the decisions of the site's summaries, finds nothing in them. A town with [document_archive] decisions_since
(YYYY-MM-DD) also has the decisions read from its archive's minutes from that day on: each minutes' decisions only,
asked as a summary of minutes asks for them (summarize.KINDS["minutes"]), from the archive's text of it, and checked
against that text without AI (pipeline/factcheck.py) as a summary's are. Without decisions_since, none are read, and
the site's build writes none.

They're read in the daily summaries' run (summarize.run()), after everything else it does: only once every summary
waiting is made, and from what's left of the run's budget, as the backlog's (older=True), at most PER_RUN a run,
newest first. Each is logged in the cost log as ARCHIVE_DECISIONS (pipeline/cost_log.py).

Each minutes' decisions are saved in data/archive-decisions/<sha256>.json, with no cost in it. A minutes is read once
(one skipped as too long or with no text is read again when the limit grows or its text changes): one the archive's
manifest for its year no longer lists (taken off, or its text withheld) has its file removed; one that has a summary
record (the site's own copy of the same document) is not read, as the site has its decisions. The site's build writes
them to /meetings/data/archive-decisions.csv (build_site.meeting_downloads()), which no page links: only the search
tools read it, beside decisions.csv, each labeled as from the archive."""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

from pipeline import cost_log, document_archive, factcheck, summarize
from pipeline.files import write_atomic

FOLDER = "archive-decisions"
# The prompt's version: a minutes' file keeps the version it was read with. Raised when what's asked changes; the
# files already saved are kept as they are.
VERSION = 1
# The STOPPED_EARLY entry's name for a minutes whose decisions couldn't be read.
WHAT = "archive-decisions"
# The most minutes read in one run.
PER_RUN = 50
# A page of minutes' text, in characters, for the output's estimate (summarize.output_estimate()).
PAGE_CHARS = 3000
# The longest text read without a long-prompt price: the longest a part of a summary is sent at
# (summarize.part_prompt_tokens()). Longer minutes are skipped and noted, as read.
MAX_CHARS = 300_000
# A run stops after this many texts in a row couldn't be read: the documents host is down, and each waits its
# timeout.
FAILED_IN_A_ROW = 3


def _spec() -> dict:
    """What's asked: the minutes summary's system prompt, and of its prompt the decisions only."""
    minutes = summarize.KINDS["minutes"]
    prompt = minutes["prompt"]
    properties = minutes["schema"]["properties"]
    return {
        "system": minutes["system"],
        "max_tokens": minutes["max_tokens"],
        "prompt": "These are the posted minutes for: {title}, {date}.\n\nReturn:\n" + prompt[prompt.index("- is_minutes:"):],
        "schema": {"type": "object",
                   "properties": {"is_minutes": properties["is_minutes"], "decisions": properties["decisions"]},
                   "required": ["is_minutes", "decisions"], "additionalProperties": False},
    }


SPEC = _spec()


def enabled(config: dict) -> str | None:
    """The town's decisions_since, or None when its archive's decisions aren't read."""
    table = config.get("document_archive")
    since = table.get("decisions_since") if isinstance(table, dict) else None
    return since or None


def folder(data_dir: Path) -> Path:
    return data_dir / FOLDER


def saved(data_dir: Path) -> dict[str, dict]:
    """Each minutes read, by sha256 (its file's name). A file that can't be read is left out."""
    found = {}
    for path in sorted(folder(data_dir).glob("*.json")) if folder(data_dir).is_dir() else []:
        try:
            found[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return found


def listed(base: str, since: str, today: date, fetch, withheld: set[str],
           years: set[str] | None = None) -> dict[str, dict]:
    """Each minutes the archive's manifests list from since on, with a text, by sha256: its date, board, title, link,
    how its text was read, and its text's address. A text withheld ([full_text] withheld, or so marked in the
    manifest) isn't listed. The years whose manifest was read are added to years. matters.TextError if a manifest
    can't be read."""
    from pipeline.matters import TextError

    found = {}
    for year in range(int(since[:4]), today.year + 2):
        body = fetch(f"{base}manifests/{year}.json")
        if body is None:
            continue
        if years is not None:
            years.add(str(year))
        try:
            documents = json.loads(body).get("documents") or {}
        except (ValueError, AttributeError) as e:
            raise TextError(f"the archive's {year} manifest isn't JSON") from e
        for _key, entry in sorted(documents.items()):
            if (not isinstance(entry, dict) or entry.get("kind") != "minutes" or not entry.get("sha256")
                    or not entry.get("text") or entry.get("withheld") or entry["sha256"] in withheld
                    or not isinstance(entry.get("date"), str) or entry["date"] < since):
                continue
            found.setdefault(entry["sha256"], {
                "sha256": entry["sha256"], "date": entry["date"], "board": entry.get("board") or "",
                "title": entry.get("title") or entry.get("board") or "Meeting",
                "source_url": entry.get("source_url") or "", "text_from": entry.get("text_from") or "text layer",
                "text_url": base + entry["text"]})
    return found


def request(model: str, text: str, title: str, day: str, effort: str | None = None) -> dict:
    """The request for a minutes' decisions, from its text."""
    block = {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": summarize.untagged(text)}}
    return {
        "model": model,
        "max_tokens": SPEC["max_tokens"],
        "system": SPEC["system"],
        "messages": [{"role": "user", "content": [
            *summarize.as_data([block]),
            {"type": "text", "text": SPEC["prompt"].format(title=title, date=day)},
        ]}],
        "output_config": {**({"effort": effort} if effort else {}),
                          "format": {"type": "json_schema", "schema": SPEC["schema"]}},
    }


def max_chars(settings: dict) -> int:
    """The longest text read: under the long-prompt price's threshold where the model has one."""
    tokens = summarize.part_prompt_tokens(settings)
    if tokens is None:
        return MAX_CHARS
    fixed = summarize.TEXT_ESTIMATE["input_fixed"]["minutes"]
    return min(MAX_CHARS, int((tokens - fixed) * summarize.TEXT_ESTIMATE["chars_per_token"]["minutes"]))


def estimate(chars: int, settings: dict) -> float:
    """What reading a minutes' decisions from a text this long is likely to cost (summarize.estimated_cost())."""
    tokens = (summarize.TEXT_ESTIMATE["input_fixed"]["minutes"]
              + math.ceil(chars / summarize.TEXT_ESTIMATE["chars_per_token"]["minutes"]))
    return summarize.cost({"input_tokens": tokens,
                           "output_tokens": summarize.output_estimate("minutes", max(1, math.ceil(chars / PAGE_CHARS)))},
                          settings)


def save(data_dir: Path, sha: str, record: dict) -> None:
    folder(data_dir).mkdir(parents=True, exist_ok=True)
    write_atomic(folder(data_dir) / f"{sha}.json", json.dumps(record, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


def has_summary(data_dir: Path, sha: str) -> bool:
    return (summarize.summaries_dir(data_dir) / f"{sha}.json").exists()


def _skipped_before(record: dict, doc: dict, longest: int) -> bool:
    """Whether a minutes skipped before is to be read now: its text has moved (read again, or OCR'd since), or it's
    no longer too long to read."""
    if not record.get("skipped"):
        return False
    if record.get("text_url") != doc["text_url"]:
        return True
    return record["skipped"] == "too long" and int(record.get("chars") or 0) <= longest


def read(steps: "summarize.SummaryRun", fetch=None) -> int:
    """Read the decisions of the archive's minutes waiting, from what's left of the run's budget (the module
    docstring). Gives how many were read."""
    from pipeline.matters import TextError, archive_base, http_get

    since, config, data_dir, settings = enabled(steps.config), steps.config, steps.data_dir, steps.settings
    base = archive_base(config)
    if not since or not base or steps.stopped or steps.unpriced:
        return 0
    if steps.waiting_count - steps.done + len(steps.waiting):
        # Every summary waiting comes first.
        return 0
    fetch = fetch or http_get
    today = steps.now.date()
    try:
        withheld = document_archive.withheld_shas(config)
        years: set[str] = set()
        found = listed(base, since, today, fetch, withheld, years)
    except (TextError, ValueError) as e:
        steps.errors.append(f"archive decisions: the archive's list couldn't be read ({e})")
        return 0
    done = saved(data_dir)
    # A minutes no longer listed: its decisions aren't kept. Only a year whose manifest was read says so: one that
    # answered nothing just now (a 403 while it's written) mustn't lose its year's decisions, to be read again.
    gone = {sha for sha, record in done.items() if sha not in found
            and (str(record.get("date") or "")[:4] in years or str(record.get("date") or "") < since)}
    for sha in sorted(gone):
        try:
            (folder(data_dir) / f"{sha}.json").unlink()
        except OSError as e:
            steps.errors.append(f"archive decisions: {sha[:12]}'s file couldn't be removed ({e})")
    tries_found = summarize.stopped_early(data_dir)
    model = settings["model"]
    longest = max_chars(settings)
    waiting = sorted((doc for sha, doc in found.items()
                      if (sha not in done or _skipped_before(done[sha], doc, longest)) and not has_summary(data_dir, sha)
                      and not summarize.gave_up(data_dir, sha, WHAT, model, VERSION, tries_found)),
                     key=lambda d: (d["date"], d["sha256"]), reverse=True)
    count = failed = 0
    for doc in waiting:
        if count >= PER_RUN or failed >= FAILED_IN_A_ROW:
            break
        if steps.over_budget(older=True):
            steps.stopped = steps.stopped or "archive decisions wait: this run's budget for them is spent"
            break
        sha = doc["sha256"]
        try:
            body = fetch(doc["text_url"])
        except TextError as e:
            steps.errors.append(f"archive decisions: {sha[:12]}'s text couldn't be read ({e})")
            failed += 1
            continue
        failed = 0
        if body is None:
            continue
        text = body.decode("utf-8", errors="replace")
        about = {k: doc[k] for k in ("sha256", "date", "board", "title", "source_url", "text_from")}
        if not text.strip() or len(text) > longest:
            # Not read, and not fetched again: too long to read at the run's price, or no text to read.
            save(data_dir, sha, {**about, "version": VERSION, "skipped": "too long" if text.strip() else "no text",
                                 "chars": len(text), "text_url": doc["text_url"],
                                 "made_at": steps.now.isoformat(timespec="seconds")})
            continue
        if steps.room(older=True) < estimate(len(text), settings):
            steps.stopped = steps.stopped or "archive decisions wait: this run's budget for them is spent"
            break
        count += 1

        def tried(why, sha=sha) -> None:
            tries = summarize.record_stopped_early(data_dir, sha, WHAT, model, VERSION)
            steps.errors.append(f"archive decisions: {sha[:12]}: {why}" + summarize.not_tried_again(tries))

        try:
            with steps.client.messages.stream(**request(model, text, doc["title"], doc["date"],
                                                        settings.get("effort"))) as stream:
                response = stream.get_final_message()
        except Exception as e:
            if steps.out_of_credit(e):
                break
            if summarize.transient(e):
                steps.errors.append(f"archive decisions: {sha[:12]}: {e}")
            else:
                tried(e)
            continue
        usage = summarize.translate.usage_of(response)
        paid = summarize.cost(usage, settings)
        steps.log.request(response, cost_log.ARCHIVE_DECISIONS, paid, doc=sha, model=model, usage=usage)
        steps.spent += paid
        steps.spent_backlog += paid
        for k in steps.tokens:
            steps.tokens[k] += usage[k]
        try:
            result, _ = summarize.summary_result(response)
            record = summarize.split_decisions({"is_minutes": bool(result.get("is_minutes")),
                                                "decisions": list(result.get("decisions") or [])})
            record["fact_check"] = factcheck.check(record, "minutes", [text], steps.check_words, meeting_date=doc["date"])
        except summarize.StoppedEarly as e:
            tried(f"stopped early ({e})")
            continue
        except Exception as e:  # one bad answer must not stop the rest
            tried(f"its answer couldn't be read ({e})")
            continue
        save(data_dir, sha, {**about, **record, "version": VERSION, "model": model,
                             "made_at": steps.now.isoformat(timespec="seconds")})
        steps.archive_decisions += 1
    return count


def shown_decisions(data_dir: Path, withheld: set[str] = frozenset()) -> list[dict]:
    """Each decision read from the archive's minutes that its fact check lets show, with its minutes: those of a
    minutes the check could read the text of, and not one the site now has a summary of (its decisions are the
    site's), nor one whose text is withheld ([full_text] withheld), which read() removes when it next lists them."""
    rows = []
    for sha, record in saved(data_dir).items():
        if record.get("skipped") or record.get("is_minutes") is False or not record.get("decisions") or sha in withheld:
            continue
        if (record.get("fact_check") or {}).get("source") not in ("pdf", "partial") or has_summary(data_dir, sha):
            continue
        display = factcheck.shown(record, record, "minutes")
        for decision in (display or {}).get("decisions") or []:
            rows.append({"date": record.get("date") or "", "board": record.get("board") or "",
                         "decision": decision, "source_url": record.get("source_url") or "", "sha256": sha})
    return sorted(rows, key=lambda r: (r["date"], r["board"], r["sha256"]), reverse=True)

