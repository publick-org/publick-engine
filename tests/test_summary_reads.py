"""A summary run reads each saved record once (summarize.Records), and saving a summary reads its PDF once
(pdftext.Pdf), with the same requests and the same files as reading them anew each time."""

import itertools
import json
import uuid
from pathlib import Path

import pytest

from conftest import FETCHED_AT
from fakes import FakeAnthropic
from test_recording_summaries import NOW, recording_config, recording_town
from test_summarize import COUNCIL, ROLL_CALLS, minutes_town, setup, with_council
from test_summarize_batch import collect, first
from test_translate import spanish_town

from pipeline import factcheck, pdftext, summarize, translate
from pipeline.config import load_config


def read_anew(monkeypatch):
    """Every record and the meetings read from their files each time they're asked for, and every PDF each time
    it's read, as before a run kept them."""
    get = summarize.Records.get

    def get_anew(self, sha256):
        self.found.pop(sha256, None)
        return get(self, sha256)

    monkeypatch.setattr(summarize.Records, "get", get_anew)
    monkeypatch.setattr(summarize.Records, "exists", lambda self, sha256: self.path(sha256).exists())
    monkeypatch.setattr(summarize.Records, "meetings",
                        lambda self: summarize.listings.read(self.data_dir, records=self)[0])
    monkeypatch.setattr(pdftext, "read", lambda pdf: pdftext.Pdf(pdf.data if isinstance(pdf, pdftext.Pdf) else pdf))


def same_ids(monkeypatch):
    """The fake client's message ids, which the cost log keeps, the same in every run."""
    count = itertools.count()
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(count)))


def spanish(tmp_path):
    """Summaries and their translations, made one at a time."""
    config = spanish_town(tmp_path)
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    return client


def batches(tmp_path):
    """Summaries sent as a batch, collected, and their translations' batches after them."""
    config = spanish_town(tmp_path)
    client = FakeAnthropic()
    first(config, client, tmp_path)
    for _ in range(3):
        collect(config, client, tmp_path)
    return client


def roll_calls(tmp_path):
    """Minutes with roll calls, summarized, then laid out and read again for a body whose members changed."""
    config = with_council(load_config("gloucester"))
    minutes_town(tmp_path, ROLL_CALLS, date="2026-01-05")
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    summarize.run(with_council(config, COUNCIL[:5]), client, tmp_path, limit=50, now=FETCHED_AT)
    return client


def laid_out_again(tmp_path):
    """Minutes with roll calls, summarized, then laid out again from the start when the layout rules change."""
    client = roll_calls(tmp_path)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(pdftext, "VERSION", pdftext.VERSION + 1)
        result = summarize.run(with_council(load_config("gloucester")), client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["laid_out"] == 1
    return client


def recording(tmp_path):
    """A recording's summary checked against its meeting's agenda, made one at a time, then made again in a batch
    once the agenda's record changes."""
    config = recording_config()
    data_dir = recording_town(tmp_path)
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    agenda = "a" * 64
    store["ac-1"]["agendas"] = [{"id": "a-1", "sha256": agenda, "file": "a-1.pdf", "source_url": "x",
                                 "fetched_at": "2026-10-20T08:00:00-04:00"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    folder = summarize.summaries_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{agenda}.json").write_text(json.dumps({
        "kind": "agenda", "prompt_version": summarize.KINDS["agenda"]["version"], "headline": "", "summary": "",
        "items": [], "start_time": "", "location": "", "plain_text": "Fire Department, $1.5 million",
        "text_version": pdftext.VERSION, "fact_check": {"version": factcheck.VERSION, "source": "pdf", "result": "ok",
                                                         "problems": []}}))
    client = FakeAnthropic()
    assert summarize.run(config, client, data_dir, limit=10, now=NOW)["summarized"] == 1
    for path in folder.glob("*.json"):
        if path.stem != agenda:
            path.unlink()
    summarize.run(config, client, data_dir, limit=10, now=NOW, batch=True)
    assert summarize.run(config, client, data_dir, limit=10, now=NOW, collecting=True)["collected"] == 1
    return client


def scan(tmp_path):
    """A scanned agenda, summarized and then transcribed."""
    config = setup(tmp_path)
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    return client


def files(folder: Path) -> dict:
    """Every file the town has, and the cost log's entries, each without the time it was logged (the clock's)."""
    out = {str(f.relative_to(folder)): f.read_bytes() for f in sorted(folder.rglob("*"))
           if f.is_file() and f.suffix != ".jsonl"}
    out["cost log"] = [{k: v for k, v in json.loads(line).items() if k != "at"}
                       for f in sorted(folder.rglob("costs/**/*.jsonl")) for line in f.read_text().splitlines()]
    return out


@pytest.mark.parametrize("make", [spanish, batches, roll_calls, laid_out_again, recording, scan])
def test_a_run_sends_and_saves_the_same_as_reading_each_time(tmp_path, monkeypatch, make):
    with monkeypatch.context() as m:
        same_ids(m)
        read_anew(m)
        before = make(tmp_path / "anew")
    same_ids(monkeypatch)
    after = make(tmp_path / "kept")
    assert after.calls == before.calls and after.batches_sent == before.batches_sent
    assert files(tmp_path / "kept") == files(tmp_path / "anew")


def record_reads(monkeypatch, data_dir: Path) -> dict[str, int]:
    """How many times each saved record (summaries/<sha256>.json) is read from its file by the run's steps, as it's
    read. Not by its drafts of the town's text (SummaryRun.draft_texts()), which reads the meetings as a build does
    (build_site.needed_texts())."""
    reads, drafting = {}, []
    read_text, draft_texts = Path.read_text, summarize.SummaryRun.draft_texts

    def counted(self, *args, **kwargs):
        if self.parent == data_dir / "summaries" and not drafting:
            reads[self.name] = reads.get(self.name, 0) + 1
        return read_text(self, *args, **kwargs)

    def uncounted(run):
        drafting.append(True)
        try:
            draft_texts(run)
        finally:
            drafting.pop()

    monkeypatch.setattr(Path, "read_text", counted)
    monkeypatch.setattr(summarize.SummaryRun, "draft_texts", uncounted)
    return reads


def translations_read(tmp_path, monkeypatch) -> dict[str, int]:
    """How many times a run that translates the town's 16 summaries reads each record."""
    config = spanish_town(tmp_path)
    english = {**config, "site": {**config["site"], "languages": ["en"]}}
    summarize.run(english, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    # The town's words, read from every summary once a process (translate.town_words()), aren't the run's reads.
    translate.town_words(tmp_path)
    reads = record_reads(monkeypatch, tmp_path)
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["translated"] == 16
    return reads


def test_a_run_reads_each_record_once(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        read_anew(m)
        anew = translations_read(tmp_path / "anew", m)
    # Read anew, each step of the run reads every record again.
    assert len(anew) == 16 and min(anew.values()) > 1
    kept = translations_read(tmp_path / "kept", monkeypatch)
    assert len(kept) == 16 and set(kept.values()) == {1}


class Counted:
    """How many times each library reads a PDF."""

    def __init__(self, monkeypatch):
        import pdfplumber
        import pypdf
        self.pypdf = self.pdfplumber = 0
        reader, opened = pypdf.PdfReader, pdfplumber.open

        def counted_reader(*args, **kwargs):
            self.pypdf += 1
            return reader(*args, **kwargs)

        def counted_open(*args, **kwargs):
            self.pdfplumber += 1
            return opened(*args, **kwargs)

        monkeypatch.setattr(pypdf, "PdfReader", counted_reader)
        monkeypatch.setattr(pdfplumber, "open", counted_open)


@pytest.mark.parametrize("pdf", ["legistar_roll_calls.pdf", "legistar_minutes.pdf"])
def test_saving_a_summary_reads_its_pdf_once(tmp_path, monkeypatch, pdf):
    """Minutes laid out as text, with roll calls and a fact check: each library reads the PDF once."""
    config = with_council(load_config("gloucester"))
    minutes_town(tmp_path, (Path(__file__).parent / "fixtures" / pdf).read_bytes(), date="2026-01-05")
    save = summarize.save_summary
    reads = []

    def counted(*args, **kwargs):
        with monkeypatch.context() as m:
            counts = Counted(m)
            new = save(*args, **kwargs)
        reads.append((counts.pypdf, counts.pdfplumber))
        return new

    monkeypatch.setattr(summarize, "save_summary", counted)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    record = summarize.cached(tmp_path, summarize.saved_summaries(tmp_path).popitem()[0], "minutes")
    assert record["transcript_source"] == "pdf" and "fact_check" in record
    assert reads == [(1, 1)]


@pytest.mark.parametrize("pdf", ["legistar_roll_calls.pdf", "legistar_minutes.pdf", "foxit_minutes.pdf", "civicplus_agenda_scanned.pdf"])
def test_a_pdf_read_once_reads_the_same_as_its_bytes(pdf):
    from pipeline import factcheck, votes
    data = (Path(__file__).parent / "fixtures" / pdf).read_bytes()
    once = pdftext.Pdf(data)
    for read in (pdftext.readable, pdftext.plain_text, pdftext.page_texts, pdftext.lines, pdftext.style,
                 pdftext.made_by, factcheck.pages, summarize.page_count):
        assert read(once) == read(data), read.__name__
    assert votes.roll_calls(once, COUNCIL) == votes.roll_calls(data, COUNCIL)
    # Lines changed by a caller (votes.roll_calls() strips them) aren't changed for the next.
    for line in pdftext.lines(once):
        line["text"] = "changed"
    assert pdftext.lines(once) == pdftext.lines(data)
