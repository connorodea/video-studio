"""Require actual execution of the existing creative rendering acceptance tests.

Run on an isolated, dependency-installed checkout with test PostgreSQL and
Chromium: uv run --offline python scripts/creative_render_gate.py
This is a targeted prerequisite, not a replacement for scripts/gate.sh.
"""

from collections import Counter
from pathlib import Path

import pytest

REQUIRED = (
    "tests/test_creative_exports.py::test_real_creative_png_and_jpeg_selected_frame",
    "tests/test_chart_render.py::test_chart_selected_png_matches_motion_samples",
    "tests/test_creative_motion_worker.py::test_real_creative_motion_two_pinned_cues",
    "tests/test_motion_audio_stage.py::test_stage_owned_ready_upload_and_cleanup",
    "tests/test_motion_audio_s3_stage.py::test_stage_s3_authorizes_before_get_and_cleans_up",
    "tests/test_motion_audio_prefix.py::test_worker_rejects_mp3_padding_before_capture",
)
PHASES = ("setup", "call", "teardown")


class RequiredExecution:
    def __init__(self, nodeids: tuple[str, ...]):
        self.expected = Counter(nodeids)
        self.collected: Counter[str] = Counter()
        self.reports: Counter[tuple[str, str]] = Counter()
        self.unsuccessful: list[str] = []

    def pytest_collection_finish(self, session):
        self.collected = Counter(item.nodeid for item in session.items)

    def pytest_runtest_logreport(self, report):
        self.reports[report.nodeid, report.when] += 1
        if not report.passed or hasattr(report, "wasxfail"):
            self.unsuccessful.append(f"{report.nodeid} {report.when}: {report.outcome}")

    def pytest_sessionfinish(self, session, exitstatus):
        expected_reports = Counter((nodeid, phase) for nodeid in self.expected for phase in PHASES)
        if self.collected == self.expected and self.reports == expected_reports and not self.unsuccessful:
            return  # Preserve any nonzero pytest exit status (including collection errors).
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line("Creative render gate: required tests did not all execute and pass.")
            for nodeid in sorted(self.expected.keys() | self.collected.keys()):
                if self.collected[nodeid] != self.expected[nodeid]:
                    reporter.write_line(f"  collection mismatch: {nodeid}")
            for nodeid, phase in sorted(expected_reports.keys() | self.reports.keys()):
                if self.reports[nodeid, phase] != expected_reports[nodeid, phase]:
                    reporter.write_line(f"  execution mismatch: {nodeid} {phase}")
            for reason in self.unsuccessful:
                reporter.write_line(f"  {reason}")
        if exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def run_required(nodeids: tuple[str, ...], root: Path) -> int:
    return int(
        pytest.main(
            ["-q", "-o", "addopts=", "-o", "xfail_strict=true", "-m", "not live", "--rootdir", str(root), *nodeids],
            plugins=[RequiredExecution(nodeids)],
        )
    )


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    if Path.cwd() != root:
        raise SystemExit("Run from the repository root.")
    raise SystemExit(run_required(REQUIRED, root))
