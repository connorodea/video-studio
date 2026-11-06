"""Custom vocabulary fed to Whisper, and the words it is unsure about."""

from collections.abc import Iterable, Sequence

MAX_TERMS_PER_REQUEST = 100
MAX_TERMS_STORED = 1000
LOW_CONFIDENCE = 0.9


def normalize_terms(terms: Iterable[object]) -> list[str]:
    """Trim, drop blanks, dedupe case-insensitively (first spelling wins), cap at MAX_TERMS_PER_REQUEST."""
    seen: set[str] = set()
    out: list[str] = []
    for term in terms:
        if not isinstance(term, str):
            raise ValueError("dictionary terms must be text")
        clean = " ".join(term.split())
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            out.append(clean)
    if len(out) > MAX_TERMS_PER_REQUEST:
        raise ValueError(f"at most {MAX_TERMS_PER_REQUEST} dictionary terms per request")
    return out


def merge_dictionary(stored: Sequence[str], new: Sequence[str], keep: int = MAX_TERMS_STORED) -> list[str]:
    """Add `new` terms to the tenant's stored list; a re-added term moves to the end; only the last `keep` stay."""
    fresh = {t.casefold() for t in new}
    merged = [t for t in stored if t.casefold() not in fresh] + list(new)
    return merged[-keep:]


def prompt_with_terms(base: str | None, terms: Sequence[str]) -> str | None:
    """Whisper `initial_prompt` carrying the vocabulary after any base prompt."""
    if not terms:
        return base
    vocab = ", ".join(terms)
    return f"{base} {vocab}" if base else vocab


def low_confidence_indices(words: Sequence[object], threshold: float = LOW_CONFIDENCE) -> list[int]:
    """Positions of words whose ASR probability is known and below `threshold`."""
    return [i for i, w in enumerate(words) if getattr(w, "probability", None) is not None and w.probability < threshold]
