"""`video-studio ask "<text>"` and free text as the first argument (UPS-695): a conversation with the agent through the
session API in client.py. The CLI is driven with a fake client; the client's request shapes are checked with a mock
transport. See docs/CLI.md, "Talk to the agent"."""

import json

import httpx
import pytest

from tests.test_cli_more import _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli
from video_studio.client import Client, ClientConfig, ClientError

CONV = "11111111-0000-0000-0000-000000000001"
RUN = "22222222-0000-0000-0000-000000000002"
RUN2 = "22222222-0000-0000-0000-000000000003"
JOB = "33333333-0000-0000-0000-000000000003"
ON = {"available": True, "reason": None, "model": "anthropic/claude-haiku-5.5", "tenant_month_usd": 0.0}
OFF = {"available": False, "reason": "the agent is off", "model": "anthropic/claude-haiku-5.5", "tenant_month_usd": 0.0}
SENTENCE = "The agent is off on this server"

TIMELINE = [
    {"seq": 1, "run_id": RUN, "kind": "run_started", "data": {"text": "x"}},
    {"seq": 2, "run_id": RUN, "kind": "assistant_text", "data": {"text": "Sure, I will write the script first."}},
    {"seq": 3, "run_id": RUN, "kind": "tool_started", "data": {"tool": "make_video", "tool_use_id": "t1"}},
    {"seq": 4, "run_id": RUN, "kind": "tool_finished", "data": {"tool": "make_video", "tool_use_id": "t1", "ok": True}},
    {"seq": 5, "run_id": RUN, "kind": "assistant_text", "data": {"text": "Your video is rendering."}},
    {
        "seq": 6,
        "run_id": RUN,
        "kind": "run_finished",
        "data": {"status": "succeeded", "stop_reason": "end_turn", "reply": "Your video is rendering."},
    },
]


def _event(seq, run, kind, **data):
    return {"seq": seq, "run_id": run, "kind": kind, "data": data}


class FakeAgent:
    """Scripted agent API: runs are handed out in order; events are every scripted event after `after`."""

    def __init__(self, *, status=ON, runs=(RUN,), timeline=TIMELINE, outcomes=(), start_error=None):
        self.status = status
        self.runs = list(runs)
        self.timeline = list(timeline)
        self.outcomes = list(outcomes)
        self.start_error = start_error
        self.sent: list[tuple[str, str]] = []
        self.answers: list[tuple[str, str, bool]] = []

    def agent_status(self):
        return self.status

    def agent_start(self, title=None):
        if self.start_error is not None:
            raise self.start_error
        return {"id": CONV, "title": title}

    def agent_send(self, conversation_id, text):
        self.sent.append((conversation_id, text))
        return {"run": {"id": self.runs.pop(0), "status": "running"}, "reply": None}

    def agent_events(self, conversation_id, after=0):
        return [e for e in self.timeline if e["seq"] > after]

    def agent_answer(self, conversation_id, run_id, approve):
        self.answers.append((conversation_id, run_id, approve))
        return {"run": {"id": run_id, "status": "running"}, "reply": None}

    def agent_outcomes(self, conversation_id):
        return list(self.outcomes)


@pytest.fixture
def read_lines(monkeypatch):
    """Scripted terminal answers. A prompt with no scripted line gets an empty line, which ends the session."""

    def _script(*lines):
        pending = list(lines)
        monkeypatch.setattr("video_studio.cli_agent._read_line", lambda prompt: pending.pop(0) if pending else "")

    return _script


def test_free_text_starts_a_session_with_that_exact_message(use_client, console, read_lines):  # noqa: F811
    c = use_client(FakeAgent())
    read_lines()
    assert cli.main(["make a 60 second video about ocean tides"]) == 0
    assert c.sent == [(CONV, "make a 60 second video about ocean tides")]


def test_ask_sends_its_text(use_client, console, read_lines):  # noqa: F811
    c = use_client(FakeAgent())
    read_lines()
    assert cli.main(["ask", "write a script about tides"]) == 0
    assert c.sent == [(CONV, "write a script about tides")]


def test_ask_joins_unquoted_words(use_client, console, read_lines):  # noqa: F811
    c = use_client(FakeAgent())
    read_lines()
    assert cli.main(["ask", "make", "a", "video"]) == 0
    assert c.sent == [(CONV, "make a video")]


def test_ask_without_text_prompts_for_it(use_client, console, read_lines):  # noqa: F811
    c = use_client(FakeAgent())
    read_lines("tides")
    assert cli.main(["ask"]) == 0
    assert c.sent == [(CONV, "tides")]


def test_replies_and_progress_stream_in_order(use_client, console, read_lines):  # noqa: F811
    use_client(FakeAgent())
    read_lines()
    cli.main(["ask", "make a video"])
    out = _out(console)
    positions = [out.index(text) for text in ("Sure, I will write", "make_video", "Your video is rendering.")]
    assert positions == sorted(positions)


def test_follow_up_lines_continue_the_same_conversation(use_client, console, read_lines):  # noqa: F811
    timeline = TIMELINE + [
        _event(7, RUN2, "assistant_text", text="Added captions."),
        _event(8, RUN2, "run_finished", status="succeeded", stop_reason="end_turn", reply="Added captions."),
    ]
    c = use_client(FakeAgent(runs=(RUN, RUN2), timeline=timeline))
    read_lines("and add captions")
    assert cli.main(["ask", "make a video"]) == 0
    assert c.sent == [(CONV, "make a video"), (CONV, "and add captions")]
    assert "Added captions." in _out(console)


def test_a_waiting_run_asks_and_answers_yes(use_client, console, read_lines):  # noqa: F811
    timeline = [
        _event(1, RUN, "run_started", text="x"),
        _event(2, RUN, "waiting", asks=[{"id": "t1", "name": "delete_job"}]),
        _event(3, RUN, "run_finished", status="succeeded", stop_reason="end_turn", reply="Deleted."),
    ]
    c = use_client(FakeAgent(timeline=timeline))
    read_lines("y")
    assert cli.main(["ask", "delete it"]) == 0
    assert c.answers == [(CONV, RUN, True)]
    assert "delete_job" in _out(console)


def test_a_finished_video_prints_its_job_id(use_client, console, read_lines):  # noqa: F811
    use_client(FakeAgent(outcomes=[{"job_id": JOB, "status": "pending", "reason": None}]))
    read_lines()
    cli.main(["ask", "make a video"])
    out = _out(console)
    assert JOB in out and f"video-studio show {JOB}" in out


def test_agent_off_prints_one_sentence_and_starts_nothing(use_client, console, read_lines, capsys):  # noqa: F811
    c = use_client(FakeAgent(status=OFF))
    read_lines()
    assert cli.main(["ask", "hi"]) == 1
    out = _out(console)
    assert SENTENCE in out and "VS_AGENT_ENABLED" in out
    assert c.sent == []
    assert "Traceback" not in capsys.readouterr().err


def test_agent_refusing_the_session_with_503_is_the_same_message(use_client, console, read_lines):  # noqa: F811
    use_client(FakeAgent(start_error=ClientError("HTTP 503: the agent is off", status=503)))
    read_lines()
    assert cli.main(["make a video"]) == 1
    assert "VS_AGENT_ENABLED" in _out(console)


def test_other_api_errors_are_still_reported(use_client, console, read_lines, capsys):  # noqa: F811
    use_client(FakeAgent(start_error=ClientError("HTTP 401: bad key", status=401)))
    read_lines()
    assert cli.main(["ask", "hi"]) == 1
    assert "HTTP 401: bad key" in capsys.readouterr().err


def test_near_miss_of_a_command_is_a_did_you_mean_error_not_a_prompt(use_client, capsys):  # noqa: F811
    c = use_client(FakeAgent())
    with pytest.raises(SystemExit) as exc:
        cli.main(["mkae"])
    assert exc.value.code == 2
    assert "Did you mean 'make'?" in capsys.readouterr().err
    assert c.sent == []


def test_a_bare_word_is_never_a_prompt_even_when_not_close_to_a_command(use_client, capsys):  # noqa: F811
    c = use_client(FakeAgent())
    with pytest.raises(SystemExit) as exc:
        cli.main(["nope"])
    assert exc.value.code == 2
    assert c.sent == []


def test_unquoted_multi_word_text_is_a_prompt(use_client, console, read_lines):  # noqa: F811
    c = use_client(FakeAgent())
    read_lines()
    assert cli.main(["tides", "and", "waves"]) == 0
    assert c.sent == [(CONV, "tides and waves")]


def test_help_epilog_shows_free_text_and_ask(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert 'video-studio "make a 60 second video' in out
    assert "video-studio ask" in out


def test_client_send_posts_without_waiting_and_events_poll_after_a_seq():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.url.params.get("wait"), request.url.params.get("after")))
        if request.method == "POST":
            assert json.loads(request.content) == {"text": "hi"}
            return httpx.Response(202, json={"run": {"id": RUN, "status": "running"}, "reply": None})
        return httpx.Response(200, json=[])

    http = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    client = Client(ClientConfig("http://api", "k"), http=http)
    client.agent_send(CONV, "hi")
    client.agent_events(CONV, after=4)
    assert seen == [
        ("POST", f"/v1/agent/conversations/{CONV}/messages", "false", None),
        ("GET", f"/v1/agent/conversations/{CONV}/events", None, "4"),
    ]
