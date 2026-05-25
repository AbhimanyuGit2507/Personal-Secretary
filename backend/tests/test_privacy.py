from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routes import privacy as privacy_routes
from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.main import create_app
from app.models.enums import DeleteScope, JobStatus
from app.models.privacy import DataExportJob
from app.workers import jobs as worker_jobs
from tests.fakes.session import FakeSession


class FakeQueueOutboxService:
    async def enqueue_maintenance(
        self, session: FakeSession, *, job_type: str, job_id: uuid.UUID
    ) -> SimpleNamespace:
        session.enqueued_maintenance.append((job_type, job_id))
        return SimpleNamespace(id=uuid.uuid4())


class PrivacyStore:
    def __init__(self) -> None:
        self.export_jobs: dict[uuid.UUID, SimpleNamespace] = {}
        self.deletion_jobs: dict[uuid.UUID, SimpleNamespace] = {}


class FakeExportRepo:
    store: PrivacyStore

    def __init__(self, session: Any) -> None:
        self.session = session

    async def create(self, *, user_id: uuid.UUID) -> SimpleNamespace:
        now = datetime.now(UTC)
        job = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=user_id,
            status=JobStatus.QUEUED,
            artifact_path=None,
            expires_at=None,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self.store.export_jobs[job.id] = job
        return job

    async def get_for_user(
        self, *, job_id: uuid.UUID, user_id: uuid.UUID
    ) -> SimpleNamespace | None:
        job = self.store.export_jobs.get(job_id)
        return job if job is not None and job.user_id == user_id else None


class FakeDeletionRepo:
    store: PrivacyStore

    def __init__(self, session: Any) -> None:
        self.session = session

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        now = datetime.now(UTC)
        job = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=kwargs["user_id"],
            status=JobStatus.QUEUED,
            delete_scope=kwargs["delete_scope"],
            started_at=kwargs.get("started_at"),
            ended_at=kwargs.get("ended_at"),
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self.store.deletion_jobs[job.id] = job
        return job

    async def get_for_user(
        self, *, job_id: uuid.UUID, user_id: uuid.UUID
    ) -> SimpleNamespace | None:
        job = self.store.deletion_jobs.get(job_id)
        return job if job is not None and job.user_id == user_id else None


@pytest.fixture()
def privacy_client(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, PrivacyStore, SimpleNamespace]:
    store = PrivacyStore()
    FakeExportRepo.store = store
    FakeDeletionRepo.store = store
    monkeypatch.setattr(privacy_routes, "DataExportJobRepository", FakeExportRepo)
    monkeypatch.setattr(privacy_routes, "DataDeletionJobRepository", FakeDeletionRepo)
    monkeypatch.setattr(privacy_routes, "QueueOutboxService", lambda: FakeQueueOutboxService())

    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )
    app = create_app(settings)

    async def fake_db():
        yield FakeSession()

    current_user = SimpleNamespace(id=uuid.uuid4(), is_active=True)
    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[privacy_routes.get_current_user] = lambda: current_user
    return TestClient(app), store, current_user


def test_privacy_routes_require_authorization() -> None:
    settings = Settings(
        trusted_hosts=["*"],
        cors_origins=["http://localhost:3000"],
        database_url="postgresql+asyncpg://user:pass@localhost:5432/app",
        redis_url="redis://localhost:6379/0",
    )
    app = create_app(settings)

    async def fake_db():
        yield FakeSession()

    app.dependency_overrides[get_db_session] = fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)

    assert client.post("/api/v1/privacy/export").status_code == 401
    assert client.post("/api/v1/privacy/delete", json={"delete_scope": "all"}).status_code == 401


def test_export_and_delete_jobs_are_user_scoped(
    privacy_client: tuple[TestClient, PrivacyStore, SimpleNamespace],
) -> None:
    client, store, current_user = privacy_client

    export_response = client.post("/api/v1/privacy/export")

    assert export_response.status_code == 202
    export_body = export_response.json()
    assert export_body["user_id"] == str(current_user.id)
    assert export_body["status"] == JobStatus.QUEUED.value
    assert uuid.UUID(export_body["id"]) in store.export_jobs

    delete_response = client.post(
        "/api/v1/privacy/delete", json={"delete_scope": DeleteScope.ALL.value}
    )

    assert delete_response.status_code == 202
    delete_body = delete_response.json()
    assert delete_body["user_id"] == str(current_user.id)
    assert delete_body["delete_scope"] == DeleteScope.ALL.value
    assert uuid.UUID(delete_body["id"]) in store.deletion_jobs


def test_date_range_delete_requires_valid_bounds(
    privacy_client: tuple[TestClient, PrivacyStore, SimpleNamespace],
) -> None:
    client, _store, _current_user = privacy_client

    missing_bounds = client.post(
        "/api/v1/privacy/delete", json={"delete_scope": DeleteScope.DATE_RANGE.value}
    )
    assert missing_bounds.status_code == 422

    inverted = client.post(
        "/api/v1/privacy/delete",
        json={
            "delete_scope": DeleteScope.DATE_RANGE.value,
            "started_at": "2026-01-02T00:00:00Z",
            "ended_at": "2026-01-01T00:00:00Z",
        },
    )
    assert inverted.status_code == 422


@pytest.mark.asyncio()
async def test_maintenance_handler_completes_export_job(monkeypatch: pytest.MonkeyPatch) -> None:
    job = DataExportJob(id=uuid.uuid4(), user_id=uuid.uuid4(), status=JobStatus.QUEUED)

    class WorkerSession:
        async def get(self, model: object, job_id: uuid.UUID) -> DataExportJob | None:
            assert model is DataExportJob
            assert job_id == job.id
            return job

    async def fake_complete_export(session: WorkerSession, export_job: DataExportJob) -> None:
        assert session is worker_session
        export_job.status = JobStatus.COMPLETED
        export_job.artifact_path = "/tmp/export.json"

    worker_session = WorkerSession()
    monkeypatch.setattr(worker_jobs, "complete_data_export", fake_complete_export)
    context = worker_jobs.JobContext(
        session=worker_session,  # type: ignore[arg-type]
        message=worker_jobs.JobMessage(
            stream_name="maintenance",
            message_id="1-0",
            outbox_id=None,
            dedupe_key="maintenance:data_export:test",
            payload={"job_type": "data_export", "job_id": str(job.id)},
        ),
    )

    await worker_jobs.maintenance_foundation_handler(context)

    assert job.status is JobStatus.COMPLETED
    assert job.artifact_path == "/tmp/export.json"
