"""Function tool `faceless_youtube_video_automation`: validate the agent's arguments,
then either describe what would run (dry run, default) or run the real pipeline
(`--execute-tools`).

YouTube upload is not implemented. Every result carries `uploaded: false` and the reason,
so the agent can never report an upload that did not happen.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .definition import function_tool_names, load_definition
from .errors import ToolArgumentError

FUNCTION_NAME = "faceless_youtube_video_automation"
UPLOAD_REFUSAL = {"uploaded": False, "reason": "upload not implemented"}
DEFAULT_MAX_IMAGES = 8  # hard cost guard passed to `au make --max-images`
PIPELINE_OUT = Path("out")

ToolHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def function_parameters(definition: dict[str, Any] | None = None) -> dict[str, Any]:
    definition = definition or load_definition()
    if FUNCTION_NAME not in function_tool_names(definition):
        raise ToolArgumentError(f"agent definition has no function tool named {FUNCTION_NAME!r}")
    for tool in definition["tools"]:
        if tool.get("type") == "function" and tool.get("name") == FUNCTION_NAME:
            return tool["parameters"]
    raise ToolArgumentError(f"function tool {FUNCTION_NAME!r} has no parameters")


def validate_arguments(arguments: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """Check arguments against the tool's JSON schema (required keys, types, no extras)."""
    if not isinstance(arguments, dict):
        raise ToolArgumentError("tool arguments must be a JSON object")
    props: dict[str, Any] = schema.get("properties", {})
    extra = sorted(set(arguments) - set(props))
    if extra and schema.get("additionalProperties") is False:
        raise ToolArgumentError(f"unexpected argument(s): {extra}")
    missing = [k for k in schema.get("required", []) if k not in arguments]
    if missing:
        raise ToolArgumentError(f"missing required argument(s): {missing}")
    for name, value in arguments.items():
        _check_value(name, value, props[name])
    if not arguments["video_topic"].strip():
        raise ToolArgumentError("video_topic must not be empty")
    return arguments


def _check_value(name: str, value: Any, spec: dict[str, Any]) -> None:
    kind = spec.get("type")
    if kind == "string" and not isinstance(value, str):
        raise ToolArgumentError(f"{name} must be a string")
    if kind == "array":
        if not isinstance(value, list):
            raise ToolArgumentError(f"{name} must be an array")
        item_spec = spec.get("items", {})
        for i, item in enumerate(value):
            _check_value(f"{name}[{i}]", item, item_spec)


def plan_notes(args: dict[str, Any]) -> list[str]:
    """Say, in plain words, which requested inputs this pipeline cannot honour."""
    notes: list[str] = []
    if args["voice_over"].strip():
        notes.append("voice_over ignored: the pipeline writes and voices its own narration")
    if args["visual_assets"]:
        notes.append("visual_assets ignored: the pipeline generates its own images")
    if args["upload_channel"].strip():
        notes.append("upload_channel ignored: YouTube upload is not implemented")
    if not args["script"].strip():
        notes.append("no script given: the director writes the narration")
    return notes


def music_path(args: dict[str, Any]) -> Path | None:
    value = args["background_music"].strip()
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_file() else None


def build_argv(args: dict[str, Any], script_file: str | None, music: Path | None) -> list[str]:
    argv = ["make", args["video_topic"].strip()]
    if script_file:
        argv += ["--script", script_file]
    argv += ["--backend", "preview", "--max-images", str(DEFAULT_MAX_IMAGES)]
    if music is not None:
        argv += ["--music", str(music)]
    return argv


def dry_run_result(args: dict[str, Any]) -> dict[str, Any]:
    music = music_path(args)
    notes = plan_notes(args)
    if args["background_music"].strip() and music is None:
        notes.append("background_music ignored: not a local file path")
    script = "<planner_script file>" if args["script"].strip() else None
    return {
        "dry_run": True,
        "would_run": ["au"] + build_argv(args, script, music),
        "notes": notes,
        **UPLOAD_REFUSAL,
    }


def _unique_path(directory: Path, stem: str, suffix: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    candidate = directory / f"{stem}-{stamp}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{stamp}-{n}{suffix}"
        n += 1
    return candidate


def run_pipeline(args: dict[str, Any]) -> dict[str, Any]:
    """Run the real `au make` pipeline in-process. Blocking; call from a worker thread."""
    from .. import cli  # imported here so tests can patch video_studio.animation.cli.main

    work = PIPELINE_OUT / cli.slug(args["video_topic"].strip())
    work.mkdir(parents=True, exist_ok=True)
    script_file: str | None = None
    if args["script"].strip():
        path = _unique_path(work, "planner_script", ".txt")  # never overwrites an earlier script
        path.write_text(args["script"], encoding="utf-8")
        script_file = str(path)
    music = music_path(args)
    argv = build_argv(args, script_file, music)
    print(f"[tool] running: au {' '.join(argv)}", flush=True)
    rc = cli.main(argv)
    return {
        "ok": rc == 0,
        "exit_code": rc,
        "work_dir": str(work),
        "script_file": script_file,
        "notes": plan_notes(args),
        **UPLOAD_REFUSAL,
    }


def make_tool_handler(*, execute: bool, parameters: dict[str, Any] | None = None) -> ToolHandler:
    schema = parameters if parameters is not None else function_parameters()

    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        mode = "execute" if execute else "dry run"
        print(f"[tool] {FUNCTION_NAME} called ({mode})", flush=True)
        try:
            args = validate_arguments(arguments, schema)
        except ToolArgumentError as e:
            print(f"[tool] rejected arguments: {e}", flush=True)
            return {"ok": False, "error": str(e), **UPLOAD_REFUSAL}
        if not execute:
            result = dry_run_result(args)
            print(f"[tool] dry run only, nothing executed. would run: {' '.join(result['would_run'])}", flush=True)
            return result
        try:
            # Off the event loop: the pipeline takes minutes and makes paid API calls.
            return await asyncio.to_thread(run_pipeline, args)
        except Exception as e:  # report to the agent, do not kill the session
            return {"ok": False, "error": f"pipeline raised {type(e).__name__}: {e}", **UPLOAD_REFUSAL}

    return handler


__all__ = [
    "DEFAULT_MAX_IMAGES",
    "FUNCTION_NAME",
    "UPLOAD_REFUSAL",
    "build_argv",
    "dry_run_result",
    "function_parameters",
    "make_tool_handler",
    "run_pipeline",
    "validate_arguments",
]
