"""Post-render finisher (DEC-0001): finish with DaVinci Resolve when reachable, FFmpeg otherwise.

Every finished video records its finisher provenance in ``<job_dir>/finisher.json`` and returns
``{"finisher": ..., "finisher_reason": ...}``. When DaVinci Resolve is unavailable or fails at
runtime, the pipeline falls back cleanly to the FFmpeg-rendered MP4 without failing the video.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

__all__ = [
    "FINISHER_FFMPEG",
    "FINISHER_OFF",
    "FINISHER_RESOLVE",
    "finish_render",
    "resolve_reachable",
]

FINISHER_RESOLVE = "resolve"
FINISHER_FFMPEG = "ffmpeg"
FINISHER_OFF = "off"

_VALID_MODES = frozenset({"auto", FINISHER_RESOLVE, FINISHER_FFMPEG, FINISHER_OFF})
_MACOS_RESOLVE_PYTHON = Path("/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Applications/ResolvePython")
_MACOS_SCRIPT_LIB = Path("/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so")
_STANDARD_MODULE_DIRS: tuple[Path, ...] = (
    Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"),
    Path("/opt/resolve/Developer/Scripting/Modules"),
)
_PROBE_TIMEOUT_S = 2.0
_CHILD_ENV_KEYS = ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")

_PROBE_SCRIPT = """
import json
import sys

sys.path.insert(0, sys.argv[1])
try:
    import DaVinciResolveScript as bridge
    app = bridge.scriptapp("Resolve")
except Exception as exc:
    print(json.dumps({"reachable": False, "reason": f"DaVinciResolveScript failed: {exc}"}))
    raise SystemExit(0)

if app is None:
    print(json.dumps({"reachable": False, "reason": "DaVinci Resolve is not running"}))
else:
    print(json.dumps({"reachable": True, "reason": "DaVinci Resolve reachable"}))
"""


def _candidate_module_dirs() -> list[Path]:
    env_api = os.environ.get("RESOLVE_SCRIPT_API", "").strip()
    if env_api:
        root = Path(env_api)
        return [root / "Modules", root]
    return list(_STANDARD_MODULE_DIRS)


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        proc.kill()


@functools.lru_cache(maxsize=16)
def _probe_resolve_subprocess(
    interpreter: str,
    module_dir: str,
    module_mtime_ns: int,
    script_lib: str,
) -> tuple[bool, str]:
    del module_mtime_ns  # cache invalidation key when module file changes
    env = {k: os.environ[k] for k in _CHILD_ENV_KEYS if k in os.environ}
    env["RESOLVE_SCRIPT_API"] = str(Path(module_dir).parent)
    if script_lib:
        env["RESOLVE_SCRIPT_LIB"] = script_lib

    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [interpreter, "-c", _PROBE_SCRIPT, module_dir],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
        stdout, stderr = proc.communicate(timeout=_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_process_group(proc)
            proc.wait()
        return False, "DaVinci Resolve connection timed out"
    except OSError as exc:
        return False, f"Could not run Resolve probe: {exc}"
    finally:
        if proc is not None:
            _kill_process_group(proc)

    if proc.returncode != 0:
        detail = stderr.strip().splitlines()[-1] if stderr.strip() else f"exit {proc.returncode}"
        return False, f"DaVinci Resolve scripting probe failed ({detail[:200]})"
    try:
        payload = json.loads(stdout.strip().splitlines()[-1])
    except (IndexError, ValueError, TypeError):
        return False, "DaVinci Resolve scripting probe returned invalid output"
    if isinstance(payload, dict) and payload.get("reachable") is True:
        return True, "DaVinci Resolve reachable"
    reason = payload.get("reason") if isinstance(payload, dict) else None
    return False, str(reason or "DaVinci Resolve is not running")


def resolve_reachable(settings: Any = None) -> tuple[bool, str]:
    """Return ``(True, "DaVinci Resolve reachable")`` when Resolve scripting is live, else ``(False, reason)``.

    Never raises. Runs native Resolve probes in a short-timeout child process so an unresponsive
    ``fusionscript.so`` IPC socket cannot hang or taint the caller process.
    """
    del settings
    try:
        if "DaVinciResolveScript" in sys.modules:
            mod = sys.modules["DaVinciResolveScript"]
            if mod is None:
                return False, "DaVinciResolveScript import disabled"
            scriptapp = getattr(mod, "scriptapp", None)
            if not callable(scriptapp):
                return False, "DaVinciResolveScript missing scriptapp"
            instance = scriptapp("Resolve")
            if instance is not None:
                return True, "DaVinci Resolve reachable"
            return False, "DaVinci Resolve is not running"

        module_file: Path | None = None
        for directory in _candidate_module_dirs():
            candidate = directory / "DaVinciResolveScript.py"
            if candidate.is_file():
                module_file = candidate
                break
        if module_file is None:
            return False, "DaVinciResolveScript not installed"

        resolved_dir = module_file.parent.resolve()
        mtime_ns = module_file.stat().st_mtime_ns
        custom_api = bool(os.environ.get("RESOLVE_SCRIPT_API", "").strip())
        interpreter = (
            str(_MACOS_RESOLVE_PYTHON) if not custom_api and _MACOS_RESOLVE_PYTHON.is_file() else sys.executable
        )
        script_lib = os.environ.get("RESOLVE_SCRIPT_LIB", "").strip()
        if not script_lib and not custom_api and _MACOS_SCRIPT_LIB.is_file():
            script_lib = str(_MACOS_SCRIPT_LIB)
        return _probe_resolve_subprocess(interpreter, str(resolved_dir), mtime_ns, script_lib)
    except Exception as exc:
        return False, f"DaVinci Resolve check failed: {exc}"


resolve_reachable.cache_clear = _probe_resolve_subprocess.cache_clear  # type: ignore[attr-defined]


def _write_finisher_json(job_dir: Path, payload: dict[str, str]) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    target = job_dir / "finisher.json"
    fd, raw_tmp = tempfile.mkstemp(prefix=".finisher.", suffix=".json.tmp", dir=job_dir)
    tmp_path = Path(raw_tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)


def _export_timeline_fcpxml(job_dir: Path, timeline_file: Path, source_video: Path) -> Path:
    from video_studio.edit_ops import Edl, Segment
    from video_studio.studio.timeline_export import ExportCaption, ExportSource, to_fcpxml

    raw = json.loads(timeline_file.read_text(encoding="utf-8"))
    duration_ms = max(1, int(raw.get("duration_ms") or 1000))
    width = int(raw.get("width") or 1080)
    height = int(raw.get("height") or 1920)
    fps = float(raw.get("fps") or 30.0)
    captions: list[ExportCaption] = []
    for item in raw.get("items") or ():
        if isinstance(item, dict) and (item.get("type") or item.get("kind")) == "caption" and item.get("text"):
            start_ms = max(0, int(item.get("start_ms") or 0))
            end_ms = min(duration_ms, start_ms + max(1, int(item.get("duration_ms") or 1)))
            if end_ms > start_ms:
                captions.append(ExportCaption(text=str(item["text"]), start_ms=start_ms, end_ms=end_ms))

    edl = Edl(duration_ms, (Segment(0, duration_ms, 0),), ())
    source = ExportSource(
        name=source_video.name,
        path=str(source_video.resolve()),
        duration_ms=duration_ms,
        width=width,
        height=height,
        fps=fps,
        has_audio=True,
    )
    fcpxml_path = job_dir / "resolve_timeline.fcpxml"
    fcpxml_path.write_text(to_fcpxml(edl, source, captions, name=job_dir.name or "Video"), encoding="utf-8")
    return fcpxml_path


def _default_resolve_runner(
    job_dir: Path,
    timeline_file: Path,
    out_path: Path,
    ffmpeg_backup: Path | None,
) -> None:
    from video_studio.resolve_finish import DEFAULT_PRESET, PRESETS, finish_with_resolve

    preset = DEFAULT_PRESET
    fcpxml_file = timeline_file
    if timeline_file.suffix.lower() not in {".fcpxml", ".xml"}:
        if ffmpeg_backup is None or not ffmpeg_backup.is_file():
            raise FileNotFoundError(f"Cannot export FCPXML without rendered source clip at {out_path}")
        raw = json.loads(timeline_file.read_text(encoding="utf-8"))
        if int(raw.get("width") or 1080) > int(raw.get("height") or 1920) and "horizontal_1920x1080_h264" in PRESETS:
            preset = "horizontal_1920x1080_h264"
        fcpxml_file = _export_timeline_fcpxml(job_dir, timeline_file, ffmpeg_backup)

    finish_with_resolve(job_dir, fcpxml_file, out_path, preset=preset)


def finish_render(
    settings: Any,
    job_dir: Path,
    timeline_file: Path,
    out_path: Path,
    *,
    resolve_runner: Callable[[Path, Path, Path], None] | None = None,
) -> dict[str, str]:
    """Finish ``out_path`` via DaVinci Resolve when reachable, falling back to FFmpeg otherwise."""
    job_dir = Path(job_dir)
    timeline_file = Path(timeline_file)
    out_path = Path(out_path)

    raw_mode = getattr(settings, "finisher", "auto") if settings is not None else "auto"
    mode = str(raw_mode or "auto").strip().lower()
    if mode not in _VALID_MODES:
        raise ValueError(f"Unknown finisher mode {mode!r}; expected one of {sorted(_VALID_MODES)}")

    if mode == FINISHER_OFF:
        result = {"finisher": FINISHER_OFF, "finisher_reason": "disabled by VS_FINISHER=off"}
        _write_finisher_json(job_dir, result)
        return result

    ffmpeg_reason = "selected by VS_FINISHER=ffmpeg"
    if mode in ("auto", FINISHER_RESOLVE):
        if resolve_runner is not None:
            can_try_resolve = True
            reach_reason = "injected resolve_runner"
        else:
            can_try_resolve, reach_reason = resolve_reachable(settings)

        if can_try_resolve:
            backup_path: Path | None = None
            if out_path.is_file() and out_path.stat().st_size > 0:
                job_dir.mkdir(parents=True, exist_ok=True)
                fd, raw_backup = tempfile.mkstemp(
                    prefix=f".{out_path.stem}.ffmpeg.",
                    suffix=out_path.suffix or ".mp4",
                    dir=job_dir,
                )
                os.close(fd)
                backup_path = Path(raw_backup)
                os.replace(out_path, backup_path)

            try:
                if resolve_runner is not None:
                    resolve_runner(job_dir, timeline_file, out_path)
                else:
                    _default_resolve_runner(job_dir, timeline_file, out_path, backup_path)

                if out_path.is_file() and out_path.stat().st_size > 0:
                    if backup_path is not None:
                        backup_path.unlink(missing_ok=True)
                    result = {"finisher": FINISHER_RESOLVE, "finisher_reason": "DaVinci Resolve"}
                    _write_finisher_json(job_dir, result)
                    return result

                log.warning("finisher: DaVinci Resolve produced no output file at %s; falling back to FFmpeg", out_path)
                ffmpeg_reason = "DaVinci Resolve produced no output file"
            except Exception as exc:
                log.warning("finisher: DaVinci Resolve failed (%s); falling back to FFmpeg", exc)
                ffmpeg_reason = f"DaVinci Resolve failed ({exc})"

            if backup_path is not None and backup_path.is_file():
                out_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(backup_path, out_path)
            elif backup_path is not None:
                backup_path.unlink(missing_ok=True)
        else:
            if mode == FINISHER_RESOLVE:
                log.warning("finisher: DaVinci Resolve requested but unreachable (%s); using FFmpeg", reach_reason)
            ffmpeg_reason = reach_reason

    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise FileNotFoundError(f"Finished video file is missing or empty: {out_path}")

    result = {"finisher": FINISHER_FFMPEG, "finisher_reason": ffmpeg_reason}
    _write_finisher_json(job_dir, result)
    return result
