from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from video_studio import db as models

pytestmark = pytest.mark.db


def test_project_source_upgrade_backfill_downgrade_and_drift(database, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    revision = "studio_project_sources_01"
    assert ScriptDirectory.from_config(cfg).get_heads() == [revision]
    # Run the full chain in a fresh schema so tests using the regular migrated database can run concurrently.
    schema = f"source_migration_{uuid4().hex}"
    admin = models.get_engine()
    with admin.begin() as db:
        db.execute(CreateSchema(schema))
    engine = create_engine(admin.url, connect_args={"options": f"-csearch_path={schema}"})
    monkeypatch.setattr(models, "get_engine", lambda: engine)
    try:
        command.upgrade(cfg, "0034")
        sessions = sessionmaker(engine)
        owner, project, admitted_job, a, b = (uuid4() for _ in range(5))
        published, master = uuid4(), uuid4()
        with sessions.begin() as db:
            db.add(models.Tenant(id=owner, name="legacy private"))
            db.flush()
            for uid in (a, b, master):
                db.add(
                    models.Upload(
                        id=uid,
                        tenant_id=owner,
                        filename="same.mp4",
                        size_bytes=4,
                        received_bytes=4,
                        sha256="a" * 64,
                        status=models.UploadStatus.READY,
                    )
                )
            db.flush()
            db.add(models.StudioProject(id=project, tenant_id=owner, name="Old reservation"))
            db.add(models.StudioProject(id=published, tenant_id=owner, name="Already assembled", upload_id=master))
            db.add(
                models.Job(
                    tenant_id=owner,
                    topic="Already assembled",
                    kind="owned_composition",
                    status=models.JobStatus.SUCCEEDED,
                    result={"master_upload_id": str(master)},
                    options={
                        "project_id": str(published),
                        "_source_pins": {
                            str(a): {"sha256": "a" * 64, "size_bytes": 4},
                            str(b): {
                                "sha256": "b" * 64,
                                "size_bytes": 4,
                            },  # Existing bytes no longer match the receipt.
                        },
                    },
                )
            )
            db.add(
                models.Job(
                    id=admitted_job,
                    tenant_id=owner,
                    topic="Old reservation",
                    kind="owned_composition",
                    options={
                        "project_id": str(project),
                        "_source_pins": {str(uid): {"sha256": "a" * 64, "size_bytes": 4} for uid in (a, b)},
                    },
                )
            )
        command.upgrade(cfg, "head")
        with sessions() as db:
            rows = db.scalars(
                select(models.StudioProjectSource).where(models.StudioProjectSource.project_id == project)
            ).all()
            assert {r.upload_id for r in rows} == {a, b} and len({r.name for r in rows}) == 2
            assert all(r.project_id == project and r.pending_job_id == admitted_job for r in rows)
            completed = db.scalars(
                select(models.StudioProjectSource).where(models.StudioProjectSource.project_id == published)
            ).all()
            assert [(r.upload_id, r.pending_job_id) for r in completed] == [(a, None)]
        command.check(cfg)
        command.downgrade(cfg, "0034")
        assert not inspect(engine).has_table("studio_project_sources")
        assert "ix_studio_projects_upload_id" not in {i["name"] for i in inspect(engine).get_indexes("studio_projects")}
        command.upgrade(cfg, "head")
        command.check(cfg)
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(DropSchema(schema, cascade=True))
