import json
from pathlib import Path

from video_studio.animation import batch, cli, formats, openrouter


def test_read_topics_skips_comments_blanks_and_repeats(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("# my list\nThe Moment You Stop\n\n  The moment you STOP!  \n\nSecond topic\n")
    assert batch.read_topics(f) == ["The Moment You Stop", "Second topic"]


def test_run_continues_past_failures_and_logs(tmp_path):
    def make(topic):
        if "bad" in topic:
            raise RuntimeError("image model returned no image")
        if "skip" in topic:
            raise batch.SkipTopic("already made")
        return tmp_path / f"{topic}.mp4"

    lines = []
    path, n = batch.run(["one", "bad two", "skip three", "four"], make, tmp_path, log=lines.append)
    assert n == {"ok": 2, "failed": 1, "skipped": 1}
    rows = [json.loads(l) for l in path.read_text().splitlines()]
    assert [r.get("status") for r in rows[:4]] == ["ok", "failed", "skipped", "ok"]
    assert "image model returned no image" in rows[1]["error"] and rows[3]["video"].endswith("four.mp4")
    assert rows[4] == {"summary": n, "topics": 4}
    assert path.name.startswith("batch_") and any("FAILED" in l for l in lines)


def test_cli_batch_makes_each_line_and_exit_code_reports_failures(tmp_path, monkeypatch):
    topics = tmp_path / "topics.txt"
    topics.write_text("alpha topic\nbeta topic\ngamma topic\n")
    made = []

    def fake_make(a, topic):
        made.append((topic, a.format, a.backend))
        if topic.startswith("beta"):
            raise RuntimeError("director did not finish")
        return tmp_path / "v.mp4"

    monkeypatch.setattr(cli, "make_one", fake_make)
    out = tmp_path / "out"
    code = cli.main(["batch", str(topics), "--out", str(out), "--backend", "preview", "--format", "long_listicle"])
    assert code == 1
    assert made == [(t, "long_listicle", "preview") for t in ("alpha topic", "beta topic", "gamma topic")]
    log = next(out.glob("batch_*.jsonl"))
    assert [json.loads(l).get("status") for l in log.read_text().splitlines()[:3]] == ["ok", "failed", "ok"]


def test_cli_batch_all_ok_exits_zero_and_skips_finished(tmp_path, monkeypatch):
    topics = tmp_path / "topics.txt"
    topics.write_text("Done Already\nNew One\n")
    out = tmp_path / "out"
    (out / "done-already").mkdir(parents=True)
    (out / "done-already" / "youtube.json").write_text("{}")
    made = []
    monkeypatch.setattr(cli, "make_one", lambda a, t: made.append(t))
    assert cli.main(["batch", str(topics), "--out", str(out)]) == 0
    assert made == ["New One"]
    rows = [json.loads(l) for l in next(out.glob("batch_*.jsonl")).read_text().splitlines()]
    assert rows[0]["status"] == "skipped" and rows[-1]["summary"] == {"ok": 1, "failed": 0, "skipped": 1}
    made.clear()
    assert cli.main(["batch", str(topics), "--out", str(out), "--force"]) == 0
    assert made == ["Done Already", "New One"]


def test_make_one_uses_format_sizing_and_plan_only(tmp_path, monkeypatch):
    seen = {}

    def fake_plan(a, fmt, topic):
        seen.update(fmt=fmt["name"], n=fmt["chapters"]["count"], topic=topic)
        w = tmp_path / "w"
        w.mkdir(exist_ok=True)
        (w / "storyboard.json").write_text("{}")
        return w

    monkeypatch.setattr(cli, "plan", fake_plan)
    assert cli.main(["make", "Signs You", "--format", "long_listicle", "--chapters", "7", "--plan-only"]) == 0
    assert seen == {"fmt": "long_listicle", "n": 7, "topic": "Signs You"}


# --- ideas ---------------------------------------------------------------------
def _made(out: Path, slug: str, title: str):
    (out / slug).mkdir(parents=True)
    (out / slug / "storyboard.json").write_text(json.dumps({"title": title}))


def test_used_titles_reads_titles_and_folders(tmp_path):
    _made(tmp_path, "the-moment-you-stop-guessing", "The Moment You Stop Guessing, Peace Arrives")
    (tmp_path / "empty-dir").mkdir()
    got = batch.used_titles(tmp_path)
    assert "The Moment You Stop Guessing, Peace Arrives" in got and "the moment you stop guessing" in got
    assert "empty dir" not in got


def test_parse_ideas_cleans_numbering_and_chatter():
    text = 'Here are ten ideas:\n1. The Moment You Stop Hiding\n- "The Moment You Rest"\n* The Moment You Let Go\n\nok'
    assert batch.parse_ideas(text) == ["The Moment You Stop Hiding", "The Moment You Rest", "The Moment You Let Go"]


def test_similar_catches_near_duplicates():
    assert batch.similar("The Moment You Stop Hiding", "the moment you stop hiding!")
    assert not batch.similar("The Moment You Stop Hiding", "The Moment You Choose Rest Over Proof")


def test_ideas_avoid_made_titles_and_examples_and_top_up(tmp_path):
    fmt = formats.load("short_reflection")
    _made(tmp_path, "x", "The Moment You Stop Hiding Your Doubt")
    replies = iter(
        [
            "1. The Moment You Stop Hiding Your Doubt\n2. The Moment You Realize Calm Is Not Yet Peace\n"
            "3. The Moment You Forgive Your Younger Self\n4. The Moment You Forgive Your Younger Self",
            "The Moment You Let Silence Answer\nThe Moment You Stop Editing Your Memories\nThe Moment You Name What You Need",
        ]
    )
    prompts = []

    def chat(messages, tools=None, model=None):
        prompts.append(messages)
        return {"role": "assistant", "content": next(replies)}

    got = batch.ideas(fmt, 3, tmp_path, chat=chat, log=lambda *_: None)
    assert got == [
        "The Moment You Forgive Your Younger Self",
        "The Moment You Let Silence Answer",
        "The Moment You Stop Editing Your Memories",
    ]
    assert len(prompts) == 2
    first = prompts[0][1]["content"]
    assert "The Moment You Stop Hiding Your Doubt" in first and "Calm Is Not Yet Peace" in first
    assert "Forgive Your Younger Self" in prompts[1][1]["content"]  # already-proposed topics are excluded too
    assert "short_reflection" in prompts[0][0]["content"] and "Reply with exactly 3 lines" in prompts[0][0]["content"]


def test_cli_ideas_prints_one_topic_per_line_and_appends(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        openrouter,
        "chat",
        lambda m, tools=None, model=None: {
            "content": "Signs You Trust Slowly - Montaigne's Essays\nSigns You Rest Without Guilt - Seneca"
        },
    )
    dest = tmp_path / "topics.txt"
    code = cli.main(
        ["ideas", "--format", "long_listicle", "-n", "2", "--out", str(tmp_path / "out"), "--write", str(dest)]
    )
    cap = capsys.readouterr()
    assert code == 0 and cap.out.splitlines() == [
        "Signs You Trust Slowly - Montaigne's Essays",
        "Signs You Rest Without Guilt - Seneca",
    ]
    assert dest.read_text().splitlines() == cap.out.splitlines()
    assert batch.read_topics(dest) == cap.out.splitlines()  # the file feeds `au batch` directly


def test_cli_ideas_reports_a_short_answer(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(openrouter, "chat", lambda m, tools=None, model=None: {"content": "Only One Idea Here"})
    assert cli.main(["ideas", "-n", "5", "--out", str(tmp_path)]) == 1
    assert "only 1 of 5" in capsys.readouterr().err
