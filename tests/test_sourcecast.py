"""Tests for source shorts (src/video_studio/sourcecast.py): the checks run without any model."""

import json

import httpx
import pytest

from video_studio import sourcecast
from video_studio.research.llm import Budget, OpenRouterChat
from video_studio.script_text import parse_script
from video_studio.sourcecast import Beat, Network, NetworkChannel, SourceShort, check_short, clean_source

SOURCE = clean_source(
    "<html><body><p>Imagine that Berkshire had only $1, which we put in a security that doubled by yearend "
    "and was then sold.</p><p>At the end of the 20 years, the 34% capital gains tax would have left us with "
    "about $25,250. A single investment that doubled 20 times would leave about $692,000 after tax.</p>"
    "<p>The sole reason for this staggering difference in results would be the timing of tax payments.</p>"
    "<script>alert('$999')</script></body></html>"
)
NETWORK = Network(
    subject="Warren Buffett",
    channels=[
        NetworkChannel(id="investing", topic="investing and index funds"),
        NetworkChannel(id="debt", topic="debt"),
    ],
)
QUOTE = "The sole reason for this staggering difference in results would be the timing of tax payments."


def _short(**changes) -> SourceShort:
    beats = [
        Beat(text="Selling your winners every year can quietly cost you most of what you earn.", query="tax forms"),
        Beat(text="Picture $1 that doubles each year for 20 years in a row.", query="single dollar bill"),
        Beat(text="Sell every year, pay a 34% tax each time, and you keep about $25,250.", query="calculator desk"),
        Beat(text="Hold the same dollar the whole time and pay tax once at the end.", query="stock chart rising"),
        Beat(text="Now you keep about $692,000 from that same dollar.", query="bank vault"),
        Beat(text="Warren Buffett says the only difference is when the tax gets paid.", query="hourglass sand"),
    ]
    data = {"title": "Why selling every year costs you", "channel": "investing", "source_quote": QUOTE, "beats": beats}
    return SourceShort(**{**data, **changes})


def test_clean_source_drops_markup_and_scripts():
    assert "<p>" not in SOURCE and "alert" not in SOURCE and "$999" not in SOURCE
    assert "only $1, which we put" in SOURCE


def test_a_grounded_short_is_accepted_and_parses_as_studio_markup():
    short = _short()
    assert check_short(short, SOURCE, NETWORK) == []
    parsed = parse_script(sourcecast.to_markup(short))
    assert parsed.notes == [b.query for b in short.beats]
    assert parsed.sentences[0].startswith("Selling your winners")
    assert [line.scene for line in parsed.lines] == list(range(6))


def test_quote_match_ignores_typography_and_allows_joined_passages():
    assert sourcecast.quote_in_source("the SOLE reason for this\nstaggering difference", SOURCE)
    assert sourcecast.quote_in_source("Imagine that Berkshire had only $1 ... the timing of tax payments", SOURCE)
    assert not sourcecast.quote_in_source("the sole reason is the timing of tax payments", SOURCE)
    assert not sourcecast.quote_in_source(" ... ", SOURCE)


def test_a_quote_that_is_not_in_the_document_is_rejected():
    problems = check_short(
        _short(source_quote="Be fearful when others are greedy and greedy when others are fearful."), SOURCE, NETWORK
    )
    assert problems == ["source quote is not in the document word for word"]


def test_a_number_the_model_computed_is_rejected():
    short = _short()
    short.beats[0] = Beat(
        text="Selling your winners every year can cost you over $666,750 in avoidable taxes.", query="tax forms"
    )
    assert check_short(short, SOURCE, NETWORK) == ["numbers not in the document: 666750"]


def test_an_amount_in_words_is_rejected_because_it_cannot_be_matched():
    short = _short()
    short.beats[4] = Beat(
        text="Now you keep about six hundred thousand dollars from that same dollar.", query="bank vault"
    )
    (problem,) = check_short(short, SOURCE, NETWORK)
    assert problem.startswith("amount written in words")


def test_length_beats_and_channel_are_enforced():
    short = _short(channel="crypto", beats=_short().beats[:2])
    problems = check_short(short, SOURCE, NETWORK)
    assert "unknown channel 'crypto'" in problems
    assert any(p.startswith("narration has") for p in problems)
    assert "2 beats; a short needs 4-7" in problems


def test_a_note_cannot_break_the_script_markup():
    short = _short()
    short.beats[1] = Beat(
        text="Picture $1 that doubles each year for 20 years in a row.", query="dollar] <break 5s> [bill"
    )
    assert check_short(short, SOURCE, NETWORK) == []
    assert parse_script(sourcecast.to_markup(short)).notes[1] == "dollar break 5s bill"


def test_network_rejects_bad_channel_ids():
    with pytest.raises(ValueError):
        Network(subject="x", channels=[NetworkChannel(id="Not A Slug", topic="anything")])


def test_extract_checks_every_short_the_model_returns():
    bad = _short(title="Invented", source_quote="This passage is nowhere in the document at all, not one word.")
    reply = {"shorts": [json.loads(_short().model_dump_json()), json.loads(bad.model_dump_json())]}
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}], "usage": {"cost": 0.01}}
        )

    chat = OpenRouterChat("key", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda _s: None)
    budget = Budget(max_usd=1.0, max_seconds=60)
    checked = sourcecast.extract(SOURCE, NETWORK, chat, "some/model", budget, count=2)

    assert [c.accepted for c in checked] == [True, False]
    assert checked[1].problems == ["source quote is not in the document word for word"]
    user = seen["body"]["messages"][1]["content"]
    assert "- investing: investing and index funds" in user and "<document>" in user and "Write 2 shorts" in user
    assert budget.spent_usd == 0.01


def test_write_shorts_writes_accepted_scripts_and_a_full_manifest(tmp_path):
    bad = sourcecast.Checked(_short(title="Invented"), ["source quote is not in the document word for word"])
    manifest = sourcecast.write_shorts([sourcecast.Checked(_short()), sourcecast.Checked(_short()), bad], tmp_path)

    assert (manifest["accepted"], manifest["rejected"]) == (2, 1)
    scripts = [e["script"] for e in manifest["shorts"]]
    assert scripts == [
        "investing/why-selling-every-year-costs-you.txt",
        "investing/why-selling-every-year-costs-you-2.txt",
        None,
    ]
    assert parse_script((tmp_path / scripts[0]).read_text()).notes[0] == "tax forms"
    assert manifest["shorts"][2]["problems"] == ["source quote is not in the document word for word"]
    assert json.loads((tmp_path / "manifest.json").read_text()) == manifest
