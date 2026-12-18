"""Tests for agenda previews, using a stand-in model client (no API calls)."""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from conftest import FETCHED_AT
from fakes import FakeAnthropic, FakeCityClient
from pipeline import fetch_meetings, summarize
from pipeline.config import load_config


def setup(tmp_path):
    config = load_config("gloucester")
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    return config


def test_preview_is_cached_by_document_hash(tmp_path):
    config = setup(tmp_path)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    # Every fixture meeting links the same agenda PDF, so it is processed once: a summary,
    # then, as it's a scan with no text of its own, a transcription.
    assert result["summarized"] == 1 and result["transcribed"] == 1
    assert len(client.calls) == 2
    again = FakeAnthropic()
    assert summarize.run(config, again, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 0
    assert again.calls == []


def test_request_sends_pdf_and_asks_for_structured_output(tmp_path):
    config = setup(tmp_path)
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=1, now=FETCHED_AT)
    call = client.calls[0]
    assert call["model"] == config["summaries"]["model"]
    document = call["messages"][0]["content"][1]
    assert document["type"] == "document" and document["source"]["media_type"] == "application/pdf"
    assert call["output_config"]["format"]["type"] == "json_schema"


def joined(*pdfs: bytes, repeat: int = 1) -> bytes:
    """The PDFs' pages one after another, each PDF repeat times, as one PDF (made by pypdf: no scanner's)."""
    import io
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    for pdf in pdfs:
        for _ in range(repeat):
            for page in PdfReader(io.BytesIO(pdf)).pages:
                writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def sources(blocks: list[dict]) -> list[str]:
    return [b["source"]["media_type"] for b in blocks]


def test_a_pdf_with_a_text_layer_is_sent_as_its_pages_text(tmp_path):
    import io
    from pypdf import PdfReader
    from pipeline import pdftext
    config = with_council(load_config("gloucester"))
    minutes_town(tmp_path)
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=1, now=FETCHED_AT)
    (_, document, _, prompt) = client.calls[0]["messages"][0]["content"]
    assert document["source"]["media_type"] == "text/plain" and prompt["type"] == "text"
    text = document["source"]["data"]
    # Each of the PDF's pages, by its number, with every line of its text, its running header and footer too.
    count = len(PdfReader(io.BytesIO(LEGISTAR)).pages)
    rows = pdftext.lines(LEGISTAR)
    for page in range(count):
        marker = f"[Page {page + 1} of {count}]\n"
        assert marker in text
        start = text.index(marker) + len(marker)
        assert text[start:].startswith("\n".join(r["text"] for r in rows if r["page"] == page))
    # The cost log has how it was sent.
    (entry,) = logged(tmp_path)
    assert entry["sent"] == {"pages": count, "text_pages": count, "text_chars": len(text)}


def test_a_pages_text_is_taken_only_when_a_second_reading_agrees():
    from pipeline import pdftext
    assert pdftext.read_alike("Item 1. Fees for planning", "Item 1.\nFees for planning")
    # Glyphs pdfplumber couldn't map, though pypdf reads the page.
    assert not pdftext.read_alike("(cid:38)(cid:44)(cid:55)(cid:60) COUNCIL", "CITY COUNCIL")
    # Words lost from one reading.
    assert not pdftext.read_alike("Item 1.", "Item 1. Amending the Schedule of Fees")
    # Words added in one reading.
    assert not pdftext.read_alike("Item 1. Amending the Schedule of Fees XQZW garbled", "Item 1. Amending the Schedule")
    # Symbols, or a font's private characters, though both readings agree.
    assert not pdftext.read_alike("\ue001\ue002\ue003 \ue004\ue005 1", "\ue001\ue002\ue003 \ue004\ue005 1")
    assert pdftext.read_alike("", "")
    assert not pdftext.read_alike("words pypdf can't find", "")


def test_a_page_is_read_from_its_image_when_its_text_cant_be_trusted_alone():
    page = lambda text, share=0.0, pictures=0.0, read=True, drawn=False, struck=0: {
        "text": text, "image_share": share, "pictures": pictures, "read": read, "drawn": drawn, "struck": struck}
    words = "word " * 300
    assert not summarize.image_page(page(words))
    # A page of text over a letterhead, a seal or a background (decoration, not pictures) stays text; a scan with its
    # text recognized doesn't.
    assert not summarize.image_page(page(words, share=0.45))
    assert summarize.image_page(page(words, share=0.95))
    # A photo, a map or a chart beside the text, however much text there is.
    assert summarize.image_page(page(words, share=0.2, pictures=0.16))
    # A page with almost no text, whatever's on it: a divider, or a plan or a notice drawn in outlines.
    assert summarize.image_page(page("NEW BUSINESS"))
    assert summarize.image_page(page(""))
    assert summarize.image_page(page(words, read=False))
    # A drawing, a stamp, a form's fields: what the text doesn't hold.
    assert summarize.image_page(page(words, drawn=True))
    # A redline: its struck words would read as standing. A line through a character or two isn't one.
    assert summarize.image_page(page(words, struck=40))
    assert not summarize.image_page(page(words, struck=summarize.STRUCK_CHARS - 1))


FIXTURES = Path(__file__).parent / "fixtures"


def test_pictures_go_as_images_and_decoration_doesnt():
    """A council packet's pages (Lewiston's, November 2026): an exhibit's aerial photo; the police department's
    letterhead; the finance office's letterheads; a law firm's memo with a watermark behind its text, on two pages; and
    a redline whose deletions are struck through."""
    from pipeline import pdftext
    pages = pdftext.pages((FIXTURES / "lewiston_packet_pages.pdf").read_bytes())
    photo, letterhead, finance, finance_memo, firm_memo, underlined, redline = pages
    assert summarize.image_page(photo) and photo["pictures"] > summarize.PICTURES
    for page in (letterhead, finance, finance_memo, firm_memo, underlined):
        assert not summarize.image_page(page) and page["pictures"] == 0
    # Insertions underlined aren't struck; deletions struck through are.
    assert underlined["struck"] == 0
    assert summarize.image_page(redline) and redline["struck"] >= summarize.STRUCK_CHARS
    text, images, count, as_text = summarize.text_and_images((FIXTURES / "lewiston_packet_pages.pdf").read_bytes())
    assert (count, as_text) == (7, 5)
    assert "[Page 1 of 7: an image, page 1 of the PDF after this text]" in text
    assert "[Page 7 of 7: an image, page 2 of the PDF after this text]" in text


def test_a_background_behind_the_text_is_decoration():
    """Malden's minutes, their text over a background image on each page: sent as text, a page alone too."""
    from pipeline import pdftext
    pdf = (FIXTURES / "malden_minutes.pdf").read_bytes()
    pages = pdftext.pages(pdf)
    assert pages[0]["image_share"] > 0.4 and not any(summarize.image_page(p) for p in pages)
    assert summarize.text_and_images(pdf)[1:] == (None, 3, 3)
    first = pages_of(pdf, [0])
    assert not summarize.image_page(pdftext.pages(first)[0])


def test_a_picture_shown_twice_is_a_picture_both_times():
    """The same photo on two pages (a staff report and its exhibit), stored once in the PDF."""
    from pipeline import pdftext
    photo = pages_of((FIXTURES / "lewiston_packet_pages.pdf").read_bytes(), [0, 0])
    assert [summarize.image_page(p) for p in pdftext.pages(photo)] == [True, True]


def pages_of(pdf: bytes, numbers: list[int]) -> bytes:
    """These pages (counting from 0) of the PDF, as a PDF of their own."""
    import io
    from pypdf import PdfReader, PdfWriter
    reader, writer = PdfReader(io.BytesIO(pdf)), PdfWriter()
    for n in numbers:
        writer.add_page(reader.pages[n])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_pdf_that_cant_be_read_is_sent_whole():
    for pdf in (b"%PDF-1.4 not really", LEGISTAR[: len(LEGISTAR) // 2]):
        assert sources(summarize.document_blocks("minutes", pdf)) == ["application/pdf"]


def test_a_pdf_sent_as_text_is_estimated_from_what_is_sent():
    """Its text, at TEXT_ESTIMATE's characters a token, and its image pages at ESTIMATE's page; a scan as before."""
    import math
    text, images, count, as_text = summarize.text_and_images(LEGISTAR)
    assert images is None and as_text == count
    whole = summarize.estimated_cost("minutes", count, HAIKU)
    sent = summarize.estimated_cost("minutes", count, HAIKU, LEGISTAR)
    tokens = (summarize.TEXT_ESTIMATE["input_fixed"]["minutes"]
              + math.ceil(len(text) / summarize.TEXT_ESTIMATE["chars_per_token"]["minutes"]))
    output = min(2000 + 1200 * count, summarize.KINDS["minutes"]["max_tokens"])
    assert sent == pytest.approx(summarize.cost({"input_tokens": tokens, "output_tokens": output}, HAIKU)) and sent < whole
    # A page sent as an image is estimated as one.
    lewiston = (FIXTURES / "lewiston_packet_pages.pdf").read_bytes()
    text, _, count, as_text = summarize.text_and_images(lewiston)
    tokens = (summarize.TEXT_ESTIMATE["input_fixed"]["agenda"]
              + math.ceil(len(text) / summarize.TEXT_ESTIMATE["chars_per_token"]["agenda"])
              + summarize.TEXT_ESTIMATE["image_page"] * (count - as_text))
    assert summarize.estimated_cost("agenda", count, HAIKU, lewiston) == pytest.approx(
        summarize.cost({"input_tokens": tokens, "output_tokens": 2500}, HAIKU))
    scan = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()
    assert summarize.estimated_cost("agenda", 1, HAIKU, scan) == summarize.estimated_cost("agenda", 1, HAIKU)


def test_the_text_estimate_errs_high():
    """Over what the eval sets' documents sent as text took, by a margin: Manchester's 79 pages of minutes, 194,439
    characters, took 67,003 input tokens; Pawtucket's agenda, 8,350 characters, 7,159."""
    measured = [("minutes", 194_439, 67_003), ("minutes", 126_909, 45_385), ("minutes", 17_851, 9_213),
                ("minutes", 2_786, 3_444), ("agenda", 879, 3_488), ("agenda", 16_457, 9_834), ("agenda", 8_350, 7_159)]
    for kind, chars, tokens in measured:
        estimate = summarize.TEXT_ESTIMATE["input_fixed"][kind] + chars / summarize.TEXT_ESTIMATE["chars_per_token"][kind]
        assert estimate >= 1.05 * tokens, (kind, chars)


def test_a_run_counts_a_pdf_sent_as_text_at_its_text_estimate(tmp_path):
    """The batch's documents are counted at their estimate until it's collected: a text PDF's, from its text."""
    from test_summarize_steps import steps
    config = with_council(load_config("gloucester"))
    minutes_town(tmp_path)
    run = steps(tmp_path, config)
    run.choose(limit=50, batch=True, collecting=False)
    (item,) = run.work[:1]
    assert run.summarize(*item) and len(run.queued) == 1
    pages = summarize.page_count(LEGISTAR)
    estimate = summarize.estimated_cost("minutes", pages, run.settings, LEGISTAR) * summarize.BATCH_PRICE
    assert run.queued_cost[item[2]["sha256"]] == pytest.approx(estimate)
    assert estimate < summarize.estimated_cost("minutes", pages, run.settings) * summarize.BATCH_PRICE
    run.result()


def test_a_kind_without_text_figures_is_estimated_as_a_whole_pdf(monkeypatch):
    monkeypatch.delitem(summarize.TEXT_ESTIMATE["chars_per_token"], "minutes")
    pages = summarize.page_count(LEGISTAR)
    assert summarize.estimated_cost("minutes", pages, HAIKU, LEGISTAR) == summarize.estimated_cost("minutes", pages, HAIKU)


def test_a_scan_is_sent_as_a_pdf():
    scan = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()
    assert sources(summarize.document_blocks("agenda", scan)) == ["application/pdf"]


def test_a_page_that_is_an_image_is_sent_as_one():
    """A scanned page among pages of text (a letter, a plan, a slide): the text, and the image in a PDF after it."""
    import base64
    import io
    from pypdf import PdfReader
    scan = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()
    pages = len(PdfReader(io.BytesIO(LEGISTAR)).pages)
    blocks = summarize.document_blocks("minutes", joined(LEGISTAR, scan))
    assert sources(blocks) == ["text/plain", "application/pdf"]
    last = pages + 1
    assert f"[Page {last} of {last}: an image, page 1 of the PDF after this text]" in blocks[0]["source"]["data"]
    images = PdfReader(io.BytesIO(base64.b64decode(blocks[1]["source"]["data"]))).pages
    assert len(images) == 1 and images[0].images


def test_a_pdf_mostly_of_images_is_sent_whole():
    scan = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()
    pdf = joined(LEGISTAR, joined(scan, repeat=20))
    assert sources(summarize.document_blocks("minutes", pdf)) == ["application/pdf"]


def test_saved_preview_records_source_and_model(tmp_path):
    config = setup(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=1, now=FETCHED_AT)
    saved = json.loads(next((tmp_path / "summaries").glob("*.json")).read_text())
    assert saved["source_url"].startswith("https://www.gloucester-ma.gov/Archive.aspx?ADID=")
    assert saved["model"] == config["summaries"]["model"]
    assert saved["summary"] and saved["items"]


def test_truncated_response_is_not_saved(tmp_path):
    config = setup(tmp_path)
    result = summarize.run(config, FakeAnthropic(stop_reason="max_tokens"), tmp_path, limit=1, now=FETCHED_AT)
    assert result["summarized"] == 0 and result["errors"]
    assert not (tmp_path / "summaries").exists()


def test_skips_without_api_key(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("sys.argv", ["summarize"])
    assert summarize.main() == 0
    assert "skipping" in capsys.readouterr().out


def test_new_prompt_version_regenerates(tmp_path, monkeypatch):
    config = setup(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    monkeypatch.setitem(summarize.KINDS["agenda"], "version", summarize.KINDS["agenda"]["version"] + 1)
    # Every meeting\'s agenda, not only those on or after remake_since.
    monkeypatch.delitem(summarize.KINDS["agenda"], "remake_since", raising=False)
    again = FakeAnthropic()
    assert summarize.run(config, again, tmp_path, limit=5, now=FETCHED_AT)["summarized"] == 1


def test_another_model_makes_new_summaries_and_keeps_those_already_made(tmp_path, monkeypatch):
    config = setup(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    sha = next((tmp_path / "summaries").glob("*.json")).stem
    config["summaries"].update(model="another-model", effort="high")
    again = FakeAnthropic()
    result = summarize.run(config, again, tmp_path, limit=5, now=FETCHED_AT)
    assert result["summarized"] == 0 and again.calls == []
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), "another-model") == []
    assert summarize.cached(tmp_path, sha, "agenda")["model"] == "claude-sonnet-5"
    # A new prompt version is made with the model configured now, which its record names.
    monkeypatch.setitem(summarize.KINDS["agenda"], "version", summarize.KINDS["agenda"]["version"] + 1)
    # Every meeting\'s agenda, not only those on or after remake_since.
    monkeypatch.delitem(summarize.KINDS["agenda"], "remake_since", raising=False)
    assert summarize.run(config, again, tmp_path, limit=5, now=FETCHED_AT)["summarized"] == 1
    assert again.calls[0]["model"] == "another-model"
    assert summarize.cached(tmp_path, sha, "agenda")["model"] == "another-model"


def test_out_of_credit_stops_after_first_failure(tmp_path):
    config = setup(tmp_path)
    # Make the documents distinct so there is more than one to process.
    from pipeline import fetch_minutes
    from fakes import FakeCityClient
    fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)

    class Broke(FakeAnthropic):
        def __init__(self):
            super().__init__()
            outer = self

            class Messages:
                def stream(self, **kwargs):
                    outer.calls.append(kwargs)
                    raise RuntimeError("Your credit balance is too low to access the Anthropic API.")

            self.messages = Messages()

    client = Broke()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert len(client.calls) == 1
    assert result["summarized"] == 0 and "out of credit" in result["errors"][0]


def test_site_keeps_older_summary_until_replaced(tmp_path, monkeypatch):
    config = setup(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    sha = next(m["agendas"][-1]["sha256"] for m in store.values() if m.get("agendas"))
    monkeypatch.setitem(summarize.KINDS["agenda"], "version", summarize.KINDS["agenda"]["version"] + 1)
    # Every meeting\'s agenda, not only those on or after remake_since.
    monkeypatch.delitem(summarize.KINDS["agenda"], "remake_since", raising=False)
    assert summarize.cached(tmp_path, sha, "agenda") is None
    assert summarize.cached(tmp_path, sha, "agenda", current=False)["summary"]
    assert summarize.cached(tmp_path, sha, "minutes", current=False) is None


def with_minutes(tmp_path):
    """The fixture calendar and minutes: an upcoming agenda and 11 recent minutes are new, 4 older minutes are backlog."""
    from pipeline import fetch_minutes
    config = setup(tmp_path)
    fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    return config


# What one FakeAnthropic request costs at the fixture's prices: 1,500 tokens in at $2, 400 out at $10 a million.
REQUEST = 0.007


def test_new_documents_go_before_the_backlog(tmp_path):
    config = with_minutes(tmp_path)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, backlog_allowance=0)
    assert result["summarized"] == 12 and result["remaining"] == 4
    assert "older documents wait" in result["stopped"] and not result["errors"]
    titles = [c["messages"][0]["content"][-1]["text"] for c in client.calls]
    assert not any("July 23" in t or "2026-07-23" in t for t in titles)


def test_backlog_gets_its_own_allowance(tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST)
    config = with_minutes(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, backlog_allowance=REQUEST * 1.5)
    # Every new document, then older ones while one more fits their allowance: one.
    assert result["summarized"] == 13 and result["remaining"] == 3


def test_stops_at_the_networks_allowance(tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "estimated_cost", lambda kind, pages, settings, content=None: REQUEST)
    config = with_minutes(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=REQUEST * 2.5)
    # Two fit; a third would go over.
    assert result["summarized"] == 2 and result["estimated_cost"] <= REQUEST * 2.5
    assert "waiting for a run with room for them" in result["stopped"]
    # Spent to the last cent, it stops outright.
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=0)
    assert result["summarized"] == 0 and "share of the network's monthly summary budget" in result["stopped"]


def test_a_document_too_costly_for_the_run_waits_for_one_with_room(tmp_path):
    config = load_config("gloucester")
    prices = summarize.summary_settings(config)
    # 120 pages of minutes: about $0.72 to read and, at their max_tokens, $0.32 to write.
    assert 1.0 < summarize.estimated_cost("minutes", 120, prices) < 1.1
    assert summarize.estimated_cost("agenda", 1, prices) < 0.04
    minutes_town(tmp_path, blank_pdf(120))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, allowance=0.50)
    assert result["summarized"] == 0 and client.calls == []
    assert result["stopped"] == "1 waiting for a run with room for them: minutes m"
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=2.0)["summarized"] == 1


def logged(data_dir, month="2026-09"):
    """The month's cost log lines, from each run's file."""
    return [json.loads(line) for file in sorted((data_dir / "costs" / month).glob("*.jsonl"))
            for line in file.read_text().splitlines()]


def summary_costs(data_dir, month="2026-09"):
    """What each document's latest summary cost, by its hash, as the log has it."""
    return {e["doc"]: e["cost"] for e in logged(data_dir, month) if e["kind"] == "summary"}


def test_ledger_counts_this_months_summaries(tmp_path):
    config = with_minutes(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())
    assert ledger == {"2026-09": {"cost": round(5 * REQUEST, 4), "documents": 5}}
    assert result["month_cost"] == round(5 * REQUEST, 2)


def test_a_saved_summary_has_no_cost_or_tokens_and_the_log_has_its_request(tmp_path):
    config = with_minutes(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=1, now=FETCHED_AT)
    (file,) = (tmp_path / "summaries").glob("*.json")
    record = json.loads(file.read_text())
    assert not {"cost", "usage", "replaced_cost", "transcript_cost", "transcript_usage"} & set(record)
    assert record["model"] == config["summaries"]["model"] and record["prompt_version"] and record["generated_at"]
    (line,) = [e for e in logged(tmp_path) if e["kind"] == "summary"]
    assert line["doc"] == file.stem and line["cost"] == REQUEST
    assert line["usage"] == {"input_tokens": 1500, "output_tokens": 400}


def test_a_record_saved_with_its_cost_is_still_read_and_saved_again_without(tmp_path):
    config = with_minutes(tmp_path)
    settings = summarize.summary_settings(config)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=1, now=FETCHED_AT)
    (file,) = (tmp_path / "summaries").glob("*.json")
    record = json.loads(file.read_text())
    assert summarize.record_cost(record, settings) is None
    # As records were saved before: with their tokens, and with their cost too.
    usage = {"input_tokens": 1500, "output_tokens": 400}
    assert summarize.record_cost({**record, "usage": usage}, settings) == pytest.approx(REQUEST)
    assert summarize.record_cost({**record, "usage": usage, "cost": 0.5}, settings) == 0.5
    file.write_text(json.dumps({**record, "usage": usage, "cost": REQUEST}))
    assert summarize.ledger_differences(tmp_path, settings) == []
    summarize.save_record(tmp_path, file.stem, json.loads(file.read_text()))
    assert json.loads(file.read_text()) == record


def test_a_summary_made_again_the_same_month_is_still_counted(tmp_path, monkeypatch):
    from pipeline import network
    config = with_minutes(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    first = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]["cost"]
    # A new minutes prompt: the ones it remakes are made again, their files replaced, both paid for.
    monkeypatch.setitem(summarize.KINDS["minutes"], "version", summarize.KINDS["minutes"]["version"] + 1)
    monkeypatch.delitem(summarize.KINDS["minutes"], "remake_since")
    remade = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"]
    row = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert remade and row["replaced_cost"] == round(remade * REQUEST, 4) and row["cost"] == first
    assert "replaced_cost" in summarize.LEDGER_COSTS
    # The network's budget counts it too.
    town = tmp_path / "net" / "towns" / "a-ma"
    (town / "config").mkdir(parents=True)
    (town / "config" / "a.toml").write_text("")
    (town / "data").mkdir()
    (town / "data" / summarize.LEDGER).write_text(json.dumps({"2026-09": {"cost": 1.0, "replaced_cost": 2.0}}))
    assert network.summary_budget(tmp_path / "net", 50.0, 1, FETCHED_AT.date())["spent"] == 3.0


def test_ledger_keeps_earlier_months_as_they_were(tmp_path):
    config = with_minutes(tmp_path)
    (tmp_path / summarize.LEDGER).write_text(json.dumps({"2026-08": {"cost": 9.0, "documents": 99}}))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=2, now=FETCHED_AT)
    # A summary from August made again in September replaces its file, so August isn't counted again.
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())
    assert ledger["2026-08"] == {"cost": 9.0, "documents": 99} and ledger["2026-09"]["documents"] == 2


def test_cut_off_responses_are_paid_for(tmp_path):
    config = with_minutes(tmp_path)
    result = summarize.run(config, FakeAnthropic(stop_reason="max_tokens"), tmp_path, limit=2, now=FETCHED_AT)
    assert result["summarized"] == 0 and result["estimated_cost"] == round(2 * REQUEST, 2)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())
    assert ledger["2026-09"]["failed_cost"] == round(2 * REQUEST, 4)
    assert summarize.month_cost(ledger, "2026-09") == round(2 * REQUEST, 4)


def test_allowances_come_from_the_environment(monkeypatch):
    monkeypatch.setenv(summarize.ALLOWANCE_ENV, "3.25")
    monkeypatch.delenv(summarize.BACKLOG_ALLOWANCE_ENV, raising=False)
    assert summarize.dollars(summarize.ALLOWANCE_ENV) == 3.25
    assert summarize.dollars(summarize.BACKLOG_ALLOWANCE_ENV) is None


def test_upcoming_agenda_is_read_again_for_its_time_and_place(tmp_path):
    config = setup(tmp_path)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    upcoming = next(m for m in store.values() if m.get("agendas") and m["date"] >= FETCHED_AT.date().isoformat())
    upcoming["start_time"] = None  # as an Agenda Center lists it
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    path = tmp_path / "summaries" / f"{upcoming['agendas'][-1]['sha256']}.json"
    record = json.loads(path.read_text())
    # A summary from before agendas gave a time and place is made again, once, while the meeting is upcoming.
    for key in ("start_time", "location"):
        del record[key]
    path.write_text(json.dumps(record))
    today = FETCHED_AT.date().isoformat()
    model = config["summaries"]["model"]
    assert [d["sha256"] for _, _, d in summarize.pending_documents(tmp_path, today, model)] == [upcoming["agendas"][-1]["sha256"]]
    summarize.run(config, FakeAnthropic(), tmp_path, limit=5, now=FETCHED_AT)
    assert summarize.pending_documents(tmp_path, today, model) == []
    # Once the meeting is past, an old summary isn't made again for it.
    path.write_text(json.dumps(record))
    assert summarize.pending_documents(tmp_path, "2026-12-31", model) == []


def test_meetings_before_since_are_not_summarized(tmp_path):
    """[summaries] since: a new town's older meetings keep their records, without summaries, so
    its history doesn't take the month's budget."""
    config = setup(tmp_path)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    dates = sorted(m["date"] for m in store.values() if m.get("agendas") or m.get("minutes"))
    today, model = FETCHED_AT.date().isoformat(), config["summaries"]["model"]
    every = summarize.pending_documents(tmp_path, today, model)
    assert every and summarize.pending_documents(tmp_path, today, model, dates[0]) == every
    after = summarize.pending_documents(tmp_path, today, model, dates[-1])
    assert after and all(m["date"] >= dates[-1] for _, m, _ in after)
    later = (FETCHED_AT.date().replace(year=FETCHED_AT.year + 1)).isoformat()
    assert summarize.pending_documents(tmp_path, today, model, later) == []
    config["summaries"]["since"] = later
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 0
    assert json.loads((tmp_path / "meetings" / "meetings.json").read_text()) == store


def test_agenda_summary_asks_for_the_meetings_time_and_place():
    schema = summarize.KINDS["agenda"]["schema"]
    assert {"start_time", "location"} <= set(schema["required"])
    assert "24-hour HH:MM" in summarize.KINDS["agenda"]["prompt"]


# ---- Readable text: the PDF's own words, or a transcription after every summary ----

LEGISTAR = (Path(__file__).parent / "fixtures" / "legistar_minutes.pdf").read_bytes()


def minutes_town(tmp_path, pdf=LEGISTAR, date="2026-07-28"):
    """A town with one meeting whose minutes are the given PDF."""
    import hashlib
    sha = hashlib.sha256(pdf).hexdigest()
    (tmp_path / "meetings" / "minutes").mkdir(parents=True)
    (tmp_path / "meetings" / "minutes" / "m.pdf").write_bytes(pdf)
    meeting = {"date": date, "title": "City Council Meeting", "body": "City Council",
               "minutes": [{"id": "m", "file": "m.pdf", "sha256": sha, "bytes": len(pdf),
                            "source_url": "https://example.org/m.pdf", "fetched_at": FETCHED_AT.isoformat()}]}
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({"m": meeting}))
    return sha


def saved(tmp_path, sha):
    return json.loads((tmp_path / "summaries" / f"{sha}.json").read_text())


def test_summaries_no_longer_ask_for_the_full_text():
    for kind in ("agenda", "minutes"):
        assert "transcript" not in summarize.KINDS[kind]["schema"]["properties"]
        assert "transcript" not in summarize.KINDS[kind]["prompt"]


def test_a_legistar_document_gets_its_own_text_and_no_transcription(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["transcribed"] == 0 and len(client.calls) == 1
    record = saved(tmp_path, sha)
    assert record["transcript_source"] == "pdf" and record["transcript"].startswith("# City of Malden")
    assert "plain_text" not in record


def test_a_pdf_a_library_cant_read_is_noted_in_its_record_and_counted(tmp_path, monkeypatch, capsys):
    """pdfplumber failing on a document (as after an update that breaks a kind of file): it's summarized from what
    pypdf reads, as before, and its record names the reading that failed, which the town's run record counts."""
    from pipeline import network, pdftext

    def broken(data):
        raise ValueError("an update that can't read this file")

    monkeypatch.setattr(pdftext, "_lines", broken)
    monkeypatch.setattr(pdftext, "_warned", 0)
    monkeypatch.setattr(pdftext, "_warned_of", set())
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1
    record = saved(tmp_path, sha)
    assert record["read_failures"] == {"pdfplumber": "ValueError"}
    # Not laid out (that needs pdfplumber's lines): with no text read, it's transcribed as a scan is.
    assert record["transcript_source"] == "ai"
    assert record["text_note"] == "couldn't be read: an update that can't read this file"
    # Warned of once, with the document's file, hash and the error's type, though its request read it first.
    out = capsys.readouterr().out
    assert out.count(f"::warning::m.pdf (sha256 {sha[:12]}): its pdfplumber reading failed") == 1
    assert "(ValueError: " in out
    counts = network.fact_checks(tmp_path, now=datetime.fromisoformat(record["read_at"]))
    assert (counts["read_failures"], counts["read_recently"], counts["read_failures_recently"]) == (1, 1, 1)

    # Read again with pdfplumber working (its text laid out anew): the record no longer names a failure.
    monkeypatch.undo()
    summarize.save_record(tmp_path, sha, {**record, "text_version": 0})
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert "read_failures" not in saved(tmp_path, sha)
    assert network.fact_checks(tmp_path)["read_failures"] == 0


def test_a_record_counts_the_pages_a_reading_of_its_text_changed():
    """The pages the fact check's text reading changed (factcheck.pages()) are kept in the record where it read the
    text, and cleared when a new reading changes none; a record whose text it didn't read keeps what it had."""
    from pipeline import pdftext
    pdf = pdftext.Pdf(b"")
    pdf.read.add("fact check's text")
    pdf.decoded = {"unmapped font": 2}
    record = summarize.with_failures({"headline": ""}, pdf, kept=True, at=FETCHED_AT)
    assert record["read_decoded"] == {"unmapped font": 2}
    pdf.decoded = {}
    assert "read_decoded" not in summarize.with_failures(record, pdf, kept=True, at=FETCHED_AT)
    assert summarize.with_failures(record, pdftext.Pdf(b""), kept=True, at=FETCHED_AT)["read_decoded"] == {"unmapped font": 2}


def test_a_failure_a_later_reading_doesnt_meet_again_is_cleared(tmp_path):
    """A record whose text is current, read again for its fact check: the readings that now work drop their failures;
    one that isn't done again keeps its own, not known to be past."""
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    record = saved(tmp_path, sha)
    assert "read_failures" not in record and record["read_at"] == FETCHED_AT.isoformat(timespec="seconds")
    summarize.save_record(tmp_path, sha, {**record, "fact_check": {**record["fact_check"], "version": 0},
                                          "read_failures": {"pypdf": "PdfReadError", "pdfplumber": "PSSyntaxError",
                                                            "annotations": "KeyError"}})
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["laid_out"] == 1
    assert saved(tmp_path, sha)["read_failures"] == {"annotations": "KeyError"}


def test_a_summary_is_checked_against_its_documents_text(tmp_path):
    """The fake summary's site plan at "12 Main St." isn't in the fixture minutes: the check says so."""
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    check = saved(tmp_path, sha)["fact_check"]
    assert check["source"] == "pdf" and check["result"] == "failed"
    assert {"field": "headline", "kind": "number", "what": "12"} in check["problems"]
    # Done once: the next run doesn't read the document again.
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["laid_out"] == 0


def test_an_old_ai_transcript_is_replaced_by_the_documents_own_text(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    summarize.save_record(tmp_path, sha, {**summarize.split_decisions(FakeAnthropic.MINUTES), "kind": "minutes", "transcript": "An AI copy.",
                                          "model": config["summaries"]["model"],
                                          "prompt_version": summarize.KINDS["minutes"]["version"],
                                          "generated_at": "2026-09-01T00:00:00-04:00", "cost": 0.1})
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["laid_out"] == 1 and client.calls == []
    record = saved(tmp_path, sha)
    assert record["transcript_source"] == "pdf" and "An AI copy." not in record["transcript"]
    # Done once: the next run leaves it.
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["laid_out"] == 0


def test_a_scan_is_transcribed_a_few_pages_a_request(tmp_path, monkeypatch):
    config = load_config("gloucester")
    scan = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()
    from pypdf import PdfReader, PdfWriter
    import io
    writer = PdfWriter()
    for _ in range(4):
        for page in PdfReader(io.BytesIO(scan)).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    long_scan = out.getvalue()
    pages = len(PdfReader(io.BytesIO(long_scan)).pages)
    monkeypatch.setitem(summarize.TRANSCRIBE, "pages", 2)
    sha = minutes_town(tmp_path, long_scan)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    asks = [c for c in client.calls if set(c["output_config"]["format"]["schema"]["properties"]) == {"transcript"}]
    assert result["transcribed"] == 1 and len(asks) == -(-pages // 2)
    assert "pages 1 to 2 of" in asks[0]["messages"][0]["content"][-1]["text"]
    record = saved(tmp_path, sha)
    assert record["transcript_source"] == "ai" and record["transcribed_at"]
    assert "transcript_cost" not in record and "transcript_usage" not in record
    # What it cost is in the log, a line a request.
    lines = [e for e in logged(tmp_path) if e["kind"] == "transcript"]
    assert len(lines) == len(asks) and all(e["doc"] == sha and e["cost"] > 0 for e in lines)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())
    assert ledger["2026-09"]["transcript_cost"] == round(sum(e["cost"] for e in lines), 4)


def test_a_summary_made_again_keeps_its_scans_transcription(tmp_path, monkeypatch):
    """A scan's summary made again (a newer prompt) keeps the transcription already paid for: no
    transcription request, and the summary is checked against it at once."""
    config = setup(tmp_path)
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["transcribed"] == 1
    sha = next((tmp_path / "summaries").glob("*.json")).stem
    first = saved(tmp_path, sha)
    assert first["transcript_source"] == "ai"
    monkeypatch.setitem(summarize.KINDS["agenda"], "version", summarize.KINDS["agenda"]["version"] + 1)
    # Every meeting\'s agenda, not only those on or after remake_since.
    monkeypatch.delitem(summarize.KINDS["agenda"], "remake_since", raising=False)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["transcribed"] == 0 and transcription_requests(client) == []
    record = saved(tmp_path, sha)
    assert record["prompt_version"] == summarize.KINDS["agenda"]["version"] and "needs_transcript" not in record
    assert {k: record.get(k) for k in summarize.TRANSCRIPTION} == {k: first.get(k) for k in summarize.TRANSCRIPTION}
    # Its cost stays recorded once, in its file and the log.
    assert summarize.ledger_differences(tmp_path, summarize.summary_settings(config)) == []


def test_a_changed_scan_is_transcribed_again(tmp_path):
    """A changed scan is another document (another hash): nothing of the old one's transcription is kept."""
    config = load_config("gloucester")
    scan = (Path(__file__).parent / "fixtures" / "civicplus_agenda_scanned.pdf").read_bytes()
    old = minutes_town(tmp_path, scan)
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["transcribed"] == 1
    from pypdf import PdfReader, PdfWriter
    import io
    import shutil
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(scan)).pages:
        writer.add_page(page)
    writer.add_metadata({"/Title": "Revised"})
    out = io.BytesIO()
    writer.write(out)
    shutil.rmtree(tmp_path / "meetings" / "minutes")
    new = minutes_town(tmp_path, out.getvalue())
    assert new != old and summarize.kept_transcription(tmp_path, new) == {}
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["transcribed"] == 1 and transcription_requests(client)
    assert saved(tmp_path, new)["transcript_source"] == "ai"
    # Nor is a transcription kept from a record that says it's another document's.
    summarize.save_record(tmp_path, new, {**saved(tmp_path, new), "source_sha256": old})
    assert summarize.kept_transcription(tmp_path, new) == {}


def test_transcriptions_wait_for_every_summary(tmp_path):
    config = setup(tmp_path)
    # The fixture agenda's summary is the only one waiting; with no room for it, nothing is transcribed.
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=0, now=FETCHED_AT)
    assert result["transcribed"] == 0 and client.calls == []


def test_transcriptions_wait_when_the_budget_is_spent(tmp_path):
    config = setup(tmp_path)
    # Summarized, with nothing left of the backlog's share for a transcription.
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, backlog_allowance=0.0)
    assert result["summarized"] == 1 and result["transcribed"] == 0
    assert "transcriptions wait" in result["stopped"]
    record = json.loads(next((tmp_path / "summaries").glob("*.json")).read_text())
    assert "transcript" not in record and record["plain_text"] == ""


def test_the_networks_budget_counts_transcriptions(tmp_path):
    from pipeline import network
    town = tmp_path / "towns" / "a-ma"
    (town / "config").mkdir(parents=True)
    (town / "config" / "a.toml").write_text("")
    (town / "data").mkdir()
    (town / "data" / summarize.LEDGER).write_text(
        json.dumps({"2026-09": {"cost": 10.0, "failed_cost": 1.0, "transcript_cost": 4.0}}))
    assert network.summary_budget(tmp_path, 50.0, 1, FETCHED_AT.date())["spent"] == 15.0
    assert summarize.month_cost(json.loads((town / "data" / summarize.LEDGER).read_text()), "2026-09") == 15.0


def transcription_requests(client):
    return [c for c in client.calls if set(c["output_config"]["format"]["schema"]["properties"]) == {"transcript"}]


def test_a_pdf_with_text_isnt_transcribed(tmp_path, monkeypatch):
    from pipeline import pdftext
    monkeypatch.setattr(pdftext, "STYLES", [])  # not a supported style, so not laid out here
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    # Screen readers can read it, so the page links it: a summary, and no transcription.
    assert result["summarized"] == 1 and result["transcribed"] == 0 and transcription_requests(client) == []
    record = saved(tmp_path, sha)
    assert "transcript" not in record and record["needs_transcript"] is False
    assert "called the meeting to order" in record["plain_text"]   # for search and the street lookup


def test_a_scanners_own_text_is_transcribed_as_a_scan(tmp_path, monkeypatch):
    from pipeline import pdftext
    assert pdftext.page_texts(LEGISTAR)
    monkeypatch.setattr(pdftext, "made_by", lambda pdf: "RICOH IM C6000")
    assert pdftext.page_texts(LEGISTAR) is None
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["transcribed"] == 1
    assert saved(tmp_path, sha)["transcript_source"] == "ai" and "needs_transcript" not in saved(tmp_path, sha)


# ---- Roll call votes, read with the minutes' text ----

ROLL_CALLS = (Path(__file__).parent / "fixtures" / "legistar_roll_calls.pdf").read_bytes()
COUNCIL = ["Peg Crowe", "Paul Condon", "Amanda Linehan", "Ryan O'Malley", "Ari Taylor", "Stephen Winslow",
           "Chris Simonelli", "Jadeane Sica", "Michelle Luong", "Karen Colón Hayes", "Carey McDonald"]


def with_council(config, members=COUNCIL):
    return {**config, "officials": {"checked": "2026-10-01", "bodies": [
        {"name": "City Council", "members": [{"name": n, "seat": "At-large"} for n in members]}]}}


def test_minutes_of_a_listed_body_get_their_roll_calls(tmp_path):
    config = with_council(load_config("gloucester"))
    sha = minutes_town(tmp_path, ROLL_CALLS, date="2026-01-05")
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    (vote,) = saved(tmp_path, sha)["votes"]
    assert vote["checked"] and vote["item"] == "1-26"


def test_roll_calls_are_read_again_when_the_members_change(tmp_path):
    config = {k: v for k, v in load_config("gloucester").items() if k != "officials"}
    sha = minutes_town(tmp_path, ROLL_CALLS, date="2026-01-05")
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert "votes" not in saved(tmp_path, sha)
    # The body is listed later: its votes are read, for free, without summarizing again.
    client = FakeAnthropic()
    result = summarize.run(with_council(config), client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["laid_out"] == 1 and client.calls == [] and saved(tmp_path, sha)["votes"][0]["checked"]
    # A member corrected: read again; unchanged: left.
    fixed = with_council(config, [m.replace("Peg Crowe", "Margaret Crowe") for m in COUNCIL])
    assert summarize.run(fixed, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["laid_out"] == 1
    assert saved(tmp_path, sha)["votes_members"][0] == "Margaret Crowe"
    assert summarize.run(fixed, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["laid_out"] == 0


def blank_pdf(pages):
    import io
    from pypdf import PdfWriter
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_long_minutes_are_summarized_at_once_up_to_200_pages(tmp_path):
    config = load_config("gloucester")
    minutes_town(tmp_path, blank_pdf(135))
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["errors"] == []


def test_minutes_over_200_pages_are_summarized_in_parts(tmp_path):
    """A document past MAX_PAGES is sent as parts of at most MAX_PAGES pages, each marked with its pages in the whole,
    then one request makes its summary from theirs, which is saved and fact checked as any summary is. Each part's
    request is logged as a part, the combining as the summary, and the month's row counts them all."""
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(450))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["errors"] == []
    parts, combining = client.calls[:3], client.calls[3]
    assert len(client.calls) == 4
    prompts = [call["messages"][0]["content"][-1]["text"] for call in parts]
    assert [re.search(r"its pages (\d+) to (\d+) of (\d+)", p).groups() for p in prompts] == [
        ("1", "200", "450"), ("201", "400", "450"), ("401", "450", "450")]
    whole = combining["messages"][0]["content"][0]["text"]
    assert "Part 3, pages 401 to 450:" in whole and "(450 pages)" in whole and "\n- decisions:" in whole
    assert combining["output_config"]["format"]["schema"] == summarize.KINDS["minutes"]["schema"]
    record = saved(tmp_path, sha)
    assert record["headline"] == FakeAnthropic.MINUTES["headline"] and "fact_check" in record
    lines = logged(tmp_path)
    assert [e["kind"] for e in lines] == ["part", "part", "part", "summary"]
    assert [e["pages"] for e in lines[:3]] == [[1, 200], [201, 400], [401, 450]]
    row = json.loads((tmp_path / "summary-costs.json").read_text())["2026-09"]
    assert row["documents"] == 1 and abs(row["cost"] - sum(e["cost"] for e in lines)) < 1e-4
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"]) == []


def test_a_part_that_stops_early_leaves_the_document_for_later(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(250))
    client = FakeAnthropic(stop_reason="max_tokens")
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    # The first part stopped early: nothing more is sent for the document, and nothing is saved.
    assert len(client.calls) == 1 and result["summarized"] == 0
    assert not (tmp_path / "summaries" / f"{sha}.json").exists()
    assert [e["kind"] for e in logged(tmp_path)] == ["failed"]
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"])


def test_a_document_in_parts_waits_for_a_run_with_room_for_every_part(tmp_path, monkeypatch):
    config = load_config("gloucester")
    minutes_town(tmp_path, blank_pdf(450))
    settings = summarize.summary_settings(config)
    parts = [summarize.estimated_cost("minutes", n, settings) for n in (200, 200, 50)]
    whole = sum(parts) + summarize.combine_estimate("minutes", 3, 450, settings)
    client = FakeAnthropic()
    # Room for the first part, but not for all of them: none is sent.
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, allowance=parts[0] + 0.01)
    assert client.calls == [] and result["summarized"] == 0
    assert result["stopped"] == "1 waiting for a run with room for them: minutes m"
    # The next run without room knows it from what's kept, without cutting the document again.
    cuts = []
    real = summarize.part_ranges
    monkeypatch.setattr(summarize, "part_ranges", lambda *a: cuts.append(a) or real(*a))
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=parts[0] + 0.01)
    assert result["summarized"] == 0 and cuts == []
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=whole + 0.01)["summarized"] == 1
    assert cuts == []


def test_documents_over_the_document_limit_are_not_sent_and_said_once(tmp_path, monkeypatch):
    config = load_config("gloucester")
    monkeypatch.setattr(summarize, "MAX_DOCUMENT_PAGES", 300)
    sha = minutes_town(tmp_path, blank_pdf(301))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert client.calls == [] and result["errors"] == ["minutes m: 301 pages, over the 300-page limit"]
    # Noted: the next run leaves it out, and it no longer waits for a summary.
    assert summarize.too_long(tmp_path, {"sha256": sha})
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["errors"] == []
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"]) == []
    # A higher limit lets it through.
    monkeypatch.setattr(summarize, "MAX_DOCUMENT_PAGES", 400)
    assert not summarize.too_long(tmp_path, {"sha256": sha})
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1


def test_a_document_found_over_200_pages_before_parts_is_waiting_again(tmp_path):
    """summary-too-long.json's documents of 201 to MAX_DOCUMENT_PAGES pages, noted when MAX_PAGES was the limit, are
    waiting again, with nothing to clear."""
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(1))
    summarize.record_too_long(tmp_path, sha, 929)
    assert not summarize.too_long(tmp_path, {"sha256": sha})
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"])


def test_parts_are_at_most_200_pages_and_22_mb(monkeypatch):
    pdf = blank_pdf(450)
    assert [(first, last) for first, last, _ in summarize.part_ranges(pdf, 450)] == [(1, 200), (201, 400), (401, 450)]
    # A run of pages over MAX_BYTES is halved until each part fits.
    one_page = len(blank_pdf(1))
    monkeypatch.setattr(summarize, "MAX_BYTES", one_page + 60 * 100)
    parts = summarize.part_ranges(pdf, 450)
    assert all(len(content) <= summarize.MAX_BYTES for _, _, content in parts)
    assert [p[:2] for p in parts][0][0] == 1 and parts[-1][1] == 450
    assert all(a[1] + 1 == b[0] for a, b in zip(parts, parts[1:], strict=False))
    monkeypatch.setattr(summarize, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="over the 20-part limit"):
        summarize.part_ranges(pdf, 450)
    monkeypatch.setattr(summarize, "MAX_PARTS", 10 ** 6)
    with pytest.raises(ValueError, match="page 1 alone"):
        summarize.part_ranges(blank_pdf(2), 2)


# ---- Parts sized under the long-prompt price's threshold (long_prompt_tokens) ----

LONG = {"input_price": 0.1, "output_price": 0.5, "long_prompt_tokens": 100_000, "long_input_price": 0.5,
        "long_output_price": 2.5}


def test_a_pdf_estimated_over_the_long_prompt_threshold_is_summarized_in_parts():
    # A blank page is sent whole, as a PDF: 1,500 tokens and 3,000 a page.
    assert summarize.estimated_input_tokens("minutes", 33, blank_pdf(33)) == 100_500
    assert summarize.in_parts("minutes", blank_pdf(33), 33, LONG)
    assert not summarize.in_parts("minutes", blank_pdf(32), 32, LONG)
    # Without all three long-prompt keys there's no threshold: cut by pages and bytes alone, as before.
    assert not summarize.in_parts("minutes", blank_pdf(150), 150, {"input_price": 0.1, "output_price": 0.5})
    assert not summarize.in_parts("minutes", blank_pdf(150), 150, {**LONG, "long_input_price": None})
    assert summarize.in_parts("minutes", blank_pdf(201), 201, {"input_price": 0.1, "output_price": 0.5})
    # Never a transcript, nor a PDF whose pages can't be counted.
    assert not summarize.in_parts("recording", "x".encode() * 2_000_000, 167, LONG)
    assert not summarize.in_parts("minutes", blank_pdf(150), None, LONG)
    assert summarize.part_prompt_tokens(LONG) == 80_000 and summarize.part_prompt_tokens({}) is None


def test_parts_are_sized_under_the_threshold_with_a_margin():
    pdf = blank_pdf(100)
    parts = summarize.part_ranges(pdf, 100, "minutes", 80_000)
    # 301,500 tokens in all: four runs of 25 pages, 76,500 tokens each.
    assert [(first, last) for first, last, _ in parts] == [(1, 25), (26, 50), (51, 75), (76, 100)]
    assert all(summarize.estimated_input_tokens("minutes", last - first + 1, content) <= 80_000
               for first, last, content in parts)
    # Without a threshold, by pages and bytes alone.
    assert [(first, last) for first, last, _ in summarize.part_ranges(pdf, 100)] == [(1, 100)]


def test_a_run_of_pages_estimated_over_it_is_halved(monkeypatch):
    """Pages 1 to 3 are heavy (30,000 tokens each, marked by their width), the rest light (1,000): the first run of
    pages is over, and halved until each part is under, down to a page."""
    import io
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    for n in range(10):
        writer.add_blank_page(width=600 if n < 3 else 612, height=792)
    out = io.BytesIO()
    writer.write(out)
    pdf = out.getvalue()

    def estimate(kind, pages, content=None, sizes=None):
        return sum(30_000 if p.mediabox.width == 600 else 1_000 for p in PdfReader(io.BytesIO(content)).pages)
    monkeypatch.setattr(summarize, "estimated_input_tokens", estimate)
    parts = summarize.part_ranges(pdf, 10, "minutes", 50_000)
    assert [(first, last) for first, last, _ in parts] == [(1, 1), (2, 2), (3, 4), (5, 8), (9, 10)]
    # A page alone over it is a part of its own.
    assert [(f, l) for f, l, _ in summarize.part_ranges(pdf, 10, "minutes", 20_000)][:3] == [(1, 1), (2, 2), (3, 3)]


def test_parts_too_many_under_the_threshold_are_cut_by_pages_and_bytes(monkeypatch):
    monkeypatch.setattr(summarize, "MAX_PARTS", 5)
    pdf = blank_pdf(100)
    # 301,500 tokens in parts of at most 10,000 would be 51: cut as without a threshold.
    assert [(first, last) for first, last, _ in summarize.part_ranges(pdf, 100, "minutes", 10_000)] == [(1, 100)]
    # As few as fit, but halving takes them past it: the same.
    assert [(first, last) for first, last, _ in summarize.part_ranges(pdf, 100, "minutes", 61_000)] == [(1, 100)]


def summary_requests(client):
    """The summary requests a run sent (its parts', and their combining), without a scan's transcription."""
    return [c for c in client.calls if c not in transcription_requests(client)]


def test_a_run_sends_a_document_over_the_threshold_in_parts_sized_under_it(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, blank_pdf(40))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["errors"] == []
    calls = summary_requests(client)
    prompts = [call["messages"][0]["content"][-1]["text"] for call in calls[:2]]
    assert [re.search(r"its pages (\d+) to (\d+) of (\d+)", p).groups() for p in prompts] == [
        ("1", "20", "40"), ("21", "40", "40")]
    assert len(calls) == 3 and "Part 2, pages 21 to 40:" in calls[2]["messages"][0]["content"][0]["text"]
    assert [e["kind"] for e in logged(tmp_path) if e["kind"] != "transcript"] == ["part", "part", "summary"]
    assert "fact_check" in saved(tmp_path, sha)
    entry = summarize.parts_entry(tmp_path, sha)
    assert entry["prompt_tokens"] == 80_000 and [p[:2] for p in entry["parts"]] == [[1, 20], [21, 40]]
    # Under the threshold: one request, as before.
    config = haiku(load_config("gloucester"))
    minutes_town(tmp_path / "b", blank_pdf(32))
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path / "b", limit=50, now=FETCHED_AT)["summarized"] == 1
    (call,) = summary_requests(client)
    assert "its pages" not in call["messages"][0]["content"][-1]["text"]


def test_a_document_cut_before_parts_were_sized_by_tokens_is_cut_again(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, blank_pdf(250))
    # Cut by pages alone, with a part's summary kept: neither fits the threshold's parts.
    summarize.save_parts_entry(tmp_path, sha, {"pages": 250, "parts": [[1, 200, None], [201, 250, None]],
                                               "results": {"x": {"1": FakeAnthropic.MINUTES}}})
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    entry = summarize.parts_entry(tmp_path, sha)
    assert entry["prompt_tokens"] == 80_000 and len(entry["parts"]) == 10 and len(summary_requests(client)) == 11


def test_a_document_with_parts_made_before_parts_were_sized_by_tokens_is_finished_as_it_was_cut(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, blank_pdf(250))
    key = f"{config['summaries']['model']}|{summarize.KINDS['minutes']['version']}|{config['summaries']['effort']}"
    summarize.save_parts_entry(tmp_path, sha, {"pages": 250, "parts": [[1, 200, None], [201, 250, None]],
                                               "results": {key: {"1": FakeAnthropic.MINUTES}}})
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    # The second part and the combining: the first, paid for, isn't asked for again.
    calls = summary_requests(client)
    assert len(calls) == 2 and "its pages 201 to 250 of 250" in calls[0]["messages"][0]["content"][-1]["text"]


def test_a_batch_leaves_a_document_over_the_threshold_to_be_sent_in_parts(tmp_path):
    config = haiku(load_config("gloucester"))
    minutes_town(tmp_path, blank_pdf(40))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, batch=True)
    assert result["summarized"] == 1 and len(summary_requests(client)) == 3
    assert not (tmp_path / summarize.BATCH_FILE).exists()


def test_parts_are_chosen_only_where_they_cost_less_than_the_whole():
    entry = {"pages": 40, "parts": [[1, 20, None], [21, 40, None]]}
    whole = summarize.estimated_cost("minutes", 40, LONG)
    assert summarize.parts_chosen("minutes", entry, LONG, whole)
    # Not where the whole is estimated to cost less (in a batch, at half its price), nor without a threshold.
    assert not summarize.parts_chosen("minutes", entry, LONG, summarize.parts_estimate("minutes", entry, LONG) - 0.001)
    assert not summarize.parts_chosen("minutes", entry, {"input_price": 0.1, "output_price": 0.5}, whole)
    # Nor one part, nor a part still over the threshold (a page alone, or a cut by pages and bytes).
    assert not summarize.parts_chosen("minutes", {"pages": 40, "parts": [[1, 40, None]]}, LONG, whole)
    over = {"pages": 60, "parts": [[1, 2, None], [3, 60, None]]}
    assert not summarize.parts_chosen("minutes", over, LONG, summarize.estimated_cost("minutes", 60, LONG))
    # The combining's prompt over the threshold is priced so: 100-page minutes in four parts cost more than whole.
    entry = {"pages": 100, "parts": [[1, 25, None], [26, 50, None], [51, 75, None], [76, 100, None]]}
    assert not summarize.parts_chosen("minutes", entry, LONG, summarize.estimated_cost("minutes", 100, LONG))


def test_a_document_cut_only_for_the_threshold_is_sent_whole_where_parts_arent_chosen(tmp_path, monkeypatch):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, blank_pdf(40))
    # Its pages can't be cut: sent whole, as before, not left out, and not cut again by the next run.
    calls = []

    def fails(*a):
        calls.append(a)
        raise ValueError("broken")
    monkeypatch.setattr(summarize, "part_ranges", fails)
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, batch=False)["summarized"] == 1
    (call,) = summary_requests(client)
    assert "its pages" not in call["messages"][0]["content"][-1]["text"]
    assert summarize.parts_entry(tmp_path, sha)["whole"] == "broken" and sha not in summarize.unsendable(tmp_path)
    (tmp_path / "summaries" / f"{sha}.json").unlink()
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    assert len(calls) == 1


def test_a_batch_takes_a_document_whose_parts_would_cost_more_than_its_half_price(tmp_path):
    # 80 pages: four parts, whose combining's prompt is over the threshold too.
    config = haiku(load_config("gloucester"))
    minutes_town(tmp_path, blank_pdf(80))
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT, batch=True)
    assert summary_requests(client) == [] and (tmp_path / summarize.BATCH_FILE).exists()


def test_the_evaluation_sets_summarize_in_parts_where_a_run_would():
    client = FakeAnthropic()
    result, _, parts = summarize.summarize_document(client, "claude-haiku-5-5", "minutes", blank_pdf(40), "Council",
                                                    "2026-07-28", LONG, "high")
    assert parts == 2 and len(client.calls) == 3 and result["headline"] == FakeAnthropic.MINUTES["headline"]
    client = FakeAnthropic()
    assert summarize.summarize_document(client, "claude-haiku-5-5", "minutes", blank_pdf(40), "Council", "2026-07-28",
                                        {"input_price": 0.1, "output_price": 0.5})[2] == 0
    assert len(client.calls) == 1


def test_a_document_that_would_take_too_many_parts_is_said_once_and_left_out(tmp_path, monkeypatch):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(450))
    monkeypatch.setattr(summarize, "MAX_PARTS", 2)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert client.calls == [] and result["errors"] == [
        "minutes m: it can't be sent in parts (it would take 3 parts or more, over the 2-part limit)"]
    assert sha in summarize.unsendable(tmp_path)
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), config["summaries"]["model"]) == []
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["errors"] == [] and client.calls == []


def test_a_large_pdf_whose_pages_cant_be_counted_is_said_once_and_left_out(tmp_path, monkeypatch):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(3))
    monkeypatch.setattr(summarize, "MAX_BYTES", 100)
    monkeypatch.setattr(summarize, "page_count", lambda pdf: None)
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert client.calls == [] and "its pages can't be counted" in result["errors"][0]
    assert sha in summarize.unsendable(tmp_path)


class APIError(Exception):
    """An error the API answers with, by its HTTP status (summarize.transient() reads it)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status_code = status


class FailsAt(FakeAnthropic):
    """FakeAnthropic, whose summary requests from the nth on raise error, until told otherwise."""

    def __init__(self, n, error, **kwargs):
        super().__init__(**kwargs)
        stream, sent = self.messages.stream, []
        self.error = error

        def failing(**params):
            sent.append(params)
            if self.error and len(sent) >= n:
                raise self.error
            return stream(**params)
        self.messages.stream = failing


def test_a_document_in_parts_goes_on_from_the_parts_it_has(tmp_path):
    """A part that fails after others were made leaves them kept: a later run sends only the parts it lacks. A failure
    the API would give again counts a try, and after MAX_TRIES the document isn't tried again; one of the moment
    doesn't count."""
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(450))
    client = FailsAt(2, APIError(400, "prompt is too long"))
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 0 and len(client.calls) == 1
    assert [e["kind"] for e in logged(tmp_path)] == ["part"]
    assert summarize.stopped_early_tries(tmp_path, sha, "summary", config["summaries"]["model"],
                                         summarize.KINDS["minutes"]["version"]) == 1
    # The next run sends parts 2 and 3 and the combining, not part 1 again.
    again = FakeAnthropic()
    assert summarize.run(config, again, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    prompts = [c["messages"][0]["content"][-1]["text"] for c in again.calls[:2]]
    assert ["its pages 201 to 400" in prompts[0], "its pages 401 to 450" in prompts[1]] == [True, True]
    assert len(again.calls) == 3
    assert [e["kind"] for e in logged(tmp_path)] == ["part", "part", "part", "summary"]
    # Its parts' summaries are no longer kept once its summary is saved; its pages are.
    entry = summarize.parts_entry(tmp_path, sha)
    assert "results" not in entry and [p[:2] for p in entry["parts"]] == [[1, 200], [201, 400], [401, 450]]
    assert summarize.ledger_differences(tmp_path, summarize.summary_settings(config)) == []


@pytest.mark.parametrize("kind", ["agenda", "minutes", "recording"])
def test_a_summary_given_up_on_is_tried_again_once_its_kinds_max_tokens_is_raised(tmp_path, monkeypatch, kind):
    """A summary cut off MAX_TRIES times isn't asked again with the same model, prompt, and max_tokens; raising
    its kind's max_tokens asks it again."""
    model, doc = "claude-test", {"sha256": "a" * 64}
    version = summarize.KINDS[kind]["version"]
    for _ in range(summarize.MAX_TRIES):
        summarize.record_stopped_early(tmp_path, doc["sha256"], "summary", model, version,
                                       **summarize.summary_limits(kind))
    assert summarize.summary_gave_up(tmp_path, doc, kind, model)
    monkeypatch.setitem(summarize.KINDS[kind], "max_tokens", summarize.KINDS[kind]["max_tokens"] * 2)
    assert not summarize.summary_gave_up(tmp_path, doc, kind, model)
    # Counted afresh under the new max_tokens.
    assert summarize.record_stopped_early(tmp_path, doc["sha256"], "summary", model, version,
                                          **summarize.summary_limits(kind)) == 1


def test_an_entry_from_before_max_tokens_was_kept_is_taken_as_asked_with_its_kinds_then(tmp_path):
    """Minutes and recordings given up on at 32,000 are tried again at 64,000; an agenda, asked with 64,000 then as
    now, stays given up on. A transcription's tries don't depend on any summary's max_tokens."""
    model, doc = "claude-test", {"sha256": "a" * 64}

    def given_up_before(kind):
        (tmp_path_ := tmp_path).joinpath(summarize.STOPPED_EARLY).write_text(json.dumps({doc["sha256"]: {
            "summary": {"model": model, "version": summarize.KINDS[kind]["version"], "tries": summarize.MAX_TRIES},
            "transcript": {"model": model, "version": summarize.TRANSCRIBE["version"], "tries": summarize.MAX_TRIES}}}))
        return summarize.summary_gave_up(tmp_path_, doc, kind, model)
    assert [given_up_before(k) for k in ("agenda", "minutes", "recording")] == [True, False, False]
    assert summarize.gave_up(tmp_path, doc["sha256"], "transcript", model, summarize.TRANSCRIBE["version"])


def test_long_recordings_and_minutes_have_room_for_their_summaries():
    """Somerville's City Council of 2026-12-10 (5 hours 27 minutes) ran past 32,000 tokens: recordings and minutes
    have the room agendas have."""
    assert summarize.KINDS["recording"]["max_tokens"] == summarize.KINDS["minutes"]["max_tokens"] == 64000
    assert summarize.KINDS["agenda"]["max_tokens"] == 64000
    # Only what's written is paid for: a long document's estimate stays at what it was, so it doesn't wait for a run
    # with room for 64,000 tokens.
    assert summarize.output_estimate("minutes", 400) == summarize.output_estimate("recording", 400) == 32000
    assert summarize.output_estimate("minutes", 10) == 2000 + 1200 * 10


def test_a_failure_of_the_moment_in_parts_isnt_a_try(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(450))
    summarize.run(config, FailsAt(2, APIError(529, "overloaded")), tmp_path, limit=50, now=FETCHED_AT)
    assert summarize.stopped_early_tries(tmp_path, sha, "summary", config["summaries"]["model"],
                                         summarize.KINDS["minutes"]["version"]) == 0


def test_minutes_in_parts_are_minutes_where_any_part_says_so(tmp_path):
    config = load_config("gloucester")
    sha = minutes_town(tmp_path, blank_pdf(250))
    client = FakeAnthropic()
    answers = iter([True, False, False])
    stream = client.messages.stream

    def some_parts_attachments(**params):
        answer = stream(**params)
        response = answer.get_final_message()
        body = json.loads(response.content[0].text)
        body["is_minutes"] = next(answers)
        response.content[0].text = json.dumps(body)

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                return response
        return Answer()
    client.messages.stream = some_parts_attachments
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    # The combining said false; a part of the minutes' own pages said true.
    assert saved(tmp_path, sha)["is_minutes"] is True and "fact_check" in saved(tmp_path, sha)


def test_the_estimates_reading_of_a_pdf_is_the_requests():
    summarize.text_and_images.cache_clear()
    summarize.SENT_SIZES.clear()
    summarize.estimated_cost("minutes", 2, {"input_price": 1.0, "output_price": 5.0}, LEGISTAR)
    summarize.summary_request("m", "minutes", LEGISTAR, "Council", "2026-07-28")
    info = summarize.text_and_images.cache_info()
    assert (info.misses, info.hits) == (1, 1)


def test_a_parts_text_is_marked_with_its_pages_in_the_whole():
    marked = summarize.text_and_images(LEGISTAR, (201, 450))
    if marked is None:
        pytest.skip("the fixture is sent whole")
    assert marked[0].startswith("[Page 201 of 450]")


def test_minutes_are_fact_checked_when_saved(tmp_path, monkeypatch):
    from pipeline import factcheck
    # With no room for the later pass that lays out and checks older summaries, a new one is still checked.
    monkeypatch.setattr(summarize, "TEXT_PER_RUN", 0)
    config = load_config("gloucester")
    sha = minutes_town(tmp_path)
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    record = saved(tmp_path, sha)
    assert factcheck.current(record) and record["fact_check"]["source"] == "pdf"


def test_a_summary_that_stops_early_is_tried_twice_then_left_until_the_prompt_changes(tmp_path, monkeypatch):
    config = load_config("gloucester")
    model = config["summaries"]["model"]
    sha = minutes_town(tmp_path)
    for _ in range(summarize.MAX_TRIES):
        result = summarize.run(config, FakeAnthropic(stop_reason="max_tokens"), tmp_path, limit=50, now=FETCHED_AT)
        assert result["summarized"] == 0 and result["estimated_cost"] > 0
    assert any(e.endswith(f"not tried again after {summarize.MAX_TRIES} tries") for e in result["errors"])
    # Each try was paid for. From now on nothing is sent for it, it isn't waiting for a summary,
    # and its page no longer says one will be added.
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 0 and client.calls == []
    assert summarize.pending_documents(tmp_path, FETCHED_AT.date().isoformat(), model) == []
    assert summarize.summary_gave_up(tmp_path, {"sha256": sha}, "minutes", model)
    # A new prompt is tried again.
    monkeypatch.setitem(summarize.KINDS["minutes"], "version", summarize.KINDS["minutes"]["version"] + 1)
    assert summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    assert saved(tmp_path, sha)["decisions"]


def test_a_transcription_that_stops_early_is_tried_twice_then_left(tmp_path):
    config = setup(tmp_path)  # the fixture agenda is a scan
    summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, backlog_allowance=0.0)
    for _ in range(summarize.MAX_TRIES):
        result = summarize.run(config, FakeAnthropic(stop_reason="max_tokens"), tmp_path, limit=50, now=FETCHED_AT)
        assert result["transcribed"] == 0
    assert any(e.startswith("transcript of") and e.endswith(f"after {summarize.MAX_TRIES} tries")
               for e in result["errors"])
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["transcribed"] == 0
    assert transcription_requests(client) == []


def test_minutes_are_saved_with_each_decisions_outcome_and_quote():
    result = summarize.split_decisions(FakeAnthropic.MINUTES)
    assert result["decisions"] == ["Approved the site plan for 12 Main St, 5-0"]
    assert result["decision_evidence"] == [{"outcome": "approved",
                                            "quote": "Motion to approve the site plan for 12 Main St. Motion carried 5-0."}]
    # An agenda, or minutes saved before, pass through as they are.
    assert summarize.split_decisions(FakeAnthropic.PREVIEW) == FakeAnthropic.PREVIEW
    older = {"decisions": ["Approved it."]}
    assert summarize.split_decisions(older) == older


def test_agendas_are_saved_with_each_items_action_and_the_agendas_words():
    result = summarize.split_items({"headline": "h", "items": [
        {"item": "Chief of Police appointment", "action": "referred", "action_words": "refer O&A"},
        {"item": "Snow and ice amortization schedule", "action": "vote", "action_words": "FCV"},
        {"item": "Holiday parade permit", "action": "information", "action_words": "Info only"},
        {"item": "Community updates", "action": "unstated", "action_words": ""}]})
    assert result["items"] == ["Chief of Police appointment", "Snow and ice amortization schedule", "Holiday parade permit",
                               "Community updates"]
    assert result["item_actions"] == ["referred", "vote", "information", "unstated"]
    assert result["item_action_words"] == ["refer O&A", "FCV", "Info only", ""]
    assert "item_sections" not in result and "item_section_words" not in result
    # Agendas saved before, with their items as phrases, and minutes, pass through as they are.
    older = {"items": ["ADA compliance"]}
    assert summarize.split_items(older) == older
    assert summarize.as_saved(FakeAnthropic.MINUTES) == summarize.split_decisions(FakeAnthropic.MINUTES)


def test_minutes_from_an_older_prompt_are_made_again_only_since_remake_since(tmp_path, monkeypatch):
    model = "claude-test"
    monkeypatch.setitem(summarize.KINDS["minutes"], "remake_since", "2026-08-04")
    meetings = {}
    for n, date in enumerate(("2026-07-20", "2026-08-04", "2026-09-15")):
        sha = f"{n}" * 64
        meetings[f"m{n}"] = {"id": f"m{n}", "body": "City Council", "title": "City Council", "date": date,
                             "url": "", "minutes": [{"sha256": sha, "file": f"{n}.pdf", "id": f"d{n}"}]}
        summarize.save_record(tmp_path, sha, {"kind": "minutes", "model": model, "prompt_version": 2,
                                              "headline": "", "summary": "", "decisions": ["Approved it."]})
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(meetings))
    todo = summarize.pending_documents(tmp_path, "2026-10-03", model)
    # The meeting before remake_since keeps its summary; the others are made again, newest first.
    assert [m["date"] for _, m, _ in todo] == ["2026-09-15", "2026-08-04"]
    # The model configured now doesn't change what's made again.
    assert summarize.pending_documents(tmp_path, "2026-10-03", "another-model") == todo
    # Without remake_since, every one is.
    monkeypatch.delitem(summarize.KINDS["minutes"], "remake_since")
    assert len(summarize.pending_documents(tmp_path, "2026-10-03", model)) == 3


# ---- A run that fails partway keeps what it paid for ----

def test_minutes_whose_text_cant_be_read_are_still_summarized_and_paid_for(tmp_path, monkeypatch):
    from pipeline import pdftext

    def unreadable(pdf):
        raise ValueError("bad xref table")
    # pdfplumber's reading fails: lines() raises it as pdftext.Unreadable.
    monkeypatch.setattr(pdftext, "_lines", unreadable)
    config = with_council(load_config("gloucester"))
    sha = minutes_town(tmp_path, ROLL_CALLS, date="2026-01-05")
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["failed"] == 0
    assert saved(tmp_path, sha)["votes"] == []
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger["documents"] == 1 and ledger["cost"] > 0


def test_a_summary_that_cant_be_saved_is_paid_for_and_the_run_goes_on(tmp_path, monkeypatch):
    from pipeline import votes
    config = with_minutes(tmp_path)
    read, seen = votes.read, []

    def first_fails(record, pdf, members):
        seen.append(record["source_sha256"])
        if len(seen) == 1:
            raise ValueError("bad xref table")
        return read(record, pdf, members)
    monkeypatch.setattr(votes, "read", first_fails)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 15 and result["failed"] == 1
    (error,) = result["errors"]
    assert error.endswith(": the summary couldn't be saved (bad xref table)")
    assert not (tmp_path / "summaries" / f"{seen[0]}.json").exists()
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger["documents"] == 15 and ledger["failed_cost"] == round(REQUEST, 4)
    # Counted as a try, so a document that can never be saved isn't paid for every run.
    tries = json.loads((tmp_path / summarize.STOPPED_EARLY).read_text())[seen[0]]["summary"]["tries"]
    assert tries == 1


class Killed(BaseException):
    """The run stopped from outside (a step's timeout), in the middle of a request."""


def test_the_ledger_is_saved_after_each_request_paid_for(tmp_path):
    config = with_minutes(tmp_path)
    client, cut_off = FakeAnthropic(), FakeAnthropic(stop_reason="max_tokens")
    stream = client.messages.stream

    def requests(**kwargs):
        sent = len(cut_off.calls) + len(client.calls)
        if sent == 0:
            return cut_off.messages.stream(**kwargs)
        if sent == 1:
            return stream(**kwargs)
        raise Killed()
    client.messages.stream = requests
    try:
        summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    except Killed:
        pass
    else:
        raise AssertionError("the run wasn't stopped")
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger == {"cost": round(REQUEST, 4), "documents": 1, "failed_cost": round(REQUEST, 4)}
    # The next run adds to it, without counting the first run's again.
    summarize.run(config, FakeAnthropic(), tmp_path, limit=1, now=FETCHED_AT)
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger == {"cost": round(2 * REQUEST, 4), "documents": 2, "failed_cost": round(REQUEST, 4)}


def test_a_run_with_a_cost_log_never_reads_the_summaries_for_the_ledger(tmp_path, monkeypatch):
    config = with_minutes(tmp_path)
    summarize.run(config, FakeAnthropic(), tmp_path, limit=2, now=FETCHED_AT)
    # The town has its log now: each request after is a line, and the ledger is made from the month's lines.
    recounts = []
    monkeypatch.setattr(summarize, "saved_summaries", lambda data_dir: recounts.append(1) or {})
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 14 and recounts == []
    ledger = json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]
    assert ledger["documents"] == 16 and ledger["cost"] == round(16 * REQUEST, 4)


def test_the_exit_status_fails_only_when_every_document_tried_failed(tmp_path):
    config = with_minutes(tmp_path)
    # Every request fails.
    failing = summarize.run(config, FakeAnthropic(stop_reason="max_tokens"), tmp_path, limit=3, now=FETCHED_AT)
    assert failing["failed"] == 3 and summarize.exit_status(failing) == 1
    # Not when collecting a batch: that would fail the network's run.
    assert summarize.exit_status(failing, collecting=True) == 0
    # Some made: the run did its work.
    made = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert made["summarized"] and summarize.exit_status(made) == 0
    # Nothing left to do.
    idle = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert idle["failed"] == 0 and summarize.exit_status(idle) == 0


def test_a_run_stopped_by_its_budget_before_trying_any_succeeds(tmp_path):
    config = with_minutes(tmp_path)
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT, allowance=0)
    assert result["summarized"] == 0 and result["stopped"] and summarize.exit_status(result) == 0


def test_main_returns_the_exit_status(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr("sys.argv", ["summarize", "--data", str(tmp_path)])
    result = {"summarized": 0, "queued": 0, "transcribed": 0, "translated": 0, "drafted_texts": 0,
              "failed": 2, "errors": ["agenda a: overloaded", "agenda b: overloaded"], "stopped": None}
    monkeypatch.setattr(summarize, "run", lambda *args, **kwargs: result)
    assert summarize.main() == 1
    monkeypatch.setenv(summarize.COLLECT_ENV, "1")
    assert summarize.main() == 0


# ---- Effort and long-prompt prices ([summaries] effort, long_prompt_tokens) ----

# Claude Haiku 5.5's list prices: dearer for a prompt over 100,000 tokens.
HAIKU = {"model": "claude-haiku-5-5", "effort": "high", "input_price": 0.1, "output_price": 0.5,
         "long_prompt_tokens": 100_000, "long_input_price": 0.5, "long_output_price": 2.5}


def haiku(config):
    config["summaries"] = {**config["summaries"], **HAIKU}
    return config


def test_the_effort_is_sent_with_every_summary_and_transcription(tmp_path):
    config = haiku(setup(tmp_path))
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 1 and result["transcribed"] == 1
    for call in client.calls:
        assert call["model"] == "claude-haiku-5-5"
        assert call["output_config"]["effort"] == "high" and call["output_config"]["format"]["type"] == "json_schema"
    # Without one, none is sent: the model's own default.
    config = setup(tmp_path / "b")
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path / "b", limit=50, now=FETCHED_AT)
    assert client.calls and all("effort" not in call["output_config"] for call in client.calls)


def test_a_long_prompt_is_priced_at_the_long_prompt_price_in_the_ledger(tmp_path):
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, LEGISTAR)
    summarize.run(config, FakeAnthropic(input_tokens=150_000), tmp_path, limit=50, now=FETCHED_AT)
    long_price = (150_000 * 0.5 + 400 * 2.5) / 1e6
    assert [e["cost"] for e in logged(tmp_path) if e.get("doc") == sha] == [round(long_price, 6)]
    assert json.loads((tmp_path / summarize.LEDGER).read_text())["2026-09"]["cost"] == round(long_price, 4)
    # At or under the threshold, the usual price.
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path / "b", LEGISTAR)
    summarize.run(config, FakeAnthropic(input_tokens=100_000), tmp_path / "b", limit=50, now=FETCHED_AT)
    assert ([e["cost"] for e in logged(tmp_path / "b") if e.get("doc") == sha]
            == [round((100_000 * 0.1 + 400 * 0.5) / 1e6, 6)])


def test_a_transcription_is_priced_request_by_request(tmp_path):
    # Eighteen pages, three requests of 60,000 tokens: none is a long prompt, though together they're over.
    client = FakeAnthropic(input_tokens=60_000)
    _, usage = summarize.transcribe_pdf(client, "claude-haiku-5-5", "minutes", blank_pdf(18), "City Council", "2026-07-28",
                                        "high")
    assert len(client.calls) == 3 and all(c["output_config"]["effort"] == "high" for c in client.calls)
    assert usage["input_tokens"] == 180_000 and len(usage["requests"]) == 3
    assert summarize.cost(usage, HAIKU) == pytest.approx(3 * (60_000 * 0.1 + 400 * 0.5) / 1e6)


def test_the_estimate_before_sending_uses_the_long_prompt_price_for_a_long_document():
    short = summarize.estimated_cost("minutes", 10, HAIKU)
    assert short == pytest.approx(((1500 + 10 * 3000) * 0.1 + (2000 + 10 * 1200) * 0.5) / 1e6)
    # Forty pages are estimated at 121,500 tokens in: over the threshold, so at its price.
    long = summarize.estimated_cost("minutes", 40, HAIKU)
    assert long == pytest.approx(((1500 + 40 * 3000) * 0.5 + 32000 * 2.5) / 1e6)


def test_a_town_with_only_some_long_prompt_keys_sends_nothing(tmp_path):
    config = setup(tmp_path)
    config["summaries"]["long_input_price"] = 4.0
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert client.calls == [] and result["summarized"] == 0
    assert "needs all of long_prompt_tokens, long_input_price, long_output_price" in result["errors"][0]


def test_the_about_page_names_each_model_whose_summaries_are_shown():
    from pipeline.build_site import model_name, models_shown
    records = [{"model": "claude-sonnet-5"}, {"model": "claude-haiku-5-5"}, {"model": "claude-sonnet-5"}, {}]
    assert models_shown("claude-haiku-5-5", records) == ["claude-haiku-5-5", "claude-sonnet-5"]
    assert models_shown("claude-haiku-5-5", []) == ["claude-haiku-5-5"]
    assert model_name("claude-haiku-5-5") == "Claude Haiku 5.5"


def test_agendas_are_saved_with_each_items_section_and_its_headings_words():
    result = summarize.split_items({"headline": "h", "items": [
        {"item": "Teacher hires", "action": "vote", "action_words": "", "section": "consent",
         "section_words": "CONSENT AGENDA"},
        {"item": "Latin curriculum", "action": "vote", "action_words": "Decision:", "section": "regular",
         "section_words": "CURRICULUM REVISION"},
        {"item": "Community updates", "action": "unstated", "action_words": "", "section": "agenda",
         "section_words": ""}]})
    assert result["item_sections"] == ["consent", "regular", "none"]
    assert result["item_section_words"] == ["CONSENT AGENDA", "CURRICULUM REVISION", ""]
    # The schema asks for both, in the order the prompt gives them.
    props = summarize.KINDS["agenda"]["schema"]["properties"]["items"]["items"]
    assert props["required"] == ["item", "action", "action_words", "section", "section_words"]
    assert props["properties"]["section"]["enum"] == list(summarize.ITEM_SECTIONS)


def test_a_summarys_usage_keeps_its_cached_input():
    # translate.usage_of(): the tokens as before, and the cached input written and read when there was any, which
    # cost() prices apart.
    from types import SimpleNamespace
    def response(**cached):
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="{}")],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=400, **cached))
    assert summarize.summary_result(response()) == ({}, {"input_tokens": 1000, "output_tokens": 400})
    assert summarize.summary_result(response(cache_creation_input_tokens=0, cache_read_input_tokens=0))[1] == {
        "input_tokens": 1000, "output_tokens": 400}
    _, usage = summarize.summary_result(response(cache_creation_input_tokens=0, cache_read_input_tokens=5000))
    assert usage == {"input_tokens": 1000, "output_tokens": 400, "cache_read_input_tokens": 5000}
    assert summarize.cost(usage, HAIKU) == pytest.approx(((1000 + summarize.CACHE_READ * 5000) * 0.1 + 400 * 0.5) / 1e6)


def test_a_cache_read_is_priced_at_its_models_share():
    """Claude Sonnet 5.5's and Opus 5.5's cache reads are 0.05 of the input price; any other model's, 0.1."""
    usage = {"input_tokens": 1000, "output_tokens": 0, "cache_read_input_tokens": 100_000}
    for model, share in (("claude-sonnet-5-5", 0.05), ("claude-opus-5-5", 0.05), ("claude-haiku-5-5", 0.1),
                         ("claude-sonnet-5", 0.1), (None, 0.1)):
        settings = {"input_price": 2.0, "output_price": 10.0, **({"model": model} if model else {})}
        assert summarize.cost(usage, settings) == pytest.approx((1000 + share * 100_000) * 2.0 / 1e6), model

def test_the_note_for_a_document_given_up_on():
    assert summarize.not_tried_again(summarize.MAX_TRIES - 1) == ""
    assert summarize.not_tried_again(summarize.MAX_TRIES) == f"; not tried again after {summarize.MAX_TRIES} tries"


def test_a_runs_ledger_prices_the_cached_input_it_logs(tmp_path, monkeypatch):
    # A response that read 50,000 tokens from the cache: its line in the cost log has them, and its cost prices them.
    from pipeline import translate
    usage_of = translate.usage_of
    monkeypatch.setattr(translate, "usage_of", lambda response: {**usage_of(response), "cache_read_input_tokens": 50_000})
    config = haiku(load_config("gloucester"))
    sha = minutes_town(tmp_path, LEGISTAR)
    summarize.run(config, FakeAnthropic(input_tokens=10_000), tmp_path, limit=50, now=FETCHED_AT)
    [line] = [e for e in logged(tmp_path) if e.get("doc") == sha]
    assert line["usage"]["cache_read_input_tokens"] == 50_000
    assert line["cost"] == round(((10_000 + summarize.CACHE_READ * 50_000) * 0.1 + 400 * 0.5) / 1e6, 6)
