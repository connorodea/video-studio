"""Batch runs and topic ideas: `au batch topics.txt` and `au ideas`."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from . import providers


def read_topics(path: Path) -> list[str]:
    """One topic per line; blank lines and lines starting with # are skipped, repeats are dropped."""
    seen, out = set(), []
    for line in Path(path).read_text().splitlines():
        t = line.strip()
        if t and not t.startswith("#") and (k := _key(t)) not in seen:
            seen.add(k)
            out.append(t)
    return out


def run(topics: list[str], make_one, out_dir: Path, log=print, now=time.time) -> tuple[Path, dict]:
    """Make every topic with `make_one(topic) -> video path | None`. A failure is logged and the batch
    goes on. Each topic appends one JSON line to out/batch_<UTC time>.jsonl as soon as it finishes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"batch_{stamp}.jsonl"
    n = {"ok": 0, "failed": 0, "skipped": 0}

    def record(row: dict):
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")

    for i, topic in enumerate(topics, 1):
        log(f"[batch {i}/{len(topics)}] {topic}")
        t0 = now()
        row = {"topic": topic}
        try:
            video = make_one(topic)
            row.update(status="ok", video=str(video) if video else None)
        except SkipTopic as e:
            row.update(status="skipped", reason=str(e))
        except Exception as e:  # keep going: one bad topic must not stop the run
            row.update(status="failed", error=f"{type(e).__name__}: {e}"[:600])
        row["seconds"] = round(now() - t0, 1)
        n[row["status"]] += 1
        record(row)
        if row["status"] == "failed":
            log(f"[batch {i}/{len(topics)}] FAILED: {row['error']}")
    record({"summary": n, "topics": len(topics)})
    log(f"[batch] done: {n['ok']} ok, {n['failed']} failed, {n['skipped']} skipped. Log: {path}")
    return path, n


class SkipTopic(Exception):
    """Raised by make_one when a topic's video already exists."""


# --- ideas -----------------------------------------------------------------------
def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def similar(a: str, b: str) -> bool:
    x, y = set(_key(a).split()), set(_key(b).split())
    return bool(x and y) and (x == y or len(x & y) / len(x | y) >= 0.8)


def used_titles(out_dir: Path) -> list[str]:
    """Titles (and topic folder names) of everything already made under out/."""
    found: list[str] = []
    for d in sorted(Path(out_dir).glob("*/")):
        for name in ("storyboard.json", "youtube.json"):
            f = d / name
            if f.exists():
                try:
                    t = json.loads(f.read_text()).get("title")
                except (OSError, json.JSONDecodeError):
                    t = None
                if t:
                    found.append(t)
        if (d / "storyboard.json").exists() or (d / "youtube.json").exists():
            found.append(d.name.replace("-", " "))
    return list(dict.fromkeys(found))


def parse_ideas(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        t = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip().strip('"“”')
        if 8 <= len(t) <= 140 and not re.match(r"(?i)^(here|sure|these|topics?:)", t):
            out.append(t)
    return out


def ideas(fmt: dict, n: int, out_dir: Path, chat=None, log=print) -> list[str]:
    """Ask the director LLM for `n` novel topics for this format, skipping anything already made
    or too close to the format's own examples. One retry tops up a short answer."""
    chat = chat or providers.chat
    avoid = used_titles(out_dir)
    examples = fmt.get("topic_examples", [])
    got: list[str] = []
    for attempt in range(2):
        need = n - len(got)
        if need <= 0:
            break
        block = "\n".join(f"- {t}" for t in avoid + examples + got) or "- (nothing yet)"
        msg = chat(
            [
                {
                    "role": "system",
                    "content": (
                        "You propose video topics for a faceless YouTube channel about inner life, psychology and "
                        f"self-reflection. FORMAT: {fmt['name']}. {fmt.get('topic_style', '')}\n"
                        "Rules: no health, healing, money or guaranteed-result claims; no supernatural powers; "
                        "every title must be honest about what the video delivers; every topic must be novel.\n"
                        f"Reply with exactly {need} lines: one topic per line, no numbering, no commentary."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Propose {need} new topics.\n\nStyle examples (match the style, do not reuse them):\n"
                        + "\n".join(f"- {t}" for t in examples)
                        + f"\n\nAlready made or already proposed (avoid these and anything close):\n{block}"
                    ),
                },
            ]
        )
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        for t in parse_ideas(content):
            if not any(similar(t, o) for o in avoid + examples + got):
                got.append(t)
        got = got[:n]
        if attempt == 0 and len(got) < n:
            log(f"[ideas] {len(got)}/{n} usable, asking again")
    return got
