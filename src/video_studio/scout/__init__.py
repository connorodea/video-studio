"""Faceless niche scout (UPS-692): one entry point, `video-studio scout`. See niches.py and docs/scout/README.md."""

from video_studio.scout.evidence import Evidence
from video_studio.scout.niches import (
    ScoutError,
    ScoutNiche,
    ScoutReport,
    format_report_lines,
    load_evidence,
    run_scout,
    scout_niches,
)

__all__ = [
    "Evidence",
    "ScoutError",
    "ScoutNiche",
    "ScoutReport",
    "format_report_lines",
    "load_evidence",
    "run_scout",
    "scout_niches",
]
