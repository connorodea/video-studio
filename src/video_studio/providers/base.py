"""Provider interfaces. Every external capability sits behind one of these."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from video_studio.timeline import Provenance


@dataclass(frozen=True)
class Script:
    title: str
    sentences: list[str]
    search_terms: list[str] = field(default_factory=list)
    # User-script markup (script_text.py). None: every sentence is its own scene with no extra pause.
    scenes: list[int] | None = None  # scene index per sentence, 0-based and non-decreasing
    pauses_ms: list[int] | None = None  # extra silence after each sentence
    lead_ms: int = 0  # silence before the first sentence
    notes: list[str] | None = None  # visual note per scene ("" = none)

    def scene_of(self) -> list[int]:
        return self.scenes if self.scenes is not None else list(range(len(self.sentences)))

    def pauses(self) -> list[int]:
        return self.pauses_ms if self.pauses_ms is not None else [0] * len(self.sentences)


# Script styles a draft can ask for (POST /v1/drafts), each with the direction given to an LLM writer.
SCRIPT_STYLES = {
    "listicle": "a numbered list: announce how many points there are, then give each one in turn",
    "story": "a short story with a character, a problem and a turning point",
    "how-to": "practical steps in order, each one an instruction the viewer can follow",
    "news": "a news report: lead with what happened, then why it matters",
    "motivational": "a direct, encouraging talk that ends with one thing the viewer can do today",
}


class ScriptProvider(Protocol):
    name: str

    def generate(self, topic: str, style: str | None = None, headings: tuple[str, ...] = ()) -> Script: ...


def heading_groups(count: int, headings: tuple[str, ...]) -> list[tuple[int, int]]:
    """Contiguous [start, end) slices partitioning `count` parts across `headings`.

    Refuses with one plain user-facing sentence when `count < len(headings)`. When `count > len(headings)`,
    keeps the first heading on index 0 and the last heading (e.g. Call to action) on index `count - 1`,
    spreading any extra middle parts evenly across the middle headings in order.
    """
    h = len(headings)
    if h == 0:
        return []
    if count < h:
        word = "sentence" if count == 1 else "sentences"
        raise ProviderError(
            f"This video style needs at least {h} sentences for its {h} parts ({', '.join(headings)}) "
            f"and only got {count} {word}, so add more sentences or pick another style.",
            retryable=False,
        )
    if h == 1:
        return [(0, count)]
    if h == 2:
        return [(0, count - 1), (count - 1, count)]
    mid_n, mid_h = count - 2, h - 2
    groups: list[tuple[int, int]] = [(0, 1)]
    cursor = 1
    for k in range(mid_h):
        size = mid_n // mid_h + (1 if k < mid_n % mid_h else 0)
        groups.append((cursor, cursor + size))
        cursor += size
    groups.append((count - 1, count))
    return groups


def fit_script_headings(script: Script, headings: tuple[str, ...]) -> Script:
    """Ensure `script` has one scene per heading in `headings`, or refuse if it has too few sentences."""
    if not headings:
        return script
    n = len(script.sentences)
    if n < len(headings):
        heading_groups(n, headings)
    old_scenes = script.scene_of()
    starts = [i for i, k in enumerate(old_scenes) if i == 0 or k != old_scenes[i - 1]]
    if len(starts) == len(headings):
        return script
    groups = heading_groups(n, headings)
    scenes = [g for g, (a, b) in enumerate(groups) for _ in range(a, b)]
    notes = None
    if script.notes is not None:
        per_sentence = [script.notes[old_scenes[i]] if old_scenes[i] < len(script.notes) else "" for i in range(n)]
        notes = ["; ".join(dict.fromkeys(note for note in per_sentence[a:b] if note)) for a, b in groups]
    return replace(script, scenes=scenes, notes=notes)


@dataclass(frozen=True)
class MediaResult:
    path: Path
    kind: str  # "image" | "video"
    provenance: Provenance


class MediaProvider(Protocol):
    name: str

    def fetch(self, query: str, index: int, out_dir: Path, width: int, height: int) -> MediaResult: ...


class TTSProvider(Protocol):
    name: str

    def synthesize(self, text: str, out_path: Path) -> Path:
        """Write a mono 16-bit PCM WAV for `text` to `out_path` and return it."""
        ...


class ProviderError(RuntimeError):
    """A provider failed. `retryable` tells the job runner whether to retry."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable
