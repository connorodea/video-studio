"""`schemas/production.schema.json`, generated from the models. `au spec schema` rewrites it; a test checks it is current."""

from __future__ import annotations

import json
from pathlib import Path

from .models import SPEC_VERSION, DirectorBeat, DirectorSubmission, Production

ID = "https://github.com/connorodea/AnimationUnlimited/schemas/production.schema.json"
PATH = Path(__file__).resolve().parents[4] / "services" / "animation" / "schemas" / "production.schema.json"


def production_schema() -> dict:
    s = Production.model_json_schema(by_alias=True)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": ID,
        "title": f"AnimationUnlimited production spec {SPEC_VERSION}",
        "description": "One video: project meta, format, style, voice, music, assets, beats, render targets, provenance.",
        **s,
    }


def inline(node, defs: dict):
    """Inline `$ref`s and drop `title`/`default` noise: chat-tool parameters travel best as one flat schema."""
    if isinstance(node, dict):
        if "$ref" in node:
            return inline(defs[node["$ref"].rsplit("/", 1)[-1]], defs)
        if "anyOf" in node:  # Optional[X] -> X: absence already means "not given"
            rest = [n for n in node["anyOf"] if n != {"type": "null"}]
            if len(rest) == 1:
                return inline(rest[0], defs)
        return {
            k: ({n: inline(x, defs) for n, x in v.items()} if k == "properties" else inline(v, defs))
            for k, v in node.items()
            if k not in ("title", "default", "$defs", "additionalProperties")
        }
    if isinstance(node, list):
        return [inline(v, defs) for v in node]
    return node


def director_schema() -> dict:
    """The JSON Schema of what the director submits (the creative fields of the spec), refs inlined."""
    s = DirectorSubmission.model_json_schema()
    return inline(s, s.get("$defs", {}))


def beat_schema() -> dict:
    s = DirectorBeat.model_json_schema()
    return inline(s, s.get("$defs", {}))


def render() -> str:
    return json.dumps(production_schema(), indent=2, ensure_ascii=False) + "\n"


def write(path: Path = PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render())
    return path
