"""Run the research stage live for one topic and optionally record every HTTP exchange as test fixtures.

Usage: uv run python scripts/research_live.py "TOPIC" OUT_DIR [--record FIXTURE_DIR]
Writes research.json and verification.json to OUT_DIR. Needs VS_OPENROUTER_API_KEY; makes live calls.
Recorded OpenRouter requests keep only the response body: the Authorization header is never written.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import httpx

from video_studio.config import Settings
from video_studio.research import GuardrailBlocked, Researcher, from_settings
from video_studio.research.http import USER_AGENT


def recorder(fixture_dir: Path):
    fixture_dir.mkdir(parents=True, exist_ok=True)
    counter = {"n": 0}

    def save(response: httpx.Response) -> None:
        response.read()
        req = response.request
        counter["n"] += 1
        entry = {"method": req.method, "url": str(req.url.copy_with(query=None)), "status": response.status_code}
        if req.method == "GET":
            entry["params"] = dict(req.url.params)
        else:
            entry["request_json"] = json.loads(req.content)
        entry["body"] = response.text
        digest = hashlib.sha256(str(req.url).encode() + req.content).hexdigest()[:10]
        (fixture_dir / f"{counter['n']:03d}_{req.url.host.split('.')[0]}_{digest}.json").write_text(
            json.dumps(entry, indent=1)
        )

    return [save]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("topic")
    ap.add_argument("out")
    ap.add_argument("--record")
    args = ap.parse_args()
    settings = Settings(script_provider="openrouter", research="on")
    researcher = from_settings(settings)
    assert isinstance(researcher, Researcher)
    if args.record:
        hooks = {"response": recorder(Path(args.record))}
        researcher.http._client = httpx.Client(headers={"User-Agent": USER_AGENT}, event_hooks=hooks)
        researcher.chat._client = httpx.Client(event_hooks=hooks)
        researcher.http._cache_dir = None  # record real responses, not cache hits
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    budget = researcher.budget()
    decision = researcher.decide(args.topic, budget)
    print("decision:", decision.active, decision.reason, decision.entities.model_dump() if decision.entities else None)
    if not decision.active:
        return 0
    sheet = researcher.fact_sheet(args.topic, decision.entities, budget)
    (out / "research.json").write_text(sheet.model_dump_json(indent=2))
    for c in sheet.claims:
        print(f"{c.id} [{c.evidence_level}] {c.text} {c.sources}")
    print("dropped:", json.dumps(sheet.dropped_claims, indent=1))
    try:
        result = researcher.script(args.topic, sheet, budget)
        report = result.report
    except GuardrailBlocked as exc:
        report = exc.report
        print("BLOCKED:", exc)
    (out / "verification.json").write_text(json.dumps({**report, "usage": budget.report()}, indent=2))
    for a in report["attempts"]:
        print(f"-- attempt {a['attempt']} coverage {a['coverage']} violations {a['violations']}")
        for r in a["sentences"]:
            print(f"   [{r['action']}/{r['verdict']}] {r['final_text'] or r['text']} {r['claims']}")
    print(f"cost ${budget.spent_usd:.4f}, {len(budget.usage)} llm calls, {researcher.http.requests} http requests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
