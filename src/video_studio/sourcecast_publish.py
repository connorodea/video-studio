"""Publish source shorts: render the next checked script and upload it to one YouTube channel.

`publish_next` takes accepted scripts from a queue of `source-shorts` runs (every `manifest.json` under the queue
directory), renders each with the normal pipeline, and uploads it. A ledger in the queue directory records every
script by the hash of its text, so a script is uploaded once whatever happens:

- the ledger entry is written as "uploading" before the upload starts and becomes "uploaded" after it;
- an entry left at "uploading" (the process died, or YouTube's answer was lost) is never retried here, because
  YouTube may already hold the video. It is reported so a person can check the channel.

See docs/SOURCE_SHORTS.md, "Publishing".
"""

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

LEDGER = "published.json"
SHORTS_MAX_S = 180


class PublishRefused(Exception):
    """A rendered short that must not be uploaded (wrong shape or length)."""


@dataclass(frozen=True)
class Item:
    title: str
    channel: str
    source_quote: str
    script_path: Path
    sha256: str

    @property
    def text(self) -> str:
        return self.script_path.read_text(encoding="utf-8")


def _load_ledger(queue: Path) -> dict:
    path = queue / LEDGER
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _save_ledger(queue: Path, ledger: dict) -> None:
    tmp = queue / f"{LEDGER}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(ledger, indent=2) + "\n")
    os.replace(tmp, queue / LEDGER)  # a crash mid-write cannot leave half a ledger


def queued(queue: Path, channel: str | None = None) -> list[Item]:
    """Every accepted script under `queue`, oldest run first, in the order its run wrote it."""
    items: list[Item] = []
    manifests = sorted(queue.rglob("manifest.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    for manifest in manifests:
        for entry in json.loads(manifest.read_text(encoding="utf-8")).get("shorts", []):
            if not entry.get("accepted") or not entry.get("script"):
                continue
            if channel is not None and entry["channel"] != channel:
                continue
            path = manifest.parent / entry["script"]
            if path.is_file():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                items.append(Item(entry["title"], entry["channel"], entry["source_quote"], path, digest))
    return items


def pending(queue: Path, channel: str | None = None) -> list[Item]:
    ledger = _load_ledger(queue)
    seen: set[str] = set()
    out = []
    for item in queued(queue, channel):
        if item.sha256 not in ledger and item.sha256 not in seen:  # the same script in two runs is one short
            out.append(item)
            seen.add(item.sha256)
    return out


def render(item: Item, job_dir: Path, settings, on_stage: Callable[[str], None] = lambda _s: None) -> Path:
    """Render one script with the configured voice and visuals. Resumes a job directory that already has work."""
    from video_studio.pipeline import build_providers, run_pipeline
    from video_studio.script_text import CustomScriptProvider

    # The script is already written and checked: no research, no director rewrite, no paid metadata call.
    settings = settings.model_copy(update={"metadata_llm": "off", "research": "off", "pipeline": "legacy"})
    providers = build_providers(settings)
    providers = type(providers)(
        script=CustomScriptProvider(item.text),
        media=providers.media,
        tts=providers.tts,
        research=None,
        director=None,
        media_budgets=providers.media_budgets,
    )
    run_pipeline(item.title, job_dir, providers, settings, on_stage=on_stage, max_duration_ms=SHORTS_MAX_S * 1000)
    return job_dir / "output.mp4"


def probe(video: Path) -> tuple[int, int, int]:
    """(width, height, duration in ms) of a rendered file."""
    fields = "stream=width,height:format=duration"
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", fields, "-of", "json", str(video)]
    data = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    stream = data["streams"][0]
    return int(stream["width"]), int(stream["height"]), int(float(data["format"]["duration"]) * 1000)


def describe(item: Item) -> str:
    return f'From the source: "{item.source_quote}"\n\nThe narration is a paraphrase of the source.'


def publish_next(
    queue: Path,
    work: Path,
    *,
    render_fn: Callable[[Item, Path], Path],
    upload_fn: Callable[[Path, dict], str],
    probe_fn: Callable[[Path], tuple[int, int, int]] = probe,
    privacy: str = "private",
    limit: int = 1,
    channel: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict:
    """Render and upload up to `limit` pending scripts. Returns what happened, including what is left."""
    from video_studio.youtube import VideoMeta, build_metadata, classify

    ledger = _load_ledger(queue)
    stuck = [{"title": v["title"], "sha256": k} for k, v in ledger.items() if v.get("state") == "uploading"]
    todo = pending(queue, channel)
    done: list[dict] = []
    for item in todo[:limit]:
        video = render_fn(item, work / item.sha256[:16])
        width, height, duration_ms = probe_fn(video)
        if classify(VideoMeta(width, height, duration_ms)) != "short":
            raise PublishRefused(f"'{item.title}' rendered as {width}x{height}, {duration_ms} ms: not a Short")
        body = build_metadata("short", item.title, describe(item), tags=[item.channel], privacy=privacy)
        entry = {"state": "uploading", "title": item.title, "channel": item.channel, "started_at": now().isoformat()}
        ledger[item.sha256] = entry
        _save_ledger(queue, ledger)  # before the upload: a crash from here on must not cause a second upload
        video_id = upload_fn(video, body)
        entry.update(state="uploaded", youtube_id=video_id, privacy=privacy, uploaded_at=now().isoformat())
        _save_ledger(queue, ledger)
        done.append(
            {
                "title": item.title,
                "channel": item.channel,
                "youtube_id": video_id,
                "url": f"https://www.youtube.com/shorts/{video_id}",
                "privacy": privacy,
                "duration_ms": duration_ms,
            }
        )
    return {"uploaded": done, "remaining": len(todo) - len(done), "outcome_unknown": stuck}


def load_token(token_path: Path):
    """OAuth credentials from an authorized-user token file, with the scopes that token was granted.

    `youtube.load_credentials` asks for youtube.readonly as well; a token granted the wider `youtube` scope
    instead cannot be refreshed under that narrower request, so this keeps the token's own scopes. The client
    library refreshes the access token on first use."""
    from google.oauth2.credentials import Credentials

    from video_studio.youtube import PublishError

    hint = "no usable YouTube token: run `video-studio youtube login` or pass --token"
    try:
        info = json.loads(Path(token_path).read_text(encoding="utf-8"))
        creds = Credentials.from_authorized_user_info(info)
    except (OSError, ValueError):
        raise PublishError(hint, kind="auth") from None
    if not creds.refresh_token:
        raise PublishError(hint, kind="auth")
    return creds
