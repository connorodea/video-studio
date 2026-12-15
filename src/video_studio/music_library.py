"""Local copyright-free background music library (`VS_MUSIC_LIBRARY_DIR`).

Owner policy (2026-12-14):
  - Background music is required for every Agentic Director video.
  - Never call ElevenLabs or paid music generators in the default path.
  - Pre-download copyright-free tracks (YouTube Audio Library, CC0, CC-BY-4.0, Pixabay,
    or other verified royalty-free sources) ahead of time with `yt-dlp` or `curl`,
    normalize to 48 kHz stereo, measure loudness/BPM/duration, and index locally under
    `VS_MUSIC_LIBRARY_DIR` so renders perform zero per-video music network fetches.
  - Refuse any track missing a license id or source URL, missing required CC-BY-4.0
    attribution, missing a license URL for `other-royalty-free`, or carrying
    Non-Commercial (NC) / No-Derivatives (ND) restrictions.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import numpy as np

from video_studio import audio_polish, proc
from video_studio.config import Settings

LicenseId = Literal[
    "youtube-audio-library",
    "cc0",
    "cc-by-4.0",
    "pixabay",
    "other-royalty-free",
]

ALLOWED_LICENSE_IDS: tuple[str, ...] = (
    "youtube-audio-library",
    "cc0",
    "cc-by-4.0",
    "pixabay",
    "other-royalty-free",
)

LICENSE_DEFAULTS: dict[str, dict[str, Any]] = {
    "youtube-audio-library": {
        "display_name": "YouTube Audio Library",
        "license_url": "https://www.youtube.com/audiolibrary",
        "license_text": "YouTube Audio Library license (monetizable commercial use permitted).",
        "attribution_required": False,
        "content_id_risk": "low - YouTube Audio Library cleared for YouTube monetization",
    },
    "cc0": {
        "display_name": "CC0 1.0 Universal (Public Domain)",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "license_text": "CC0 1.0 Universal Public Domain Dedication (commercial & derivative use permitted).",
        "attribution_required": False,
        "content_id_risk": "low - CC0 1.0 public domain dedication",
    },
    "cc-by-4.0": {
        "display_name": "Creative Commons Attribution 4.0 International (CC-BY-4.0)",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "license_text": "CC-BY-4.0 (commercial & derivative use permitted with required attribution).",
        "attribution_required": True,
        "content_id_risk": "low-medium - CC-BY-4.0 requires attribution in description and SOURCES.md",
    },
    "pixabay": {
        "display_name": "Pixabay Content License",
        "license_url": "https://pixabay.com/service/license-summary/",
        "license_text": "Pixabay Content License (royalty-free commercial use permitted).",
        "attribution_required": False,
        "content_id_risk": "medium - Pixabay royalty-free (keep Pixabay license certificate for Content ID disputes)",
    },
    "other-royalty-free": {
        "display_name": "Verified Royalty-Free Commercial License",
        "license_url": "",
        "license_text": "Third-party royalty-free commercial license (see license_url).",
        "attribution_required": False,
        "content_id_risk": "verify - confirm Content ID clearance at license_url",
    },
}

DIRECT_AUDIO_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".webm"})
INDEX_FILENAME = "index.json"
TRACKS_SUBDIR = "tracks"
TARGET_SAMPLE_RATE = 48000
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB safety cap

# Patterns identifying non-commercial or no-derivatives restrictions that must NEVER ship.
_FORBIDDEN_LICENSE_RE = re.compile(
    r"(?i)(?:"
    r"\bno[\s_-]?derivatives?\b|"
    r"\bnoderivs?\b|"
    r"\bnon[\s_-]?commercial\b|"
    r"\bcc[\s_-]?by[\s_-]?nc(?:[\s_-]?(?:sa|nd))?\b|"
    r"\bcc[\s_-]?by[\s_-]?nd\b|"
    r"\bby[\s_-]?nc\b|"
    r"\bby[\s_-]?nd\b|"
    r"\bnc[\s_-]?(?:sa|nd)\b|"
    r"\ball[\s_-]+rights[\s_-]+reserved\b"
    r")"
)

_MOOD_FAMILIES: dict[str, tuple[str, ...]] = {
    "investigative": ("curious", "investigative", "analytical", "documentary", "mystery", "journalism", "explainer"),
    "tension": ("tension", "dramatic", "dark", "suspense", "intense", "urgent", "noir", "serious"),
    "warm": ("warm", "resolving", "calm", "hopeful", "ambient", "reflective", "uplifting", "gentle", "peaceful"),
    "energetic": ("energetic", "upbeat", "fast", "driving", "momentum", "tech", "modern", "electronic"),
    "historical": ("historical", "archival", "classical", "orchestral", "cinematic", "editorial", "acoustic"),
}

_MOOD_TARGET_BPM: dict[str, float] = {
    "calm": 82.0,
    "ambient": 80.0,
    "warm": 88.0,
    "resolving": 90.0,
    "reflective": 84.0,
    "gentle": 82.0,
    "curious": 104.0,
    "investigative": 106.0,
    "analytical": 108.0,
    "documentary": 104.0,
    "explainer": 108.0,
    "mystery": 100.0,
    "historical": 96.0,
    "archival": 96.0,
    "cinematic": 102.0,
    "tension": 118.0,
    "dramatic": 116.0,
    "suspense": 116.0,
    "dark": 112.0,
    "urgent": 128.0,
    "upbeat": 124.0,
    "energetic": 130.0,
    "driving": 126.0,
    "fast": 134.0,
}


class MusicLibraryError(RuntimeError):
    """Base error for music library operations."""


class MusicLibraryValidationError(MusicLibraryError, ValueError):
    """Raised when a track fails URL, license, attribution, or non-commercial/no-derivatives checks."""


class MusicLibraryNotFoundError(MusicLibraryError, LookupError):
    """Raised when a requested track id is not present in the library index."""


class MusicLibraryEmptyError(MusicLibraryError):
    """Raised at plan time when Director requires library music but no valid tracks exist."""


@dataclass
class MusicLibraryTrack:
    id: str
    source_url: str
    title: str
    channel: str
    license_id: str
    license_text: str
    license_url: str
    attribution: str
    attribution_required: bool
    mood: list[str] = field(default_factory=list)
    bpm: float = 100.0
    duration_s: float = 0.0
    loudness_lufs: float | None = None
    true_peak_dbtp: float | None = None
    sample_rate: int = TARGET_SAMPLE_RATE
    channels: int = 2
    audio_file: str = ""
    sha256: str = ""
    size_bytes: int = 0
    content_id_risk: str = ""
    downloader: str = "yt-dlp"
    added_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MusicLibraryTrack:
        return cls(
            id=str(data.get("id", "")),
            source_url=str(data.get("source_url", "")),
            title=str(data.get("title", "")),
            channel=str(data.get("channel", "")),
            license_id=str(data.get("license_id", "")),
            license_text=str(data.get("license_text", "")),
            license_url=str(data.get("license_url", "")),
            attribution=str(data.get("attribution", "")),
            attribution_required=bool(data.get("attribution_required", False)),
            mood=parse_mood_tags(data.get("mood")),
            bpm=float(data.get("bpm") or 100.0),
            duration_s=float(data.get("duration_s") or 0.0),
            loudness_lufs=(None if data.get("loudness_lufs") is None else float(data["loudness_lufs"])),
            true_peak_dbtp=(None if data.get("true_peak_dbtp") is None else float(data["true_peak_dbtp"])),
            sample_rate=int(data.get("sample_rate") or TARGET_SAMPLE_RATE),
            channels=int(data.get("channels") or 2),
            audio_file=str(data.get("audio_file", "")),
            sha256=str(data.get("sha256", "")),
            size_bytes=int(data.get("size_bytes") or 0),
            content_id_risk=str(data.get("content_id_risk", "")),
            downloader=str(data.get("downloader", "yt-dlp")),
            added_at=str(data.get("added_at") or ""),
        )


def resolve_library_dir(settings: Settings | None = None, explicit: Path | str | None = None) -> Path:
    """Resolve `VS_MUSIC_LIBRARY_DIR` from explicit arg, Settings, env var, or `<data_dir>/music_library`."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    if settings is not None and settings.music_library_dir is not None:
        return Path(settings.music_library_dir).expanduser().resolve()
    env_dir = os.environ.get("VS_MUSIC_LIBRARY_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if settings is not None:
        return (Path(settings.data_dir) / "music_library").resolve()
    return (Path("data") / "music_library").resolve()


def parse_mood_tags(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Normalize mood tags from a comma/space-separated string or iterable."""
    if raw is None:
        return []
    tokens: list[str] = []
    items = [raw] if isinstance(raw, str) else list(raw)
    for item in items:
        for part in re.split(r"[,;]+", str(item)):
            cleaned = re.sub(r"[^a-z0-9_-]+", " ", part.strip().lower()).strip()
            if not cleaned:
                continue
            for sub in cleaned.split():
                if sub and sub not in tokens:
                    tokens.append(sub)
    return tokens


def _check_forbidden_terms(value: str | None, field_name: str) -> None:
    if not value:
        return
    match = _FORBIDDEN_LICENSE_RE.search(value)
    if match:
        raise MusicLibraryValidationError(
            f"{field_name} contains forbidden non-commercial or no-derivatives restriction ({match.group(0)!r}); "
            "tracks marked non-commercial (NC) or no-derivatives (ND) must never be shipped."
        )


def validate_source_url(source_url: str | None) -> str:
    """Validate that source_url is a non-empty http(s) URL safe to pass to CLI downloaders."""
    url = (source_url or "").strip()
    if not url:
        raise MusicLibraryValidationError("source URL is required")
    if url.startswith("-"):
        raise MusicLibraryValidationError("source URL must not start with '-'")
    if any(ch in url for ch in ("\n", "\r", "\x00")):
        raise MusicLibraryValidationError("source URL contains invalid control characters")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise MusicLibraryValidationError(f"source URL must be an http(s) URL with a valid host (got {url!r})")
    return url


def validate_license(
    license_id: str | None,
    *,
    attribution: str = "",
    license_url: str = "",
    license_text: str = "",
) -> dict[str, Any]:
    """Validate license_id, attribution requirements, and reject non-commercial / no-derivatives terms."""
    raw_id = (license_id or "").strip().lower()
    if not raw_id:
        raise MusicLibraryValidationError(f"license id is required; allowed: {', '.join(ALLOWED_LICENSE_IDS)}")
    _check_forbidden_terms(raw_id, "license")
    _check_forbidden_terms(license_text, "license_text")
    _check_forbidden_terms(license_url, "license_url")
    _check_forbidden_terms(attribution, "attribution")

    if raw_id not in ALLOWED_LICENSE_IDS:
        raise MusicLibraryValidationError(
            f"unsupported license id {raw_id!r}; allowed: {', '.join(ALLOWED_LICENSE_IDS)}"
        )

    defaults = LICENSE_DEFAULTS[raw_id]
    attr_clean = (attribution or "").strip()
    url_clean = (license_url or "").strip() or str(defaults["license_url"])
    text_clean = (license_text or "").strip() or str(defaults["license_text"])

    if raw_id == "cc-by-4.0" and not attr_clean:
        raise MusicLibraryValidationError(
            "license 'cc-by-4.0' requires a non-empty --attribution string "
            "(e.g. 'Track Title by Artist — CC-BY-4.0, https://...')"
        )
    if raw_id == "other-royalty-free":
        if not url_clean:
            raise MusicLibraryValidationError(
                "license 'other-royalty-free' requires --license-url pointing to the license terms"
            )
        parsed = urlsplit(url_clean)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise MusicLibraryValidationError(
                f"license_url for 'other-royalty-free' must be a valid http(s) URL (got {url_clean!r})"
            )

    return {
        "license_id": raw_id,
        "license_text": text_clean,
        "license_url": url_clean,
        "attribution": attr_clean,
        "attribution_required": bool(defaults["attribution_required"]),
        "default_content_id_risk": str(defaults["content_id_risk"]),
    }


def is_direct_audio_url(url: str) -> bool:
    """Return True if URL path directly references an audio file suitable for `curl`."""
    path = urlsplit(url).path.lower()
    return any(path.endswith(ext) for ext in DIRECT_AUDIO_EXTENSIONS)


def _slugify(text: str, *, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:max_len] or "track").strip("-")


def _track_id_for(source_url: str, title: str) -> str:
    digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:10]
    return f"{_slugify(title, max_len=36)}-{digest}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_index_raw(library_dir: Path) -> dict[str, Any]:
    index_path = library_dir / INDEX_FILENAME
    if not index_path.is_file():
        return {"version": 1, "tracks": []}
    try:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MusicLibraryError(f"Failed to read music library index at {index_path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("tracks"), list):
        raise MusicLibraryError(f"Invalid music library index format at {index_path}")
    return raw


def _save_index(library_dir: Path, tracks: list[MusicLibraryTrack]) -> Path:
    index_path = library_dir / INDEX_FILENAME
    payload = {
        "version": 1,
        "updated_at": datetime.now(UTC).isoformat(),
        "tracks": [t.to_dict() for t in tracks],
    }
    _atomic_write_json(index_path, payload)
    return index_path


def _download_with_curl(url: str, work_dir: Path, *, timeout_s: float = 180.0) -> tuple[Path, dict[str, Any]]:
    ext = Path(urlsplit(url).path).suffix.lower() or ".mp3"
    if ext not in DIRECT_AUDIO_EXTENSIONS:
        ext = ".mp3"
    dest = work_dir / f"source{ext}"
    cmd = [
        "curl",
        "-fsSL",
        "--max-filesize",
        str(MAX_DOWNLOAD_BYTES),
        "-o",
        str(dest),
        "--",
        url,
    ]
    res = proc.run_bounded(cmd, timeout=timeout_s, cpu_limit=False, text=True)
    if res.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        raise MusicLibraryError(f"curl download failed for {url}: {str(res.stderr or '')[-300:]}")
    stem = Path(urlsplit(url).path).stem or "Direct Audio Track"
    return dest, {"title": stem.replace("-", " ").replace("_", " ").strip(), "channel": urlsplit(url).netloc}


def _download_with_yt_dlp(url: str, work_dir: Path, *, timeout_s: float = 300.0) -> tuple[Path, dict[str, Any]]:
    out_tmpl = str(work_dir / "source.%(ext)s")
    cmd = [
        "uv",
        "tool",
        "run",
        "--from",
        "yt-dlp[default]",
        "yt-dlp",
        "--remote-components",
        "ejs:github",
        "--no-playlist",
        "--write-info-json",
        "-x",
        "--audio-format",
        "m4a",
        "-o",
        out_tmpl,
        "--",
        url,
    ]
    res = proc.run_bounded(cmd, timeout=timeout_s, cpu_limit=False, text=True)
    if res.returncode != 0:
        raise MusicLibraryError(f"yt-dlp download failed for {url}: {str(res.stderr or '')[-400:]}")

    meta: dict[str, Any] = {}
    info_files = sorted(work_dir.glob("*.info.json"))
    if info_files:
        try:
            info = json.loads(info_files[0].read_text(encoding="utf-8"))
            if isinstance(info, dict):
                meta = {
                    "title": str(info.get("title") or "").strip(),
                    "channel": str(info.get("channel") or info.get("uploader") or "").strip(),
                    "upstream_license": str(info.get("license") or "").strip(),
                }
        except (OSError, json.JSONDecodeError):
            meta = {}

    audio_candidates = [
        p
        for p in sorted(work_dir.iterdir())
        if p.is_file() and not p.name.endswith(".json") and p.suffix.lower() in DIRECT_AUDIO_EXTENSIONS
    ]
    if not audio_candidates:
        raise MusicLibraryError(f"yt-dlp completed but produced no audio file for {url}")
    return audio_candidates[0], meta


def _probe_audio_stream(audio_path: Path, *, timeout_s: float = 60.0) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(audio_path),
    ]
    res = proc.run_bounded(cmd, timeout=timeout_s, cpu_limit=True, text=True)
    if res.returncode != 0:
        raise MusicLibraryError(f"ffprobe failed on {audio_path.name}: {str(res.stderr or '')[-300:]}")
    try:
        raw = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise MusicLibraryError(f"ffprobe returned invalid JSON for {audio_path.name}") from exc
    streams = raw.get("streams") or []
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if astream is None:
        raise MusicLibraryError(f"No audio stream found in {audio_path.name}")
    fmt = raw.get("format") or {}
    dur = float(fmt.get("duration") or astream.get("duration") or 0.0)
    if not math.isfinite(dur) or dur <= 0:
        raise MusicLibraryError(f"Invalid audio duration ({dur}) in {audio_path.name}")
    return {
        "duration_s": round(dur, 3),
        "sample_rate": int(astream.get("sample_rate") or 0),
        "channels": int(astream.get("channels") or 0),
        "codec": str(astream.get("codec_name") or ""),
    }


def normalize_to_48k(src_path: Path, dst_path: Path, *, timeout_s: float = 180.0) -> Path:
    """Transcode and normalize any audio file to 48 kHz stereo AAC `.m4a` atomically."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(
        prefix=f".{dst_path.stem}.", suffix=dst_path.suffix or ".m4a", dir=str(dst_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_raw)
    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(src_path),
            "-vn",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-ac",
            "2",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(tmp_path),
        ]
        res = proc.run_bounded(cmd, timeout=timeout_s, cpu_limit=True, text=True)
        if res.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise MusicLibraryError(f"ffmpeg 48 kHz normalization failed: {str(res.stderr or '')[-300:]}")
        os.replace(tmp_path, dst_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return dst_path


def estimate_bpm(audio_path: Path, *, timeout_s: float = 60.0) -> float:
    """Estimate tempo in BPM (60..180) from a decoded mono energy-onset envelope using NumPy."""
    sr = 22050
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-t",
        "60",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "s16le",
        "pipe:1",
    ]
    res = proc.run_bounded(
        cmd,
        timeout=timeout_s,
        cpu_limit=True,
        text=False,
        max_stdout_bytes=8 * 1024 * 1024,
        on_overflow="truncate",
    )
    if res.returncode != 0 or not res.stdout:
        return 100.0
    raw = bytes(res.stdout)
    usable = (len(raw) // 2) * 2
    if usable < sr * 2:  # < 1 second
        return 100.0
    samples = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32) / 32768.0
    hop = 512
    n_frames = len(samples) // hop
    if n_frames < 16:
        return 100.0
    frames = samples[: n_frames * hop].reshape(n_frames, hop)
    energy = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    onset = np.maximum(0.0, np.diff(energy))
    if float(np.max(onset)) < 1e-4:
        return 100.0
    onset = onset - float(np.mean(onset))
    corr = np.correlate(onset, onset, mode="full")[len(onset) - 1 :]
    frame_rate = sr / float(hop)
    min_lag = max(1, int(round(frame_rate * 60.0 / 180.0)))
    max_lag = min(len(corr) - 1, int(round(frame_rate * 60.0 / 60.0)))
    if max_lag <= min_lag:
        return 100.0
    window = corr[min_lag : max_lag + 1]
    if float(np.max(window)) <= 0:
        return 100.0
    best_lag = int(np.argmax(window)) + min_lag
    bpm = 60.0 * frame_rate / float(best_lag)
    return round(max(60.0, min(180.0, bpm)), 1)


def add_track(
    library_dir: Path,
    source_url: str,
    *,
    license_id: str | None,
    attribution: str = "",
    mood: str | list[str] | tuple[str, ...] | None = None,
    title: str | None = None,
    channel: str | None = None,
    license_url: str = "",
    license_text: str = "",
    content_id_risk: str = "",
    bpm: float | None = None,
    timeout_s: float = 300.0,
) -> MusicLibraryTrack:
    """Download, validate, normalize to 48 kHz, measure loudness/BPM/duration, and index a library track."""
    clean_url = validate_source_url(source_url)
    lic = validate_license(
        license_id,
        attribution=attribution,
        license_url=license_url,
        license_text=license_text,
    )
    mood_tags = parse_mood_tags(mood)

    library_dir = Path(library_dir).expanduser().resolve()
    tracks_dir = library_dir / TRACKS_SUBDIR
    tracks_dir.mkdir(parents=True, exist_ok=True)

    direct = is_direct_audio_url(clean_url)
    downloader = "curl" if direct else "yt-dlp"

    with tempfile.TemporaryDirectory(prefix=".music-dl-", dir=str(library_dir)) as tmp_dir_raw:
        tmp_dir = Path(tmp_dir_raw)
        if direct:
            raw_audio, dl_meta = _download_with_curl(clean_url, tmp_dir, timeout_s=min(timeout_s, 180.0))
        else:
            raw_audio, dl_meta = _download_with_yt_dlp(clean_url, tmp_dir, timeout_s=timeout_s)

        # Reject if upstream yt-dlp metadata itself declares NC/ND restrictions.
        _check_forbidden_terms(dl_meta.get("upstream_license"), "upstream track license")

        resolved_title = (title or "").strip() or dl_meta.get("title") or "Untitled Track"
        resolved_channel = (channel or "").strip() or dl_meta.get("channel") or ""
        track_id = _track_id_for(clean_url, resolved_title)
        rel_audio = f"{TRACKS_SUBDIR}/{track_id}.m4a"
        dst_audio = library_dir / rel_audio

        normalize_to_48k(raw_audio, dst_audio, timeout_s=min(timeout_s, 180.0))

    probe = _probe_audio_stream(dst_audio)
    try:
        measured = audio_polish.measure_loudness(dst_audio, timeout_s=60)
        loudness_lufs = None if measured.is_silent else round(measured.input_i, 2)
        true_peak_dbtp = None if measured.is_silent else round(measured.input_tp, 2)
    except audio_polish.AudioPolishError:
        loudness_lufs, true_peak_dbtp = None, None

    if bpm is not None:
        if not (30.0 <= float(bpm) <= 240.0):
            raise MusicLibraryValidationError(f"bpm must be between 30 and 240 (got {bpm})")
        resolved_bpm = round(float(bpm), 1)
    else:
        resolved_bpm = estimate_bpm(dst_audio)

    record = MusicLibraryTrack(
        id=track_id,
        source_url=clean_url,
        title=resolved_title,
        channel=resolved_channel,
        license_id=lic["license_id"],
        license_text=lic["license_text"],
        license_url=lic["license_url"],
        attribution=lic["attribution"],
        attribution_required=lic["attribution_required"],
        mood=mood_tags or ["documentary"],
        bpm=resolved_bpm,
        duration_s=probe["duration_s"],
        loudness_lufs=loudness_lufs,
        true_peak_dbtp=true_peak_dbtp,
        sample_rate=probe["sample_rate"],
        channels=probe["channels"],
        audio_file=rel_audio,
        sha256=_sha256_file(dst_audio),
        size_bytes=dst_audio.stat().st_size,
        content_id_risk=(content_id_risk or "").strip() or lic["default_content_id_risk"],
        downloader=downloader,
    )

    # Write per-track sidecar JSON + update canonical index atomically.
    _atomic_write_json(tracks_dir / f"{track_id}.json", record.to_dict())
    existing = list_tracks(library_dir)
    updated = [t for t in existing if t.id != record.id and t.source_url != record.source_url]
    updated.append(record)
    _save_index(library_dir, updated)
    return record


def list_tracks(
    library_dir: Path,
    *,
    mood: str | None = None,
    license_id: str | None = None,
    q: str | None = None,
) -> list[MusicLibraryTrack]:
    """List indexed tracks from `VS_MUSIC_LIBRARY_DIR`, optionally filtered by mood, license, or substring."""
    raw = _load_index_raw(Path(library_dir).expanduser().resolve())
    tracks = [MusicLibraryTrack.from_dict(item) for item in raw.get("tracks", []) if isinstance(item, dict)]
    if mood:
        wanted_moods = set(parse_mood_tags(mood))
        tracks = [t for t in tracks if wanted_moods & set(t.mood)]
    if license_id:
        want_lic = license_id.strip().lower()
        tracks = [t for t in tracks if t.license_id.lower() == want_lic]
    if q:
        needle = q.strip().lower()
        tracks = [
            t
            for t in tracks
            if needle in t.title.lower()
            or needle in t.channel.lower()
            or needle in t.id.lower()
            or needle in t.attribution.lower()
            or any(needle in m for m in t.mood)
        ]
    return tracks


def remove_from_index(
    library_dir: Path,
    track_id: str,
    *,
    delete_audio: bool = False,
) -> dict[str, Any]:
    """Remove a track record from `index.json` (and optionally delete its stored audio/sidecar files)."""
    lib_dir = Path(library_dir).expanduser().resolve()
    tracks = list_tracks(lib_dir)
    target = next((t for t in tracks if t.id == track_id), None)
    if target is None:
        raise MusicLibraryNotFoundError(f"Music library track {track_id!r} not found in index")
    remaining = [t for t in tracks if t.id != track_id]
    _save_index(lib_dir, remaining)
    audio_deleted = False
    if delete_audio:
        audio_path = (lib_dir / target.audio_file).resolve()
        if str(audio_path).startswith(str(lib_dir)) and audio_path.is_file():
            audio_path.unlink(missing_ok=True)
            audio_deleted = True
        sidecar = lib_dir / TRACKS_SUBDIR / f"{target.id}.json"
        sidecar.unlink(missing_ok=True)
    return {
        "removed": True,
        "track_id": target.id,
        "title": target.title,
        "audio_deleted": audio_deleted,
        "remaining_tracks": len(remaining),
    }


def verify_library(
    library_dir: Path,
    *,
    track_id: str | None = None,
) -> dict[str, Any]:
    """Verify indexed tracks: file presence, SHA-256 integrity, 48 kHz stream, license & attribution compliance."""
    lib_dir = Path(library_dir).expanduser().resolve()
    tracks = list_tracks(lib_dir)
    if track_id is not None:
        tracks = [t for t in tracks if t.id == track_id]
        if not tracks:
            raise MusicLibraryNotFoundError(f"Music library track {track_id!r} not found in index")

    results: list[dict[str, Any]] = []
    valid_count = 0
    for track in tracks:
        problems: list[str] = []
        try:
            validate_source_url(track.source_url)
        except MusicLibraryValidationError as exc:
            problems.append(f"source_url: {exc}")
        try:
            validate_license(
                track.license_id,
                attribution=track.attribution,
                license_url=track.license_url,
                license_text=track.license_text,
            )
        except MusicLibraryValidationError as exc:
            problems.append(f"license: {exc}")

        audio_path = (lib_dir / track.audio_file).resolve() if track.audio_file else None
        if audio_path is None or not str(audio_path).startswith(str(lib_dir)) or not audio_path.is_file():
            problems.append(f"audio file missing: {track.audio_file}")
        else:
            if track.sha256:
                actual_sha = _sha256_file(audio_path)
                if actual_sha != track.sha256:
                    problems.append(f"sha256 mismatch (expected {track.sha256[:12]}, got {actual_sha[:12]})")
            try:
                probe = _probe_audio_stream(audio_path)
                if probe["sample_rate"] != TARGET_SAMPLE_RATE:
                    problems.append(f"expected {TARGET_SAMPLE_RATE} Hz sample_rate, got {probe['sample_rate']} Hz")
                if probe["duration_s"] <= 0:
                    problems.append("audio duration is zero")
            except MusicLibraryError as exc:
                problems.append(f"probe: {exc}")

        ok = len(problems) == 0
        if ok:
            valid_count += 1
        results.append(
            {
                "id": track.id,
                "title": track.title,
                "license_id": track.license_id,
                "audio_file": track.audio_file,
                "ok": ok,
                "problems": problems,
            }
        )

    return {
        "ok": valid_count == len(tracks) and len(tracks) > 0,
        "library_dir": str(lib_dir),
        "total_tracks": len(tracks),
        "valid_tracks": valid_count,
        "invalid_tracks": len(tracks) - valid_count,
        "tracks": results,
    }


def _mood_families_for(tags: list[str]) -> set[str]:
    fams: set[str] = set()
    tag_set = set(tags)
    for fam, members in _MOOD_FAMILIES.items():
        if tag_set & set(members):
            fams.add(fam)
    return fams


def _target_bpm_for_mood(mood_tags: list[str]) -> float:
    bpms = [_MOOD_TARGET_BPM[t] for t in mood_tags if t in _MOOD_TARGET_BPM]
    return sum(bpms) / len(bpms) if bpms else 104.0


def load_valid_tracks(library_dir: Path) -> list[tuple[MusicLibraryTrack, Path]]:
    """Load all playable, license-compliant tracks from `library_dir`."""
    lib_dir = Path(library_dir).expanduser().resolve()
    valid: list[tuple[MusicLibraryTrack, Path]] = []
    for track in list_tracks(lib_dir):
        if not track.audio_file:
            continue
        audio_path = (lib_dir / track.audio_file).resolve()
        if not str(audio_path).startswith(str(lib_dir)) or not audio_path.is_file():
            continue
        try:
            validate_source_url(track.source_url)
            validate_license(
                track.license_id,
                attribution=track.attribution,
                license_url=track.license_url,
                license_text=track.license_text,
            )
        except MusicLibraryValidationError:
            continue
        valid.append((track, audio_path))
    return valid


def select_track_for_act(
    candidates: list[tuple[MusicLibraryTrack, Path]],
    *,
    act_index: int,
    mood: str,
    duration_s: float,
    used_track_ids: list[str] | set[str] | None = None,
) -> tuple[MusicLibraryTrack, Path]:
    """Select the best matching library track for an act by mood, BPM, and duration without repeating tracks."""
    if not candidates:
        raise MusicLibraryEmptyError(
            "Music library is empty; add copyright-free tracks with "
            '`video-studio music library add <url> --license <id> --attribution "..." --mood <tags>`.'
        )
    del act_index
    used = list(used_track_ids or [])
    used_set = set(used)
    unused_available = any(t.id not in used_set for t, _ in candidates)

    act_tags = parse_mood_tags(mood)
    act_tag_set = set(act_tags)
    act_families = _mood_families_for(act_tags)
    target_bpm = _target_bpm_for_mood(act_tags)
    want_dur = max(1.0, float(duration_s))

    def _score(item: tuple[MusicLibraryTrack, Path]) -> tuple[float, str]:
        track, _ = item
        score = 0.0
        # 1. Strongly avoid repeating tracks within a video unless library is smaller than act count.
        if unused_available and track.id not in used_set:
            score += 100.0
        elif not unused_available and used:
            # Prefer least-recently used track if we must cycle.
            try:
                recency = len(used) - 1 - used[::-1].index(track.id)
                score -= recency * 5.0
            except ValueError:
                score += 10.0

        # 2. Mood tag overlap + mood family overlap.
        track_tag_set = set(track.mood)
        exact_overlap = len(act_tag_set & track_tag_set)
        family_overlap = len(act_families & _mood_families_for(track.mood))
        score += exact_overlap * 25.0 + family_overlap * 12.0

        # 3. BPM proximity (up to +15 points).
        bpm_diff = abs(float(track.bpm or 100.0) - target_bpm)
        score += max(0.0, 15.0 - bpm_diff * 0.35)

        # 4. Duration fit: prefer tracks that cover the act without excessive looping.
        tdur = max(0.1, float(track.duration_s or 0.0))
        if tdur >= want_dur:
            score += 8.0
        else:
            ratio = min(1.0, tdur / want_dur)
            score += ratio * 6.0

        # Negative track.id for deterministic ascending tie-break when maximizing.
        return (score, "")

    best_score = max(_score(item)[0] for item in candidates)
    tied = [item for item in candidates if abs(_score(item)[0] - best_score) < 1e-6]
    tied.sort(key=lambda item: item[0].id)
    return tied[0]


def format_attribution_line(bed: dict[str, Any]) -> str | None:
    """Format the required or provided attribution line for a music bed entry."""
    attribution = str(bed.get("attribution") or "").strip()
    license_id = str(bed.get("license_id") or "").strip().lower()
    attribution_required = bool(bed.get("attribution_required")) or license_id == "cc-by-4.0"
    title = str(bed.get("title") or bed.get("track_id") or "").strip()
    channel = str(bed.get("channel") or "").strip()
    source_url = str(bed.get("source_url") or "").strip()

    if attribution:
        return attribution
    if attribution_required and title:
        parts = [title]
        if channel:
            parts.append(f"by {channel}")
        parts.append(f"({license_id.upper()})")
        if source_url:
            parts.append(source_url)
        return " ".join(parts)
    return None
