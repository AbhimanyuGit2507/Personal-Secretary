"""Database enum values used by foundation models."""

from __future__ import annotations

from enum import StrEnum


class SourceType(StrEnum):
    WHATSAPP = "whatsapp"
    CHROME_EXTENSION = "chrome_extension"
    GOOGLE_HISTORY = "google_history"
    MANUAL = "manual"
    SYSTEM = "system"


class PrivacyLevel(StrEnum):
    METADATA_ONLY = "metadata_only"
    MANUAL_USER_TEXT = "manual_user_text"
    IMPORT_HISTORY = "import_history"


class ProcessingStatus(StrEnum):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"
    IGNORED = "ignored"


class EventKind(StrEnum):
    BROWSER_ACTIVITY = "browser_activity"
    MANUAL_ACTIVITY = "manual_activity"
    GOAL_INPUT = "goal_input"
    QUESTION = "question"
    REMINDER_RESPONSE = "reminder_response"
    GOOGLE_HISTORY_ITEM = "google_history_item"


class ActivityCategory(StrEnum):
    DSA = "dsa"
    DEVELOPMENT = "development"
    LEARNING = "learning"
    STUDY = "study"
    FITNESS = "fitness"
    LIFE_ADMIN = "life_admin"
    REST = "rest"
    DISTRACTION = "distraction"
    COMMUNICATION = "communication"
    UNKNOWN = "unknown"


class ClassificationMethod(StrEnum):
    RULE = "rule"
    MANUAL = "manual"
    LLM_PENDING = "llm_pending"
    LLM = "llm"


class RuleType(StrEnum):
    DOMAIN = "domain"
    URL_CONTAINS = "url_contains"
    TITLE_CONTAINS = "title_contains"
    REGEX = "regex"


class GoalType(StrEnum):
    LEARNING = "learning"
    EXAM = "exam"
    CLIENT_DEADLINE = "client_deadline"
    HABIT = "habit"
    PROJECT = "project"


class GoalStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class Priority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class SessionType(StrEnum):
    STUDY = "study"
    WORK = "work"
    FITNESS = "fitness"
    LIFE = "life"
    DISTRACTION = "distraction"
    REST = "rest"
    UNKNOWN = "unknown"


class RebuildReason(StrEnum):
    NEW_EVENT = "new_event"
    LATE_EVENT = "late_event"
    IMPORT_BACKFILL = "import_backfill"
    MANUAL_BACKFILL = "manual_backfill"
    RECLASSIFICATION = "reclassification"


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class WindowStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class MessageDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class ImportType(StrEnum):
    GOOGLE_MY_ACTIVITY_JSON = "google_my_activity_json"
    GOOGLE_CHROME_HISTORY_JSON = "google_chrome_history_json"
    GOOGLE_YOUTUBE_HISTORY_JSON = "google_youtube_history_json"
    GOOGLE_HISTORY_CSV = "google_history_csv"


class OutboxChannel(StrEnum):
    WHATSAPP = "whatsapp"


class OutboxStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    UNKNOWN_AFTER_SEND = "unknown_after_send"
    FAILED = "failed"


class QueueOutboxStatus(StrEnum):
    PENDING = "pending"
    PUBLISHED = "published"
    FAILED = "failed"


class RawRetentionMode(StrEnum):
    MAX_ANALYTICS = "max_analytics"


class DeleteScope(StrEnum):
    ALL = "all"
    RAW_PAYLOADS = "raw_payloads"
    DATE_RANGE = "date_range"
