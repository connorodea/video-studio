"""Cinematic shot reference-frame approval gate.

Before committing to a full shot or film render, the cinematic method renders (or reuses) a single full-resolution
reference test frame, persists it per tenant, and requires explicit approval before the full render starts.
Callers may bypass the gate with `skip_frame_gate=True` (`--skip-frame-gate`).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

GateStatus = Literal["awaiting_approval", "approved", "rejected"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ShotFrameGate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    tenant_id: str
    shot_id: str
    film_id: str | None = None
    spec_sha256: str
    status: GateStatus = "awaiting_approval"
    frame_path: str
    frame_sha256: str
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    reused_preview: bool = False
    notes: str = ""
    approved_at: str | None = None
    created_at: str = Field(default_factory=_now_iso)
    updated_at: str = Field(default_factory=_now_iso)


class FrameGateError(RuntimeError):
    """Raised when a full shot render is attempted before its reference frame is approved."""


def _gate_dir(data_dir: Path, tenant_id: uuid.UUID, gate_id: uuid.UUID) -> Path:
    return data_dir / "tenants" / str(tenant_id) / "shot_gates" / str(gate_id)


def _gate_state_path(data_dir: Path, tenant_id: uuid.UUID, gate_id: uuid.UUID) -> Path:
    return _gate_dir(data_dir, tenant_id, gate_id) / "gate.json"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _valid_png_dimensions(path: Path, expected: tuple[int, int] | None = None) -> tuple[int, int] | None:
    if not path.is_file():
        return None
    try:
        with Image.open(path) as img:
            dims = (img.width, img.height)
    except OSError:
        return None
    if expected is not None and dims != expected:
        return None
    return dims


def save_gate(data_dir: Path, tenant_id: uuid.UUID, gate: ShotFrameGate) -> ShotFrameGate:
    gid = uuid.UUID(gate.id)
    gate.updated_at = _now_iso()
    path = _gate_state_path(data_dir, tenant_id, gid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(gate.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return gate


def load_gate(data_dir: Path, tenant_id: uuid.UUID, gate_id: uuid.UUID) -> ShotFrameGate | None:
    path = _gate_state_path(data_dir, tenant_id, gate_id)
    if not path.is_file():
        return None
    return ShotFrameGate.model_validate_json(path.read_text(encoding="utf-8"))


def list_gates(
    data_dir: Path,
    tenant_id: uuid.UUID,
    *,
    film_id: str | None = None,
    shot_id: str | None = None,
) -> list[ShotFrameGate]:
    root = data_dir / "tenants" / str(tenant_id) / "shot_gates"
    if not root.is_dir():
        return []
    out: list[ShotFrameGate] = []
    for child in root.iterdir():
        gp = child / "gate.json"
        if not gp.is_file():
            continue
        try:
            g = ShotFrameGate.model_validate_json(gp.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if film_id is not None and g.film_id != film_id:
            continue
        if shot_id is not None and g.shot_id != shot_id:
            continue
        out.append(g)
    out.sort(key=lambda g: g.updated_at, reverse=True)
    return out


def find_matching_gate(
    data_dir: Path,
    tenant_id: uuid.UUID,
    *,
    shot_id: str,
    spec_sha256: str,
    film_id: str | None = None,
) -> ShotFrameGate | None:
    for gate in list_gates(data_dir, tenant_id, film_id=film_id, shot_id=shot_id):
        if gate.spec_sha256 == spec_sha256 and Path(gate.frame_path).is_file():
            return gate
    return None


def prepare_reference_frame(
    data_dir: Path,
    tenant_id: uuid.UUID,
    *,
    shot_id: str,
    spec_sha256: str,
    render_fn: Callable[[Path], Path],
    expected_size: tuple[int, int] | None = None,
    film_id: str | None = None,
    existing_preview: Path | None = None,
) -> ShotFrameGate:
    """Create or reuse a full-resolution test frame gate for a shot.

    Preview reuse precedence:
      1. Existing valid gate for the same `(tenant, film_id, shot_id, spec_sha256)`.
      2. Caller-supplied `existing_preview` PNG if present and matching `expected_size`.
      3. Fresh render via `render_fn(dest_png)`.
    """
    existing = find_matching_gate(data_dir, tenant_id, shot_id=shot_id, spec_sha256=spec_sha256, film_id=film_id)
    if existing is not None and _valid_png_dimensions(Path(existing.frame_path), expected_size) is not None:
        return existing

    gate_id = uuid.uuid4()
    gdir = _gate_dir(data_dir, tenant_id, gate_id)
    gdir.mkdir(parents=True, exist_ok=True)
    dest = gdir / "reference_frame.png"

    reused = False
    if existing_preview is not None and _valid_png_dimensions(existing_preview, expected_size) is not None:
        shutil.copy2(existing_preview, dest)
        reused = True
    else:
        render_fn(dest)

    dims = _valid_png_dimensions(dest)
    if dims is None:
        raise FrameGateError("reference frame render did not produce a valid PNG image")

    gate = ShotFrameGate(
        id=str(gate_id),
        tenant_id=str(tenant_id),
        shot_id=shot_id,
        film_id=film_id,
        spec_sha256=spec_sha256,
        status="awaiting_approval",
        frame_path=str(dest),
        frame_sha256=_sha256_file(dest),
        width=dims[0],
        height=dims[1],
        reused_preview=reused,
    )
    return save_gate(data_dir, tenant_id, gate)


def approve_gate(data_dir: Path, tenant_id: uuid.UUID, gate_id: uuid.UUID, *, notes: str = "") -> ShotFrameGate:
    gate = load_gate(data_dir, tenant_id, gate_id)
    if gate is None:
        raise KeyError("reference frame gate not found")
    gate.status = "approved"
    gate.approved_at = _now_iso()
    if notes:
        gate.notes = notes
    return save_gate(data_dir, tenant_id, gate)


def reject_gate(data_dir: Path, tenant_id: uuid.UUID, gate_id: uuid.UUID, *, notes: str = "") -> ShotFrameGate:
    gate = load_gate(data_dir, tenant_id, gate_id)
    if gate is None:
        raise KeyError("reference frame gate not found")
    gate.status = "rejected"
    gate.approved_at = None
    gate.notes = notes
    return save_gate(data_dir, tenant_id, gate)


def require_approved_or_skip(
    data_dir: Path,
    tenant_id: uuid.UUID,
    *,
    shot_id: str,
    spec_sha256: str,
    film_id: str | None = None,
    skip_frame_gate: bool = False,
) -> ShotFrameGate | None:
    """Return the approved gate (or None when `skip_frame_gate=True`), or raise `FrameGateError`."""
    if skip_frame_gate:
        return None
    gate = find_matching_gate(data_dir, tenant_id, shot_id=shot_id, spec_sha256=spec_sha256, film_id=film_id)
    if gate is None:
        raise FrameGateError(
            "reference frame gate required: render and approve a full-res test frame first, "
            "or pass skip_frame_gate=true"
        )
    if gate.status != "approved":
        raise FrameGateError(
            f"reference frame {gate.id} is {gate.status}; approve it before full render or pass skip_frame_gate=true"
        )
    return gate


def gate_summary(gate: ShotFrameGate) -> dict[str, Any]:
    return {
        "id": gate.id,
        "shot_id": gate.shot_id,
        "film_id": gate.film_id,
        "status": gate.status,
        "spec_sha256": gate.spec_sha256,
        "frame_sha256": gate.frame_sha256,
        "width": gate.width,
        "height": gate.height,
        "reused_preview": gate.reused_preview,
        "notes": gate.notes,
        "approved_at": gate.approved_at,
        "created_at": gate.created_at,
        "updated_at": gate.updated_at,
        "frame_url": f"/v1/films/shots/{gate.id}/frame",
    }
