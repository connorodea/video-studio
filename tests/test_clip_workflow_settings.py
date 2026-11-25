"""Workflow recovery exposes only the accepted customer settings."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from video_studio.studio_api import ClipWorkflowOut


@pytest.mark.parametrize("state", ["transcribing", "waiting", "clipping", "succeeded", "failed", "cancelled"])
@pytest.mark.parametrize("style", [None, "retired-style"])
def test_workflow_recovery_settings(state, style):
    settings = {"count": 2, "min_seconds": 11, "max_seconds": 37, "caption_style": style}
    row = SimpleNamespace(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        state=state,
        transcribe_job_id=uuid.uuid4(),
        clips_job_id=None,
        error=None,
        created_at=datetime.now(UTC),
        options={**settings, "internal_marker": "not a customer setting"},
        creation_key="not public",
    )
    view = ClipWorkflowOut.model_validate(row, from_attributes=True)
    app = FastAPI()

    @app.get("/status", response_model=ClipWorkflowOut)
    def status():
        return view

    @app.get("/history", response_model=list[ClipWorkflowOut])
    def history():
        return [view.model_dump()]

    with TestClient(app) as client:
        response = client.get("/status")
        history_response = client.get("/history")
    assert response.status_code == history_response.status_code == 200
    body = response.json()
    assert body["settings"] == settings
    assert "options" not in body and "creation_key" not in body
    assert history_response.json() == [body]
