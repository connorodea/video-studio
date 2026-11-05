"""Hand the spec's timeline to DaVinci Resolve in one call instead of building it clip by clip.

The call-by-call path (`--finisher resolve`) grades and assembles in Resolve; this one imports the exported
OTIO or FCPXML with `MediaPool.ImportTimelineFromFile`. Needs Resolve Studio running with scripting on.
"""

from __future__ import annotations

from pathlib import Path

from ..resolve import connector


def import_timeline(path: Path, name: str, session=None):
    """Import `path` (.otio or .fcpxml) as timeline `name` into the current Resolve project."""
    session = session or connector.connect()
    pm = session.resolve.GetProjectManager()
    proj = pm.GetCurrentProject() or pm.CreateProject(name)
    if proj is None:
        raise connector.ResolveError("could not open or create a Resolve project")
    tl = proj.GetMediaPool().ImportTimelineFromFile(str(path), {"timelineName": name, "importSourceClips": True})
    if not tl:
        raise connector.ResolveError(f"Resolve refused to import {path.name}")
    return tl
