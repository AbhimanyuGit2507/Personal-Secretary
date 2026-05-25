"""initial foundation schema

Revision ID: 0001_initial_foundation
Revises:
Create Date: 2026-05-23
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0001_initial_foundation"
down_revision = None
branch_labels = None
depends_on = None

ENUMS = {
    "source_type": ("whatsapp", "chrome_extension", "google_history", "manual", "system"),
    "privacy_level": ("metadata_only", "manual_user_text", "import_history"),
    "processing_status": ("pending", "processed", "failed", "ignored"),
    "event_kind": (
        "browser_activity",
        "manual_activity",
        "goal_input",
        "question",
        "reminder_response",
        "google_history_item",
    ),
    "activity_category": (
        "dsa",
        "development",
        "learning",
        "study",
        "fitness",
        "life_admin",
        "rest",
        "distraction",
        "communication",
        "unknown",
    ),
    "classification_method": ("rule", "manual", "llm_pending", "llm"),
    "rule_type": ("domain", "url_contains", "title_contains", "regex"),
    "goal_type": ("learning", "exam", "client_deadline", "habit", "project"),
    "goal_status": ("active", "completed", "paused", "cancelled"),
    "priority": ("low", "medium", "high", "urgent"),
    "session_type": ("study", "work", "fitness", "life", "distraction", "rest", "unknown"),
    "rebuild_reason": (
        "new_event",
        "late_event",
        "import_backfill",
        "manual_backfill",
        "reclassification",
    ),
    "window_status": ("pending", "processing", "completed", "failed"),
    "message_direction": ("inbound", "outbound"),
    "import_type": (
        "google_my_activity_json",
        "google_chrome_history_json",
        "google_youtube_history_json",
        "google_history_csv",
    ),
    "job_status": ("queued", "processing", "completed", "failed"),
    "outbox_channel": ("whatsapp",),
    "outbox_status": ("queued", "sending", "sent", "unknown_after_send", "failed"),
    "queue_outbox_status": ("pending", "published", "failed"),
    "raw_retention_mode": ("max_analytics",),
    "delete_scope": ("all", "raw_payloads", "date_range"),
}


def enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS "citext"')
    op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto"')
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).create(op.get_bind(), checkfirst=True)

    op.create_table(
        "users",
        uuid_pk(),
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("phone_e164", sa.String(32)),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("display_name", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *timestamps(),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint("phone_e164", name="uq_users_phone_e164"),
    )

    op.create_table(
        "refresh_tokens",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "replaced_by_token_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("refresh_tokens.id", ondelete="SET NULL"),
        ),
        sa.Column("user_agent", sa.String(512)),
        sa.Column("ip_address", sa.String(64)),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
    )
    op.create_index(
        "ix_refresh_tokens_user_id_expires_at", "refresh_tokens", ["user_id", "expires_at"]
    )

    op.create_table(
        "user_sources",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_type", enum("source_type"), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(255)),
        sa.Column("api_key_hash", sa.String(128)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *timestamps(),
        sa.UniqueConstraint(
            "user_id", "source_type", "external_id", name="uq_user_sources_user_source_external"
        ),
    )

    op.create_table(
        "raw_events",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_type", enum("source_type"), nullable=False),
        sa.Column("external_event_id", sa.String(255)),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload_encrypted", postgresql.BYTEA(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("confidence", sa.Numeric(4, 3)),
        sa.Column("privacy_level", enum("privacy_level"), nullable=False),
        sa.Column(
            "processing_status", enum("processing_status"), nullable=False, server_default="pending"
        ),
        sa.Column("processing_error", sa.Text()),
        *timestamps(),
    )
    op.create_index(
        "uq_raw_events_source_external_event",
        "raw_events",
        ["source_id", "external_event_id"],
        unique=True,
        postgresql_where=sa.text("external_event_id IS NOT NULL"),
    )
    op.create_index("ix_raw_events_user_id_occurred_at", "raw_events", ["user_id", "occurred_at"])
    op.create_index(
        "ix_raw_events_processing_status_received_at",
        "raw_events",
        ["processing_status", "received_at"],
    )

    op.create_table(
        "behavioral_events",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "raw_event_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("raw_events.id", ondelete="SET NULL"),
        ),
        sa.Column("event_kind", enum("event_kind"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column("title_encrypted", postgresql.BYTEA()),
        sa.Column("url_encrypted", postgresql.BYTEA()),
        sa.Column("domain", sa.String(255)),
        sa.Column("activity_label", sa.String(255)),
        sa.Column("topic", sa.String(255)),
        sa.Column("category", enum("activity_category"), nullable=False),
        sa.Column("productivity_score", sa.Integer()),
        sa.Column("confidence", sa.Numeric(4, 3)),
        sa.Column("classification_method", enum("classification_method"), nullable=False),
        sa.Column("metadata_encrypted", postgresql.BYTEA()),
        *timestamps(),
        sa.CheckConstraint(
            "productivity_score >= 0 AND productivity_score <= 100",
            name="ck_behavioral_events_productivity_score_range",
        ),
        sa.UniqueConstraint("raw_event_id", name="uq_behavioral_events_raw_event_id"),
    )
    op.create_index(
        "ix_behavioral_events_user_id_started_at", "behavioral_events", ["user_id", "started_at"]
    )
    op.create_index(
        "ix_behavioral_events_user_id_domain", "behavioral_events", ["user_id", "domain"]
    )
    op.create_index(
        "ix_behavioral_events_user_id_category", "behavioral_events", ["user_id", "category"]
    )

    op.create_table(
        "classification_rules",
        uuid_pk(),
        sa.Column("rule_type", enum("rule_type"), nullable=False),
        sa.Column("pattern", sa.String(512), nullable=False),
        sa.Column("category", enum("activity_category"), nullable=False),
        sa.Column("topic", sa.String(255)),
        sa.Column("productivity_score", sa.Integer()),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )

    op.create_table(
        "goals",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_event_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("behavioral_events.id", ondelete="SET NULL"),
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description_encrypted", postgresql.BYTEA()),
        sa.Column("topic", sa.String(255)),
        sa.Column("goal_type", enum("goal_type"), nullable=False),
        sa.Column("target_date", sa.Date()),
        sa.Column("status", enum("goal_status"), nullable=False, server_default="active"),
        sa.Column("priority", enum("priority"), nullable=False, server_default="medium"),
        sa.Column("parsed_from_text_encrypted", postgresql.BYTEA()),
        *timestamps(),
        sa.UniqueConstraint("source_event_id", name="uq_goals_source_event_id"),
    )
    op.create_index("ix_goals_user_id_target_date", "goals", ["user_id", "target_date"])
    op.create_index("ix_goals_user_id_status", "goals", ["user_id", "status"])

    op.create_table(
        "activity_sessions",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("session_type", enum("session_type"), nullable=False),
        sa.Column("topic", sa.String(255)),
        sa.Column("category", enum("activity_category"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Numeric(4, 3)),
        sa.Column("reconstruction_method", sa.String(100)),
        sa.Column("summary", sa.Text()),
        sa.Column("rebuild_window_start", sa.DateTime(timezone=True)),
        sa.Column("rebuild_window_end", sa.DateTime(timezone=True)),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
        *timestamps(),
    )
    op.create_index(
        "ix_activity_sessions_user_id_started_at", "activity_sessions", ["user_id", "started_at"]
    )
    op.create_index(
        "ix_activity_sessions_user_id_category", "activity_sessions", ["user_id", "category"]
    )
    op.create_index(
        "ix_activity_sessions_user_id_rebuild_window",
        "activity_sessions",
        ["user_id", "rebuild_window_start", "rebuild_window_end"],
    )

    op.create_table(
        "activity_session_events",
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("activity_sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "behavioral_event_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("behavioral_events.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
    )

    op.create_table(
        "session_rebuild_windows",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("affected_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("affected_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", enum("rebuild_reason"), nullable=False),
        sa.Column("status", enum("window_status"), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        *timestamps(),
        sa.UniqueConstraint(
            "user_id",
            "affected_start",
            "affected_end",
            "reason",
            name="uq_session_rebuild_windows_user_window_reason",
        ),
    )

    op.create_table(
        "whatsapp_messages",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("evolution_message_id", sa.String(255), nullable=False),
        sa.Column("direction", enum("message_direction"), nullable=False),
        sa.Column("message_type", sa.String(100), nullable=False),
        sa.Column("body_encrypted", postgresql.BYTEA()),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivery_status", sa.String(100)),
        sa.Column("raw_payload_encrypted", postgresql.BYTEA()),
        *timestamps(),
        sa.UniqueConstraint(
            "evolution_message_id", name="uq_whatsapp_messages_evolution_message_id"
        ),
    )

    op.create_table(
        "import_jobs",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("import_type", enum("import_type"), nullable=False),
        sa.Column("status", enum("job_status"), nullable=False, server_default="queued"),
        sa.Column("input_filename", sa.String(255), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("events_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("events_ignored", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text()),
        *timestamps(),
    )

    op.create_table(
        "outbox_messages",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", enum("outbox_channel"), nullable=False),
        sa.Column("recipient", sa.String(255), nullable=False),
        sa.Column("template_key", sa.String(255)),
        sa.Column("body_encrypted", postgresql.BYTEA(), nullable=False),
        sa.Column("status", enum("outbox_status"), nullable=False, server_default="queued"),
        sa.Column("provider_message_id", sa.String(255)),
        sa.Column("provider_idempotency_key", sa.String(255)),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        *timestamps(),
    )

    op.create_table(
        "queue_outbox",
        uuid_pk(),
        sa.Column("stream_name", sa.String(100), nullable=False),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", enum("queue_outbox_status"), nullable=False, server_default="pending"),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text()),
        sa.UniqueConstraint("stream_name", "dedupe_key", name="uq_queue_outbox_stream_dedupe"),
    )
    op.create_index(
        "ix_queue_outbox_status_available_at", "queue_outbox", ["status", "available_at"]
    )
    op.create_index("ix_queue_outbox_stream_name_status", "queue_outbox", ["stream_name", "status"])

    op.create_table(
        "privacy_settings",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "raw_retention_mode",
            enum("raw_retention_mode"),
            nullable=False,
            server_default="max_analytics",
        ),
        sa.Column("raw_retention_days", sa.Integer()),
        sa.Column(
            "encrypt_raw_payloads", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "redact_credential_url_params",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )

    op.create_table(
        "data_export_jobs",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", enum("job_status"), nullable=False, server_default="queued"),
        sa.Column("artifact_path", sa.String(1024)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("error_message", sa.Text()),
        *timestamps(),
    )

    op.create_table(
        "data_deletion_jobs",
        uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", enum("job_status"), nullable=False, server_default="queued"),
        sa.Column("delete_scope", enum("delete_scope"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("error_message", sa.Text()),
        *timestamps(),
    )

    op.bulk_insert(
        sa.table(
            "classification_rules",
            sa.column("rule_type"),
            sa.column("pattern"),
            sa.column("category"),
            sa.column("topic"),
            sa.column("productivity_score"),
            sa.column("priority"),
            sa.column("is_active"),
        ),
        [
            {
                "rule_type": "domain",
                "pattern": "leetcode",
                "category": "dsa",
                "topic": "dsa",
                "productivity_score": 90,
                "priority": 10,
                "is_active": True,
            },
            {
                "rule_type": "domain",
                "pattern": "github",
                "category": "development",
                "topic": "development",
                "productivity_score": 85,
                "priority": 20,
                "is_active": True,
            },
            {
                "rule_type": "domain",
                "pattern": "udemy",
                "category": "learning",
                "topic": "learning",
                "productivity_score": 80,
                "priority": 30,
                "is_active": True,
            },
            {
                "rule_type": "url_contains",
                "pattern": "youtube.com/shorts",
                "category": "distraction",
                "topic": "shorts",
                "productivity_score": 5,
                "priority": 5,
                "is_active": True,
            },
            {
                "rule_type": "domain",
                "pattern": "instagram",
                "category": "distraction",
                "topic": "social",
                "productivity_score": 5,
                "priority": 10,
                "is_active": True,
            },
            {
                "rule_type": "title_contains",
                "pattern": "docs",
                "category": "study",
                "topic": "study",
                "productivity_score": 75,
                "priority": 50,
                "is_active": True,
            },
            {
                "rule_type": "domain",
                "pattern": "chatgpt",
                "category": "learning",
                "topic": "ai",
                "productivity_score": 75,
                "priority": 40,
                "is_active": True,
            },
        ],
    )


def downgrade() -> None:
    for table in [
        "data_deletion_jobs",
        "data_export_jobs",
        "privacy_settings",
        "queue_outbox",
        "outbox_messages",
        "import_jobs",
        "whatsapp_messages",
        "session_rebuild_windows",
        "activity_session_events",
        "activity_sessions",
        "goals",
        "classification_rules",
        "behavioral_events",
        "raw_events",
        "user_sources",
        "refresh_tokens",
        "users",
    ]:
        op.drop_table(table)
    for name, values in reversed(ENUMS.items()):
        postgresql.ENUM(*values, name=name).drop(op.get_bind(), checkfirst=True)
