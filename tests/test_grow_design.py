import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "design" / "grow.md"
README = ROOT / "README.md"

REQUIRED_SECTIONS = [
    "## 0. Executive Summary",
    "## 1. Where Grow Sits",
    "## 2. Inputs",
    "## 3. Content Calendar",
    "## 4. Title and Thumbnail Tests",
    "## 5. Posting Cadence",
    "## 6. The Weekly Report",
    "## 7. Guardrails",
    "## 8. First-Run Experience",
    "## 9. Rollout and Acceptance Tests",
    "## 10. Data and Tenant Isolation",
    "## 11. Errors, Untrusted Input and Secrets",
]

# Every reference to an existing Python module must be `path.py:LINE: symbol`, with the full path, the exact
# line, and the symbol on that line. Line numbers that drift are caught here, not in review.
STRICT_CITE = re.compile(r"`(src/video_studio/[^\s`:]+\.py):(\d+): ?([A-Za-z_]\w*)`")
ANY_PY_REF = re.compile(r"[\w/.-]*\w\.py\b")


def _strict_citations(text: str) -> list[tuple[str, int, str]]:
    return [(path, int(line), sym) for path, line, sym in STRICT_CITE.findall(text)]


def _py_references(text: str) -> list[str]:
    # Planned grow/ modules have no line yet, and test files are not code the spec reuses.
    return [ref for ref in ANY_PY_REF.findall(text) if "grow/" not in ref and not ref.startswith("tests/")]


def test_spec_exists_and_names_the_one_setting():
    text = SPEC.read_text()
    assert text.startswith("# Grow"), "spec must start with the Grow title"
    assert "grow my channel" in text, "the single user setting must be named"


def test_spec_has_required_sections_in_order():
    text = SPEC.read_text()
    positions = []
    for heading in REQUIRED_SECTIONS:
        assert heading in text, f"missing section: {heading}"
        positions.append(text.index(heading))
    assert positions == sorted(positions), "sections out of order"


def test_spec_covers_scout_and_site_to_video_ideas():
    text = SPEC.read_text()
    assert "Scout" in text
    assert "Site-to-Video" in text
    assert "docs/design/site-to-video.md" in text


def test_spec_cites_only_existing_modules_outside_new_grow_package():
    text = SPEC.read_text()
    cited = set(re.findall(r"src/video_studio/[A-Za-z0-9_/]+\.py", text))
    assert cited, "spec must name the existing modules it reuses"
    new_package = {p for p in cited if p.startswith("src/video_studio/grow/")}
    assert new_package, "spec must name its planned grow/ modules"
    missing = sorted(p for p in cited - new_package if not (ROOT / p).exists())
    assert missing == [], f"spec cites modules that do not exist: {missing}"


def test_every_python_reference_is_a_full_path_line_symbol_citation():
    text = SPEC.read_text()
    refs = _py_references(text)
    strict = _strict_citations(text)
    assert refs, "spec must cite the existing modules it reuses"
    assert len(refs) == len(strict), (
        f"{len(refs) - len(strict)} module reference(s) are not `path.py:LINE: symbol` citations: "
        f"{sorted(set(refs) - {p for p, _, _ in strict})}"
    )


def test_cited_line_exists_and_names_the_symbol():
    text = SPEC.read_text()
    for path, line, sym in _strict_citations(text):
        target = ROOT / path
        assert target.is_file(), f"cited file is missing: {path}"
        lines = target.read_text().splitlines()
        assert 1 <= line <= len(lines), f"{path}:{line} is outside the file (1..{len(lines)})"
        assert sym in lines[line - 1], f"{path}:{line} does not contain {sym!r}: {lines[line - 1].strip()!r}"


def test_spec_states_the_code_thresholds_it_relies_on():
    text = SPEC.read_text()
    # experiments.summarize gates on impressions per variant, not views (experiments.py:132).
    assert "100 impressions" in text
    assert "100 views" not in text
    # metadata.check_llm_metadata raises Rejected; it does not strip claims (metadata.py:427-431).
    assert "removed, not guessed" not in text


def test_spec_does_not_assume_account_fields_that_do_not_exist():
    text = SPEC.read_text()
    # Tenant has no timezone or email column (db.py:64). The timezone lives on the channel (channels.py:110).
    assert "account's time zone" not in text
    assert "Monday email" not in text


def test_spec_forbids_setup_before_first_video():
    text = SPEC.read_text()
    assert "no settings page" in text.lower()
    assert "no setup" in text.lower()


def test_readme_links_grow_spec():
    assert "docs/design/grow.md" in README.read_text()
