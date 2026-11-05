"""Templates: partial spec documents with `extends` inheritance and `{{variables}}`.

  format preset  ->  template  ->  episode
  (base)             (extends X)   (extends Y, adds title, beats)

A document may carry three authoring keys that never reach the finished spec:

  "extends":   name of a template, or a path to a .json file (relative to the document)
  "variables": {"topic": {"type": "string", "required": true, "description": "..."},
                "chapters": {"type": "integer", "default": 12}}
  "template":  {"name": ..., "description": ...}   (free-form notes)

Merging walks the chain root first: objects merge key by key, anything else (lists, numbers, null)
in the child replaces the parent. `{{name}}` in any string is replaced after merging; a string that
is exactly `{{name}}` takes the variable's declared type (integer, number, boolean, string).
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from ..env import get as env_get
from .models import Production

BUILTIN = Path(__file__).parent / "templates"
SUFFIX = ".template.json"
META = ("extends", "variables", "template", "$schema")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}


class SpecError(RuntimeError):
    """A spec or template that cannot be used; the message says what to fix."""


def search_dirs(extra: list[Path] | None = None) -> list[Path]:
    env = [Path(p) for p in env_get("AU_TEMPLATES", "").split(os.pathsep) if p]
    return [*(extra or []), *env, Path("templates"), BUILTIN]


def names() -> list[str]:
    seen: dict[str, None] = {}
    for d in search_dirs():
        for p in sorted(d.glob(f"*{SUFFIX}")) if d.is_dir() else []:
            seen.setdefault(p.name[: -len(SUFFIX)])
    return sorted(seen)


def find(ref: str, base: Path | None = None) -> Path:
    """A template by name or a document by path. Paths are tried relative to `base` (the extending file)."""
    looks_like_path = "/" in ref or ref.endswith(".json")
    if looks_like_path:
        for p in ([base / ref] if base else []) + [Path(ref)]:
            if p.is_file():
                return p
    else:
        for d in search_dirs([base] if base else None):
            p = d / f"{ref}{SUFFIX}"
            if p.is_file():
                return p
    raise SpecError(f"unknown template '{ref}'. Available: {', '.join(names()) or 'none'}")


def read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise SpecError(f"{path}: not valid JSON ({e})") from e
    if not isinstance(doc, dict):
        raise SpecError(f"{path}: the top level must be a JSON object")
    if "spec_version" not in doc and "extends" not in doc and "format" not in doc and "motions" in doc:
        from .convert import doc_from_format  # a legacy format preset (the old formats/*.json shape)

        return doc_from_format(doc)
    return doc


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def chain(source: Path | dict, base: Path | None = None, stack: tuple[str, ...] = ()) -> list[dict]:
    """Documents from the root ancestor down to `source` itself."""
    if isinstance(source, Path):
        key = str(source.resolve())
        if key in stack:
            raise SpecError("extends cycle: " + " -> ".join([*stack, key]))
        doc, here, stack = read(source), source.parent, (*stack, key)
    else:
        doc, here = source, base
    parent = doc.get("extends")
    if parent is None:
        return [doc]
    if not isinstance(parent, str):
        raise SpecError("`extends` must be a template name or a path")
    return [*chain(find(parent, here), None, stack), doc]


def declared(docs: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for d in docs:
        for name, spec in (d.get("variables") or {}).items():
            out[name] = {**out.get(name, {}), **(spec if isinstance(spec, dict) else {"default": spec})}
    return out


def _typed(name: str, spec: dict, value):
    kind = spec.get("type", "string")
    if kind not in TYPES:
        raise SpecError(f"variable '{name}': unknown type '{kind}' (use {', '.join(TYPES)})")
    if isinstance(value, str) and kind != "string":
        try:
            return {"integer": int, "number": float, "boolean": lambda s: {"true": True, "false": False}[s.lower()]}[
                kind
            ](value)
        except (ValueError, KeyError):
            raise SpecError(f"variable '{name}' must be {kind}, got '{value}'") from None
    if kind == "string" and not isinstance(value, str):
        return str(value)
    return value


def values(decl: dict[str, dict], given: dict) -> dict:
    """Final variable values: given or default, typed; every problem reported together."""
    problems = [
        f"unknown variable '{k}' (declared: {', '.join(sorted(decl)) or 'none'})" for k in given if k not in decl
    ]
    out = {}
    for name, spec in decl.items():
        if name in given:
            src = given[name]
        elif "default" in spec:
            src = spec["default"]
        elif spec.get("required", True):
            problems.append(
                f"variable '{name}' is required" + (f" ({spec['description']})" if spec.get("description") else "")
            )
            continue
        else:
            continue
        try:
            out[name] = _typed(name, spec, src)
        except SpecError as e:
            problems.append(str(e))
    if problems:
        raise SpecError("; ".join(problems))
    return out


def substitute(node, vals: dict, problems: list[str], path: str = ""):
    if isinstance(node, dict):
        return {k: substitute(v, vals, problems, f"{path}.{k}" if path else k) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute(v, vals, problems, f"{path}[{i}]") for i, v in enumerate(node)]
    if not isinstance(node, str) or "{{" not in node:
        return node
    whole = PLACEHOLDER.fullmatch(node.strip())
    if whole:
        if whole[1] not in vals:
            problems.append(f"{path}: undefined variable '{whole[1]}'")
            return node
        return vals[whole[1]]

    def one(m):
        if m[1] not in vals:
            problems.append(f"{path}: undefined variable '{m[1]}'")
            return m[0]
        return str(vals[m[1]])

    return PLACEHOLDER.sub(one, node)


def resolve(source: Path | str | dict, variables: dict | None = None, base: Path | None = None) -> dict:
    """The flattened document: parents merged in, variables filled in, authoring keys removed."""
    if isinstance(source, str):
        source = find(source)
    docs = chain(source, base)
    merged: dict = {}
    for d in docs:
        merged = deep_merge(merged, {k: v for k, v in d.items() if k not in ("extends", "variables", "template")})
    vals = values(declared(docs), variables or {})
    problems: list[str] = []
    out = substitute(merged, vals, problems)
    if problems:
        raise SpecError("; ".join(problems))
    out.pop("$schema", None)
    return out


# --- validation ----------------------------------------------------------------------------------
def _fmt_errors(e: ValidationError) -> str:
    lines = []
    for err in e.errors():
        where = ".".join(str(p) for p in err["loc"]) or "(document)"
        lines.append(f"{where}: {err['msg']}")
    return "\n".join(lines)


def validate(doc: dict, partial: bool = False) -> Production | dict:
    """A spec must satisfy the whole model. A template (`partial`) is checked section by section."""
    doc = {k: v for k, v in doc.items() if k != "$schema"}
    if not partial:
        try:
            return Production.model_validate(doc)
        except ValidationError as e:
            raise SpecError(_fmt_errors(e)) from e
    fields = {f.alias or n: f for n, f in Production.model_fields.items()}
    problems = []
    for key, value in doc.items():
        if key not in fields:
            problems.append(f"{key}: unknown section")
            continue
        if key == "project" and isinstance(value, dict):
            value = {"title": "(untitled)", **value}
        try:
            TypeAdapter(fields[key].annotation).validate_python(value)
        except ValidationError as e:
            problems.extend(f"{key}.{line}" for line in _fmt_errors(e).splitlines())
    if problems:
        raise SpecError("\n".join(problems))
    return doc


def load(source: Path | str, variables: dict | None = None) -> Production:
    """A finished episode: resolve inheritance and variables, then validate against the schema."""
    return validate(resolve(Path(source) if Path(str(source)).is_file() else source, variables))
