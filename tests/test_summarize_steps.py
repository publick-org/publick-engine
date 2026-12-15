"""Each step of a summary run on its own (pipeline/summarize.py's SummaryRun): choosing the documents,
summarizing one, translating, laying out text, sending the batch, and transcribing scans."""

import json
from pathlib import Path

import pytest

from conftest import FETCHED_AT
from fakes import FakeAnthropic
from test_summarize import COUNCIL, REQUEST, minutes_town, setup, with_council, with_minutes
from test_translate import spanish_town

from pipeline import summarize
from pipeline.config import load_config


def steps(tmp_path, config, client=None, **kwargs) -> summarize.SummaryRun:
    """A run of the town's summaries, its cost log open, before any step."""
    run = summarize.SummaryRun(config, client or FakeAnthropic(), tmp_path, now=FETCHED_AT, **kwargs)
    run.start()
    return run


def unfetchable(run):
    """The run's documents can't be fetched."""
    def get(folder, name):
        raise summarize.FetchError("404 Not Found")
    run.storage.get = get


def test_new_documents_are_chosen_first_with_the_translations_after_them(tmp_path):
    run = steps(tmp_path, with_minutes(tmp_path))
    run.choose(limit=50, batch=False, collecting=False)
    # An upcoming agenda and 11 recent minutes are new, 4 older minutes are backlog.
    assert run.work.index(summarize.TRANSLATE) == 12 and len(run.work) == 17
    assert run.waiting_count == 16 and len(run.older) == 4
    assert all(summarize.doc_key(item) in run.older for item in run.work[13:])
    assert not run.batching and not run.batching_translations
    run.result()


def test_the_limit_cuts_the_backlog_first(tmp_path):
    run = steps(tmp_path, with_minutes(tmp_path))
    run.choose(limit=12, batch=True, collecting=False)
    assert summarize.TRANSLATE == run.work[-1] and len(run.work) == 13
    assert run.waiting_count == 16 and run.batching and run.batching_translations
    run.result()


def test_a_town_without_prices_chooses_nothing(tmp_path):
    config = with_minutes(tmp_path)
    del config["summaries"]["input_price"]
    run = steps(tmp_path, config)
    assert run.collect(collecting=False, wait=True)
    run.choose(limit=50, batch=False, collecting=False)
    assert run.work == [] and run.errors == [f"{run.unpriced}; nothing summarized"]
    run.result()


def test_one_document_is_summarized_alone(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, with_minutes(tmp_path), client)
    run.choose(limit=50, batch=False, collecting=False)
    assert run.summarize(*run.work[0])
    assert run.done == 1 and len(client.calls) == 1 and run.spent == pytest.approx(REQUEST)
    assert run.result()["summarized"] == 1


def test_a_document_in_the_batch_is_counted_at_half_its_estimate(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, with_minutes(tmp_path), client)
    run.choose(limit=50, batch=True, collecting=False)
    kind, meeting, doc = run.work[0]
    assert run.summarize(kind, meeting, doc)
    assert client.calls == [] and len(run.queued) == 1 and run.done == 0
    estimate = summarize.estimated_cost(kind, 1, run.settings) * summarize.BATCH_PRICE
    assert run.spent == pytest.approx(estimate) == run.queued_cost[doc["sha256"]]
    run.result()


def test_summarizing_stops_at_the_towns_limit_for_one_run(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, with_minutes(tmp_path), client)
    run.choose(limit=50, batch=False, collecting=False)
    run.spent = run.settings["max_cost_per_run"]
    assert not run.summarize(*run.work[0])
    assert client.calls == [] and "max_cost_per_run" in run.errors[0]
    run.result()


def test_a_document_that_cant_be_fetched_fails_and_the_run_goes_on(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, with_minutes(tmp_path), client)
    run.choose(limit=50, batch=False, collecting=False)
    unfetchable(run)
    assert run.summarize(*run.work[0])
    assert client.calls == [] and run.failed == 1 and "404 Not Found" in run.errors[0]
    run.result()


def test_the_backlogs_share_bounds_older_documents_only(tmp_path):
    run = steps(tmp_path, load_config("gloucester"), allowance=1.0, backlog_allowance=0.25)
    run.spent, run.spent_backlog = 0.5, 0.25
    assert run.over_budget(older=True) and not run.over_budget(older=False)
    assert run.room(older=True) == 0.0 and run.room(older=False) == 0.5
    run.spent = 1.0
    assert run.over_budget(older=False)
    run.result()


def summarized_in_english(tmp_path):
    """The Spanish town's summaries, made with no translations, and the town's config."""
    config = spanish_town(tmp_path)
    english = {**config, "site": {**config["site"], "languages": ["en"]}}
    assert summarize.run(english, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 16
    return config


def test_new_documents_translations_go_first_then_the_rest(tmp_path):
    config = summarized_in_english(tmp_path)
    run = steps(tmp_path, config)
    run.translate_summaries(only_new=True)
    assert run.translated == 12 and run.spent_backlog == 0
    run.translate_summaries(only_new=False)
    assert run.translated == 16 and run.spent_backlog > 0
    run.result()


def test_translations_wait_when_the_budget_is_spent(tmp_path):
    config = summarized_in_english(tmp_path)
    client = FakeAnthropic()
    run = steps(tmp_path, config, client, backlog_allowance=0.0)
    # New documents' translations aren't held to the backlog's share; the others' are.
    run.translate_summaries(only_new=False)
    assert client.calls == [] and run.stopped == "translations wait: this run's budget for them is spent"
    run.translate_summaries(only_new=True)
    assert run.translated == 12
    run.result()


def test_translations_need_their_prices(tmp_path):
    config = summarized_in_english(tmp_path)
    # Another translation model than the default, with no prices given for it.
    config["summaries"] = {**config["summaries"], "translation_model": "another-model"}
    client = FakeAnthropic()
    run = steps(tmp_path, config, client)
    run.translate_summaries(only_new=True)
    assert client.calls == [] and "nothing translated" in run.errors[0]
    run.result()


def test_text_is_laid_out_and_votes_read_without_the_model(tmp_path):
    config = with_council(load_config("gloucester"))
    sha = minutes_town(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    # The body's members change: its roll calls are read again, for free.
    client = FakeAnthropic()
    run = steps(tmp_path, with_council(config, COUNCIL[:5]), client)
    run.lay_out_texts()
    assert run.laid_out == 1 and client.calls == []
    record = json.loads((tmp_path / "summaries" / f"{sha}.json").read_text())
    assert record["votes_members"] == COUNCIL[:5]
    run.result()


def test_text_that_cant_be_fetched_is_left_for_the_next_run(tmp_path, monkeypatch):
    config = with_council(load_config("gloucester"))
    minutes_town(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    run = steps(tmp_path, with_council(config, COUNCIL[:5]))
    unfetchable(run)
    run.lay_out_texts()
    assert run.laid_out == 0 and run.failed == 0 and "404 Not Found" in run.errors[0]
    run.result()
    # No more than TEXT_PER_RUN a run.
    monkeypatch.setattr(summarize, "TEXT_PER_RUN", 0)
    run = steps(tmp_path, with_council(config, COUNCIL[:5]))
    run.lay_out_texts()
    assert run.laid_out == 0 and run.errors == []
    run.result()


def needing_a_transcript(tmp_path):
    """The fixture town's scanned agenda, summarized and waiting for its transcription."""
    config = setup(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, backlog_allowance=0.0)
    assert result["summarized"] == 1 and result["transcribed"] == 0
    return config


def test_a_scan_is_transcribed_once_no_summary_is_waiting(tmp_path):
    config = needing_a_transcript(tmp_path)
    client = FakeAnthropic()
    run = steps(tmp_path, config, client)
    # Before choose(), the run doesn't know what's waiting; afterwards, nothing is.
    run.waiting_count = 1
    run.transcribe_scans()
    assert client.calls == []
    run.choose(limit=50, batch=False, collecting=False)
    run.transcribe_scans()
    assert run.transcribed == 1 and len(client.calls) == 1 and run.spent_backlog == run.spent > 0
    run.result()


def test_a_transcription_waits_when_the_budget_is_spent(tmp_path):
    config = needing_a_transcript(tmp_path)
    client = FakeAnthropic()
    run = steps(tmp_path, config, client)
    run.spent = run.settings["max_cost_per_run"]
    run.transcribe_scans()
    assert client.calls == [] and run.stopped == "transcriptions wait: this run's budget for them is spent"
    run.result()


def test_a_scan_that_cant_be_fetched_fails_and_the_run_goes_on(tmp_path):
    config = needing_a_transcript(tmp_path)
    run = steps(tmp_path, config)
    unfetchable(run)
    run.transcribe_scans()
    assert run.transcribed == 0 and run.failed == 1 and "404 Not Found" in run.errors[0]
    run.result()


def test_a_refused_batch_sends_one_at_a_time_only_what_fits_at_full_price(tmp_path):
    client = FakeAnthropic()

    def refused(requests):
        raise RuntimeError("batches are unavailable")
    client.messages.batches.create = refused
    run = steps(tmp_path, with_minutes(tmp_path), client, allowance=1.0)
    run.choose(limit=50, batch=True, collecting=False)
    run.summaries()
    assert len(run.queued) == 16 and client.calls == []
    # What's left of the network's allowance holds any one of them at half price, none at full price.
    run.allowance = min(run.queued_cost.values())
    run.send_queued()
    assert run.queued == [] and client.calls == [] and run.spent == 0
    assert len(run.too_costly) == 16 and "couldn't be sent" in run.errors[0]
    run.result()


def refused_batch(tmp_path, client, **kwargs):
    """A run whose batch of the town's sixteen documents can't be sent, before it sends it."""
    def refused(requests):
        raise RuntimeError("batches are unavailable")
    client.messages.batches.create = refused
    run = steps(tmp_path, with_minutes(tmp_path), client, **kwargs)
    run.choose(limit=50, batch=True, collecting=False)
    run.summaries()
    assert len(run.queued) == 16 and client.calls == [] and run.stopped is None
    return run


def test_a_refused_batch_sends_older_documents_only_within_the_backlogs_share(tmp_path):
    client = FakeAnthropic()
    run = refused_batch(tmp_path, client, allowance=100.0, backlog_allowance=100.0)
    older = [f"{kind} {doc['id']}" for kind, _, doc, _ in run.queued if doc["sha256"] in run.older]
    assert older and len(older) < 16
    # The backlog's share holds the older documents at half price, but not at full price.
    run.backlog_allowance = min(cost for sha, cost in run.queued_cost.items() if sha in run.older)
    run.send_queued()
    # The new documents are sent; the older ones wait.
    assert len(client.calls) == 16 - len(older) and run.spent_backlog == 0
    assert sorted(run.too_costly) == sorted(older)
    run.result()


def test_a_refused_batch_names_what_didnt_fit_in_the_runs_result(tmp_path):
    client = FakeAnthropic()
    run = refused_batch(tmp_path, client, allowance=1.0)
    run.allowance = min(run.queued_cost.values())
    run.send_queued()
    result = run.result()
    assert result["stopped"].startswith("16 waiting for a run with room for them: ")
    assert run.too_costly[0] in result["stopped"]


def test_whats_left_out_after_choosing_is_added_to_the_runs_stopped_message(tmp_path):
    run = steps(tmp_path, with_minutes(tmp_path))
    run.too_costly = ["minutes a"]
    run.report_too_costly()
    assert run.stopped == "1 waiting for a run with room for them: minutes a"
    run.too_costly.append("minutes b")
    run.report_too_costly()
    assert run.stopped == "2 waiting for a run with room for them: minutes a, minutes b"
    run.result()


def test_a_refused_batch_names_what_didnt_fit_after_the_reason_the_run_stopped(tmp_path):
    client = FakeAnthropic()
    run = refused_batch(tmp_path, client, allowance=1.0)
    run.stopped = "translations wait: this run's budget for them is spent"
    run.allowance = min(run.queued_cost.values())
    run.send_queued()
    assert run.stopped.startswith("translations wait: this run's budget for them is spent; 16 waiting for a run "
                                  "with room for them: ")
    # Named once, however many times more are left out.
    run.too_costly.append("minutes x")
    run.report_too_costly()
    assert run.stopped.count("waiting for a run") == 1 and run.stopped.count("translations wait") == 1
    assert "17 waiting" in run.stopped
    run.result()


def test_nothing_queued_sends_no_batch(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, with_minutes(tmp_path), client)
    run.send_queued()
    assert client.batches_sent == [] and run.errors == []
    run.result()


SCAN = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()


def scan_of(pages: int) -> bytes:
    """The fixture's scanned page, this many times, as one PDF (a scan its transcription reads in several requests)."""
    import io
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_page(PdfReader(io.BytesIO(SCAN)).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def overloaded():
    """The API's answer when it's overloaded (529): an error of the moment."""
    import anthropic
    import httpx2
    response = httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    return anthropic.InternalServerError("Overloaded", response=response, body=None)


def failing_at(client, call: int, error=None):
    """The client, with its call-th request (counting from 1) raising error (overloaded()) before it's answered."""
    stream, count = client.messages.stream, []

    def failing(**kwargs):
        count.append(1)
        if len(count) == call:
            raise error or overloaded()
        return stream(**kwargs)
    client.messages.stream = failing
    return client


def answering_at(client, call: int, alter):
    """The client, with its call-th request's response changed by alter(response) (counting from 1)."""
    stream, count = client.messages.stream, []

    class Altered:
        def __init__(self, **kwargs):
            count.append(1)
            self.kwargs, self.nth = kwargs, len(count)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_final_message(self):
            with stream(**self.kwargs) as s:
                response = s.get_final_message()
            if self.nth == call:
                alter(response)
            return response
    client.messages.stream = Altered
    return client


def cut_off(response):
    response.stop_reason = "max_tokens"


def unreadable(response):
    from types import SimpleNamespace
    response.content = [SimpleNamespace(type="text", text="not JSON")]


def long_scan_waiting(tmp_path, pages: int = 13):
    """The fixture town's scan, summarized and waiting for its transcription, as a scan of this many pages."""
    return needing_a_transcript(tmp_path), scan_of(pages)


def transcribing(tmp_path, config, client, pdf, **kwargs):
    run = steps(tmp_path, config, client, **kwargs)
    run.storage.get = lambda folder, name: pdf
    run.choose(limit=50, batch=False, collecting=False)
    logged = []
    log = run.log.request
    run.log.request = lambda response, kind, *a, **k: logged.append(kind) or log(response, kind, *a, **k)
    run.logged = logged
    run.transcribe_scans()
    return run


def kept_parts(tmp_path) -> dict:
    """Each document's kept pages, by hash."""
    folder = tmp_path / summarize.TRANSCRIPT_PARTS
    return {f.stem: json.loads(f.read_text()) for f in folder.glob("*.json")} if folder.exists() else {}


def tries(tmp_path) -> int:
    path = tmp_path / summarize.STOPPED_EARLY
    return next(iter(json.loads(path.read_text()).values()))["transcript"]["tries"] if path.exists() else 0


def test_a_transcription_stopped_after_some_requests_keeps_them_and_counts_what_it_paid(tmp_path):
    """A scan read in three requests, the third failing (the API overloaded): the first two are paid for, counted in
    the run's spending and tokens, logged, and kept; the next run asks only for the third, and the transcription is
    whole."""
    config, pdf = long_scan_waiting(tmp_path)
    client = failing_at(FakeAnthropic(), 3)
    run = transcribing(tmp_path, config, client, pdf)
    assert run.transcribed == 0 and run.failed == 1 and "Overloaded" in run.errors[-1]
    assert len(client.calls) == 2 and run.spent == run.spent_backlog == pytest.approx(2 * REQUEST)
    assert run.logged == ["transcript", "transcript"]
    one = {"input_tokens": 1500, "output_tokens": 400}  # FakeAnthropic's, a transcription request's
    result = run.result()
    assert (result["input_tokens"], result["output_tokens"]) == (2 * one["input_tokens"], 2 * one["output_tokens"])
    (entry,) = kept_parts(tmp_path).values()
    assert sorted(entry["parts"]) == ["1", "7"] and entry["parts"]["7"]["last"] == 12
    # Not a try: the API was overloaded, and the next run goes on from where this one stopped.
    assert tries(tmp_path) == 0

    client = FakeAnthropic()
    run = transcribing(tmp_path, config, client, pdf)
    assert run.transcribed == 1 and len(client.calls) == 1 and run.spent == pytest.approx(REQUEST)
    assert "pages 13 to 13 of 13" in client.calls[0]["messages"][0]["content"][-1]["text"]
    result = run.result()
    assert (result["input_tokens"], result["output_tokens"]) == (one["input_tokens"], one["output_tokens"])
    assert not (tmp_path / summarize.TRANSCRIPT_PARTS).exists()
    record = next(iter(summarize.saved_summaries(tmp_path).values()))
    assert [p[1:] for p in record["transcript_pages"]] == [[1, 6], [7, 12], [13, 13]]
    assert record["transcript"].count(FakeAnthropic.TRANSCRIPT["transcript"].strip()) == 3


@pytest.mark.parametrize("alter, why", [(cut_off, "max_tokens"), (unreadable, "couldn't be read")])
def test_a_request_cut_off_or_unreadable_keeps_the_pages_before_it_and_counts_a_try(tmp_path, alter, why):
    """Its pages before are kept; it's paid for, logged as failed, and a try; given up after MAX_TRIES, its kept
    pages go."""
    config, pdf = long_scan_waiting(tmp_path)
    run = transcribing(tmp_path, config, answering_at(FakeAnthropic(), 3, alter), pdf)
    assert run.failed == 1 and why in run.errors[-1] and run.spent == pytest.approx(3 * REQUEST)
    assert run.logged == ["transcript", "transcript", "failed"]
    run.result()
    assert tries(tmp_path) == 1 and sorted(next(iter(kept_parts(tmp_path).values()))["parts"]) == ["1", "7"]

    client = answering_at(FakeAnthropic(), 1, alter)
    run = transcribing(tmp_path, config, client, pdf)
    assert len(client.calls) == 1 and "not tried again after 2 tries" in run.errors[-1]
    run.result()
    assert tries(tmp_path) == summarize.MAX_TRIES and not (tmp_path / summarize.TRANSCRIPT_PARTS).exists()


def test_an_error_that_would_come_again_counts_as_a_try(tmp_path):
    """A request the API refuses (400) would be refused each run: it's a try, as one cut off is."""
    import anthropic
    import httpx2
    response = httpx2.Response(400, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    refused = anthropic.BadRequestError("request too large", response=response, body=None)
    config, pdf = long_scan_waiting(tmp_path)
    run = transcribing(tmp_path, config, failing_at(FakeAnthropic(), 2, refused), pdf)
    assert run.failed == 1 and "too large" in run.errors[-1]
    run.result()
    assert tries(tmp_path) == 1 and sorted(next(iter(kept_parts(tmp_path).values()))["parts"]) == ["1"]


def test_a_transcription_stops_between_requests_when_the_runs_budget_is_spent(tmp_path):
    """The budget is checked before each request, not only each scan: a run with room for one request sends one,
    keeps its pages, and stops without counting a failure; the next goes on."""
    config, pdf = long_scan_waiting(tmp_path)
    client = FakeAnthropic()
    run = transcribing(tmp_path, config, client, pdf, backlog_allowance=REQUEST / 2)
    assert len(client.calls) == 1 and run.failed == 0 and run.transcribed == 0
    assert "budget" in run.stopped and run.spent == pytest.approx(REQUEST)
    run.result()
    assert tries(tmp_path) == 0 and sorted(next(iter(kept_parts(tmp_path).values()))["parts"]) == ["1"]

    client = FakeAnthropic()
    run = transcribing(tmp_path, config, client, pdf)
    assert run.transcribed == 1 and len(client.calls) == 2
    run.result()


def test_a_kept_pages_file_that_cant_be_read_is_read_again(tmp_path):
    config, pdf = long_scan_waiting(tmp_path)
    transcribing(tmp_path, config, failing_at(FakeAnthropic(), 3), pdf).result()
    (path,) = (tmp_path / summarize.TRANSCRIPT_PARTS).glob("*.json")
    path.write_text("{")
    client = FakeAnthropic()
    run = transcribing(tmp_path, config, client, pdf)
    assert run.transcribed == 1 and len(client.calls) == 3
    run.result()


def test_kept_pages_of_a_scan_no_longer_waiting_are_cleared(tmp_path):
    """Another document's kept pages (one transcribed elsewhere, changed, or gone) go; a waiting scan's stay."""
    config, pdf = long_scan_waiting(tmp_path)
    transcribing(tmp_path, config, failing_at(FakeAnthropic(), 2), pdf).result()
    (sha,) = kept_parts(tmp_path)
    summarize.save_transcript_parts(tmp_path, "0" * 64, {"model": "m", "version": 1, "parts": {}})
    client = failing_at(FakeAnthropic(), 1)
    transcribing(tmp_path, config, client, pdf).result()
    assert list(kept_parts(tmp_path)) == [sha]


def test_a_transcription_request_is_as_it_was():
    """The request transcribe_request() makes, field for field, as transcribe_pdf() made it inline before, with the
    scan between the tags the system prompt names as the town's data."""
    import base64
    request = summarize.transcribe_request("a-model", "agenda", SCAN, 7, 12, 13, "City Council", "2026-09-29", "low")
    assert request == {
        "model": "a-model",
        "max_tokens": summarize.TRANSCRIBE["max_tokens"],
        "system": summarize.TRANSCRIBE["system"],
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "<town_document>"},
                {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.standard_b64encode(SCAN).decode("ascii")}},
                {"type": "text", "text": "</town_document>"},
                {"type": "text", "text": summarize.TRANSCRIBE["prompt"].format(
                    first=7, last=12, pages=13, kind="agenda", title="City Council", date="2026-09-29")},
            ],
        }],
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": summarize.TRANSCRIBE["schema"]}},
    }
    assert "effort" not in summarize.transcribe_request("m", "agenda", SCAN, 1, 1, 1, "t", "d")["output_config"]


def test_a_resumed_transcription_sends_the_same_requests_as_one_never_stopped(tmp_path):
    """The request a resumed scan sends for its last pages is the one a run that never stopped sent for them."""
    config, pdf = long_scan_waiting(tmp_path / "whole")
    whole = FakeAnthropic()
    transcribing(tmp_path / "whole", config, whole, pdf).result()
    assert len(whole.calls) == 3

    config, pdf = long_scan_waiting(tmp_path / "resumed")
    transcribing(tmp_path / "resumed", config, failing_at(FakeAnthropic(), 3), pdf).result()
    resumed = FakeAnthropic()
    transcribing(tmp_path / "resumed", config, resumed, pdf).result()
    assert resumed.calls == whole.calls[2:]
    saved = [next(iter(summarize.saved_summaries(tmp_path / d).values())) for d in ("whole", "resumed")]
    assert all(s["transcript"] == saved[0]["transcript"] and s["transcript_pages"] == saved[0]["transcript_pages"]
               for s in saved)


@pytest.mark.parametrize("changed", ["model", "version", "effort"])
def test_pages_read_with_another_model_prompt_or_effort_are_read_again(tmp_path, changed):
    config, pdf = long_scan_waiting(tmp_path)
    transcribing(tmp_path, config, failing_at(FakeAnthropic(), 3), pdf).result()
    ((sha, entry),) = kept_parts(tmp_path).items()
    entry[changed] = "another"
    summarize.save_transcript_parts(tmp_path, sha, entry)

    client = FakeAnthropic()
    run = transcribing(tmp_path, config, client, pdf)
    assert run.transcribed == 1 and len(client.calls) == 3
    run.result()
    assert not (tmp_path / summarize.TRANSCRIPT_PARTS).exists()
