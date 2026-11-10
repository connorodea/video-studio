"""Talk to the agent from the terminal (UPS-695): `video-studio ask "<text>"`, and quoted free text as the first
argument (`video-studio "make a 60 second video about ocean tides"`). Both open an agent conversation through the same
session API the dashboard uses (the agent_* methods in client.py; docs/AGENT.md). Replies and progress stream to the
terminal, each video is reported with its link when made, and follow-up lines continue the conversation. An empty line
or Ctrl-D ends it. The main parser routes free text here; see cli._route_free_text."""

import argparse
import time

AGENT_OFF = 'The agent is off on this server. Make a video now with `video-studio make "<topic>"`.'
AGENT_BUSY = "The agent is busy right now. Try again in a minute."
SIGN_IN = "Please sign in first with `video-studio login`."
POLL_S = 1.0
RUN_TIMEOUT_S = 30 * 60

_STOP_MESSAGES = {
    "call_limit": "This request reached its step limit. Send another message to continue.",
    "tool_limit": "This request reached its action limit. Send another message to continue.",
    "time_limit": "This request ran out of time. Send another message to continue.",
    "abandoned": "The server lost track of this request. Send another message to continue.",
    "interrupted": "Stopped, as you asked. Send another message to continue.",
    "too_long": "That message is too long. Try a shorter message.",
}

_NON_VIDEO_TOOLS = {
    "get_job",
    "list_jobs",
    "get_captions",
    "list_job_files",
    "cancel_job",
    "purge_job",
    "set_outcome",
    "transcribe_project",
}


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("ask", help="Talk to the agent: it writes scripts and makes videos for you")
    p.add_argument("text", nargs="*", help="what you want; with none, you are asked for it")
    p.set_defaults(func=_ask)


def _ask(args: argparse.Namespace) -> int:
    from video_studio import cli
    from video_studio.client import ClientError

    console = cli._console()
    text = " ".join(args.text).strip() or _read_line("you> ")
    if not text:
        _say(console, 'Nothing to ask. Usage: video-studio ask "<text>"')
        return 1
    try:
        client = cli._client()
    except ClientError:
        _say(console, SIGN_IN)
        return 1
    return converse(client, console, text)


def _title(text: str) -> str:
    line = " ".join(text.split())
    return f"{line[:59]}…" if len(line) > 60 else line


def _is_busy_503(exc, session_started: bool) -> bool:
    code = getattr(exc, "code", None)
    if code in ("off", "agent_off", "disabled", "unavailable"):
        return False
    if code in ("busy", "agent_busy", "overloaded") or getattr(exc, "retry_after", None) is not None:
        return True
    return session_started


def converse(c, console, first: str) -> int:
    """One conversation: send `first`, follow the reply, then each follow-up line until an empty one."""
    from video_studio.client import ClientError

    started = False
    try:
        if not c.agent_status().get("available"):
            _say(console, AGENT_OFF)
            return 1
        conversation_id = c.agent_start(title=_title(first))["id"]
        started = True
        seen_videos: set[str] = set()
        after, message = 0, first
        while message:
            turn = c.agent_send(conversation_id, message)
            run_id = str(turn["run"]["id"])
            after = _follow(c, console, conversation_id, run_id, after)
            _report_videos(c, console, conversation_id, seen_videos, run_id=run_id)
            message = _read_line("you> ")
    except ClientError as exc:
        if exc.status == 401 or "not logged in" in str(exc).lower():
            _say(console, SIGN_IN)
            return 1
        if exc.status == 503:
            _say(console, AGENT_BUSY if _is_busy_503(exc, started) else AGENT_OFF)
            return 1
        raise
    return 0


def _follow(c, console, conversation_id: str, run_id: str, after: int) -> int:
    """Prints this turn's events as they arrive, until its run_finished. Returns the last seq seen."""
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while True:
        events = c.agent_events(conversation_id, after=after)
        for event in events:
            after = event["seq"]
            if event["run_id"] == run_id and _show(c, console, conversation_id, run_id, event):
                return after
        if time.monotonic() >= deadline:
            _say(
                console,
                "Stopped waiting after 30 minutes. "
                "Your request keeps going on the server; check `video-studio menu` later.",
            )
            return after
        time.sleep(POLL_S)


def _show(c, console, conversation_id: str, run_id: str, event: dict) -> bool:
    """Prints one event. True once the turn has finished."""
    kind, data = event["kind"], event.get("data") or {}
    if kind == "assistant_text":
        _say(console, data.get("text", ""))
    elif kind == "tool_started":
        _say(console, f"  running {data.get('tool')}...", style="dim")
    elif kind == "tool_finished":
        _say(console, f"  {data.get('tool')}: {'done' if data.get('ok') else 'failed'}", style="dim")
    elif kind == "waiting":
        names = ", ".join(str(ask.get("name")) for ask in data.get("asks") or [])
        _say(console, f"The agent wants to use {names}.")
        approve = _read_line("Allow it? [y/N] ").lower() in ("y", "yes")
        c.agent_answer(conversation_id, run_id, approve)
    elif kind == "run_finished":
        if data.get("status") != "succeeded":
            msg = (
                data.get("reply")
                or _STOP_MESSAGES.get(str(data.get("stop_reason") or ""))
                or "This request did not finish. Try again or send another message."
            )
            _say(console, msg)
        return True
    return False


def _conversation_videos(c, conversation_id: str, run_id: str | None = None) -> list[tuple[str, str | None]]:
    """Videos made in `run_id` (this turn), as (video_id, job_status) pairs in creation order."""
    if not hasattr(c, "agent_trace"):
        return []
    trace = list(c.agent_trace(conversation_id))
    if run_id is None and trace and isinstance(trace[0], dict) and "run" in trace[0]:
        trace = trace[:1]
    statuses: dict[str, str | None] = {}
    for item in reversed(trace):
        if not isinstance(item, dict):
            continue
        if "run" in item:
            item_run = str((item.get("run") or {}).get("id") or "")
            if run_id is not None and item_run != str(run_id):
                continue
            events = item.get("events") or ()
        else:
            if run_id is not None and item.get("run_id") is not None and str(item.get("run_id")) != str(run_id):
                continue
            events = (item,)
        for event in events:
            if not isinstance(event, dict) or not event.get("job_id"):
                continue
            if event.get("outcome") not in (None, "ok") or event.get("tool") in _NON_VIDEO_TOOLS:
                continue
            video_id = str(event["job_id"])
            status = str(event["job_status"]) if event.get("job_status") else statuses.get(video_id)
            statuses[video_id] = status
    return list(statuses.items())


def _video_link(c, video_id: str, files: dict | None = None) -> str:
    if files is None and hasattr(c, "files"):
        try:
            files = c.files(video_id)
        except Exception:  # noqa: S110  (when signed links are unavailable, fall back to the plain CLI command)
            files = None
    url = files.get("output.mp4") if isinstance(files, dict) else None
    if isinstance(url, str) and url and not url.rstrip("/").endswith(f"/v1/media/{video_id}"):
        return url
    return f"Run: video-studio download {video_id}"


def _report_videos(c, console, conversation_id: str, seen: set[str], run_id: str | None = None) -> None:
    from video_studio.client import ClientError

    for video_id, status in _conversation_videos(c, conversation_id, run_id=run_id):
        if video_id in seen:
            continue
        if status in ("queued", "running"):
            seen.add(video_id)
            _say(
                console,
                "Your video is still being made. Check back in a few minutes. "
                f"(watch with `video-studio watch {video_id}`)",
            )
        elif status in ("failed", "cancelled"):
            seen.add(video_id)
            _say(
                console,
                f"Making your video failed ({video_id}); "
                'send another message or try again with `video-studio make "<topic>"`.',
            )
        elif status == "succeeded":
            if hasattr(c, "files"):
                try:
                    files = c.files(video_id)
                except ClientError as exc:
                    if exc.status in (404, 409, 410):
                        continue
                    files = {"output.mp4": ""}
                except Exception:
                    files = {"output.mp4": ""}
                if not isinstance(files, dict) or "output.mp4" not in files:
                    continue
            else:
                files = {"output.mp4": ""}
            seen.add(video_id)
            link = _video_link(c, video_id, files)
            _say(
                console,
                f"Your video is ready ({video_id}): watch with `video-studio watch {video_id}`, "
                f"download with `video-studio show {video_id}` — {link}",
            )


def _read_line(prompt: str) -> str:
    """A line from the terminal, stripped. Ctrl-D reads as an empty line."""
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def _say(console, text: str, style: str | None = None) -> None:
    # markup off: agent replies may contain square brackets
    console.print(text, style=style, markup=False, highlight=False)
