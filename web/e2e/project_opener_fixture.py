"""Seed the disposable local API database selected by project-opener.spec.ts."""

import json
import os
import sys

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from video_studio.db import StudioProject, Upload, UploadStatus, create_tenant
from video_studio.edit_ops import Edl, Segment


def fixtures() -> dict[str, str]:
    url = make_url(os.environ["E2E_PROJECT_TEST_DATABASE_URL"])
    if url.host not in ("localhost", "127.0.0.1", "::1") or not (url.database or "").startswith("video_studio_test_"):
        raise ValueError("Select a local video_studio_test_ database for the browser fixtures.")
    with Session(create_engine(url)) as db, db.begin():
        owner, owner_key = create_tenant(db, "Project browser test")
        _, other_key = create_tenant(db, "Other browser workspace")
        source = Upload(tenant_id=owner.id, filename="Interview-source.wav", size_bytes=1024, status=UploadStatus.READY)
        db.add(source)
        db.flush()
        ready = StudioProject(
            name="Interview rough cut",
            folder="/Interviews",
            tenant_id=owner.id,
            duration_ms=7000,
            upload_id=source.id,
            transcript={"words": [["Outtake.", 0, 1000], ["Keep", 2000, 2500], ["this.", 2800, 3100]]},
            edl=Edl(7000, (Segment(2000, 5000, 0),), ()).to_json(),
        )
        pending = StudioProject(name="Interview notes", tenant_id=owner.id)
        silent = StudioProject(name="Silent cut", tenant_id=owner.id, transcript={"words": []})
        db.add_all([ready, pending, silent])
        db.flush()
        return {
            "ready": str(ready.id),
            "pending": str(pending.id),
            "silent": str(silent.id),
            "ownerKey": owner_key,
            "otherKey": other_key,
        }


if __name__ == "__main__":
    if sys.stdout.isatty():
        raise SystemExit("Run this helper through the Playwright fixture.")
    json.dump(fixtures(), sys.stdout)
