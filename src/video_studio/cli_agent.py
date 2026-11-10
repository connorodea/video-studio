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


def converse(c, console, first: str) -> int:
    """One conversation: send `first`, follow the reply, then each follow-up line until an empty one."""
    from video_studio.client import ClientError

    try:
        if not c.agent_status().get("available"):
            _say(console, AGENT_OFF)
            return 1
        conversation_id = c.agent_start(title=_title(first))["id"]
        seen_videos: set[str] = set()
        after, message = 0, first
        while message:
            turn = c.agent_send(conversation_id, message)
            after = _follow(c, console, conversation_id, turn["run"]["id"], after)
            _report_videos(c, console, conversation_id, seen_videos)
            message = _read_line("you> ")
    except ClientError as exc:
        if exc.status == 401 or "not logged in" in str(exc).lower():
            _say(console, SIGN_IN)
            return 1
        if exc.status == 503:
            _say(console, AGENT_BUSY if "busy" in str(exc).lower() else AGENT_OFF)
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


def _conversation_videos(c, conversation_id: str) -> list[str]:
    videos: list[str] = []
    if hasattr(c, "agent_trace"):
        for item in reversed(c.agent_trace(conversation_id)):
            events = item.get("events") if isinstance(item, dict) and "events" in item else [item]
            for event in events or ():
                if isinstance(event, dict) and event.get("job_id"):
                    videos.append(str(event["job_id"]))
    if hasattr(c, "agent_outcomes"):
        for outcome in c.agent_outcomes(conversation_id):
            if isinstance(outcome, dict) and outcome.get("job_id"):
                videos.append(str(outcome["job_id"]))
            for p in (outcome.get("passes") or ()) if isinstance(outcome, dict) else ():
                if isinstance(p, dict) and p.get("job_id"):
                    videos.append(str(p["job_id"]))
    return videos


def _video_link(c, video_id: str) -> str:
    if hasattr(c, "files"):
        try:
            files = c.files(video_id)
            if isinstance(files, dict) and files.get("output.mp4"):
                return str(files["output.mp4"])
        except Exception:  # noqa: S110  (a video still being made has no signed files yet; fall back to the media URL)
            pass
    base = (getattr(getattr(c, "cfg", None), "url", None) or "http://localhost:8080").rstrip("/")
    return f"{base}/v1/media/{video_id}"


def _report_videos(c, console, conversation_id: str, seen: set[str]) -> None:
    for video_id in _conversation_videos(c, conversation_id):
        if video_id not in seen:
            seen.add(video_id)
            link = _video_link(c, video_id)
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
