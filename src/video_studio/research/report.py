"""Bounded, reviewable research reports from the Perplexity Agent API.

Source URLs and model confidence estimates are unverified suggestions. They do
not replace the existing research fact-checking pipeline.
"""

import os

import httpx
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError


class ReportSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=500)
    url: HttpUrl
    relevance: str = Field(max_length=1000)


class ReportSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str = Field(min_length=1, max_length=500)
    content: str = Field(min_length=1, max_length=20000)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    sources: list[ReportSource] = Field(max_length=30)


class ResearchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=20000)
    sections: list[ReportSection] = Field(min_length=1, max_length=20)
    conclusion: str = Field(min_length=1, max_length=20000)
    overall_confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class ResearchError(Exception):
    """Research failed without exposing credentials or provider output."""


def research(topic: str, *, model: str | None = None, client: httpx.Client | None = None) -> ResearchReport:
    topic = topic.strip()
    if not topic or len(topic) > 2000:
        raise ResearchError("The topic must contain 1 to 2000 characters.")
    key = os.environ.get("PERPLEXITY_API_KEY", "").strip()
    if not key:
        raise ResearchError("Set PERPLEXITY_API_KEY to use research.")
    if model is not None and (not model.strip() or len(model) > 200):
        raise ResearchError("The model name must contain 1 to 200 characters.")
    payload = {
        "effort": "medium",
        "input": "Research the following topic. Cite sources for each section and report uncertainty. Topic: " + topic,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "research_report", "schema": ResearchReport.model_json_schema()},
        },
        "max_output_tokens": 4096,
        "store": False,
    }
    if model:
        payload["model"] = model
    own_client = client is None
    http = client or httpx.Client(timeout=120, follow_redirects=False)
    try:
        response = http.post(
            "https://api.perplexity.ai/v1/agent", headers={"Authorization": f"Bearer {key}"}, json=payload
        )
        response.raise_for_status()
        data = response.json()
        if data.get("status") != "completed":
            raise ResearchError("Research did not complete.")
        parts = [
            part["text"]
            for item in data.get("output", [])
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        ]
        if len(parts) != 1:
            raise ResearchError("Research returned an invalid report.")
        return ResearchReport.model_validate_json(parts[0])
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
        raise ResearchError("Research failed or returned an invalid report.") from exc
    finally:
        if own_client:
            http.close()
