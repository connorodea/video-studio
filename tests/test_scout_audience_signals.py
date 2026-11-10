"""Audience signals for scout: objections, requests and resonance from competitor comments (UPS-692).

Every comment is untrusted text written by a stranger. These tests fake the comment source.
"""

from video_studio.scout import audience_signals as asig
from video_studio.scout.monid import MonidError


def test_a_third_person_quiz_pitch_is_promotional():
    assert asig.is_promotional("Amara Lorne archetype quiz tells you everything, go take it")
    assert asig.is_promotional("check out my book, link in bio")
    assert not asig.is_promotional("This made me think about my father for the first time.")


def test_objection_outranks_a_compliment_in_the_same_comment():
    assert asig.classify("great video but the AI voice is unbearable") == "objection"


def test_a_personal_story_with_disagree_is_not_an_objection():
    text = "I just accepted his version because I did not want to deal with the fallout if I disagreed"
    assert asig.classify(text) != "objection"


def test_requests_need_an_actual_ask_not_a_bare_part_two():
    assert asig.classify("Please make a video on shadow work next") == "request"
    assert asig.classify("I am gearing up for part 2 of my life") is None


def test_sanitize_strips_invisible_control_characters():
    assert asig.sanitize("hi\u202e there\u200b  friend") == "hi there friend"
    assert asig.sanitize(None) == ""


def test_clean_drops_owner_posts_promos_short_lines_and_repeats():
    raw = [
        {"comment": "Please make a video on the persona mask next time", "voteCount": 4, "videoId": "v1"},
        {"comment": "please MAKE a video on the persona mask next time!!", "voteCount": 1, "videoId": "v2"},
        {"comment": "Please make a video on the persona mask next time", "authorIsChannelOwner": True},
        {"comment": "Take my archetype quiz at https://spam.example now", "videoId": "v1"},
        {"comment": "too short", "videoId": "v1"},
    ]
    cleaned = asig.clean_comments(raw)
    assert len(cleaned) == 1
    assert cleaned[0]["kind"] == "request" and cleaned[0]["votes"] == 4


def test_signals_group_by_kind_heaviest_first():
    cleaned = [
        {"text": "the AI voice is unbearable honestly", "votes": 1, "kind": "objection"},
        {"text": "the AI voice is unbearable, sorry to say", "votes": 9, "kind": "objection"},
        {"text": "this hit me harder than I expected", "votes": 3, "kind": "resonance"},
    ]
    grouped = asig.extract_signals(cleaned)
    assert [c["votes"] for c in grouped["objections"]] == [9, 1]
    assert len(grouped["resonance"]) == 1 and grouped["requests"] == []


def test_mine_reads_comments_per_video_and_reports_failures():
    def provider(video_id, **_):
        if video_id == "down":
            raise MonidError("provider returned HTTP 402")
        return [{"comment": "Please do a video on shadow work soon", "votes": 2, "videoId": video_id}]

    result = asig.mine(["ok", "down"], provider=provider)
    assert result["comments_fetched"] == 1 and result["comments_kept"] == 1
    assert result["untrusted"] is True
    assert result["errors"] == ["down: provider returned HTTP 402"]
    assert len(result["requests"]) == 1


def test_fetch_comments_caps_the_request_and_asks_one_video_per_call():
    seen = {}

    def call(provider, endpoint, *, body=None, **_):
        seen.update(body=body, provider=provider)
        return [{"comment": "x"}]

    asig.fetch_comments("abc123", max_comments=9999, call=call)
    assert seen["body"]["maxComments"] == asig.MAX_COMMENTS_CEILING
    assert seen["body"]["startUrls"] == [{"url": "https://www.youtube.com/watch?v=abc123"}]
    assert seen["provider"] == "apify"
