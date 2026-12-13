"""Whisper given the meeting's agenda as hotwords (pipeline/transcribe.py)."""

from types import SimpleNamespace

from pipeline import transcribe


class HotwordModel:
    """Whisper, made up: with hotwords, the second chunk loses most of its words, as Whisper's did on a Concord
    Planning Board meeting, and the third is written over and over."""

    def __init__(self):
        self.asked = []

    def transcribe(self, audio, **options):
        hot = options.get("hotwords")
        self.asked.append((hot, options.get("best_of")))
        chunk = audio[0]
        if hot and chunk == 1:
            text = " Hurd Street."
        elif hot and chunk == 2:
            text = " Hurd Street, Hurd Street, Hurd Street." * 10
        elif hot:
            text = " The hearing on 41 Hurd Street is continued to the next meeting."
        else:
            text = " The hearing on 41 Heard Street is continued to the next meeting."
        return [SimpleNamespace(start=1.0, end=2.0, text=text)], None


def read(path, start, seconds):
    return [start / 1800]


def test_whisper_with_hotwords_keeps_a_chunk_without_them_where_they_lost_or_added_words():
    model, chunks = HotwordModel(), {}
    out = transcribe.transcribe(model, "audio.ogg", length=5400, chunk=1800, read=read, hot="Hurd Street", chunks=chunks)
    assert [text for _, _, text in out] == ["The hearing on 41 Hurd Street is continued to the next meeting."] + [
        "The hearing on 41 Heard Street is continued to the next meeting."] * 2
    assert chunks == {"hotwords": 1, "without": 2}
    # Each chunk read twice: without hotwords, then with them, sampled once where it falls back.
    assert model.asked == [(None, None), ("Hurd Street", 1)] * 3


def test_whisper_without_hotwords_reads_each_chunk_once_as_before():
    model = HotwordModel()
    out = transcribe.transcribe(model, "audio.ogg", length=1800, chunk=1800, read=read)
    assert out == [(1.0, 2.0, "The hearing on 41 Heard Street is continued to the next meeting.")]
    assert model.asked == [(None, None)]


class Tokens:
    """A tokenizer that counts a word a token, and adds its own start and end unless told not to."""

    def encode(self, text, add_special_tokens=True):
        return SimpleNamespace(ids=["<s>", *text.split(), "</s>"] if add_special_tokens else text.split())


def test_whisper_hotwords_are_the_agendas_terms_as_many_as_its_tokens_allow(monkeypatch):
    model = SimpleNamespace(hf_tokenizer=Tokens())
    agenda = "1. 41 HURD ST - Variance. 2. 585 Pawtucket Boulevard. Applicant: Thyrin Development."
    assert transcribe.hotwords(model, agenda) == "Hurd Street, Pawtucket Boulevard, Thyrin"
    # Counted as faster-whisper counts them, without the tokenizer's start and end: the streets in half of it.
    monkeypatch.setattr(transcribe, "HOTWORD_TOKENS", 4)
    assert transcribe.hotwords(model, agenda) == "Hurd Street, Thyrin"
    assert transcribe.hotwords(model, "") == ""


def test_a_recording_given_hotwords_counts_its_chunks_kept_each_way(tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe, "save_audio", lambda media, out, user_agent: out.write_bytes(b"OggS"))
    monkeypatch.setattr(transcribe, "duration", lambda path: 3600.0)
    monkeypatch.setattr(transcribe, "samples", read)
    model = SimpleNamespace(hf_tokenizer=Tokens(), transcribe=HotwordModel().transcribe)
    took = transcribe.run(model, {"url": "u"}, tmp_path, "r", "ua", agenda="41 Hurd Street - Variance.")
    assert took["hotword_chunks"] == {"hotwords": 1, "without": 1}
    assert "41 Hurd Street" in (tmp_path / "r.txt").read_text()
    # An agenda with no street or name: read once, as before, with nothing counted.
    took = transcribe.run(model, {"url": "u"}, tmp_path, "r", "ua", agenda="The meeting will be held.")
    assert "hotword_chunks" not in took
