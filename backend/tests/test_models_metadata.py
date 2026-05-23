from __future__ import annotations

import app.models  # noqa: F401
from app.db.base import Base

EXPECTED_TABLES = {
    "users",
    "refresh_tokens",
    "user_sources",
    "raw_events",
    "behavioral_events",
    "classification_rules",
    "goals",
    "activity_sessions",
    "activity_session_events",
    "session_rebuild_windows",
    "whatsapp_messages",
    "import_jobs",
    "outbox_messages",
    "queue_outbox",
    "privacy_settings",
    "data_export_jobs",
    "data_deletion_jobs",
}


def test_model_metadata_includes_every_schema_table() -> None:
    assert EXPECTED_TABLES <= set(Base.metadata.tables)


def test_metadata_contains_required_indexes_and_constraints() -> None:
    raw_events = Base.metadata.tables["raw_events"]
    raw_index_names = {index.name for index in raw_events.indexes}
    assert "uq_raw_events_source_external_event" in raw_index_names
    assert "ix_raw_events_processing_status_received_at" in raw_index_names

    behavioral_events = Base.metadata.tables["behavioral_events"]
    assert "ix_behavioral_events_user_id_started_at" in {
        index.name for index in behavioral_events.indexes
    }
    assert any(
        constraint.name == "ck_behavioral_events_productivity_score_range"
        for constraint in behavioral_events.constraints
    )

    queue_outbox = Base.metadata.tables["queue_outbox"]
    assert "ix_queue_outbox_status_available_at" in {index.name for index in queue_outbox.indexes}
    assert any(
        constraint.name == "uq_queue_outbox_stream_dedupe"
        for constraint in queue_outbox.constraints
    )
