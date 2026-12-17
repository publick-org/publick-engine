"""A daily run's summaries sent as one batch, at half the price, and collected at the end of the job
(pipeline/summarize.py), with a stand-in for the Message Batches API."""

import json
from datetime import datetime, timedelta, timezone

from conftest import FETCHED_AT
from fakes import FakeAnthropic
from test_summarize import HAIKU, LEGISTAR, REQUEST, blank_pdf, haiku, minutes_town, summary_costs, with_minutes
from test_summarize import logged
from test_translate import (REVIEW, TRANSLATION, english_of, lines_for, review_calls, spanish_town, summary_translation_calls,
                            translations)

from pipeline import data_format, summarize, translate
from pipeline.config import load_config

SENT = datetime(2026, 9, 26, 16, 0, tzinfo=timezone.utc)


def at(*minutes):
    """A clock that reads SENT plus each of these minutes in turn, then stays at the last."""
    times = [SENT + timedelta(minutes=m) for m in minutes]
    return lambda: times.pop(0) if len(times) > 1 else times[0]


def first(config, client, tmp_path, **kwargs):
    """A daily run's first part: the town's summaries sent as one batch."""
    return summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, batch=True, clock=at(0),
                         sleep=lambda s: None, **kwargs)


def collect(config, client, tmp_path, clock=None, **kwargs):
    """The end of the job: the batch collected, and what it didn't make sent one at a time."""
    return summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, collecting=True,
                         clock=clock or at(5), sleep=lambda s: None, **kwargs)


def saved(tmp_path):
    return [json.loads(f.read_text()) for f in sorted((tmp_path / "summaries").glob("*.json"))]


def test_a_daily_run_sends_its_summaries_as_one_batch_and_saves_them_when_collected(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    result = first(config, client, tmp_path)
    # Sixteen documents in one batch, none sent alone, nothing saved yet: no transcription while they wait.
    assert result["queued"] == 16 and result["summarized"] == 0 and result["transcribed"] == 0
    assert len(client.batches_sent) == 1 and len(client.batches_sent[0]) == 16 and client.calls == []
    pending = json.loads((tmp_path / summarize.BATCH_FILE).read_text())
    assert pending["id"] == "batch-1" and pending["sent_at"] == SENT.isoformat()
    assert {d["doc"]["sha256"] for d in pending["documents"]} == {
        t[2]["sha256"] for t in summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(),
                                                             config["summaries"]["model"])}
    # Each request is the one a run would send on its own.
    assert client.batches_sent[0][0]["output_config"]["format"]["type"] == "json_schema"

    result = collect(config, client, tmp_path)
    assert result["collected"] == 16 and result["summarized"] == 16 and result["remaining"] == 0
    assert not (tmp_path / summarize.BATCH_FILE).exists()
    records = saved(tmp_path)
    # At half the price, checked as they're saved, as one sent alone would be.
    costs = summary_costs(tmp_path)
    assert len(records) == 16 and len(costs) == 16 and all(c == REQUEST / 2 for c in costs.values())
    assert all("cost" not in r and "usage" not in r for r in records)
    assert all("fact_check" in r for r in records if r.get("is_minutes") is not False)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger["cost"] == round(16 * REQUEST / 2, 4) and ledger["documents"] == 16
    # The scans are transcribed now that no summary is waiting, one request at a time.
    assert result["transcribed"] > 0 and len(client.calls) == result["transcribed"]


def test_the_batch_is_counted_against_the_runs_budget_at_half_the_estimate(tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST)
    config = with_minutes(tmp_path)
    # Room for five at half price, where two would fit one at a time.
    client = FakeAnthropic()
    result = first(config, client, tmp_path, allowance=REQUEST * 2.6)
    assert result["queued"] == 5 and result["estimated_cost"] == round(5 * REQUEST / 2, 2)
    assert "waiting for a run with room for them" in result["stopped"]
    # Collected, the run goes on from what it had spent: the rest still don't fit.
    result = collect(config, client, tmp_path, allowance=REQUEST * 2.6)
    assert result["collected"] == 5 and result["summarized"] == 5 and result["remaining"] == 11
    pending = summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"])
    assert len(pending) == 11


def test_a_batch_not_done_in_time_is_cancelled_and_what_it_didnt_make_is_sent_one_at_a_time(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic(batch_polls=None)
    first(config, client, tmp_path)
    # Five minutes after it was sent, then past BATCH_WAIT.
    result = collect(config, client, tmp_path, clock=at(5, 31))
    assert client.cancelled == ["batch-1"]
    assert any("cancelled" in e for e in result["errors"])
    # Every document made one at a time, at the full price, in the same run.
    assert result["collected"] == 0 and result["summarized"] == 16 and result["remaining"] == 0
    assert len(saved(tmp_path)) == 16 and all(c == REQUEST for c in summary_costs(tmp_path).values())
    assert not (tmp_path / summarize.BATCH_FILE).exists()


def test_a_request_the_batch_didnt_make_is_sent_one_at_a_time(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic(batch_results={0: "errored", 3: "expired"})
    first(config, client, tmp_path)
    result = collect(config, client, tmp_path)
    assert result["collected"] == 14 and result["summarized"] == 16
    summary_calls = [c for c in client.calls if "transcript" not in c["output_config"]["format"]["schema"]["properties"]]
    assert len(summary_calls) == 2
    assert list(summary_costs(tmp_path).values()).count(REQUEST) == 2
    assert sum("not made in the batch (errored: overloaded)" in e for e in result["errors"]) == 1


def test_an_uncollected_batch_is_collected_by_the_next_run_then_paid_from_its_budget(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    # The job was stopped before it collected the batch. The next day's run collects it first, counts what
    # it cost against its own budget, and has nothing left to send.
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT + timedelta(days=1), batch=True,
                           clock=at(60 * 20), sleep=lambda s: None, allowance=1.0)
    assert result["collected"] == 16 and result["queued"] == 0 and len(client.batches_sent) == 1
    assert result["estimated_cost"] >= round(16 * REQUEST / 2, 2)
    assert not (tmp_path / summarize.BATCH_FILE).exists()


def test_a_batch_that_cant_be_collected_is_kept_and_its_documents_arent_sent_again(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)

    def unreachable(batch_id):
        raise ConnectionError("no route to the API")
    client.messages.batches.retrieve = unreachable
    result = collect(config, client, tmp_path)
    assert any("couldn't be collected" in e for e in result["errors"])
    assert result["summarized"] == 0 and client.calls == []
    assert (tmp_path / summarize.BATCH_FILE).exists()
    # A daily run while it's still out sends nothing new as a batch, and none of its documents alone.
    again = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, batch=True, clock=at(10),
                          sleep=lambda s: None)
    assert again["queued"] == 0 and again["summarized"] == 0 and len(client.batches_sent) == 1


def test_collecting_with_no_batch_does_nothing(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    result = collect(config, client, tmp_path)
    assert result["summarized"] == 0 and client.calls == [] and not (tmp_path / "summaries").exists()


def test_a_batch_that_cant_be_sent_is_sent_one_at_a_time(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()

    def refused(requests):
        raise RuntimeError("batches are unavailable")
    client.messages.batches.create = refused
    result = first(config, client, tmp_path)
    assert result["queued"] == 0 and result["summarized"] == 16
    assert any("couldn't be sent" in e for e in result["errors"])
    assert not (tmp_path / summarize.BATCH_FILE).exists()


def test_documents_past_the_batchs_size_are_sent_one_at_a_time(tmp_path, monkeypatch):
    config = with_minutes(tmp_path)
    monkeypatch.setattr(summarize, "BATCH_MAX_BYTES", 1)
    client = FakeAnthropic()
    result = first(config, client, tmp_path)
    assert result["queued"] == 0 and result["summarized"] == 16 and client.batches_sent == []


def test_a_summary_cut_off_in_the_batch_is_paid_for_and_counted_as_a_try(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic(stop_reason="max_tokens")
    first(config, client, tmp_path)
    result = collect(config, client, tmp_path)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    # Each paid for at half price in the batch, then tried once more alone (cut off again, at full price).
    assert ledger["failed_cost"] == round(16 * REQUEST / 2 + 16 * REQUEST, 4)
    tries = json.loads((tmp_path / summarize.STOPPED_EARLY).read_text())
    assert all(t["summary"]["tries"] == 2 for t in tries.values())
    # With the max_tokens it was asked with, so a summary cut off is tried again once that's raised.
    assert all(t["summary"]["max_tokens"] == summarize.KINDS["minutes"]["max_tokens"] for t in tries.values())
    assert result["summarized"] == 0


def test_a_summary_cut_off_in_a_batch_sent_before_max_tokens_was_kept_counts_under_its_kinds_then(tmp_path):
    """A batch file from before max_tokens was kept, its minutes sent at 32,000 and collected once minutes have
    64,000: their cut-off counts under 32,000, so it isn't one of the tries at 64,000; the one sent alone after it is."""
    config = with_minutes(tmp_path)
    client = FakeAnthropic(stop_reason="max_tokens")
    first(config, client, tmp_path)
    path = tmp_path / summarize.BATCH_FILE
    pending = json.loads(path.read_text())
    assert all(d["max_tokens"] == summarize.KINDS[d["kind"]]["max_tokens"] for d in pending["documents"])
    for d in pending["documents"]:
        del d["max_tokens"]
    path.write_text(json.dumps(pending))
    collect(config, client, tmp_path)
    kinds = {d["doc"]["sha256"]: d["kind"] for d in pending["documents"]}
    tries = {kinds[sha]: t["summary"] for sha, t in json.loads((tmp_path / summarize.STOPPED_EARLY).read_text()).items()}
    assert tries["minutes"]["tries"] == 1 and tries["minutes"]["max_tokens"] == 64000
    # An agenda was asked with 64,000 then as now: its cut-off in the batch is one of its tries.
    assert tries["agenda"]["tries"] == 2 and tries["agenda"]["max_tokens"] == 64000


def test_new_summaries_are_translated_in_the_next_batch_and_reviewed_in_the_one_after(tmp_path):
    """Collecting the summaries sends their translations as the next batch, at half the price; collecting
    those sends their reviews; each translation is shown once its review passes. None is sent alone."""
    config = spanish_town(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    assert translations(tmp_path) == {}
    result = collect(config, client, tmp_path)
    assert result["collected"] == 16 and result["translated"] == 0 and result["queued_translations"] == 16
    pending = json.loads((tmp_path / summarize.BATCH_FILE).read_text())
    assert pending["id"] == "batch-2" and {d["type"] for d in pending["documents"]} == {"translation"}
    assert summary_translation_calls(client) == [] and translations(tmp_path) == {}

    # The next collecting run saves them, each waiting for its review, and sends the reviews.
    result = collect(config, client, tmp_path)
    assert result["translated"] == 16 and result["queued_translations"] == 16
    assert all(r["review"] == translate.WAITING and r["check"] == "ok" for r in translations(tmp_path).values())
    assert {d["type"] for d in json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]} == {"review"}
    assert not any(translate.shown(tmp_path, "es", sha, english_of(tmp_path, sha), r["kind"])
                   for sha, r in translations(tmp_path).items())

    # And the one after, the reviews: each translation is shown, and nothing more is sent.
    result = collect(config, client, tmp_path)
    assert result["translated"] == 16 and result["queued_translations"] == 0
    assert not (tmp_path / summarize.BATCH_FILE).exists()
    for sha, record in translations(tmp_path).items():
        assert record["review"] == "ok" and "review_retries" not in record and record["attempts"] == 1
        assert translate.shown(tmp_path, "es", sha, english_of(tmp_path, sha), record["kind"])
        # Each at half its model's price, logged once under the batch's id.
        lines = lines_for(tmp_path, sha)
        assert [(e["kind"], e["cost"]) for e in lines] == [("translation", TRANSLATION / 2), ("review", REVIEW / 2)]
        assert lines[0]["key"].startswith("batch-2:") and lines[1]["key"].startswith("batch-3:")
    assert summary_translation_calls(client) == [] and review_calls(client) == []
    assert summarize.ledger_differences(tmp_path, summarize.summary_settings(config)) == []


def test_a_daily_runs_batch_has_the_translations_of_summaries_already_made(tmp_path):
    """Summaries made before Spanish was turned on: the daily run's batch has their translations, counted in
    its budget at half their estimate until collected, and not those of a summary made again in it."""
    config = spanish_town(tmp_path, languages=("en",))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    config["site"]["languages"] = ["en", "es"]
    client = FakeAnthropic()
    result = first(config, client, tmp_path)
    assert result["queued"] == 0 and result["queued_translations"] == 16 and summary_translation_calls(client) == []
    assert 0 < result["estimated_cost"]
    result = collect(config, client, tmp_path)
    assert result["translated"] == 16 and result["queued_translations"] == 16
    assert len(translations(tmp_path)) == 16


def test_a_translation_the_batch_didnt_make_waits_for_the_next_batch(tmp_path):
    config = spanish_town(tmp_path, languages=("en",))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    config["site"]["languages"] = ["en", "es"]
    client = FakeAnthropic(batch_results={0: "errored"})
    first(config, client, tmp_path)
    missed = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"][0]["doc"]["sha256"]
    result = collect(config, client, tmp_path)
    assert result["translated"] == 15 and any("not made in the batch" in e for e in result["errors"])
    assert missed not in translations(tmp_path) and summary_translation_calls(client) == []
    # Sent again in the batch the collecting run sends, with the others' reviews: not paid for twice.
    again = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    assert [d["type"] for d in again if d["doc"]["sha256"] == missed] == ["translation"]
    assert sum(d["type"] == "review" for d in again) == 15
    assert not any(e["kind"] == "failed" for e in logged(tmp_path))


def test_a_translation_whose_english_changed_while_its_batch_was_out_isnt_saved(tmp_path):
    config = spanish_town(tmp_path, languages=("en",))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    config["site"]["languages"] = ["en", "es"]
    client = FakeAnthropic()
    first(config, client, tmp_path)
    sha = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"][0]["doc"]["sha256"]
    english = english_of(tmp_path, sha)
    (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps({**english, "headline": "Another headline."}))
    result = collect(config, client, tmp_path)
    assert result["translated"] == 15 and sha not in translations(tmp_path)
    assert [e["kind"] for e in lines_for(tmp_path, sha)] == ["failed"]


def test_how_a_batch_sent_each_document_is_logged_as_it_was_sent(tmp_path, monkeypatch):
    """Noted when the batch is sent, so a document is logged as it was sent, whatever the code that collects it."""
    config = load_config("gloucester")
    minutes_town(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    (entry,) = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    assert entry["sent"]["pages"] == 3 and entry["sent"]["text_pages"] == 3
    monkeypatch.setattr(summarize, "sent_as", lambda kind, content: {"pages": 3, "text_pages": 0})
    collect(config, client, tmp_path)
    (logged_entry,) = [e for e in logged(tmp_path) if e["kind"] == "summary"]
    assert logged_entry["sent"] == entry["sent"]


def test_a_long_document_is_estimated_at_half_price_in_the_batch(tmp_path):
    config = load_config("gloucester")
    minutes_town(tmp_path, blank_pdf(120))
    # About $1.04 alone, so it waits with $0.60 left; in a batch, about $0.52, so it goes.
    alone = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=0.60)
    assert alone["summarized"] == 0 and "waiting for a run with room" in alone["stopped"]
    batched = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=0.60,
                            batch=True, clock=at(0), sleep=lambda s: None)
    assert batched["queued"] == 1


def test_a_summary_the_batch_returns_that_cant_be_read_is_paid_for_and_sent_again(tmp_path):
    from types import SimpleNamespace
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    results = client.messages.batches.results

    def garbled(batch_id):
        out = list(results(batch_id))
        out[0].result.message = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="{")],
                                                usage=SimpleNamespace(input_tokens=1500, output_tokens=400))
        return out
    client.messages.batches.results = garbled
    result = collect(config, client, tmp_path)
    assert result["collected"] == 15 and result["summarized"] == 16
    assert any("couldn't be read" in e for e in result["errors"])
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger["failed_cost"] == round(REQUEST / 2, 4)


def test_collecting_sends_alone_only_what_the_batch_didnt_make(tmp_path, monkeypatch):
    """The documents that didn't fit in the first part's budget wait for the next run's batch, even when the
    batch cost less than its estimate and left room: sent now, they'd cost twice as much."""
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    config = with_minutes(tmp_path)
    client = FakeAnthropic(batch_results={1: "errored"})
    # Room for five at the (high) estimate's half price.
    result = first(config, client, tmp_path, allowance=REQUEST * 5.5)
    assert result["queued"] == 5
    result = collect(config, client, tmp_path, allowance=REQUEST * 5.5)
    # Four collected, the one it didn't make sent alone, and none of the eleven others.
    summary_calls = [c for c in client.calls if "transcript" not in c["output_config"]["format"]["schema"]["properties"]]
    assert result["collected"] == 4 and len(summary_calls) == 1 and result["summarized"] == 5
    pending = summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"])
    assert len(pending) == 11


def test_a_batch_not_ended_yet_is_left_for_later_when_collecting_only_what_is_ready(tmp_path, monkeypatch):
    config = with_minutes(tmp_path)
    # Ended the second time it's looked at.
    client = FakeAnthropic(batch_polls=2)
    first(config, client, tmp_path)
    # Between the job's towns: still running, so nothing is done, nothing is cancelled or sent alone, and the town's
    # words (read for the checks) aren't read either.
    read = []
    town_words = summarize.translate.town_words
    monkeypatch.setattr(summarize.translate, "town_words", lambda data_dir: read.append(data_dir) or town_words(data_dir))
    result = collect(config, client, tmp_path, ready_only=True)
    assert result["collected"] == 0 and result["summarized"] == 0 and client.cancelled == [] and client.calls == []
    assert read == []
    assert (tmp_path / summarize.BATCH_FILE).exists() and result["stopped"] == "the batch isn't done yet"
    # The next look finds it ended, and collects it as at the end of the job.
    result = collect(config, client, tmp_path, ready_only=True)
    assert result["collected"] == 16 and not (tmp_path / summarize.BATCH_FILE).exists()


def test_the_batch_sends_the_effort_and_prices_a_long_prompt_at_half_the_long_prompt_price(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, LEGISTAR)
    client = FakeAnthropic(input_tokens=150_000)
    assert first(config, client, tmp_path)["queued"] == 1
    params = client.batches_sent[0][0]
    assert params["model"] == "claude-haiku-5-5"
    assert params["output_config"]["effort"] == "high" and params["output_config"]["format"]["type"] == "json_schema"
    assert collect(config, client, tmp_path)["collected"] == 1
    # Half of each price; the threshold is the same.
    assert summary_costs(tmp_path)[sha] == round((150_000 * 0.25 + 400 * 1.25) / 1e6, 6)


def test_a_batch_is_priced_as_it_was_sent_though_the_model_has_changed_since(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, LEGISTAR)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    assert json.loads((tmp_path / summarize.BATCH_FILE).read_text())["prices"] == {"input_price": 2.0, "output_price": 10.0}
    collect(haiku(config), client, tmp_path)
    record = json.loads((tmp_path / "summaries" / f"{sha}.json").read_text())
    assert record["model"] == "claude-sonnet-5" and summary_costs(tmp_path)[sha] == REQUEST / 2
    assert HAIKU["model"] == config["summaries"]["model"]


def test_a_document_whose_summary_is_made_again_has_no_translation_in_the_batch(tmp_path, monkeypatch):
    """Its translation would be of the summary about to be replaced: it waits for the new one."""
    config = spanish_town(tmp_path, languages=("en",))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    config["site"]["languages"] = ["en", "es"]
    # The minutes' summaries from an older prompt, all to be made again.
    monkeypatch.delitem(summarize.KINDS["minutes"], "remake_since", raising=False)
    for file in (tmp_path / "summaries").glob("*.json"):
        record = json.loads(file.read_text())
        if record.get("kind") == "minutes":
            file.write_text(json.dumps({**record, "prompt_version": 0}))
    client = FakeAnthropic()
    first(config, client, tmp_path)
    documents = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    remade = {d["doc"]["sha256"] for d in documents if not d.get("type")}
    translated = {d["doc"]["sha256"] for d in documents if d.get("type")}
    assert remade and translated and not remade & translated
    assert {d["kind"] for d in documents if d.get("type")} == {"agenda"}


def test_a_batch_sent_under_an_older_prompt_is_saved_as_that_version_and_made_again_in_the_next_batch(tmp_path, monkeypatch):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, LEGISTAR)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    sent = summarize.KINDS["minutes"]["version"]
    assert json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"][0]["version"] == sent
    # A new prompt released while the batch is out, for every meeting's minutes.
    monkeypatch.setitem(summarize.KINDS, "minutes", {**summarize.KINDS["minutes"], "version": sent + 1,
                                                     "remake_since": None})
    result = collect(config, client, tmp_path)
    record = data_format.load("summary", tmp_path / "summaries" / f"{sha}.json")
    assert result["collected"] == 1 and record["prompt_version"] == sent
    # Shown as it is until it's made again, in the next run's batch rather than alone at full price now.
    assert summarize.cached(tmp_path, sha, "minutes") is None
    assert summarize.cached(tmp_path, sha, "minutes", current=False) == record
    assert [c for c in client.calls if "transcript" not in c["output_config"]["format"]["schema"]["properties"]] == []
    assert first(config, client, tmp_path)["queued"] == 1


def test_a_batch_file_without_versions_is_saved_as_the_current_version(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, LEGISTAR)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    path = tmp_path / summarize.BATCH_FILE
    pending = json.loads(path.read_text())
    for entry in pending["documents"]:
        del entry["version"]
    path.write_text(json.dumps(pending))
    collect(config, client, tmp_path)
    record = json.loads((tmp_path / "summaries" / f"{sha}.json").read_text())
    assert record["prompt_version"] == summarize.KINDS["minutes"]["version"]


def test_a_translation_that_stops_early_in_the_batch_counts_as_a_try(tmp_path):
    """A batch's translation that stops early is paid for though nothing is saved: counted against ATTEMPTS,
    it's in the batch the collecting run sends, and after its second try in none."""
    config = spanish_town(tmp_path, languages=("en",))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    config["site"]["languages"] = ["en", "es"]
    client = FakeAnthropic(translation_stop_reason="max_tokens")
    first(config, client, tmp_path)
    # Counted as asked when sent, whatever changes before the batch is collected.
    sent = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    assert all(d["tries_as"]["how"] == translate.asked_how(config) for d in sent if d.get("type"))
    for tries in range(1, translate.ATTEMPTS + 1):
        result = collect(config, client, tmp_path)
        assert result["translated"] == 0 and not translations(tmp_path)
        assert sum("not tried again" in e for e in result["errors"]) == (16 if tries == translate.ATTEMPTS else 0)
        failed = json.loads((tmp_path / translate.FAILED_TRIES).read_text())["es"]
        assert len(failed) == 16 and {f["tries"] for f in failed.values()} == {tries}
    batch = tmp_path / summarize.BATCH_FILE
    assert not batch.exists() or not any(d.get("type") for d in json.loads(batch.read_text())["documents"])
    assert summary_translation_calls(client) == []


def test_a_batch_asks_only_for_a_changed_summarys_new_entries_and_keeps_the_rest(tmp_path):
    """A summary made again with one item changed: the batch's translation asks for that item alone, the batch's
    file keeps what's kept, and the translation collected is whole; its review, in the next batch, has only it."""
    config = spanish_town(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    sha = next(s for s, r in translations(tmp_path).items() if r["kind"] == "agenda")
    before = translations(tmp_path)[sha]
    items = list(english_of(tmp_path, sha)["items"])
    items[0] = "Approved a site plan for 14 Main St."
    file = tmp_path / "summaries" / f"{sha}.json"
    file.write_text(json.dumps({**english_of(tmp_path, sha), "items": items}))
    client = FakeAnthropic()
    first(config, client, tmp_path)
    [entry] = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    assert entry["type"] == "translation" and entry["keep"]["items"] == [None, *before["items"][1:]]
    [request] = [r for batch in client.batches_sent for r in batch]
    content = request["messages"][0]["content"]
    assert json.JSONDecoder().raw_decode(content, content.index("\n{") + 1)[0] == {"items": [items[0]]}

    collect(config, client, tmp_path)
    after = translations(tmp_path)[sha]
    assert after["items"] == ["ES aprobó a site plan for 14 Main St.", *before["items"][1:]]
    assert after["headline"] == before["headline"] and after["review"] == translate.WAITING
    [review] = json.loads((tmp_path / summarize.BATCH_FILE).read_text())["documents"]
    assert review["type"] == "review"
    [request] = client.batches_sent[-1]
    assert '"english": "Approved a site plan for 14 Main St."' in request["messages"][0]["content"]
    assert '"id": "headline"' not in request["messages"][0]["content"]
    collect(config, client, tmp_path)
    assert translate.shown(tmp_path, "es", sha, english_of(tmp_path, sha), "agenda")["review"] == "ok"


def saving_in_the_store(monkeypatch, push=None, files=None):
    """A town kept in the town data store alone, whose job names the run holding its lock: each save of a file alone
    is recorded, with whether the batch's file was there when it was, and in files (a list), the file as saved."""
    from pipeline import town_data
    monkeypatch.setenv(summarize.TOWN_DATA_RUN_ENV, "job-1")
    monkeypatch.setattr(town_data, "mode", lambda config, env=None: "store")
    monkeypatch.setattr(town_data, "make_client", lambda quick=False: f"client quick={quick}")
    monkeypatch.setattr(town_data, "Store", lambda config, client=None: f"store with {client}")
    pushes = []

    def pushed(store, data_dir, writer, run, at=None, only=None, mid_run=False):
        path = data_dir / summarize.BATCH_FILE
        pushes.append({"store": store, "writer": writer, "run": run, "only": only, "mid_run": mid_run,
                       "there": path.exists()})
        if files is not None:
            files.append(json.loads(path.read_text()) if path.exists() else None)
        if push:
            push()
    monkeypatch.setattr(town_data, "push", pushed)
    return pushes


def test_a_batch_sent_by_a_town_kept_in_the_store_has_its_file_saved_there_at_once(tmp_path, monkeypatch):
    pushes = saving_in_the_store(monkeypatch)
    config = with_minutes(tmp_path)
    result = first(config, FakeAnthropic(), tmp_path)
    assert result["queued"] == 16 and result["errors"] == []
    assert pushes == [{"store": "store with client quick=True", "writer": "daily", "run": "job-1",
                       "only": [summarize.BATCH_FILE], "mid_run": True, "there": True}]


def test_a_batch_file_that_cant_be_saved_at_once_is_kept_for_the_jobs_own_push(tmp_path, monkeypatch):
    from pipeline import town_data

    def refused():
        raise town_data.TownDataError("town data: run job-1 doesn't hold nashua-nh's daily lock, so it saves nothing")
    saving_in_the_store(monkeypatch, push=refused)
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    result = first(config, client, tmp_path)
    # Still sent as one batch, its file in the folder, and nothing sent one at a time.
    assert result["queued"] == 16 and len(client.batches_sent) == 1 and client.calls == []
    assert (tmp_path / summarize.BATCH_FILE).exists()
    assert [e for e in result["errors"] if "couldn't be saved in the town data store yet" in e and "doesn't hold" in e]
    assert collect(config, client, tmp_path)["collected"] == 16


def test_a_batch_file_is_saved_at_once_only_for_a_town_kept_in_the_store_whose_job_names_its_run(tmp_path, monkeypatch):
    from pipeline import town_data
    pushes = saving_in_the_store(monkeypatch)
    monkeypatch.delenv(summarize.TOWN_DATA_RUN_ENV)
    first(with_minutes(tmp_path / "a"), FakeAnthropic(), tmp_path / "a")
    monkeypatch.setenv(summarize.TOWN_DATA_RUN_ENV, "job-1")
    monkeypatch.setattr(town_data, "mode", lambda config, env=None: "both")
    first(with_minutes(tmp_path / "b"), FakeAnthropic(), tmp_path / "b")
    assert pushes == []



def kept_in_the_store(config):
    return {**config, "town_data": {"mode": "store"}}


def sent_after_spending(config, client, tmp_path):
    """A run that collects an earlier run's batch, paying for it, then sends its own: what it had spent before its
    batch isn't 0. Each estimate is twice what a request is paid, so the first batch is of five documents."""
    assert first(config, client, tmp_path, allowance=REQUEST * 5.5)["queued"] == 5
    result = first(config, client, tmp_path, allowance=REQUEST * 10)
    assert result["collected"] == 5 and result["queued"] == 7
    return round(5 * REQUEST / 2, 6)


def test_a_town_kept_in_the_store_keeps_what_the_run_had_spent_in_its_batch_file(tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    config = kept_in_the_store(with_minutes(tmp_path))
    before = sent_after_spending(config, FakeAnthropic(), tmp_path)
    pending = json.loads((tmp_path / summarize.BATCH_FILE).read_text())
    assert pending["id"] == "batch-2" and pending["spent_before"] == before and pending["backlog_before"] == 0.0
    # The same as the machine that sent it keeps.
    kept = json.loads((tmp_path / "costs" / summarize.BATCH_SPENT).read_text())
    assert kept == {"id": "batch-2", "spent_before": before, "backlog_before": 0.0}


def test_a_collect_on_another_machine_counts_what_the_run_had_spent_before_its_batch(tmp_path, monkeypatch):
    """A town kept in the town data store alone: its collect is another job, whose folder is pulled from the store,
    with nothing of data/costs/ (never uploaded). It goes on from what the run had spent before its batch."""
    import shutil
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    config = kept_in_the_store(with_minutes(tmp_path))
    client = FakeAnthropic()
    before = sent_after_spending(config, client, tmp_path)
    shutil.rmtree(tmp_path / "costs")
    result = collect(config, client, tmp_path, allowance=REQUEST * 10)
    assert result["collected"] == 7
    assert result["estimated_cost"] == round(before + 7 * REQUEST / 2, 2)


def test_a_collect_the_next_day_doesnt_count_what_an_earlier_days_run_had_spent(tmp_path, monkeypatch):
    """A batch a job left uncollected, collected by a later day's collect: that run's allowance is its own."""
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    config = kept_in_the_store(with_minutes(tmp_path))
    client = FakeAnthropic()
    sent_after_spending(config, client, tmp_path)
    pending = json.loads((tmp_path / summarize.BATCH_FILE).read_text())
    assert pending["spent_before"] > 0
    elsewhere = tmp_path / "elsewhere"
    assert summarize.batch_spent(elsewhere, pending, SENT + summarize.BATCH_RUN) == (pending["spent_before"], 0.0)
    assert summarize.batch_spent(elsewhere, pending, SENT + summarize.BATCH_RUN + timedelta(minutes=1)) == (0.0, 0.0)
    result = collect(config, client, tmp_path, clock=at(24 * 60), allowance=REQUEST * 10)
    assert result["collected"] == 7 and result["estimated_cost"] == round(7 * REQUEST / 2, 2)


def test_a_batch_file_keeping_what_was_spent_is_saved_without_it_once_the_town_is_in_git(tmp_path, monkeypatch):
    """A town moved out of the town data store with a batch waiting: its file may be committed, so what the run had
    spent goes out of it, to data/costs/, and the same job's collect still counts it."""
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    config = kept_in_the_store(with_minutes(tmp_path))
    client = FakeAnthropic(batch_polls=2)
    before = sent_after_spending(config, client, tmp_path)
    (tmp_path / "costs" / summarize.BATCH_SPENT).unlink()
    config = {**config, "town_data": {"mode": "both"}}
    assert collect(config, client, tmp_path, ready_only=True)["stopped"] == "the batch isn't done yet"
    pending = json.loads((tmp_path / summarize.BATCH_FILE).read_text())
    assert pending["id"] == "batch-2" and "spent_before" not in pending and "backlog_before" not in pending
    assert pending["documents"] and pending["sent_at"]
    kept = json.loads((tmp_path / "costs" / summarize.BATCH_SPENT).read_text())
    assert kept == {"id": "batch-2", "spent_before": before, "backlog_before": 0.0}
    result = collect(config, client, tmp_path, allowance=REQUEST * 10)
    assert result["collected"] == 7 and result["estimated_cost"] == round(before + 7 * REQUEST / 2, 2)


def test_a_town_in_git_keeps_what_the_run_had_spent_out_of_its_batch_file(tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    for mode in (None, "git", "both"):
        data_dir = tmp_path / str(mode)
        config = with_minutes(data_dir)
        if mode:
            config = {**config, "town_data": {"mode": mode}}
        before = sent_after_spending(config, FakeAnthropic(), data_dir)
        pending = json.loads((data_dir / summarize.BATCH_FILE).read_text())
        assert "spent_before" not in pending and "backlog_before" not in pending
        # Its collect, in the same job, has it from data/costs/.
        assert summarize.batch_spent(data_dir, pending, SENT) == (before, 0.0)


def test_a_batch_file_saved_in_the_store_at_once_keeps_what_the_run_had_spent(tmp_path, monkeypatch):
    """A job stopped after its batch's file was saved alone leaves the batch to the town's next run, on another
    machine: the file it saved already says what the run had spent."""
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST * 2)
    files = []
    pushes = saving_in_the_store(monkeypatch, files=files)
    config = kept_in_the_store(with_minutes(tmp_path))
    before = sent_after_spending(config, FakeAnthropic(), tmp_path)
    assert [p["there"] for p in pushes] == [True, True]
    assert files[-1]["id"] == "batch-2" and files[-1]["spent_before"] == before and files[-1]["backlog_before"] == 0.0
