"""Whisper's thread count: faster-whisper's default, or WHISPER_THREADS where a job shares its machine."""

import pytest

from pipeline import transcribe


def test_every_core_by_default():
    assert transcribe.whisper_threads({}) == 0
    assert transcribe.whisper_threads({"WHISPER_THREADS": " "}) == 0


def test_threads_from_the_environment():
    assert transcribe.whisper_threads({"WHISPER_THREADS": "2"}) == 2


@pytest.mark.parametrize("value", ["two", "-1", "1.5", "\u00b2"])
def test_threads_must_be_a_count(value):
    with pytest.raises(ValueError):
        transcribe.whisper_threads({"WHISPER_THREADS": value})


def test_a_bad_count_is_not_a_failed_recording():
    # A run stops at it: fetch_recordings counts only FetchError and TranscribeError as a recording's failed try.
    assert not issubclass(ValueError, transcribe.TranscribeError)
