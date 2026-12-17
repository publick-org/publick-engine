"""The state search functions on AWS Lambda, beside the file system that holds the states' search files
(pipeline/state_search.py, pipeline/state_query.py). Two handlers, from the same package as the meetings server's:

search: one search of one state's files, for the meetings server, which searches the state town by town if this
    answers with an error or not at all. Event: {"state", "query", "towns" (slugs, optional), "kind", "start",
    "end", "board", "sort", "limit", "seconds" (optional: how long it may run, up to SEARCH_SECONDS), "town_limit"
    (optional: how many towns by_town gives, up to MAX_TOWNS; BY_TOWN_LIMIT if left out)}.
    Answer: {"total", "results", "alternatives", "by_town", "towns_matched"}, or {"error", "reason"}: alternatives
    true, as the query's OR in capitals is read as alternatives (an earlier release read it as a word); by_town, the
    first town_limit towns with a match, as state_query.by_town() gives them, and towns_matched, how many there are,
    both left out where there wasn't time for them.

    With "decisions" (the words, as search_decisions takes them) in place of "query", a search of the decisions the
    state's files hold (state_query.decisions()): {"state", "decisions", "towns" (optional), "kind", "start", "end",
    "limit", "seconds" (optional)}. Answer: {"decisions": true, "total", "results" (decisions.csv's columns and
    "town"), "by_town" (every town with a match: "town", "count", "newest", "oldest"), "missing" (the towns asked
    for that the files hold no decisions for)}, or {"error", "reason"}: reason "no decisions" for files from a
    release before them. A release before decisions reads such an event as a search of no words, and answers with
    no "decisions".

load: an S3 event for a state's staged.json, which names the state's base and delta under the staging prefix
    (STATE_SEARCH_PREFIX/<st>/, in STATE_SEARCH_BUCKET):
    {"format": STAGED_FORMAT, "version": 1, "state": "MA", "base": "<file>", "delta": "<file>" or null}
    Each file the folder doesn't have yet is copied in through a .part file and renamed (a name is never written
    twice), each checked to be the state's base or delta of the digest its name gives; then the state's pointer is
    replaced (written aside, then renamed), so a search sees the old files or the new ones, never a mix. The files it
    no longer names are kept GRACE_SECONDS, for searches that have them open, then deleted.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote_plus

from pipeline import document_search, state_query
from pipeline.meetings_query import DECISION_KINDS, QueryError, _any_of, _has_all, _has_any, _words

STAGED_FORMAT, STAGED_VERSION = "publick-statesearch-staged", 1
STAGED = "staged.json"
# A file the pointer no longer names is kept this long: no search holds a file longer than the function's timeout.
GRACE_SECONDS = 3600
MAX_LIMIT = 100
# Towns named in one search: more than any state's municipalities (about 2,600 in the largest).
MAX_TOWNS = 5000
NAME = re.compile(r"(?P<st>[a-z]{2})-(?P<kind>base|delta)-(?P<digest>[0-9a-f]{64})\.sqlite")

_files: state_query.StateFiles | None = None


class BadRequest(ValueError):
    pass


def _request(event: dict) -> dict:
    if not isinstance(event, dict):
        raise BadRequest("not an object")
    state = str(event.get("state") or "").lower()
    if not re.fullmatch(r"[a-z]{2}", state):
        raise BadRequest("state: two letters")
    sort = event.get("sort") or "newest"
    if sort not in state_query.SORTS:
        raise BadRequest(f"sort: one of {', '.join(state_query.SORTS)}")
    limit = event.get("limit") or 20
    if not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise BadRequest(f"limit: 1 to {MAX_LIMIT}")
    towns = event.get("towns")
    if towns is not None and (not isinstance(towns, list) or len(towns) > MAX_TOWNS
                              or not all(isinstance(t, str) for t in towns)):
        raise BadRequest(f"towns: up to {MAX_TOWNS} slugs")
    town_limit = event.get("town_limit", state_query.BY_TOWN_LIMIT)
    if isinstance(town_limit, bool) or not isinstance(town_limit, int) or not 1 <= town_limit <= MAX_TOWNS:
        raise BadRequest(f"town_limit: 1 to {MAX_TOWNS}")
    seconds = event.get("seconds")
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                or not 0 < seconds <= document_search.SEARCH_SECONDS):
        raise BadRequest(f"seconds: more than 0, up to {document_search.SEARCH_SECONDS}")
    for field in ("query", "kind", "start", "end", "board"):
        if event.get(field) is not None and not isinstance(event[field], str):
            raise BadRequest(f"{field}: a string")
    # The query and the board as the meetings server takes them: each word is more work on every match.
    why = (document_search.refused(event.get("query"), "query")
           or document_search.refused(event.get("board"), "board", alternatives=False))
    if why:
        raise BadRequest(why)
    return {"state": state, "text": event.get("query") or "", "towns": towns, "kind": event.get("kind"),
            "start": event.get("start"), "end": event.get("end"), "board_words": _words(event.get("board")),
            "sort": sort, "limit": limit, "seconds": seconds, "town_limit": town_limit}


def _decisions_request(event: dict) -> dict:
    """A search of decisions, checked as the meetings server checks search_decisions' arguments."""
    state = str(event.get("state") or "").lower()
    if not re.fullmatch(r"[a-z]{2}", state):
        raise BadRequest("state: two letters")
    text = event.get("decisions")
    if not isinstance(text, str):
        raise BadRequest("decisions: a string")
    try:
        groups = _any_of(text)
    except QueryError as e:
        raise BadRequest(str(e)) from None
    if not groups:
        raise BadRequest("decisions: no words")
    limit = event.get("limit") or 25
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise BadRequest(f"limit: 1 to {MAX_LIMIT}")
    towns = event.get("towns")
    if towns is not None and (not isinstance(towns, list) or len(towns) > MAX_TOWNS
                              or not all(isinstance(t, str) for t in towns)):
        raise BadRequest(f"towns: up to {MAX_TOWNS} slugs")
    kind = event.get("kind")
    if kind is not None and kind not in DECISION_KINDS:
        raise BadRequest(f"kind: one of {', '.join(DECISION_KINDS)}")
    for field in ("start", "end"):
        value = event.get(field)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
            raise BadRequest(f"{field}: a date, YYYY-MM-DD")
    seconds = event.get("seconds")
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                or not 0 < seconds <= document_search.SEARCH_SECONDS):
        raise BadRequest(f"seconds: more than 0, up to {document_search.SEARCH_SECONDS}")
    return {"state": state, "groups": groups, "towns": towns, "kind": kind, "start": event.get("start"),
            "end": event.get("end"), "limit": limit, "seconds": seconds}


def _search_decisions(event: dict) -> dict:
    global _files
    try:
        r = _decisions_request(event)
    except BadRequest as e:
        return {"error": str(e), "reason": "request"}
    if _files is None:
        _files = state_query.StateFiles(state_query.folder())
    if r["towns"] == []:
        return {"decisions": True, "total": 0, "results": [], "by_town": [], "missing": []}
    try:
        db, _ = _files.get(r["state"])
        found, total, by_town, missing = state_query.decisions(db, r["groups"], r["towns"], r["kind"], r["start"],
                                                               r["end"], r["limit"], _has_any, r["seconds"])
    except state_query.NoDecisions as e:
        return {"error": str(e), "reason": "no decisions"}
    except state_query.SearchTooLong as e:
        return {"error": str(e), "reason": "too long"}
    except (state_query.StateFileError, sqlite3.Error) as e:
        _files.drop(r["state"])
        return {"error": str(e), "reason": "unavailable"}
    return {"decisions": True, "total": total, "results": found, "by_town": by_town, "missing": missing}


def search(event, context=None) -> dict:
    global _files
    if isinstance(event, dict) and "decisions" in event:
        return _search_decisions(event)
    try:
        r = _request(event)
    except BadRequest as e:
        return {"error": str(e), "reason": "request"}
    if _files is None:
        _files = state_query.StateFiles(state_query.folder())
    if r["towns"] == []:
        # A filter that leaves no town: nothing, not the whole state.
        return {"total": 0, "results": [], "alternatives": True}
    try:
        db, stats = _files.get(r["state"])
        found, total, towns = state_query.search(db, stats, r["text"], r["towns"], r["kind"], r["start"], r["end"],
                                                 r["board_words"], r["sort"], r["limit"], _has_all, r["seconds"],
                                                 r["town_limit"])
    except state_query.SearchTooLong as e:
        return {"error": str(e), "reason": "too long"}
    except (state_query.StateFileError, sqlite3.Error) as e:
        # Opened again on the next search: a connection that failed (a stale file handle, say) isn't kept.
        _files.drop(r["state"])
        return {"error": str(e), "reason": "unavailable"}
    out = {"total": total, "results": found, "alternatives": True}
    if towns is not None:
        out["by_town"], out["towns_matched"] = towns
    return out


# --- load ---

def _check(path: Path, st: str, kind: str, digest: str) -> None:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta"))
    finally:
        db.close()
    if (meta.get("format"), meta.get("version"), meta.get("kind"), meta.get("digest"), (meta.get("state") or "").lower()) \
            != (state_query.FORMAT, state_query.VERSION, kind, digest, st):
        raise ValueError(f"{path.name}: its meta isn't the {st.upper()} {kind} of that digest")


def _copy_in(s3, bucket: str, key: str, folder: Path, name: str) -> bool:
    """Copy one staged file into the folder, if it isn't there; whether it was copied."""
    target = folder / name
    if target.exists():
        return False
    part = folder / f".{name}.{uuid.uuid4().hex}.part"
    s3.download_file(bucket, key, str(part))
    with open(part, "rb") as f:
        os.fsync(f.fileno())
    m = NAME.fullmatch(name)
    _check(part, m["st"], m["kind"], m["digest"])
    os.replace(part, target)
    return True


def publish(folder: Path, st: str, base: str, delta: str | None, now: float) -> dict:
    """Replace the state's pointer to name base and delta; let go of what it named before (kept GRACE_SECONDS),
    and delete the state's files let go of longer ago, and leftovers no pointer names. Gives the new pointer."""
    path = folder / f"{st}.json"
    try:
        old = json.loads(path.read_text())
        readable = isinstance(old, dict)
    except FileNotFoundError:
        old, readable = {}, True
    except (OSError, ValueError):
        # Another load's pointer, or a damaged one: nothing is let go of or deleted on its word.
        old, readable = {}, False
    old = old if isinstance(old, dict) else {}
    ours = lambda name: isinstance(name, str) and (m := NAME.fullmatch(name)) is not None and m["st"] == st  # noqa: E731
    retired = {n: w for n, w in (old.get("retired") or {}).items() if ours(n) and isinstance(w, (int, float))}
    for name in (old.get("base"), old.get("delta")):
        if ours(name) and name not in (base, delta):
            retired.setdefault(name, now)
    # A name tonight's files have again (a digest that came back) is named, not retired.
    retired.pop(base, None)
    retired.pop(delta, None)
    for name, when in list(retired.items()):
        if now - when >= GRACE_SECONDS:
            (folder / name).unlink(missing_ok=True)
            del retired[name]
    pointer = {"format": state_query.POINTER_FORMAT, "version": state_query.POINTER_VERSION, "state": st.upper(),
               "base": base, "delta": delta, "retired": retired,
               "published_at": datetime.fromtimestamp(now, timezone.utc).replace(microsecond=0).isoformat()}
    aside = folder / f".{st}.json.{uuid.uuid4().hex}.part"
    with open(aside, "w") as f:
        json.dump(pointer, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(aside, path)
    if not readable:
        return pointer
    # Leftovers: the state's files (or parts) neither named nor let go of, older than the grace (a copy that died).
    keep = {base, delta, *retired}
    for p in folder.iterdir():
        part = p.name.endswith(".part")
        name = re.sub(r"\.[0-9a-f]{32}\.part$", "", p.name.lstrip(".")) if part else p.name
        m = NAME.fullmatch(name)
        if not m or m["st"] != st or (not part and name in keep):
            continue
        try:
            if now - p.stat().st_mtime >= GRACE_SECONDS:
                p.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    return pointer


def load(event, context=None) -> dict:
    import boto3

    bucket_name = os.environ["STATE_SEARCH_BUCKET"]
    prefix = os.environ.get("STATE_SEARCH_PREFIX", "statesearch").strip("/")
    folder = state_query.folder()
    s3 = boto3.client("s3")
    done = []
    for record in (event or {}).get("Records") or []:
        key = unquote_plus(record["s3"]["object"]["key"])
        m = re.fullmatch(rf"{re.escape(prefix)}/([a-z]{{2}})/{re.escape(STAGED)}", key)
        if record["s3"]["bucket"]["name"] != bucket_name or not m:
            continue
        st = m[1]
        staged = json.loads(s3.get_object(Bucket=bucket_name, Key=key)["Body"].read())
        if staged.get("format") != STAGED_FORMAT or staged.get("version") != STAGED_VERSION:
            raise ValueError(f"{key}: not a staged file this reads")
        names = {"base": staged.get("base"), "delta": staged.get("delta")}
        for kind, name in names.items():
            if name is None and kind == "delta":
                continue
            n = NAME.fullmatch(name or "")
            if not n or n["st"] != st or n["kind"] != kind:
                raise ValueError(f"{key}: its {kind} {name!r} isn't a {st.upper()} {kind}'s name")
        copied = [name for name in names.values()
                  if name and _copy_in(s3, bucket_name, f"{prefix}/{st}/{name}", folder, name)]
        pointer = publish(folder, st, names["base"], names["delta"], time.time())
        done.append({"state": st.upper(), "copied": copied, "base": pointer["base"], "delta": pointer["delta"]})
    print(json.dumps({"loaded": done}))
    return {"loaded": done}
