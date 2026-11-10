"""Keyless YouTube autocomplete angles for scout: dedupe, filter, rank (UPS-692). Network is a fake."""

from video_studio.scout import niche_research as nr


def test_suggest_parses_the_firefox_shape_and_survives_failure():
    body = '["sleep", ["sleep tips", "sleep music", "  "]]'
    assert nr.youtube_suggest("sleep", fetch=lambda url: body) == ["sleep tips", "sleep music"]

    def broken(url):
        raise OSError("no network")

    assert nr.youtube_suggest("sleep", fetch=broken) == []
    assert nr.youtube_suggest("sleep", fetch=lambda url: "<html>") == []


def test_expand_keeps_the_best_rank_and_one_spelling():
    got = dict(nr.expand_topics({"a": ["Sleep Tips", "sleep music"], "b": ["sleep tips!", "x"]}))
    assert got == {"Sleep Tips": 0, "sleep music": 1, "x": 1}


def test_forbidden_and_blocked_topics_are_removed_and_order_is_deterministic():
    candidates = [("Money habits for students", 0), ("Sleep tips", 1), ("Sleep tips", 3), ("Bad word topic", 0)]
    ranked = nr.rank_topics(candidates, forbidden=["bad word"], blocked={"money habits for students"})
    names = [t for t, _ in ranked]
    assert "Bad word topic" not in names and "Money habits for students" not in names
    assert names == ["Sleep tips", "Sleep tips"]


def test_demand_rank_beats_a_lower_rank_with_equal_wording():
    assert nr.score_topic("calm sleep routine for parents", 0) > nr.score_topic("calm sleep routine for parents", 5)


def test_rpm_terms_are_capped_so_keyword_stuffing_cannot_win():
    assert nr.rpm_boost("money wealth finance income career success") == nr.RPM_BOOST_CAP


def test_suggestions_for_a_topic_are_ranked_with_the_topic_as_seed():
    seen = []

    def fake(seed):
        seen.append(seed)
        return ["calm sleep for parents", "sleep"]

    ranked = nr.suggest_topics("sleep", suggest=fake, forbidden=[])
    assert seen == ["sleep"]
    assert ranked[0][0] == "calm sleep for parents"
