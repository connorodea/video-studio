import json

import httpx
import pytest

from video_studio.research.report import ResearchError, research


def test_research_uses_bounded_request_and_validates_output(monkeypatch):
    monkeypatch.setenv("PERPLEXITY_API_KEY", "test-key")
    report = {
        "title": "Report",
        "summary": "Summary",
        "sections": [
            {
                "heading": "Evidence",
                "content": "Content",
                "confidence": 0.5,
                "sources": [{"title": "Source", "url": "https://example.com/a", "relevance": "Relevant"}],
            }
        ],
        "conclusion": "Conclusion",
        "overall_confidence": 0.5,
    }

    def handler(request):
        payload = json.loads(request.content)
        assert str(request.url) == "https://api.perplexity.ai/v1/agent"
        assert payload["effort"] == "medium"
        assert payload["max_output_tokens"] == 4096
        assert payload["store"] is False
        assert "model" not in payload
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(report)}]}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = research("  Test topic  ", client=client)
    assert result.title == "Report"
    assert str(result.sections[0].sources[0].url) == "https://example.com/a"


def test_research_rejects_missing_key_and_incomplete_result(monkeypatch):
    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    with pytest.raises(ResearchError, match="PERPLEXITY_API_KEY"):
        research("Topic")
    monkeypatch.setenv("PERPLEXITY_API_KEY", "test-key")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "incomplete"}))
    ) as client:
        with pytest.raises(ResearchError, match="did not complete"):
            research("Topic", client=client)


def test_cli_json_is_machine_readable(monkeypatch, capsys):
    from video_studio.cli import main
    from video_studio.research.report import ResearchReport

    report = ResearchReport.model_validate(
        {
            "title": "Report",
            "summary": "Summary",
            "sections": [{"heading": "Evidence", "content": "Content", "confidence": 0.5, "sources": []}],
            "conclusion": "Conclusion",
            "overall_confidence": 0.5,
        }
    )
    monkeypatch.setattr("video_studio.research.report.research", lambda topic, model=None: report)
    assert main(["research", "topic", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "Report"


@pytest.mark.parametrize(
    "payload", [[], {"status": "completed", "output": []}, {"status": "completed", "output": [None]}]
)
def test_research_rejects_malformed_responses_without_exposing_content(monkeypatch, payload):
    monkeypatch.setenv("PERPLEXITY_API_KEY", "test-secret")
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        with pytest.raises(ResearchError) as caught:
            research("Topic", client=client)
    assert "test-secret" not in str(caught.value)
