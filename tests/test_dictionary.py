"""Custom dictionary and low-confidence word flagging (S2)."""

from types import SimpleNamespace

import pytest

from video_studio import align
from video_studio.dictionary import (
    MAX_TERMS_PER_REQUEST,
    low_confidence_indices,
    merge_dictionary,
    normalize_terms,
    prompt_with_terms,
)


def test_normalize_terms_strips_dedupes_and_keeps_order():
    assert normalize_terms([" Kubernetes ", "kubernetes", "", "Qdrant", "  "]) == ["Kubernetes", "Qdrant"]


def test_normalize_terms_rejects_more_than_the_request_cap():
    with pytest.raises(ValueError, match=str(MAX_TERMS_PER_REQUEST)):
        normalize_terms([f"term{i}" for i in range(MAX_TERMS_PER_REQUEST + 1)])


def test_normalize_terms_rejects_non_text():
    with pytest.raises(ValueError):
        normalize_terms(["ok", 7])


def test_merge_dictionary_keeps_newest_and_caps_stored_terms():
    stored = [f"old{i}" for i in range(10)]
    merged = merge_dictionary(stored, ["new", "old3"], keep=5)
    assert merged == ["old7", "old8", "old9", "new", "old3"]


def test_prompt_with_terms_appends_vocabulary_to_base_prompt():
    assert prompt_with_terms("um uh", ["Qdrant"]) == "um uh Qdrant"
    assert prompt_with_terms(None, ["Qdrant", "Hetzner"]) == "Qdrant, Hetzner"
    assert prompt_with_terms("um uh", []) == "um uh"
    assert prompt_with_terms(None, []) is None


def test_low_confidence_indices_flags_words_under_the_threshold():
    words = [
        align.Word("a", 0, 10, 0.99),
        align.Word("b", 10, 20, 0.5),
        align.Word("c", 20, 30, None),
        align.Word("d", 30, 40, 0.89),
    ]
    assert low_confidence_indices(words) == [1, 3]
    assert low_confidence_indices(words, threshold=0.4) == []


def test_aligner_keeps_whisper_word_probability():
    class W:
        def __init__(self, word, start, end, probability):
            self.word, self.start, self.end, self.probability = word, start, end, probability

    class Model:
        def transcribe(self, *_a, **_k):
            return iter([SimpleNamespace(words=[W(" hi ", 0.0, 0.5, 0.42)])]), SimpleNamespace(language="en")

    aligner = align.WhisperAligner(model_factory=lambda *_: Model())
    (word,) = aligner.words("missing.wav")
    assert word.probability == pytest.approx(0.42)
