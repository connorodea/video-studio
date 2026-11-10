"""Evidence gathering for scout (UPS-692): free suggestions by default, Monid sources with --deep.

Every network source here is a fake. The figures in evidence text are the only numbers the ideas may cite.
"""

import pytest

from video_studio.providers.base import ProviderError
from video_studio.research.llm import Budget
from video_studio.scout import Evidence, ScoutError, gather, run_scout
from video_studio.scout.monid import MonidError
from video_studio.scout.topic_demand import measure


class FakeChat:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
        self.calls.append(user)
        return schema.model_validate(self.reply)


def _budget():
    return Budget(max_usd=1.0, max_seconds=600.0)


def test_default_gathering_is_free_suggestions_only():
    calls = []

    result = gather.gather_evidence(
        "sleep",
        suggest=lambda seed: calls.append(seed) or ["calm sleep for parents", "sleep music"],
        deep=False,
    )
    assert calls == ["sleep"]
    assert [e.id for e in result.evidence] == ["s1", "s2"]
    assert result.evidence[0].url.startswith("https://www.youtube.com/results?search_query=")
    assert result.notes == []


def test_a_dead_suggestion_source_is_a_note_not_a_crash():
    def broken(seed):
        raise OSError("offline")

    result = gather.gather_evidence("sleep", suggest=broken, deep=False)
    assert result.evidence == []
    assert result.notes == ["YouTube suggestions could not be reached, so no search evidence was added."]


def test_deep_without_the_monid_cli_says_how_to_fix_it(monkeypatch):
    monkeypatch.setattr(gather.monid, "available", lambda: False)
    result = gather.gather_evidence("sleep", suggest=lambda s: [], deep=True)
    assert any("Monid tool" in n and "VS_MONID_BIN" in n for n in result.notes)


def test_deep_gathering_turns_each_source_into_cited_evidence_with_its_figures(monkeypatch):
    monkeypatch.setattr(gather.monid, "available", lambda: True)

    def search(query, **_):
        return [
            {
                "video_id": "hit1",
                "title": "Calm sleep",
                "author": "Sleepy Hut",
                "number_of_views": 12300 * 5,
                "published_time": "5 days ago",
                "video_length": "10:00",
            },
            {
                "video_id": "meh",
                "title": "Old",
                "author": "Z",
                "number_of_views": 10,
                "published_time": "5 days ago",
                "video_length": "10:00",
            },
        ]

    def trend(topic, **_):
        return {"series": [{"value": v, "partial": False} for v in [10, 20, 30, 40, 50, 60, 70, 80]]}

    def comments(video_id, **_):
        return [{"comment": "Please make a video on sleep for night shift workers", "votes": 3, "videoId": video_id}]

    result = gather.gather_evidence(
        "sleep",
        suggest=lambda s: ["calm sleep"],
        deep=True,
        competitor_search=search,
        demand=lambda topics: measure(topics, provider=trend),
        comments=comments,
    )
    ids = [e.id for e in result.evidence]
    assert "s1" in ids and "c1" in ids and "d1" in ids and "a1" in ids
    competitor = next(e for e in result.evidence if e.id == "c1")
    assert "Sleepy Hut" in competitor.text and "61,500" in competitor.text
    assert competitor.url == "https://www.youtube.com/watch?v=hit1"
    demand = next(e for e in result.evidence if e.id == "d1")
    assert "out of 100" in demand.text
    assert all(isinstance(e, Evidence) for e in result.evidence)


def test_a_failing_monid_source_leaves_the_others_and_says_so(monkeypatch):
    monkeypatch.setattr(gather.monid, "available", lambda: True)

    def search(query, **_):
        raise MonidError("provider returned HTTP 503")

    result = gather.gather_evidence(
        "sleep",
        suggest=lambda s: ["calm sleep"],
        deep=True,
        competitor_search=search,
        demand=lambda topics, **kw: ({}, []),
        comments=lambda v, **kw: [],
    )
    assert [e.id for e in result.evidence] == ["s1"]
    assert any("competitor" in n.lower() and "HTTP 503" in n for n in result.notes)


def test_run_scout_merges_gathered_evidence_into_the_ideas(monkeypatch):
    def fake_gather(topic, *, deep=False):
        return gather.GatherResult(
            evidence=[Evidence(id="s1", title="calm sleep", url="https://x.test/s", text="search suggestion")],
            notes=["a note"],
        )

    monkeypatch.setattr(gather, "gather_evidence", fake_gather)
    chat = FakeChat(
        {"niches": [{"name": "Calm", "format": "explainer", "why": "Search suggests it.", "evidence_ids": ["s1"]}]}
    )
    report = run_scout("sleep", api_key="k", chat=chat, budget=_budget(), research=True)
    assert report.niches[0].evidence[0].id == "s1"
    assert report.notes == ["a note"]
    assert "calm sleep" in chat.calls[0]


def test_gathered_ids_cannot_silently_replace_a_supplied_source(monkeypatch):
    def fake_gather(topic, *, deep=False):
        return gather.GatherResult(evidence=[Evidence(id="e1", title="x", text="y")], notes=[])

    monkeypatch.setattr(gather, "gather_evidence", fake_gather)
    with pytest.raises(ScoutError, match="share the id e1"):
        run_scout(
            "sleep",
            api_key="k",
            chat=FakeChat({"niches": []}),
            budget=_budget(),
            evidence=[Evidence(id="e1", title="mine", text="t")],
            research=True,
        )


def test_no_key_still_stops_before_any_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("gathering must not run without a key")

    monkeypatch.setattr(gather, "gather_evidence", boom)
    with pytest.raises(ScoutError, match="VS_OPENROUTER_API_KEY"):
        run_scout("sleep", api_key="", research=True)


def test_provider_errors_from_the_llm_stay_plain(monkeypatch):
    class Broken:
        def structured(self, *a, **k):
            raise ProviderError("OpenRouter responded with HTTP 402", retryable=False)

    monkeypatch.setattr(gather, "gather_evidence", lambda t, deep=False: gather.GatherResult([], []))
    with pytest.raises(ScoutError, match="HTTP 402"):
        run_scout("sleep", api_key="k", chat=Broken(), budget=_budget(), research=True)
