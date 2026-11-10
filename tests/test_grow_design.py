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
]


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


def test_spec_forbids_setup_before_first_video():
    text = SPEC.read_text()
    assert "no settings page" in text.lower()
    assert "no setup" in text.lower()


def test_readme_links_grow_spec():
    assert "docs/design/grow.md" in README.read_text()
