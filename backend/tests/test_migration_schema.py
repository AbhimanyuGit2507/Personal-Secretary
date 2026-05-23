from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command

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


def alembic_config(url: str) -> Config:
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config()
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for Alembic integration test",
)
def test_alembic_upgrade_creates_foundation_schema() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    cfg = alembic_config(url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    engine = create_engine(url.replace("+asyncpg", ""))
    try:
        inspector = inspect(engine)
        assert EXPECTED_TABLES <= set(inspector.get_table_names())
        assert "ix_queue_outbox_status_available_at" in {
            idx["name"] for idx in inspector.get_indexes("queue_outbox")
        }
        assert any(
            c["name"] == "ck_behavioral_events_productivity_score_range"
            for c in inspector.get_check_constraints("behavioral_events")
        )
        with engine.connect() as connection:
            assert {"citext", "pgcrypto"} <= {
                row[0] for row in connection.execute(text("select extname from pg_extension"))
            }
            enum_labels = {
                row[0]
                for row in connection.execute(
                    text(
                        "select enumlabel from pg_enum "
                        "join pg_type on pg_enum.enumtypid = pg_type.oid "
                        "where typname = 'activity_category'"
                    )
                )
            }
        assert "development" in enum_labels
    finally:
        engine.dispose()
