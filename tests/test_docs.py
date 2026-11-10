import re
from pathlib import Path

import pytest

from video_studio.api import app
from video_studio.config import Settings

DOC = Path(__file__).resolve().parents[1] / "docs" / "API.md"


def test_every_api_route_is_documented():
    live = {f"{m.upper()} {p}" for p, ops in app.openapi()["paths"].items() for m in ops}
    headings = set(re.findall(r"^### `((?:GET|POST|PUT|PATCH|DELETE) [^`]+)`", DOC.read_text(), re.M))
    assert live - headings == set(), "routes missing from docs/API.md"
    assert headings - live == set(), "docs/API.md documents routes that do not exist"


def test_api_doc_names_the_running_version():
    from video_studio import __version__

    doc = (Path(__file__).parent.parent / "docs/API.md").read_text()
    assert f"API version {__version__})" in doc


PIPELINE_DOC = Path(__file__).resolve().parents[1] / "docs" / "pipeline" / "PIPELINE.md"


@pytest.mark.parametrize(
    ("env", "field"),
    [
        ("VS_DIRECTOR_WRITER_MODEL", "director_writer_model"),
        ("VS_DIRECTOR_JUDGE_MODEL", "director_judge_model"),
        ("VS_DIRECTOR_VISION_MODEL", "director_vision_model"),
        ("VS_DIRECTOR_CHEAP_MODEL", "director_cheap_model"),
        ("VS_ORCHESTRATOR_MODEL", "orchestrator_model"),
    ],
)
def test_pipeline_doc_states_each_director_model_default(env, field):
    default = Settings.model_fields[field].default
    row = next(line for line in PIPELINE_DOC.read_text().splitlines() if f"`{env}`" in line)
    assert f"`{default}`" in row, f"{env} row in PIPELINE.md does not state the default {default}"


def test_pipeline_doc_no_setting_defaults_to_sonnet():
    rows = [line for line in PIPELINE_DOC.read_text().splitlines() if line.startswith("| `VS_")]
    assert rows, "PIPELINE.md has no settings table"
    assert [line for line in rows if "sonnet" in line.lower()] == []


REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_TO_VIDEO_DOC = REPO_ROOT / "docs" / "design" / "site-to-video.md"
PLANNED_PATH_PREFIXES = (
    "src/video_studio/sites/",
    "src/video_studio/sites_api.py",
    "src/video_studio/cli_sites.py",
    "src/video_studio/nexserp/",
    "src/video_studio/commissioning/",
    "src/video_studio/grow/",
    "migrations/versions/0031_sites.py",
    "tests/test_sites_",
)


def test_readme_links_to_site_to_video_design_doc():
    readme = (REPO_ROOT / "README.md").read_text()
    assert "(docs/design/site-to-video.md)" in readme
    assert SITE_TO_VIDEO_DOC.is_file()


def test_design_docs_citations_resolve():
    design_docs = sorted((REPO_ROOT / "docs" / "design").glob("*.md"))
    assert design_docs, "expected at least one docs/design/*.md file"
    cite_re = re.compile(
        r"`((?:src/video_studio/[^\s`:]+|migrations/[^\s`:]+|docs/[^\s`:]+|tests/[^\s`:]+))"
        r"(?::([0-9,-]+))?(?::\s*([a-zA-Z0-9_]+))?`"
    )
    checked = 0
    for doc_path in design_docs:
        for lineno, line in enumerate(doc_path.read_text().splitlines(), 1):
            for match in cite_re.finditer(line):
                rel_path, lines_str, sym = match.group(1), match.group(2), match.group(3)
                if (
                    any(rel_path.startswith(p) for p in PLANNED_PATH_PREFIXES)
                    or "*" in rel_path
                    or "{" in rel_path
                    or "<" in rel_path
                ):
                    continue
                target = REPO_ROOT / rel_path
                assert target.exists(), f"{doc_path.name}:{lineno} cites missing path {rel_path}"
                if target.is_dir():
                    checked += 1
                    continue
                file_lines = target.read_text().splitlines()
                if lines_str:
                    for part in lines_str.split(","):
                        start, end = map(int, part.split("-")) if "-" in part else (int(part), int(part))
                        assert 1 <= start <= end <= len(file_lines), (
                            f"{doc_path.name}:{lineno} {rel_path}:{part} out of bounds (1..{len(file_lines)})"
                        )
                        if sym:
                            window = "\n".join(file_lines[max(0, start - 2) : min(len(file_lines), end + 2)])
                            assert sym in window, (
                                f"{doc_path.name}:{lineno} symbol {sym!r} not found at {rel_path}:{part}"
                            )
                checked += 1
    assert checked >= 50


def test_site_to_video_similarity_guard_and_brand_bypasses():
    text = SITE_TO_VIDEO_DOC.read_text()
    blocks = re.findall(r"```python\n(.*?)```", text, re.S)
    guard_code = next(b for b in blocks if "def check_script_similarity" in b)
    ns: dict = {}
    exec(guard_code, ns)  # noqa: S102 - executes the design doc's own reference snippet in test
    check = ns["check_script_similarity"]

    sources = {
        "https://example.org/study": (
            "randomized trial showed magnesium glycinate reduced sleep onset latency by twelve minutes in adults"
        )
    }

    # 1. Original script passes.
    ok = check(
        script_text="Clinical trials show magnesium supplementation helps adults fall asleep faster at night.",
        source_texts_by_url=sources,
        forbidden_brand_terms=("Forbes", "forbes.com"),
    )
    assert ok.passed is True
    assert ok.brand_violations == ()

    # 2. 8+ contiguous word copy fails.
    copied = check(
        script_text="A randomized trial showed magnesium glycinate reduced sleep onset latency in patients.",
        source_texts_by_url=sources,
        forbidden_brand_terms=("Forbes",),
    )
    assert copied.passed is False
    assert copied.max_contiguous_words >= 8

    # 3. Direct and obfuscated brand mentions (zero-width, fullwidth, Cyrillic, hyphenated, spaced) all fail.
    for probe in ("Forbes", "forbes.com", "For\u200bbes", "ＦＯＲＢＥＳ", "Forb\u0435s", "f-o-r-b-e-s", "F orbes"):
        res = check(
            script_text=f"According to {probe}, retirement savers should review tax brackets annually.",
            source_texts_by_url=sources,
            forbidden_brand_terms=("Forbes",),
        )
        assert res.passed is False, f"brand probe {probe!r} was not blocked"
        assert res.brand_violations == ("Forbes",)
