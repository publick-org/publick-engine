"""The town's private record of matters (pipeline/matters.py): which documents are read and when, the events kept
from the model's answer, the status worked out from them, the record each request is given, the caps, the checks and
second looks, and where it's all kept."""

import itertools
import json
import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from fakes import FakePrivateBucket
from pipeline import config as config_module
from pipeline import cost_log, matters, network, summarize, town_data, update
from pipeline.config import load_config

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 6, 10, 9, 0, tzinfo=TZ)
CAPS = {"MATTERS_MONTHLY": "50", "MATTERS_CATCHUP": "500"}
IDS = itertools.count(1)
FILLER = ("The meeting was called to order at 7:00 PM in the council chamber at City Hall. Members present were "
          "noted by the clerk, and the pledge of allegiance was recited by all who attended the meeting. ")


def doc_text(*lines: str) -> str:
    """A document's text with enough letters to count as text (document_archive.MIN_TEXT)."""
    return FILLER + "\n".join(lines) + "\n" + FILLER


class Town:
    """A town's data folder with meetings, each with an agenda or minutes and its summary record's text."""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.meetings = {}
        self.n = 0

    def add(self, day: str, kind: str, text: str, board: str = "City Council", decisions=None) -> str:
        self.n += 1
        sha = f"{self.n:064x}"
        field = "agendas" if kind == "agenda" else "minutes"
        self.meetings[f"m{self.n}"] = {"date": day, "body": board, "title": board, "status": "scheduled",
                                       field: [{"id": f"d{self.n}", "sha256": sha, "file": f"{sha}.pdf"}]}
        (self.data_dir / "meetings").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "meetings" / "meetings.json").write_text(json.dumps(self.meetings))
        record = {"transcript": text, "transcript_source": "pdf"}
        if decisions is not None:
            record["decisions"] = [d for d, _ in decisions]
            record["decision_evidence"] = [{"outcome": o, "quote": ""} for _, o in decisions]
        (self.data_dir / "summaries").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "summaries" / f"{sha}.json").write_text(json.dumps(record))
        return sha


def documents_in(prompt: str) -> list[dict]:
    """The documents a request's prompt gives the model: label, board, date, kind and text."""
    found = []
    for m in re.finditer(r"===== (D\d+) \| ([^|]+) \| (\S+) \| (\w+) \|[^\n]*\n<town_document>\n(.*?)\n</town_document>",
                         prompt, re.S):
        found.append({"label": m.group(1), "board": m.group(2).strip(), "date": m.group(3), "kind": m.group(4),
                      "text": m.group(5)})
    return found


def event(doc: dict, matter: str, action: str, quote: str, **fields) -> dict:
    return {"matter": matter, "title": fields.get("title", ""), "numbers": fields.get("numbers", []),
            "place": fields.get("place", ""), "doc": doc["label"], "board": doc["board"], "date": doc["date"],
            "action": action, "vote": fields.get("vote", ""), "next_date": fields.get("next_date", ""),
            "next_board": "", "note": fields.get("note", ""), "quote": quote}


def response(answer, stop_reason="end_turn", content=None, usage=None):
    return SimpleNamespace(id=f"msg_matters_{next(IDS)}", model=matters.MODEL, stop_reason=stop_reason,
                           content=content or [SimpleNamespace(type="text", text=json.dumps(answer))],
                           usage=usage or SimpleNamespace(input_tokens=20_000, output_tokens=2_000, iterations=None))


class FakeClient:
    """Stands in for anthropic.Anthropic's streamed beta messages: answer(request) gives each request's answer (a dict,
    or a response). Each request is kept; advance moves the fake clock by that many seconds a request."""

    def __init__(self, answer=None, clock=None, advance=0):
        self.answer = answer or (lambda request: {"events": []})
        self.requests, self.clock, self.advance = [], clock, advance
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    def stream(self, **request):
        self.requests.append(request)
        if self.clock is not None:
            self.clock.now += self.advance
        answer = self.answer(request)
        result = answer if isinstance(answer, SimpleNamespace) else response(answer)

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                return result

        return Stream()

    def prompts(self) -> list[str]:
        return [r["messages"][0]["content"] for r in self.requests]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def matters_config(mode="shadow", since="2026-01-01") -> dict:
    config = load_config("gloucester")
    config["matters"] = {"mode": mode, "since": since}
    return config


def state_of(data_dir):
    return matters.LocalState(data_dir)


def saved(data_dir, name):
    return json.loads((data_dir / matters.FOLDER / name).read_text())


# ---- The config, and the step -----------------------------------------------------------------------------------------

def test_the_step_runs_only_for_a_town_with_matters():
    step = next(s for s in update.SOURCES if s.module == "pipeline.matters")
    assert step.tables() == ("matters",) and "matters" in config_module.TABLES
    names = [s.name for s in update.SOURCES]
    assert names.index("Summarize agendas") < names.index(step.name) < names.index("Write digest subject")
    assert set(step.secrets) == {"ANTHROPIC_API_KEY", *cost_log.PRIVATE_KEYS, *cost_log.MATTERS_CAP_KEYS}
    assert set(cost_log.MATTERS_CAP_KEYS) <= set(network.FETCH_KEYS)
    assert step.name in network.FOLLOW_ON_STEPS


def test_mode_off_or_no_table_makes_no_request(tmp_path):
    client = FakeClient()
    for config in (load_config("gloucester"), matters_config(mode="off")):
        result = matters.run(config, tmp_path, client, NOW, env=CAPS)
        assert result == {"skipped": "[matters] mode is off"}
    assert client.requests == [] and not (tmp_path / matters.FOLDER).exists()


def test_a_bad_mode_or_a_missing_since_stops_with_its_name():
    with pytest.raises(SystemExit, match="mode"):
        matters.settings({"matters": {"mode": "always", "since": "2026-01-01"}})
    with pytest.raises(SystemExit, match="since"):
        matters.settings({"matters": {"mode": "shadow"}})
    with pytest.raises(SystemExit, match="mode"):
        config_module.check_types({"matters": {"mode": "maybe"}}, {})
    config_module.check_types({"matters": {"mode": "on", "since": "2026-01-01"}}, {})


def test_on_keeps_the_record_as_shadow_does(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the budget transfer."))
    client = FakeClient()
    assert matters.run(matters_config(mode="on"), tmp_path, client, NOW, env=CAPS)["requests"] == 1


# ---- The caps ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("env", [{}, {"MATTERS_MONTHLY": "50"}, {"MATTERS_CATCHUP": "500"},
                                 {"MATTERS_MONTHLY": "fifty", "MATTERS_CATCHUP": "500"},
                                 {"MATTERS_MONTHLY": "", "MATTERS_CATCHUP": "500"},
                                 {"MATTERS_MONTHLY": "nan", "MATTERS_CATCHUP": "500"}])
def test_without_both_caps_no_request_is_made(tmp_path, env):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the budget transfer."))
    client = FakeClient()
    result = matters.run(matters_config(), tmp_path, client, NOW, env=env)
    assert client.requests == [] and result["skipped"].startswith("matters are off for want of a cap")
    assert "fifty" not in result["skipped"] and "50" not in result["skipped"]
    assert not (tmp_path / matters.FOLDER).exists() and not (tmp_path / cost_log.FOLDER).exists()


def test_a_cap_reached_makes_no_request(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the budget transfer."))
    client = FakeClient()
    # Catching up: its cap leaves no room for the request's estimate.
    result = matters.run(matters_config(), tmp_path, client, NOW, env={**CAPS, "MATTERS_CATCHUP": "0.001"})
    assert client.requests == [] and result["requests"] == 0
    assert result["stopped"] == "the catching-up cap leaves no room for the next request"
    # Caught up, with the month's cap spent by an earlier request this month.
    town.add("2026-06-08", "minutes", doc_text("The council voted to approve the budget transfer again."))
    done = saved(tmp_path, matters.DONE)
    done.update(caught_up_since="2026-01-01", documents={}, last_call=None)
    state_of(tmp_path).put(matters.DONE, json.dumps(done))
    log = summarize.open_log(tmp_path, summarize.summary_settings(matters_config()), NOW, matters_config())
    log.add("matters", "earlier", 0.5, phase="weekly")
    log.close()
    result = matters.run(matters_config(), tmp_path, client, NOW, env={**CAPS, "MATTERS_MONTHLY": "0.5"})
    assert client.requests == [] and result["stopped"] == "the monthly cap leaves no room for the next request"
    # With room, the request is made.
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    assert len(client.requests) == 1 and result["phase"] == "weekly"


def test_the_catch_up_cap_counts_every_month_since_the_record_began(tmp_path):
    town = Town(tmp_path)
    town.add("2026-02-02", "minutes", doc_text("The council voted to approve the budget transfer."))
    config = matters_config()
    state_of(tmp_path).put(matters.DONE, json.dumps({"documents": {}, "started": "2026-04-01T09:00:00-04:00"}))
    for month, cost in (("2026-03", 100.0), ("2026-04", 1.0), ("2026-05", 2.0)):
        log = summarize.open_log(tmp_path, summarize.summary_settings(config),
                                 datetime.fromisoformat(f"{month}-15T09:00:00-04:00"), config)
        log.add("matters", f"k{month}", cost, phase="catch-up")
        log.close()
    client = FakeClient()
    # Before the record began (March) doesn't count; April and May do.
    result = matters.run(config, tmp_path, client, NOW, env={**CAPS, "MATTERS_CATCHUP": "3.01"})
    assert client.requests == [] and "catching-up cap" in result["stopped"]
    result = matters.run(config, tmp_path, client, NOW, env={**CAPS, "MATTERS_CATCHUP": "4"})
    assert len(client.requests) == 1


def test_the_matters_cost_is_logged_outside_the_summaries_budget(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the budget transfer."))
    config = matters_config()
    matters.run(config, tmp_path, FakeClient(), NOW, env=CAPS)
    store = cost_log.LocalStore(tmp_path)
    lines = cost_log.read_month(store, "2026-06")
    assert [(e["kind"], e["phase"], e["ok"]) for e in lines] == [("matters", "catch-up", True)]
    row = cost_log.load_ledger(store)["2026-06"]
    assert row["matters_cost"] == pytest.approx(summarize.cost({"input_tokens": 20_000, "output_tokens": 2_000},
                                                               matters.PRICES), abs=1e-4)
    assert summarize.month_cost({"2026-06": row}, "2026-06") == 0
    assert summarize.ledger_differences(tmp_path, summarize.summary_settings(config), store=store) == []


def test_no_amount_is_printed(tmp_path, monkeypatch, capsys):
    """The run's log is public: it says what was done, never a cost or a cap."""
    import anthropic

    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the budget transfer."))
    client = FakeClient(lambda r: {"events": [event(documents_in(r["messages"][0]["content"])[0], "new:x", "approved",
                                                    "voted to approve the budget transfer", title="Budget transfer")]})
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    monkeypatch.setattr(matters, "load_config", lambda town: matters_config())
    monkeypatch.setattr("sys.argv", ["matters", "--town", "gloucester", "--data", str(tmp_path)])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("MATTERS_MONTHLY", "12.34")
    monkeypatch.setenv("MATTERS_CATCHUP", "567.89")
    assert matters.main() == 0
    out = capsys.readouterr().out
    assert '"events_kept": 1' in out
    cost = summarize.cost({"input_tokens": 20_000, "output_tokens": 2_000}, matters.PRICES)
    for amount in ("12.34", "567.89", "$", f"{cost}", f"{cost:.2f}", "cost"):
        assert amount not in out
    monkeypatch.delenv("MATTERS_CATCHUP")
    assert matters.main() == 0
    out = capsys.readouterr().out
    assert "off for want of a cap" in out and "12.34" not in out and len(client.requests) == 1


# ---- Which documents, and when ----------------------------------------------------------------------------------------

def test_catching_up_goes_a_week_at_a_time_until_the_time_is_used_then_resumes(tmp_path):
    town = Town(tmp_path)
    shas = [town.add((date(2026, 1, 5) + timedelta(weeks=w, days=d)).isoformat(), kind,
                     doc_text(f"Week {w} {kind} of the council."))
            for w in range(6) for d, kind in ((0, "agenda"), (2, "minutes"))]
    town.add("2025-12-29", "minutes", doc_text("Before since: never read."))
    clock = Clock()
    client = FakeClient(clock=clock, advance=matters.TIME_BUDGET / 2.5)
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS, clock=clock)
    # Three requests start within the time (at 0, 0.4 and 0.8 of it); the fourth would start after it.
    assert result["requests"] == 3 and result["stopped"].startswith("the run's time is used")
    weeks = [{d["date"] for d in documents_in(p)} for p in client.prompts()]
    assert weeks == [{"2026-01-05", "2026-01-07"}, {"2026-01-12", "2026-01-14"}, {"2026-01-19", "2026-01-21"}]
    done = saved(tmp_path, matters.DONE)
    assert set(done["documents"]) == set(shas[:6]) and done["caught_up_since"] is None
    # The next run goes on from there, and catches up.
    clock.now = 0.0
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS, clock=Clock())
    assert result["requests"] == 3 and result["phase"] == "catch-up"
    done = saved(tmp_path, matters.DONE)
    assert set(done["documents"]) == set(shas) and done["caught_up_since"] == "2026-01-01"
    assert all("Before since" not in p for p in client.prompts())


def test_a_weeks_documents_past_the_limit_are_split(tmp_path, monkeypatch):
    monkeypatch.setattr(matters, "MAX_CHARS", 1_000)
    town = Town(tmp_path)
    for day in ("2026-05-04", "2026-05-05", "2026-05-06"):
        town.add(day, "minutes", doc_text("Council business " + "x" * 300))
    client = FakeClient()
    matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    assert [len(documents_in(p)) for p in client.prompts()] == [1, 1, 1]


def test_a_document_too_long_or_failing_is_set_aside(tmp_path, monkeypatch):
    monkeypatch.setattr(matters, "MAX_DOCUMENT_CHARS", 1_000)
    town = Town(tmp_path)
    long = town.add("2026-05-04", "minutes", doc_text("x" * 2_000))
    failing = town.add("2026-05-12", "minutes", doc_text("The council met."))
    client = FakeClient(lambda r: response({}, stop_reason="max_tokens"))
    for _ in range(matters.MAX_FAILURES):
        result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
        assert result["stopped"].startswith("a request failed: it stopped early (max_tokens)")
    done = saved(tmp_path, matters.DONE)
    assert done["documents"][long]["set_aside"] == "too long"
    assert done["documents"][failing]["set_aside"].startswith("failed 3 runs")
    # Each failed request was sent again once, and each paid for.
    assert len(client.requests) == 2 * matters.MAX_FAILURES
    lines = cost_log.read_month(cost_log.LocalStore(tmp_path), "2026-06")
    assert len(lines) == 6 and not any(e["ok"] for e in lines)


def test_once_caught_up_a_request_a_week_on_the_towns_day(tmp_path):
    config = matters_config()
    day = matters.town_day(config)
    monday = date(2026, 6, 8)
    its_day = monday + timedelta(days=day)
    other_day = its_day + timedelta(days=1)
    assert not matters.weekly_due({"last_call": (its_day - timedelta(days=3)).isoformat()}, its_day, day)
    assert matters.weekly_due({"last_call": (its_day - timedelta(days=7)).isoformat()}, its_day, day)
    assert not matters.weekly_due({"last_call": (other_day - timedelta(days=8)).isoformat()}, other_day, day)
    assert matters.weekly_due({"last_call": (other_day - timedelta(days=14)).isoformat()}, other_day, day)
    assert matters.weekly_due({"last_call": None}, other_day, day)
    assert matters.weekly_due({"last_call": (other_day - timedelta(days=1)).isoformat(), "unfinished": True},
                              other_day, day)

    town = Town(tmp_path)
    town.add("2026-05-28", "minutes", doc_text("Council business for the week."))
    when = datetime.combine(its_day, datetime.min.time(), TZ).replace(hour=9)
    state_of(tmp_path).put(matters.DONE, json.dumps({
        "documents": {}, "caught_up_since": "2026-01-01", "started": "2026-01-01T00:00:00-05:00",
        "last_call": (when - timedelta(days=3)).isoformat()}))
    client = FakeClient()
    result = matters.run(config, tmp_path, client, when, env=CAPS)
    assert client.requests == [] and result["stopped"] == "the weekly request isn't due"
    # A week after the last, on its day: every document waiting, in one request, whatever its week.
    town.add("2026-06-03", "agenda", doc_text("Council agenda for the next week."))
    result = matters.run(config, tmp_path, client, when + timedelta(days=7), env=CAPS)
    assert result["phase"] == "weekly" and len(client.requests) == 1
    assert len(documents_in(client.prompts()[0])) == 2


def test_caught_up_documents_posted_late_wait_for_the_weekly_request(tmp_path):
    town = Town(tmp_path)
    town.add("2026-06-01", "agenda", doc_text("Council agenda."))
    client = FakeClient()
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    # Nothing waiting was older than CAUGHT_UP_DAYS: caught up from the start.
    assert result["phase"] == "weekly" and len(client.requests) == 1
    town.add("2026-02-02", "minutes", doc_text("Minutes posted months late."))
    result = matters.run(matters_config(), tmp_path, client, NOW + timedelta(days=1), env=CAPS)
    assert result["phase"] == "weekly" and result["stopped"] == "the weekly request isn't due"
    # An earlier since goes back to catching up.
    result = matters.run(matters_config(since="2025-06-01"), tmp_path, client, NOW + timedelta(days=1), env=CAPS)
    assert result["phase"] == "catch-up" and len(client.requests) == 2


def test_the_archives_documents_are_read_from_its_public_address(tmp_path):
    config = matters_config()
    config["document_archive"] = {"since": "2020-01-01"}
    base = "https://files.publick.org/gloucester-ma/archive/"
    manifest = {"format": "publick-archive", "documents": {
        "a": {"sha256": "a" * 64, "date": "2026-03-02", "board": "Planning Board", "kind": "minutes",
              "text": "text/a.txt", "text_from": "OCR"},
        "b": {"sha256": "b" * 64, "date": "2026-03-02", "board": "Planning Board", "kind": "transcript",
              "text": "text/b.txt"},
        "c": {"sha256": "c" * 64, "date": "2025-03-02", "board": "Planning Board", "kind": "minutes",
              "text": "text/c.txt"},
        "d": {"sha256": "d" * 64, "date": "2026-03-09", "board": "Planning Board", "kind": "agenda"}}}
    files = {f"{base}manifests/2026.json": json.dumps(manifest).encode(),
             f"{base}text/a.txt": doc_text("The board voted to approve the site plan.").encode()}
    asked = []

    def fetch(url):
        asked.append(url)
        return files.get(url)

    client = FakeClient()
    matters.run(config, tmp_path, client, NOW, env=CAPS, fetch=fetch)
    (sent,) = [documents_in(p) for p in client.prompts()]
    assert [(d["board"], d["kind"]) for d in sent] == [("Planning Board", "minutes")]
    assert "text read by OCR" in client.prompts()[0]
    assert f"{base}text/b.txt" not in asked

    def broken(url):
        raise matters.TextError("it answered 503")

    result = matters.run(config, tmp_path, client, NOW, env=CAPS, fetch=broken)
    assert result["warning"] and "nothing read this run" in result["skipped"]


# ---- The events, and the status ---------------------------------------------------------------------------------------

def test_an_event_whose_quote_isnt_in_its_document_is_dropped(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("Order CC2026-014 Fire lanes on Rackliffe Street.",
                                               "The council voted 7-0 to approve the fire lanes."))

    def answer(request):
        d = documents_in(request["messages"][0]["content"])[0]
        return {"events": [
            event(d, "new:lanes", "approved", "voted 7\u20140 to approve the fire lanes", title="Fire lanes",
                  numbers=["CC2026-014", "Item 1", "TBD"], vote="7-0"),
            event(d, "new:other", "approved", "voted to approve the parking ban", title="Parking ban"),
            event(d, "new:x", "approved", "voted", title="Too short"),
            event({**d, "label": "D9"}, "new:y", "approved", "voted 7-0 to approve", title="No such document"),
            event(d, "M0099", "approved", "voted 7-0 to approve the fire lanes"),
            {**event(d, "new:z", "approved", "voted 7-0 to approve the fire lanes"), "action": "passed"},
        ]}

    result = matters.run(matters_config(), tmp_path, FakeClient(answer), NOW, env=CAPS)
    assert result["events_kept"] == 1 and result["events_dropped"] == 5
    record = saved(tmp_path, matters.RECORD)
    (matter,) = record["matters"].values()
    # Placeholder numbers name nothing: they're dropped.
    assert matter["title"] == "Fire lanes" and matter["numbers"] == ["CC2026-014"]
    assert matters.status(matter) == "approved"
    log = next((tmp_path / matters.FOLDER / "runs").glob("*.json"))
    dropped = sorted(d["why"] for d in json.loads(log.read_text())["dropped"])
    assert dropped == ["bad action", "bad doc label", "quote length", "quote not found", "unknown matter"]


def test_quotes_match_through_whitespace_curly_quotes_and_dashes():
    text = "The Council\u2019s vote\u2014on   the\n\u201cfire lanes\u201d \u2013 carried."
    assert matters.quote_found("Council's vote-on the \"fire lanes\" - carried.", text)
    assert not matters.quote_found("Council's vote on the fire lanes", text)


def test_the_status_is_the_latest_outcome_by_the_events_own_date():
    def ev(day, action):
        return {"date": day, "action": action, "board": "City Council", "vote": "", "next_date": "", "quote": "q",
                "note": ""}

    matter = {"id": "M0001", "title": "Fire lanes", "numbers": [], "place": "", "events": []}
    matters.add_event(matter, ev("2026-03-10", "approved"))
    # Minutes of an earlier meeting, posted after: they don't change the outcome.
    matters.add_event(matter, ev("2026-02-10", "failed"))
    matters.add_event(matter, ev("2026-03-01", "continued"))
    assert matters.status(matter) == "approved" and matters.status_event(matter)["date"] == "2026-03-10"
    assert [e["date"] for e in matter["events"]] == ["2026-02-10", "2026-03-01", "2026-03-10"]
    matters.add_event(matter, ev("2026-04-01", "withdrawn"))
    assert matters.status(matter) == "withdrawn"
    assert matters.status({"events": [ev("2026-01-01", "recommended")]}) == "pending"


def test_new_matters_and_events_across_requests(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "agenda", doc_text("Item 3. Order CC2026-014 Fire lanes on Rackliffe Street, public hearing."))
    town.add("2026-05-13", "minutes", doc_text("CC2026-014 Fire lanes: the motion fails. 2 in favor, 7 opposed."))

    def answer(request):
        prompt = request["messages"][0]["content"]
        (d,) = documents_in(prompt)
        if d["kind"] == "agenda":
            return {"events": [event(d, "new:lanes", "hearing_scheduled", "Fire lanes on Rackliffe Street, public hearing",
                                     title="Fire lanes on Rackliffe Street", numbers=["CC2026-014"],
                                     place="Rackliffe Street")]}
        assert "M0001 | CC2026-014 | Fire lanes on Rackliffe Street" in prompt
        return {"events": [event(d, "M0001", "failed", "the motion fails.", vote="2 in favor, 7 opposed")]}

    client = FakeClient(answer)
    matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    record = saved(tmp_path, matters.RECORD)
    assert matters.status(record["matters"]["M0001"]) == "failed" and record["next_id"] == 2
    events = [json.loads(line) for f in (tmp_path / matters.FOLDER / "events").glob("*.jsonl")
              for line in f.read_text().splitlines()]
    assert [(e["matter"], e["action"]) for e in events] == [("M0001", "hearing_scheduled"), ("M0001", "failed")]


# ---- The record a request is given ------------------------------------------------------------------------------------

def make_record(entries) -> dict:
    record = {"matters": {}, "next_id": 1, "phrases": {}, "docs_seen": 0}
    for title, numbers, place, events in entries:
        mid = f"M{record['next_id']:04d}"
        record["next_id"] += 1
        record["matters"][mid] = {"id": mid, "title": title, "numbers": numbers, "place": place, "events": [
            {"date": day, "action": action, "board": "City Council", "vote": "", "next_date": "", "next_board": "",
             "quote": "q", "note": "", "kind": "minutes", "doc": "x"} for day, action in events]}
    return record


def test_the_record_is_trimmed_to_the_matters_likely_to_bear_on_the_documents():
    record = make_record([
        ("Fire lanes on Rackliffe Street", ["CC2026-014"], "", [("2026-01-05", "approved")]),     # closed, named
        ("Sidewalk repair on Main Street", ["CC2025-101"], "", [("2025-02-05", "approved")]),     # closed, not named
        ("Budget transfer for snow removal", [], "", [("2026-05-01", "approved")]),               # closed recently
        ("Special permit at 12 Elm Street", ["Item 1"], "12 Elm Street", [("2025-01-05", "failed")]),  # by address
        ("Harbor plan update", [], "", [("2026-04-01", "referred")]),                              # pending
        ("Old pending matter", ["ZB2024-001"], "", [("2024-01-05", "referred")]),                  # idle, not named
        ("Reappoint Jane Smith to the Board of Health", [], "", [("2025-01-05", "approved")]),     # a person's name
    ])
    # A name the town's documents use often still names an appointment.
    record["phrases"] = {"jane smith": [40, 0]}
    record["docs_seen"] = 100
    text = doc_text("Order CC 2026-14 fire lanes, amended.", "A variance at 12 Elm St was discussed.",
                    "Jane Smith was thanked for her service.", "Item 1. Item 2.")
    batch = [{"date": "2026-06-01", "board": "City Council", "kind": "minutes", "read_by": "layout"}]
    shown, counts = matters.trimmed(record, batch, [matters.Seen(text)])
    titles = {m["title"] for m in shown}
    assert titles == {"Fire lanes on Rackliffe Street", "Budget transfer for snow removal",
                      "Special permit at 12 Elm Street", "Harbor plan update",
                      "Reappoint Jane Smith to the Board of Health"}
    assert counts == {"shown": 5, "pending": 1, "recent": 1, "named": 3, "of": 7}
    prompt, _ = matters.prompt(record, batch, [matters.Seen(text)])
    assert prompt.startswith("THE RECORD (trimmed: 5 of 7 matters shown") and "Sidewalk repair" not in prompt


def test_a_title_phrase_common_in_the_towns_documents_names_nothing():
    record = make_record([("Water main replacement on Elm", [], "", [("2025-01-05", "approved")])])
    record["docs_seen"] = 100
    seen = matters.Seen(doc_text("The water main replacement program continues."))
    batch = [{"date": "2026-06-01"}]
    assert len(matters.trimmed(record, batch, [seen])[0]) == 1
    record["phrases"] = {"water main": [30, 0], "main replacement": [30, 0], "replacement on": [30, 0]}
    assert matters.trimmed(record, batch, [seen])[0] == []


def test_placeholder_numbers_name_nothing():
    for number in ("Item 1", "TBD", "CC2026-XXX", "Article 12", "?", "1234"):
        assert not matters.real_number(number)
    for number in ("CC2026-014", "PH2026-030", "ZBA 25-17"):
        assert matters.real_number(number)
    assert matters.number_pattern("CC2026-014").search("council order cc 2026-14 was read")


# ---- Saving -----------------------------------------------------------------------------------------------------------

def test_the_record_is_saved_after_each_request(tmp_path):
    town = Town(tmp_path)
    town.add("2026-01-05", "minutes", doc_text("Week one: the council voted to approve the harbor plan."))
    town.add("2026-01-12", "minutes", doc_text("Week two."))

    class Stopped(BaseException):
        pass

    def answer(request):
        (d,) = documents_in(request["messages"][0]["content"])
        if d["date"] == "2026-01-12":
            raise Stopped
        return {"events": [event(d, "new:h", "approved", "the council voted to approve the harbor plan",
                                 title="Harbor plan")]}

    with pytest.raises(Stopped):
        matters.run(matters_config(), tmp_path, FakeClient(answer), NOW, env=CAPS)
    record, done = saved(tmp_path, matters.RECORD), saved(tmp_path, matters.DONE)
    assert [m["title"] for m in record["matters"].values()] == ["Harbor plan"]
    assert [d["date"] for d in done["documents"].values()] == ["2026-01-05"]
    assert len(list((tmp_path / matters.FOLDER / "events").glob("*.jsonl"))) == 1
    assert (tmp_path / matters.FOLDER / ".gitignore").read_text() == "*\n"
    assert any(p.startswith(matters.FOLDER + "/") for p in town_data.PRIVATE)


def test_with_the_keys_the_record_is_kept_in_the_private_store(tmp_path, monkeypatch):
    bucket = FakePrivateBucket()
    for key in cost_log.PRIVATE_KEYS:
        monkeypatch.setenv(key, "private-test")
    monkeypatch.setattr(cost_log, "private_client", lambda **kw: bucket)
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council met."))
    matters.run(matters_config(), tmp_path, FakeClient(), NOW, env=CAPS)
    keys = sorted(k for k in bucket.objects if k.startswith("matters/"))
    assert keys[:2] == ["matters/gloucester-ma/done.json", "matters/gloucester-ma/record.json"]
    assert keys[2].startswith("matters/gloucester-ma/runs/")
    assert not (tmp_path / matters.FOLDER).exists()
    assert [e["kind"] for e in bucket.lines("costs/gloucester-ma/")] == ["matters"]


# ---- The response -----------------------------------------------------------------------------------------------------

def test_a_fallbacks_answer_and_every_attempts_tokens_are_read():
    content = [SimpleNamespace(type="text", text='{"events": [1]}'), SimpleNamespace(type="fallback"),
               SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text='{"events": []}')]
    usage = SimpleNamespace(input_tokens=100, output_tokens=10, iterations=[
        SimpleNamespace(type="message", input_tokens=100, output_tokens=5),
        SimpleNamespace(type="fallback_message", input_tokens=100, output_tokens=10)])
    reply = response(None, content=content, usage=usage)
    assert matters.answer_of(reply) == {"events": []}
    assert matters.usage_of(reply) == {"input_tokens": 200, "output_tokens": 15}
    with pytest.raises(matters.StoppedEarly, match="refusal"):
        matters.answer_of(response({}, stop_reason="refusal"))


def test_each_request_asks_for_the_schema_with_the_fallback_on(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council met."))
    client = FakeClient()
    matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    (request,) = client.requests
    assert request["model"] == matters.MODEL and request["max_tokens"] == matters.MAX_TOKENS
    assert request["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": matters.SCHEMA}}
    assert request["betas"] == [matters.FALLBACK_BETA] and request["fallbacks"] == "default"
    assert "cache_control" not in json.dumps(request)
    assert request["system"] == matters.SYSTEM and "<town_document>" in request["messages"][0]["content"]


def test_a_failed_request_is_sent_again_once(tmp_path):
    town = Town(tmp_path)
    town.add("2026-05-04", "minutes", doc_text("The council voted to approve the harbor plan."))
    answers = iter([response({}, stop_reason="refusal"),
                    {"events": []}])
    client = FakeClient(lambda r: next(answers))
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    assert len(client.requests) == 2 and result["documents_read"] == 1
    lines = cost_log.read_month(cost_log.LocalStore(tmp_path), "2026-06")
    assert [e["ok"] for e in lines] == [False, True]


# ---- The checks and the second looks ----------------------------------------------------------------------------------

def test_a_flagged_matter_is_looked_at_again_and_changed_only_with_a_quote_found(tmp_path):
    town = Town(tmp_path)
    minutes = doc_text("CC2026-014 Fire lanes on Rackliffe Street. Roll call: 2 in favor, 7 opposed.",
                       "The motion fails.")
    sha = town.add("2026-05-13", "minutes", minutes,
                   decisions=[("Fire lanes on Rackliffe Street denied by the council", "denied")])

    def answer(request):
        prompt = request["messages"][0]["content"]
        if request["system"] == matters.SYSTEM:
            (d,) = documents_in(prompt)
            # Read wrong: approved, with a vote that says otherwise.
            return {"events": [event(d, "new:lanes", "approved", "Fire lanes on Rackliffe Street", vote="2 in favor, 7 opposed",
                                     title="Fire lanes on Rackliffe Street", numbers=["CC2026-014"])]}
        assert "FLAGGED BECAUSE" in prompt and "has more opposed" in prompt and "P1 |" in prompt
        return {"status": "failed", "status_changed": True, "date": "2026-05-13", "passage": "P1",
                "quote": "Roll call: 2 in favor, 7 opposed. The motion fails.", "next_date": "", "next_changed": False,
                "reason": "The roll call failed."}

    client = FakeClient(answer)
    result = matters.run(matters_config(), tmp_path, client, NOW, env=CAPS)
    assert result["flags"] >= 1 and result["second_looks"] == 1 and result["changed"] == 1
    record = saved(tmp_path, matters.RECORD)
    matter = record["matters"]["M0001"]
    assert matters.status(matter) == "failed" and matter["events"][-1]["relook"] and matter["events"][-1]["doc"] == sha
    relook = client.requests[-1]
    assert relook["output_config"]["effort"] == matters.RELOOK_EFFORT and relook["system"] == matters.RELOOK_SYSTEM
    lines = cost_log.read_month(cost_log.LocalStore(tmp_path), "2026-06")
    assert [e["kind"] for e in lines] == ["matters", "matters-relook"] and "phase" not in lines[1]


def test_a_second_look_without_its_quote_changes_nothing():
    matter = {"id": "M0001", "title": "Fire lanes", "numbers": [], "place": "", "events": [
        {"date": "2026-05-13", "action": "approved", "board": "City Council", "vote": "", "next_date": "",
         "quote": "q", "note": "", "kind": "minutes", "doc": "a" * 64}]}
    documents = SimpleNamespace(docs={"a" * 64: {"date": "2026-05-13", "board": "City Council", "kind": "minutes"}},
                                text=lambda sha: doc_text("The motion carried."))
    answer = {"status": "failed", "passage": "P1", "quote": "the motion failed on a roll call", "date": "2026-05-13",
              "next_date": "", "next_changed": False, "reason": "r"}
    change, added = matters.apply_relook(matter, answer, {"P1": "a" * 64}, documents, "run")
    assert added is None and change["why"] == "quote not found" and matters.status(matter) == "approved"
    change, added = matters.apply_relook(matter, {**answer, "status": "pending"}, {"P1": "a" * 64}, documents, "run")
    assert added is None and not change["changed"]


def test_second_looks_stop_at_their_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(matters, "RELOOK_PER_RUN", 2)
    town = Town(tmp_path)
    lines = [f"Order CC2026-{n:03d} item {n}: 1 in favor, 8 opposed." for n in range(1, 6)]
    town.add("2026-05-13", "minutes", doc_text(*lines))

    def answer(request):
        if request["system"] == matters.SYSTEM:
            (d,) = documents_in(request["messages"][0]["content"])
            return {"events": [event(d, f"new:{n}", "approved", lines[n - 1], vote="1 in favor, 8 opposed",
                                     title=f"Item {n}", numbers=[f"CC2026-{n:03d}"]) for n in range(1, 6)]}
        return {"status": "approved", "status_changed": False, "date": "", "passage": "P1", "quote": "", "next_date": "",
                "next_changed": False, "reason": "As recorded."}

    result = matters.run(matters_config(), tmp_path, FakeClient(answer), NOW, env=CAPS)
    assert result["flags"] >= 5 and result["second_looks"] == 2 and result["changed"] == 0


def test_a_pending_matter_named_after_a_long_silence_is_flagged():
    record = make_record([("Harbor plan update", ["HP2025-007"], "", [("2026-01-05", "referred")])])
    read = [{"sha": "s", "date": "2026-05-01", "board": "City Council", "kind": "agenda"}]
    found = matters.flags(record, set(), read, {"s": matters.Seen(doc_text("Order HP2025-007 harbor plan update."))})
    assert [f["check"] for f in found] == ["stale_named"]


def test_the_run_fits_inside_the_steps_timeout():
    assert matters.TIME_BUDGET + matters.CALL_TIMEOUT < network.STEP_TIMEOUT
