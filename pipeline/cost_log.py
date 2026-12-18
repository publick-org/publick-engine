"""What a town's requests to the model cost: a line for each one, and each month's totals made from them.

Every request the model answers is paid for, whether what it made is saved or not. Each one is
written, as soon as it's answered, to the run's log for the month (the month in the town's time
zone, as the run's), one JSON object a line:

    {"at": "2026-10-15T09:12:03-04:00", "kind": "summary", "key": "msg_01...", "doc": "<SHA-256>",
     "model": "...", "usage": {"input_tokens": 41200, "output_tokens": 1650}, "cost": <dollars>}

kind is what the request was for: summary (a summary saved), part (a part of a document too long to
summarize at once, summarized for its summary, with its first and last pages, "pages"; the summary line of such a
document has "sent" as {"parts", "pages"}, not as a request sent whole has it), transcript (some pages of a scan
transcribed), translation (a summary translated), draft (a batch of the town's own text drafted in
another language), review (a translation's or a draft's meaning reviewed), digest (the weekly digest's
subject chosen and written, pipeline/digest_subject.py, with the issue's Monday, "issue"), recording (a part of a
meeting's video transcribed by Gemini, pipeline/youtube.py, with the recording's id as its "doc"), matters and
matters-relook (a request for the town's record of matters, pipeline/matters.py, a matters line with its "phase"),
archive-decisions (the decisions read from minutes in the town's document archive, pipeline/archive_decisions.py),
failed (one that
stopped early, or whose result couldn't be read or saved), or seed (the month's costs from before its log,
below). A translation's, draft's, or review's line also has its language, "lang". key names the
request: its response's id, or for one request of a batch, the batch's id and the request's
custom_id.

One kind of line is no request paid for: batch-sent (SENT), written when a batch is sent, keyed by its id
(sent_key()), with its summaries' and translations' counts and its "estimated_cost", and no "cost":

    {"at": "...", "kind": "batch-sent", "key": "msgbatch_01...:sent", "documents": 16, "translations": 3,
     "estimated_cost": <dollars>}

Its requests are paid for, and logged, when the batch is collected, so the month's row, the network's total and a
run's record leave it out (totals(), run_usage()): a batch with a sent line and none of its own (keys starting
with its id) is one sent but not collected yet. A key the month's lines already have isn't written again, so each request counts once
however often it's recorded: a batch collected again after a run was stopped partway, or a write
tried again.

Where the costs are kept
------------------------

Not in git: the town's data folder is public, and so is everything committed to it. With the
private store's keys (PRIVATE_KEYS: an S3-compatible bucket with no public address, Cloudflare R2
for the Publick network), a town's costs are kept in that bucket under costs/<town>/, where <town>
is its [storage] prefix, or else its config's name (town_prefix):

    costs/<town>/<YYYY-MM>/<run>.jsonl   one run's lines for the month, one object a run
    costs/<town>/<YYYY-MM>/seed.jsonl    the month's lines from before the town had a log (below)
    costs/<town>/summary-costs.json      each month's totals, made from the lines (the ledger)
    costs/<town>/started                 the town's log has begun (it has been seeded)

A bucket has no append, so each run writes an object of its own, named for the run (a time and a
random part), and a month's lines are all of its objects' lines, read in the order of their names
(seed first), each key once. Each line is first appended to a local copy of the run's object,
data/costs/pending/<YYYY-MM>/<run>.jsonl, flushed to disk (fsync), then the whole copy is uploaded
in place of the run's object, and the ledger with it. So a run stopped at any moment has counted
every request but the one in flight, even if its machine is lost. A copy whose upload failed, or
that a stopped run left behind, is uploaded by the next run that opens the town's log on the same
machine (the next step of the same job), and deleted once uploaded.

Without the keys (the tests, a town run on its own, a run without the private store), the same
layout is kept in the town's own folder: each run's lines in data/costs/<YYYY-MM>/<run>.jsonl,
written in place, and the ledger in data/summary-costs.json, where the engine has always kept it.
data/costs/ has a .gitignore that leaves all of it out of git, so its lines are never committed
whatever the repository's own .gitignore says.

Each run adds an object to its month, so a month's reads would grow with its runs: once a month has
MERGE_AT runs' objects, the next run to open the log merges those started more than OPEN_HOURS ago into
one (merge_month), named after the last run it holds with "-merged" at the end, so it sorts where that
run did; the seed stays apart, and so do runs that may still be open.

Two runs of a town can have its log open at once (a recordings run beside the daily one). Each writes
only its own run's object; the ledger's month row is counted again from every run's object at each
save, after the ledger is read, and the ledger written only if no other run wrote it since (If-Match),
so neither run's lines drop out of the row or the network's total.

Each line written in a network run (pipeline/network.py's run_town) has the run's name too, "run" (RUN_ENV, which
the run gives each of its steps, and they their own processes). At the run's end, what its lines add up to (run_usage:
its requests, tokens and cost, in all and by kind) is kept with the costs, as runs/<run>.json (save_run), for reading
what each town's runs cost. A batch's lines are written when it's collected, so its cost is the collecting run's. A
run apart from run_town (pipeline.fetch_recordings, run by the network's recordings workflow) has no run name: its
lines count in the month's row, and in no run's record.

    costs/<town>/runs/<run>.json         {"run", "started_at", "finished_at", "seconds", "requests", "cost", ...}

and without the keys, in data/costs/runs/, out of git with the rest.

A line cut short by a stop is skipped when the lines are read, and the next one starts on a line of
its own.

The network's total
-------------------

With the private store, the network's budget step reads one object for the month rather than every town's
ledger: costs/_network/<YYYY-MM>.json, each town's cost for the month so far by its prefix, as its ledger's
month row counts it (month_cost), with "complete" once every town is in it:

    {"towns": {"gloucester-ma": 12.3456, ...}, "complete": true}

A town's run writes its own entry when its log opens, when it closes, and between at most every
TOTAL_EVERY seconds, as its month's cost, not an amount added, so a write tried again changes nothing.
So a run stopped before it closes leaves at most that much of its spending out of the total until the
town's next run opens its log.
Runs of many towns write it at once, so each write is conditional (If-Match on the ETag read, or
If-None-Match for the month's first): one that another run's write beat reads the object again and
tries again (NetworkTotal.update). A write that still fails is reported and left to the run's next one;
the town's ledger stays the record, and the budget step fills a town's entry from it when the month's
object isn't complete (network.py's summary_budget).

A day's requests to a shared service
-----------------------------------

A service every town's runs share, under one key, limits the requests it takes a day (Gemini's, which
transcribes YouTube videos: pipeline/youtube.py). Each request is counted before it's sent, in one object
for the day: costs/_network/requests/<service>/<YYYY-MM-DD>.json, {"requests": n}, written as the total
is, conditionally, so the count holds across every town running at once (DailyRequests). A request the
day's limit doesn't leave room for isn't sent. Without the private store, the count is kept in the town's
data/costs/, as its lines are.

The ledger
----------

The ledger's month row (summary-costs.json), which the network reads for its monthly budget, is
made from the month's lines after each line, in the form it has always had: cost and documents for
each document's latest summary this month, replaced_cost for the earlier summaries of a document
made again this month, failed_cost, transcript_cost, and translation_cost and translations
(translations, their reviews, and drafts; each document's translation into a language counts once,
and a batch of drafts as one), digest_cost, recording_cost, archive_decisions_cost, and matters_cost. matters_cost isn't in COSTS: the
record of matters has caps of its own (pipeline/matters.py), so what it costs doesn't count toward a month's
summaries' budget or the network's total. Making it reads the one month's lines, never the summaries. A month
with no lines keeps its row as it is, as do the months before the town had a log.

The summary, transcription, and translation records saved in the town's data folder, and its
drafts file, carry no cost or token counts (ON_RECORDS; without_costs() takes them out of a record
as it's saved): the folder is public, and the lines hold each request's. A record saved by an
older version of the engine may still have them; it's read as it is, and loses them when it's saved
again.

A town from before the log starts one with the current month, once: a seed object with a line for
each summary and translation saved this month, and each batch of drafts, at the cost its file
records (none, for a record saved without one), and one seed line with the rest of the month's row
(failed, transcript, and replaced costs, which no file records, and whatever of its cost and
translation_cost the files' lines don't account for). The month's total goes on from what it was.
The row comes from the ledger the town had: the private store's, which the network's budget step imports from the town's
data/summary-costs.json before any town runs (import_ledger), or else that file itself. With the
private store, the local data/summary-costs.json is deleted once the store has the town's log, so
the run's data commit takes it out of git.

pipeline.summarize's `ledger --check` compares the lines with the summary, transcription, and
translation files saved in each month (and, for a file that records a cost, that cost), and lists
every difference without changing either.

Nothing here prints what anything cost: the network's run logs are public.
"""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline.files import write_atomic

FOLDER = "costs"
# The network run a step's requests are part of, which each line written then names ("run"), and where each run's
# totals are kept (save_run).
RUN_ENV = "PUBLICK_RUN"
RUNS = "runs"
# What each month cost, made from the lines; the network reads it (pipeline/network.py's town_ledger).
LEDGER = "summary-costs.json"
# What a month's row of the ledger counts as paid for.
COSTS = ("cost", "failed_cost", "transcript_cost", "translation_cost", "replaced_cost", "digest_cost", "recording_cost",
         "archive_decisions_cost")
# The kinds of line that count as translation_cost.
TRANSLATING = ("translation", "draft", "review")
# The record of matters' requests (pipeline/matters.py): counted in the row as matters_cost, which isn't in COSTS.
MATTERS_KINDS = ("matters", "matters-relook")
# The decisions read from archived minutes (pipeline/archive_decisions.py): counted as archive_decisions_cost.
ARCHIVE_DECISIONS = "archive-decisions"
# A batch sent, before any of its requests is paid for (the module docstring): counted nowhere.
SENT = "batch-sent"
KINDS = ("summary", "part", "transcript", "failed", "seed", "digest", "recording", ARCHIVE_DECISIONS,
         SENT) + TRANSLATING + MATTERS_KINDS
# What a request cost and the tokens it took, which records saved in the town's data folder don't carry:
# its lines in the log hold them (the module docstring).
ON_RECORDS = ("cost", "usage", "replaced_cost", "transcript_cost", "transcript_usage")
# In data/costs/: nothing in the folder is committed, this file included.
GITIGNORE = "*\n"
# The run copies waiting to be uploaded to the private store, under data/costs/.
PENDING = "pending"
SEED = "seed"
STARTED = "started"
# The private store: an S3-compatible endpoint (https://<account id>.r2.cloudflarestorage.com), its
# bucket, and a key that can read and write that bucket. Every step that reads or writes costs gets
# them; no other step does (pipeline/network.py's keyed, pipeline/update.py's step_env).
PRIVATE_KEYS = ("PRIVATE_ENDPOINT", "PRIVATE_BUCKET", "PRIVATE_ACCESS_KEY_ID", "PRIVATE_SECRET_ACCESS_KEY")
# The private store's region, optional: R2 takes "auto", the default; Amazon S3 needs the bucket's own
# (us-east-2, say), with PRIVATE_ENDPOINT its regional address (https://s3.us-east-2.amazonaws.com).
PRIVATE_REGION = "PRIVATE_REGION"

# The network's running total for each month (the module docstring): costs/_network/<YYYY-MM>.json.
NETWORK = "_network"
# Each day's requests to a service many towns share (DailyRequests): costs/_network/requests/<service>/<day>.json.
REQUESTS = "requests"
# How often a run writes its town's entry in the total while it runs, in seconds; and at its log's open and close.
TOTAL_EVERY = 60
# Tries at a conditional write of the total before giving up for now, waiting a little longer after each.
TOTAL_TRIES = 8
# A month's run objects are merged into one at a run's open once there are this many (merge_month).
MERGE_AT = 20
# Hours a run's log may be open: a run object started more recently may still be written, so no merge takes it in.
OPEN_HOURS = 24
# The end of a merged object's name: after the name of the last run it holds.
MERGED = "-merged"
# The network's monthly budget for summaries and translations, and a month with its own
# (YYYY-MM=amount, several separated by commas). Secrets, so the run logs never show them.
BUDGET_KEYS = ("SUMMARY_BUDGET", "SUMMARY_BUDGET_MONTH")
# The record of matters' caps, each in dollars: a month's weekly requests and second looks, and catching up in all
# (pipeline/matters.py).
MATTERS_CAP_KEYS = ("MATTERS_MONTHLY", "MATTERS_CATCHUP")


def without_costs(record: dict) -> dict:
    """A record as it's saved in the town's data folder: without what its requests cost or the tokens they
    took (ON_RECORDS)."""
    return {k: v for k, v in record.items() if k not in ON_RECORDS}


class StoreError(RuntimeError):
    """The private store couldn't be read or written."""


def private_configured(env=None) -> bool:
    env = os.environ if env is None else env
    return all(env.get(k) for k in PRIVATE_KEYS)


def private_client(quick: bool = False):
    """boto3's client for the private store. quick: one that gives up within seconds (short timeouts, no retries),
    for work a run can go on without (save_run)."""
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 1}) if quick else None
    return boto3.client("s3", endpoint_url=os.environ["PRIVATE_ENDPOINT"],
                        region_name=os.environ.get(PRIVATE_REGION) or "auto",
                        aws_access_key_id=os.environ["PRIVATE_ACCESS_KEY_ID"],
                        aws_secret_access_key=os.environ["PRIVATE_SECRET_ACCESS_KEY"], config=config)


def town_prefix(config: dict, slug: str | None = None) -> str:
    """The town's name in the private store: its [storage] prefix (<town>-<state> in a network), or its
    config's name. Never one starting with "_", which the network's own objects use (NETWORK)."""
    prefix = (config.get("storage") or {}).get("prefix") or slug or config["slug"]
    prefix = prefix.strip("/")
    if prefix.startswith("_"):
        raise ValueError(f"a town's storage prefix can't start with '_': {prefix}")
    return prefix


def monthly_budget(month: str, env=None) -> float | None:
    """The network's budget for the month: SUMMARY_BUDGET_MONTH's, if it names the month, else
    SUMMARY_BUDGET's; None if neither is set."""
    env = os.environ if env is None else env
    for part in env.get("SUMMARY_BUDGET_MONTH", "").split(","):
        named, _, amount = part.strip().partition("=")
        if named.strip() == month and amount.strip():
            return float(amount)
    value = env.get("SUMMARY_BUDGET", "").strip()
    return float(value) if value else None


def parse(text: str) -> list[dict]:
    """The lines of one log, in order, each a request's. A line that can't be read (cut short by a stop)
    is skipped."""
    entries = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("kind") in KINDS:
            entries.append(entry)
    return entries


def unique(entries: list[dict]) -> list[dict]:
    """Each key once (its first line)."""
    out, keys = [], set()
    for entry in entries:
        if entry.get("key") in keys:
            continue
        keys.add(entry.get("key"))
        out.append(entry)
    return out


def ordered(names: list[str]) -> list[str]:
    """A month's objects in the order their lines count: the seed first, then the runs by name (by time)."""
    return sorted(names, key=lambda name: (name != SEED, name))


def append(file: Path, entries: list[dict]) -> None:
    """Add lines to a log in one append, on disk (fsync) when this returns."""
    file.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in entries).encode("utf-8")
    fd = os.open(file, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        # After a line cut short, a line of its own.
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        while data:
            data = data[os.write(fd, data):]
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(file: Path) -> dict | None:
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else None


def ignored(data_dir: Path) -> Path:
    """data/costs/, with the .gitignore that keeps it out of git."""
    folder = data_dir / FOLDER
    if not (folder / ".gitignore").exists():
        write_atomic(folder / ".gitignore", GITIGNORE)
    return folder


class LocalStore:
    """The town's costs in its own folder, without the private store: data/costs/<YYYY-MM>/<name>.jsonl
    (out of git) and data/summary-costs.json."""

    private = False

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.folder = data_dir / FOLDER

    def copy(self, month: str, name: str) -> Path:
        """Where a run's lines are appended: the run's object itself."""
        return self.folder / month / f"{name}.jsonl"

    def upload(self, month: str, name: str, copy: Path) -> None:
        pass

    def put(self, month: str, name: str, text: str) -> None:
        ignored(self.data_dir)
        write_atomic(self.copy(month, name), text)

    def logs(self, month: str) -> list[str]:
        return [text for _, text in self.named_logs(month)]

    def named_logs(self, month: str) -> list[tuple[str, str]]:
        folder = self.folder / month
        names = [f.stem for f in folder.glob("*.jsonl")] if folder.is_dir() else []
        out = []
        for name in ordered(names):
            try:
                out.append((name, (folder / f"{name}.jsonl").read_text(encoding="utf-8")))
            except FileNotFoundError:
                # Merged and deleted by another run since it was listed: its lines are in the merged object.
                continue
        return out

    def delete(self, month: str, name: str) -> None:
        self.copy(month, name).unlink(missing_ok=True)

    def months(self) -> list[str]:
        return sorted(d.name for d in self.folder.iterdir() if d.is_dir() and d.name != PENDING
                      and any(d.glob("*.jsonl"))) if self.folder.is_dir() else []

    def ledger(self) -> dict | None:
        return read_json(self.data_dir / LEDGER)

    def save_ledger(self, ledger: dict) -> None:
        write_atomic(self.data_dir / LEDGER, json.dumps(ledger, indent=2) + "\n")

    def update_ledger(self, change, written=None) -> dict:
        ledger = change(self.ledger() or {}, None)
        self.save_ledger(ledger)
        return ledger

    def started(self) -> bool:
        return (self.folder / STARTED).exists()

    def start(self) -> None:
        write_atomic(ignored(self.data_dir) / STARTED, "")

    def leftovers(self) -> list[tuple[str, str, Path]]:
        return []

    def put_run(self, name: str, record: dict) -> None:
        write_atomic(ignored(self.data_dir) / RUNS / f"{name}.json", json.dumps(record, indent=2) + "\n")

    def run(self, name: str) -> dict | None:
        return read_json(self.folder / RUNS / f"{name}.json")


class BucketStore:
    """The town's costs in the private store, under costs/<prefix>/ (the module docstring). client is
    boto3's S3 client, or a stand-in with the same calls."""

    private = True

    def __init__(self, client, bucket: str, prefix: str, data_dir: Path):
        self.client, self.bucket, self.data_dir, self.prefix = client, bucket, data_dir, prefix
        self.root = f"{FOLDER}/{prefix}"

    def key(self, name: str) -> str:
        return f"{self.root}/{name}"

    def _get(self, name: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self.key(name))["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None
        except Exception as e:  # botocore errors
            raise StoreError(f"the private store couldn't be read ({type(e).__name__})") from e

    def _put(self, name: str, body: bytes, content_type: str) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=self.key(name), Body=body, ContentType=content_type)
        except Exception as e:  # botocore errors
            raise StoreError(f"the private store couldn't be written ({type(e).__name__})") from e

    def _list(self, prefix: str, delimiter: str | None = None) -> tuple[list[str], list[str]]:
        keys, folders, token = [], [], None
        try:
            while True:
                page = self.client.list_objects_v2(Bucket=self.bucket, Prefix=prefix,
                                                   **({"Delimiter": delimiter} if delimiter else {}),
                                                   **({"ContinuationToken": token} if token else {}))
                keys += [o["Key"] for o in page.get("Contents", [])]
                folders += [p["Prefix"] for p in page.get("CommonPrefixes", [])]
                if not page.get("IsTruncated"):
                    return keys, folders
                token = page["NextContinuationToken"]
        except Exception as e:  # botocore errors
            raise StoreError(f"the private store couldn't be listed ({type(e).__name__})") from e

    def copy(self, month: str, name: str) -> Path:
        """The local copy of a run's object, appended to and then uploaded."""
        return ignored(self.data_dir) / PENDING / month / f"{name}.jsonl"

    def upload(self, month: str, name: str, copy: Path) -> None:
        self._put(f"{month}/{name}.jsonl", copy.read_bytes(), "application/x-ndjson")

    def put(self, month: str, name: str, text: str) -> None:
        self._put(f"{month}/{name}.jsonl", text.encode("utf-8"), "application/x-ndjson")

    def logs(self, month: str) -> list[str]:
        return [text for _, text in self.named_logs(month)]

    def named_logs(self, month: str) -> list[tuple[str, str]]:
        keys, _ = self._list(self.key(f"{month}/"))
        names = {k.rsplit("/", 1)[1].removesuffix(".jsonl"): k for k in keys if k.endswith(".jsonl")}
        out = []
        for name in ordered(list(names)):
            body = self._get(f"{month}/{name}.jsonl")
            if body is not None:
                out.append((name, body.decode("utf-8", errors="replace")))
        return out

    def delete(self, month: str, name: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self.key(f"{month}/{name}.jsonl"))
        except Exception as e:  # botocore errors
            raise StoreError(f"the private store couldn't be deleted from ({type(e).__name__})") from e

    def months(self) -> list[str]:
        _, folders = self._list(self.key(""), "/")
        return sorted(name for f in folders if is_month(name := f.rstrip("/").rsplit("/", 1)[1]))

    def ledger(self) -> dict | None:
        body = self._get(LEDGER)
        return None if body is None else json.loads(body)

    def save_ledger(self, ledger: dict) -> None:
        self._put(LEDGER, (json.dumps(ledger, indent=2) + "\n").encode("utf-8"), "application/json")

    def read_ledger(self) -> tuple[dict | None, str | None]:
        """The ledger and its ETag; (None, None) if there's none."""
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.key(LEDGER))
            return json.loads(response["Body"].read()), response.get("ETag")
        except self.client.exceptions.NoSuchKey:
            return None, None
        except Exception as e:  # botocore errors, or a body that isn't JSON
            raise StoreError(f"the private store couldn't be read ({type(e).__name__})") from e

    def update_ledger(self, change, written=None) -> dict:
        """The ledger changed by change(ledger, its ETag), written only if no other run wrote it since it was read,
        else read and changed again (update_object): two runs of the town at once each count the other's lines.
        written(etag): as update_object()'s."""
        seen = {}

        def read():
            ledger, seen["etag"] = self.read_ledger()
            return ledger, seen["etag"]

        return update_object(self.client, self.bucket, self.key(LEDGER), read,
                             lambda ledger: change(ledger or {}, seen["etag"]), "the ledger", written=written) or {}

    def started(self) -> bool:
        return self._get(STARTED) is not None

    def start(self) -> None:
        self._put(STARTED, b"", "text/plain")

    def leftovers(self) -> list[tuple[str, str, Path]]:
        """Run copies a stopped run, or a failed upload, left behind: (month, run, copy)."""
        pending = self.data_dir / FOLDER / PENDING
        return sorted((f.parent.name, f.stem, f) for f in pending.glob("*/*.jsonl")) if pending.is_dir() else []

    def put_run(self, name: str, record: dict) -> None:
        self._put(f"{RUNS}/{name}.json", (json.dumps(record, indent=2) + "\n").encode("utf-8"), "application/json")

    def run(self, name: str) -> dict | None:
        body = self._get(f"{RUNS}/{name}.json")
        return json.loads(body) if body else None

    def import_ledger(self) -> dict:
        """The store's ledger; for a town it has none for yet, the one in the town's data/summary-costs.json
        (from before the private store), saved to the store first. Called by the network's budget step, so
        the month's total is there before any town of the run spends from it."""
        ledger = self.ledger()
        if ledger is None:
            ledger = read_json(self.data_dir / LEDGER) or {}
            if ledger:
                self.save_ledger(ledger)
        return ledger


def conflict(error: Exception) -> bool:
    """Whether a write is worth trying again: its condition no longer held (another write came first, 412,
    or at the same moment, 409; or the object went, 404), or the store asked it to slow down (429, 503
    SlowDown: R2 and S3 limit how often one key is written)."""
    response = getattr(error, "response", None) or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    code = (response.get("Error") or {}).get("Code")
    return status in (404, 409, 412, 429, 503) or code in (
        "PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey", "SlowDown", "TooManyRequests")


class NetworkTotal:
    """The network's running total for each month, in the private store (the module docstring). client is
    boto3's S3 client, or a stand-in with the same calls."""

    def __init__(self, client, bucket: str, sleep=time.sleep):
        self.client, self.bucket, self.sleep = client, bucket, sleep

    def key(self, month: str) -> str:
        return f"{FOLDER}/{NETWORK}/{month}.json"

    def read(self, month: str) -> tuple[dict | None, str | None]:
        """The month's total and its ETag; (None, None) if it has none yet."""
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.key(month))
            total = json.loads(response["Body"].read())
        except self.client.exceptions.NoSuchKey:
            return None, None
        except Exception as e:  # botocore errors, or a body that isn't JSON
            raise StoreError(f"the network's total couldn't be read ({type(e).__name__})") from e
        if not isinstance(total, dict) or not isinstance(total.get("towns"), dict):
            raise StoreError("the network's total couldn't be read (not a total)")
        return total, response.get("ETag")

    def update(self, month: str, change) -> dict | None:
        """The month's total changed by change(total or None), which gives the new total, or None to leave
        it as it is; written only if no other run wrote it since it was read, else read and changed again."""
        return update_object(self.client, self.bucket, self.key(month), lambda: self.read(month), change,
                             "the network's total", self.sleep)

    def record(self, month: str, prefix: str, cost: float) -> None:
        """A town's cost for the month so far, in place of the one the total had, if it's more."""
        cost = round(cost, 6)

        def change(total):
            total = total or {"towns": {}}
            # A month's cost only grows as lines are added: a run's view older than another's, written after it,
            # doesn't take the total back.
            if total["towns"].get(prefix, -1) >= cost:
                return None
            total["towns"][prefix] = cost
            return total

        self.update(month, change)


def update_object(client, bucket: str, key: str, read, change, what: str, sleep=time.sleep, written=None) -> dict | None:
    """An object of the private store that many runs write at once, changed by change(object or None), which
    gives the new object, or None to leave it as it is: read() gives it and its ETag, and it's written only if
    no other run wrote it since (If-Match, or If-None-Match for its first), else read and changed again, up to
    TOTAL_TRIES times. written(etag), if given, gets the ETag the store gives the object written (None if none).
    """
    for attempt in range(TOTAL_TRIES):
        current, etag = read()
        new = change(json.loads(json.dumps(current)) if current else None)
        if new is None:
            return current
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        try:
            response = client.put_object(Bucket=bucket, Key=key, ContentType="application/json",
                                         Body=(json.dumps(new, sort_keys=True) + "\n").encode("utf-8"), **condition)
            if written:
                written((response or {}).get("ETag"))
            return new
        except Exception as e:  # botocore errors
            if not conflict(e):
                raise StoreError(f"{what} couldn't be written ({type(e).__name__})") from e
        sleep(random.uniform(0, 0.1 * 2 ** attempt))
    raise StoreError(f"{what} kept changing under this run")


class DailyRequests:
    """The requests sent to a service many towns share in one day, counted across every run at once, so a limit
    on them holds for the whole network however many towns run in parallel. With the private store, one object
    for the day, costs/_network/requests/<service>/<YYYY-MM-DD>.json ({"requests": n}), each request taken by a
    conditional write (update_object); without it (a town run on its own), the same file in the town's
    data/costs/, out of git, which counts that town's runs alone. store: open_store()'s. day: the day as the
    service counts its own (a date)."""

    def __init__(self, store, service: str, day: str, sleep=time.sleep):
        self.store, self.sleep = store, sleep
        self.name = f"{NETWORK}/{REQUESTS}/{service}/{day}.json"

    def read(self) -> tuple[dict | None, str | None]:
        if not self.store.private:
            return read_json(self.store.folder / self.name), None
        client, key = self.store.client, f"{FOLDER}/{self.name}"
        try:
            response = client.get_object(Bucket=self.store.bucket, Key=key)
            count = json.loads(response["Body"].read())
        except client.exceptions.NoSuchKey:
            return None, None
        except Exception as e:  # botocore errors, or a body that isn't JSON
            raise StoreError(f"the day's requests couldn't be read ({type(e).__name__})") from e
        if not isinstance(count, dict) or not isinstance(count.get("requests"), int):
            raise StoreError("the day's requests couldn't be read (not a count)")
        return count, response.get("ETag")

    def take(self, limit: int) -> bool:
        """One more request counted, if the day's are fewer than limit; False, and none counted, if not."""
        taken = False

        def change(count):
            nonlocal taken
            sent = (count or {}).get("requests", 0)
            taken = sent < limit
            return {"requests": sent + 1} if taken else None

        if self.store.private:
            update_object(self.store.client, self.store.bucket, f"{FOLDER}/{self.name}", self.read, change,
                          "the day's requests", self.sleep)
        else:
            new = change(self.read()[0])
            if new is not None:
                ignored(self.store.data_dir)
                write_atomic(self.store.folder / self.name, json.dumps(new) + "\n")
        return taken


def lock_file(copy: Path) -> Path:
    """Beside a run's local copy, the file its run holds a lock on while its log is open (hold())."""
    return copy.with_name(copy.name + ".lock")


def hold(copy: Path) -> int:
    """Lock a run's local copy as open (flock on lock_file()), so another run on the machine doesn't take it for one
    a stopped run left (in_use()); the lock goes with the process, however it stops."""
    import fcntl

    copy.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file(copy), os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def release(copy: Path, fd: int) -> None:
    import fcntl

    lock_file(copy).unlink(missing_ok=True)
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def in_use(copy: Path) -> bool:
    """Whether a run on this machine has this local copy's log open (holds its lock)."""
    import fcntl

    try:
        fd = os.open(lock_file(copy), os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def is_month(name: str) -> bool:
    return len(name) == 7 and name[4] == "-" and name[:4].isdigit() and name[5:].isdigit()


def open_store(config: dict, data_dir: Path, client=None):
    """The private store for this town when its keys are set, else the town's own folder."""
    if client is None and not private_configured():
        return LocalStore(data_dir)
    return BucketStore(client or private_client(), os.environ.get("PRIVATE_BUCKET", ""), town_prefix(config),
                       data_dir)


def read_month(store, month: str) -> list[dict]:
    """A month's lines, from every run's object, the seed first, each key once."""
    return unique([e for text in store.logs(month) for e in parse(text)])


def lines_text(entries: list[dict]) -> str:
    return "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in entries)


def started(name: str) -> datetime | None:
    """When a run object's run started, from its name (run_name(); a merged object's, from the last run it holds)."""
    try:
        return datetime.strptime(name[:23], "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def closed(name: str, now: datetime | None = None) -> bool:
    """Whether a run object's run started more than OPEN_HOURS ago, so its log is closed and its object written
    for the last time. An object whose name gives no time isn't taken for closed."""
    began = started(name)
    return began is not None and (now or datetime.now(timezone.utc)) - began > timedelta(hours=OPEN_HOURS)


def merge_month(store, month: str, warn=print, now: datetime | None = None) -> list[dict]:
    """A month's lines, as read_month, with its runs' objects merged into one once there are MERGE_AT of
    them, so a month's reads stop growing with its runs: the merged object is written first, named after
    the last run it holds (so it sorts where that run did, before any later run), then the runs it holds
    are deleted, the newest first, so the runs a stop or a failed delete leaves are the oldest, still
    read before the merged object: lines in two objects count once (each key once), in their order. The
    seed stays an object of its own. Runs started in the last OPEN_HOURS are left out (closed()): another run
    of the town may have its log open at the same time, and its object is still being written."""
    named = store.named_logs(month)
    entries = unique([e for _, text in named for e in parse(text)])
    runs = [name for name, _ in named if name != SEED]
    if len(runs) < MERGE_AT:
        return entries
    # Only runs that can't still be open: another run of the town (a recordings run beside the daily one) may be
    # writing its object now, and a merge that deleted it after that run's last upload would lose its lines.
    runs = [name for name in runs if closed(name, now)]
    # Enough of them that a merge isn't made at every open of a town with many runs a day.
    if len(runs) < max(2, MERGE_AT // 2):
        return entries
    merged = unique([e for name, text in named if name in runs for e in parse(text)])
    try:
        store.put(month, f"{runs[-1]}{MERGED}", lines_text(merged))
        for name in reversed(runs):
            store.delete(month, name)
    except StoreError as e:
        # Nothing is lost; merged again at a later run's open.
        warn(f"::warning::cost log: {e}; the month's runs weren't merged")
    return entries


def totals(entries: list[dict]) -> dict:
    """A month's row of the ledger, from its lines (see the module docstring)."""
    paid = dict.fromkeys(COSTS, 0.0)
    # Each document's latest summary this month, and each document's translations, by language.
    latest: dict[str, float] = {}
    translated, drafts, matters = set(), 0, 0.0
    for entry in entries:
        kind, cost = entry["kind"], entry.get("cost", 0.0)
        if kind == SENT:
            # Not paid for: its requests' own lines are, when it's collected.
            continue
        if kind == "seed":
            for key, value in entry.get("totals", {}).items():
                if key in paid:
                    paid[key] += value
        elif kind == "summary":
            if entry["doc"] in latest:
                paid["replaced_cost"] += latest[entry["doc"]]
            latest[entry["doc"]] = cost
        elif kind == "part":
            # Paid for the document's summary, whichever of its summaries it was made for.
            paid["cost"] += cost
        elif kind == "failed":
            paid["failed_cost"] += cost
        elif kind == "transcript":
            paid["transcript_cost"] += cost
        elif kind == "digest":
            paid["digest_cost"] += cost
        elif kind == "recording":
            paid["recording_cost"] += cost
        elif kind == ARCHIVE_DECISIONS:
            paid["archive_decisions_cost"] += cost
        elif kind in MATTERS_KINDS:
            matters += cost
        else:
            paid["translation_cost"] += cost
            if kind == "translation":
                translated.add((entry.get("lang"), entry.get("doc")))
            elif kind == "draft":
                drafts += 1
    # A seed's cost is what the summaries' own seed lines didn't account for.
    row = {"cost": round(sum(latest.values()) + paid["cost"], 4), "documents": len(latest)}
    if translated or drafts or paid["translation_cost"]:
        row.update(translation_cost=round(paid["translation_cost"], 4), translations=len(translated) + drafts)
    for key in ("failed_cost", "transcript_cost", "replaced_cost", "digest_cost", "recording_cost", "archive_decisions_cost"):
        if paid[key]:
            row[key] = round(paid[key], 4)
    if matters:
        row["matters_cost"] = round(matters, 4)
    return row


def run_usage(entries: list[dict], run: str) -> dict:
    """What a run's lines (each naming it, "run") add up to: requests, cost, and each token count the lines give,
    in all and by kind."""
    def add(into: dict, entry: dict) -> None:
        into["requests"] = into.get("requests", 0) + 1
        into["cost"] = round(into.get("cost", 0.0) + entry.get("cost", 0.0), 6)
        for key, value in (entry.get("usage") or {}).items():
            # A count given in parts (cache_creation's by how long it's kept) is kept by part: "cache_creation.<part>".
            for name, count in (value.items() if isinstance(value, dict) else [(None, value)]):
                if isinstance(count, (int, float)) and not isinstance(count, bool):
                    into[f"{key}.{name}" if name else key] = into.get(f"{key}.{name}" if name else key, 0) + count
    total: dict = {"requests": 0, "cost": 0.0}
    kinds: dict[str, dict] = {}
    for entry in entries:
        if entry.get("run") == run and entry["kind"] != SENT:
            add(total, entry)
            add(kinds.setdefault(entry["kind"], {}), entry)
    return {**total, "kinds": dict(sorted(kinds.items()))}


def run_months(started_at: datetime, finished_at: datetime) -> list[str]:
    """The months a run's lines can be in: each a line's time zone (the town's) can put its start or its end in."""
    return sorted({(t + timedelta(hours=h)).strftime("%Y-%m") for t in (started_at, finished_at) for h in (-14, 0, 14)})


def save_run(store, run: str, started_at: datetime, finished_at: datetime) -> dict | None:
    """Keep what a run's requests cost with the town's costs (runs/<run>.json), from its lines in the months it
    ran in, with when it started and ended and its seconds. The lines are the store's and those still only in this
    machine's copies (a step stopped, or an upload that failed, which the next run uploads). Returns the record, or
    None for a run that logged no request (nothing kept). Raises StoreError when the store can't be read or
    written."""
    months = run_months(started_at, finished_at)
    entries = [e for month in months for e in read_month(store, month)]
    for month, _name, copy in store.leftovers():
        if month in months:
            try:
                entries += parse(copy.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
    usage = run_usage(unique(entries), run)
    if not usage["requests"]:
        return None
    record = {"run": run, "started_at": started_at.isoformat(timespec="seconds"),
              "finished_at": finished_at.isoformat(timespec="seconds"),
              "seconds": round((finished_at - started_at).total_seconds(), 1), **usage}
    store.put_run(run, record)
    return record


def month_cost(row: dict) -> float:
    """Everything a month's row counts as paid for."""
    return sum(row.get(key, 0.0) for key in COSTS)


def load_ledger(store) -> dict:
    return store.ledger() or {}


def save_ledger(store, rows: dict[str, dict], ledger: dict | None = None) -> dict:
    """The ledger with these months' rows replaced, saved."""
    ledger = {**(load_ledger(store) if ledger is None else ledger), **rows}
    ledger = dict(sorted(ledger.items()))
    store.save_ledger(ledger)
    return ledger


def rebuild(store) -> dict:
    """The ledger with every month that has lines made again from them; other months kept as they are."""
    rows = {month: totals(entries) for month in store.months() if (entries := read_month(store, month))}
    return save_ledger(store, rows)


def request_key(response) -> str:
    """The key of a request answered on its own: its response's id (one without, a key of its own)."""
    rid = getattr(response, "id", None)
    return rid if isinstance(rid, str) and rid else f"local-{uuid.uuid4().hex}"


def batch_key(batch_id: str, custom_id: str) -> str:
    return f"{batch_id}:{custom_id}"


def sent_key(batch_id: str) -> str:
    """The key of a batch's sent line (SENT): no request's custom_id is "sent"."""
    return batch_key(batch_id, "sent")


def usage_line(usage: dict) -> dict:
    """A request's tokens as a line keeps them: the counts the API gave, without zeros."""
    return {k: v for k, v in usage.items() if k != "requests" and v}


def run_name(now: datetime | None = None) -> str:
    """A run's object name: when it started (UTC), so a month's objects sort in the order of their runs,
    and a random part, so two runs never share one."""
    return f"{(now or datetime.now(timezone.utc)).astimezone(timezone.utc):%Y%m%dT%H%M%S.%fZ}-{uuid.uuid4().hex[:8]}"


class Log:
    """A town's log for one month, and the month's row of the ledger made from it.

    store: LocalStore or BucketStore (open_store). seed: for a town with no log yet, a function of the
    month's row from the ledger it had, giving the lines the month starts with (the module docstring);
    called once, when the log is first opened. warn: where a failed upload is reported (the run goes on,
    and the copy is uploaded later)."""

    def __init__(self, store, month: str, tz: ZoneInfo | None = None, seed=None, warn=print):
        self.store, self.month, self.tz, self.warn = store, month, tz, warn
        self.uploaded = True
        # A stopped run's copies, uploaded before the month is read, so their lines count. One another run on this
        # machine still has open (in_use()) is left to it: it uploads its copy itself, and a run closing deletes
        # its copy before it lets its lock go, so a copy no run holds is one a stopped run left.
        for m, name, copy in store.leftovers():
            if in_use(copy):
                continue
            try:
                store.upload(m, name, copy)
            except FileNotFoundError:
                continue
            copy.unlink(missing_ok=True)
            lock_file(copy).unlink(missing_ok=True)
        self.lock, self.ledger_etag = None, None
        self.name = run_name()
        self.copy = store.copy(month, self.name)
        self.entries = merge_month(store, month, warn)
        started = store.started()
        ledger = load_ledger(store)
        if not started and store.private and not ledger:
            # Not imported by the network's budget step (a run on its own): the ledger from before.
            ledger = read_json(store.data_dir / LEDGER) or {}
        if not started:
            seeded = any(e["kind"] == "seed" or str(e.get("key", "")).startswith("seed") for e in self.entries)
            if not seeded:
                keys = {e["key"] for e in self.entries}
                lines = [e for e in (seed(ledger.get(month, {})) if seed else []) if e["key"] not in keys]
                if lines:
                    store.put(month, SEED, lines_text(lines))
                    self.entries = read_month(store, month)
        self.keys = {e["key"] for e in self.entries}
        self.row = totals(self.entries)
        # Months with lines whose row is missing (the ledger lost, or made before the lines were), and this one.
        rows = {m: totals(read_month(store, m)) for m in store.months() if m not in ledger and m != month}
        if self.entries and ledger.get(month) != self.row:
            rows[month] = self.row
        self.ledger = ledger
        if rows or (store.private and not started and ledger):
            # Written as each save writes it (save()), so a run saving at the same moment isn't overwritten.
            self.ledger = store.update_ledger(lambda current, etag: self.recount({**(current or ledger), **rows}, None),
                                              self.wrote)
        if not started:
            store.start()
        if store.private and (self.ledger or self.entries):
            # The store has the town's ledger: the copy from before, in git, goes with the run's data commit.
            (store.data_dir / LEDGER).unlink(missing_ok=True)
        self.recorded, self.total_failed = None, False
        self.record_total()

    def record_total(self) -> None:
        """The town's cost for the month in the network's total (the module docstring). A failure is reported
        (without amounts) and left to the next write: the ledger stays the record."""
        if not self.store.private:
            return
        # Set whether the write succeeds or not, so a key the store is throttling is tried again TOTAL_EVERY
        # seconds later, not by every line in between with TOTAL_TRIES writes of its own.
        self.recorded = time.monotonic()
        try:
            NetworkTotal(self.store.client, self.store.bucket).record(self.month, self.store.prefix,
                                                                      month_cost(self.row))
        except StoreError as e:
            # Tried again TOTAL_EVERY seconds later, at the run's close, and at the town's next run; reported once.
            if not self.total_failed:
                self.warn(f"::warning::cost log: {e}; the town's ledger has its cost")
            self.total_failed = True

    def add(self, kind: str, key: str, cost: float | None, **fields) -> bool:
        """Log one request paid for, and save the month's row; False (and nothing written) when the
        month's lines already have its key. fields: doc, lang, model, usage, and anything else to keep. A cost
        of None (a SENT line, no request paid for) is no "cost" at all."""
        if key in self.keys:
            return False
        entry = {"at": datetime.now(self.tz).isoformat(timespec="seconds"), "kind": kind, "key": key,
                 **{k: v for k, v in fields.items() if v is not None},
                 **({"cost": round(cost, 6)} if cost is not None else {})}
        if os.environ.get(RUN_ENV):
            entry["run"] = os.environ[RUN_ENV]
        if "usage" in entry:
            entry["usage"] = usage_line(entry["usage"])
        began = started(self.name)
        if began and datetime.now(timezone.utc) - began > timedelta(hours=OPEN_HOURS / 2):
            self.rotate()
        if self.store.private and self.lock is None:
            self.lock = hold(self.copy)
        append(self.copy, [entry])
        self.entries.append(entry)
        self.keys.add(key)
        self.row = totals(self.entries)
        self.save()
        return True

    def save(self) -> bool:
        """The run's lines and the month's row, in the store. A failure is reported (without amounts) and
        tried again on the next line, at close, or by the next run."""
        try:
            self.store.upload(self.month, self.name, self.copy)
            # Another run of the town may have its log open too (a recordings run beside the daily one): the month's
            # row is counted again from every run's lines, read after the ledger, and the ledger written only if no
            # other run wrote it since, so neither drops the other's lines (recount()).
            self.ledger = self.store.update_ledger(self.recount, self.wrote)
            if self.recorded is None or time.monotonic() - self.recorded >= TOTAL_EVERY:
                self.record_total()
        except StoreError as e:
            if self.uploaded:
                self.warn(f"::warning::cost log: {e}; kept on this machine and uploaded later")
            self.uploaded = False
            return False
        self.uploaded = True
        return True

    def rotate(self) -> None:
        """A log open half of OPEN_HOURS goes on in a new run object, so no merge takes in one still written."""
        # A copy that couldn't be uploaded stays, for a later run to upload: no run holds it once its lock goes.
        if self.copy.exists() and self.save() and self.store.private:
            self.copy.unlink()
        if self.lock is not None:
            release(self.copy, self.lock)
            self.lock = None
        self.name = run_name()
        self.copy = self.store.copy(self.month, self.name)

    def recount(self, ledger: dict, etag: str | None) -> dict:
        """The ledger with this month's row made from every run's lines as the store has them now, with this run's
        own (read_month()); self.row becomes it, so the network's total has every run's cost too. When the ledger
        read is the one this run last wrote (etag), no run has written it since, so the lines this run knows are
        all there are to count: a run that has uploaded lines since writes the ledger after this one, and counts
        them. A month without lines keeps the row it has."""
        if etag is None or etag != self.ledger_etag:
            self.entries = unique(read_month(self.store, self.month) + self.entries)
            self.keys = {e["key"] for e in self.entries}
        self.row = totals(self.entries)
        return dict(sorted({**ledger, **({self.month: self.row} if self.entries else {})}.items()))

    def wrote(self, etag: str | None) -> None:
        self.ledger_etag = etag

    def close(self) -> None:
        """At the end of a run: its copy uploaded (again, if the last try failed) and, once in the private
        store, deleted."""
        if not self.store.private:
            return
        if self.copy.exists():
            if self.save():
                self.copy.unlink()
        else:
            # No line of its own, or none since its copy was uploaded: the month counted again before its cost is
            # written to the total, so it doesn't write the cost it read at its open.
            try:
                self.ledger = self.store.update_ledger(self.recount, self.wrote)
            except StoreError as e:
                self.warn(f"::warning::cost log: {e}; the month is counted again by the next run")
        self.record_total()
        if self.lock is not None:
            release(self.copy, self.lock)
            self.lock = None

    def request(self, response, kind: str, cost: float, **fields) -> bool:
        """Log a request answered on its own, by its response's id."""
        return self.add(kind, request_key(response), cost, **fields)

    def sent(self, batch_id: str, documents: int, translations: int, estimated_cost: float) -> bool:
        """Log a batch as it's sent (SENT): what it holds and what it's estimated to cost, which nothing counts as
        paid. Saved to the store at once, as any line, so a batch whose job stops before it's collected still shows."""
        return self.add(SENT, sent_key(batch_id), None, documents=documents, translations=translations,
                        estimated_cost=round(estimated_cost, 6))

    def month_cost(self) -> float:
        return month_cost(self.row)
