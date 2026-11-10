"""Talk to the agent from the terminal (UPS-695): `video-studio ask "<text>"`, and quoted free text as the first
argument (`video-studio "make a 60 second video about ocean tides"`). Both open an agent conversation through the same
session API the dashboard uses (the agent_* methods in client.py; docs/AGENT.md). Replies and run progress stream to
the terminal, a video's job id is printed when one is made, and follow-up lines continue the conversation. An empty
line or Ctrl-D ends it. The main parser routes free text here; see cli._route_free_text."""

import argparse
import time

AGENT_OFF = (
    "The agent is off on this server: set VS_AGENT_ENABLED=true and VS_ANTHROPIC_API_KEY (or VS_OPENROUTER_API_KEY) "
    "in the API's .env, then restart the API."
)
POLL_S = 1.0
RUN_TIMEOUT_S = 30 * 60


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("ask", help="Talk to the agent: it writes scripts and makes videos for you")
    p.add_argument("text", nargs="*", help="what you want; with none, you are asked for it")
    p.set_defaults(func=_ask)


def _ask(args: argparse.Namespace) -> int:
    from video_studio import cli

    text = " ".join(args.text).strip() or _read_line("you> ")
    if not text:
        _say(cli._console(), 'Nothing to ask. Usage: video-studio ask "<text>"')
        return 1
    return converse(cli._client(), cli._console(), text)


def converse(c, console, first: str) -> int:
    """One conversation: send `first`, follow the run, then each follow-up line until an empty one."""
    from video_studio.client import ClientError

    try:
        if not c.agent_status().get("available"):
            _say(console, AGENT_OFF)
            return 1
        conversation_id = c.agent_start()["id"]
    except ClientError as exc:
        if exc.status == 503:
            _say(console, AGENT_OFF)
            return 1
        raise
    seen_jobs: set[str] = set()
    after, message = 0, first
    while message:
        turn = c.agent_send(conversation_id, message)
        after = _follow(c, console, conversation_id, turn["run"]["id"], after)
        _report_videos(c, console, conversation_id, seen_jobs)
        message = _read_line("you> ")
    return 0


def _follow(c, console, conversation_id: str, run_id: str, after: int) -> int:
    """Prints this run's events as they arrive, until its run_finished. Returns the last seq seen."""
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while True:
        events = c.agent_events(conversation_id, after=after)
        for event in events:
            after = event["seq"]
            if event["run_id"] == run_id and _show(c, console, conversation_id, run_id, event):
                return after
        if not events:
            if time.monotonic() > deadline:
                _say(console, "Stopped waiting after 30 minutes. The run keeps going on the server.")
                return after
            time.sleep(POLL_S)


def _show(c, console, conversation_id: str, run_id: str, event: dict) -> bool:
    """Prints one event. True once the run has finished."""
    kind, data = event["kind"], event.get("data") or {}
    if kind == "assistant_text":
        _say(console, data.get("text", ""))
    elif kind == "tool_started":
        _say(console, f"  running {data.get('tool')}...", style="dim")
    elif kind == "tool_finished":
        _say(console, f"  {data.get('tool')}: {'done' if data.get('ok') else 'failed'}", style="dim")
    elif kind == "waiting":
        names = ", ".join(str(ask.get("name")) for ask in data.get("asks") or [])
        _say(console, f"The agent wants to run {names}.")
        approve = _read_line("Allow it? [y/N] ").lower() in ("y", "yes")
        c.agent_answer(conversation_id, run_id, approve)
    elif kind == "run_finished":
        if data.get("status") != "succeeded":
            _say(console, data.get("reply") or f"The run ended ({data.get('stop_reason') or data.get('status')}).")
        return True
    return False


def _report_videos(c, console, conversation_id: str, seen: set[str]) -> None:
    for outcome in c.agent_outcomes(conversation_id):
        job_id = outcome.get("job_id")
        if job_id and job_id not in seen:
            seen.add(job_id)
            _say(
                console,
                f"Video job {job_id}: watch with `video-studio watch {job_id}`, "
                f"download with `video-studio show {job_id}`.",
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
