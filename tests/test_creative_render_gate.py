"""Exercise the gate against real pytest sessions without requiring media or DB services."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("def test_required():\n    assert True\n", 0),
        ("def test_required():\n    assert False\n", 1),
        ("import pytest\ndef test_required():\n    pytest.skip('runtime missing')\n", 1),
        ("import pytest\n@pytest.mark.xfail\ndef test_required():\n    assert False\n", 1),
        ("import pytest\n@pytest.mark.xfail(strict=False)\ndef test_required():\n    pass\n", 1),
        ("import pytest\n@pytest.mark.live\ndef test_required():\n    pass\n", 5),
        ("import pytest\n@pytest.fixture\ndef dep():\n    yield\n    assert False\ndef test_required(dep):\n    pass\n", 1),
        ("def test_other():\n    pass\n", 4),
    ],
)
def test_required_execution(tmp_path, body, expected):
    (tmp_path / "test_sample.py").write_text(body)
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = live: live service test\n")
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; from scripts.creative_render_gate import run_required; "
            "raise SystemExit(run_required(('test_sample.py::test_required',), Path.cwd()))",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == expected, proc.stdout + proc.stderr
    if expected:
        assert "required tests did not all execute and pass" in proc.stdout
