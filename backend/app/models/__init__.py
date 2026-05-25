"""Import all ORM models so Base.metadata is complete."""

from app.models.classification import ClassificationRule
from app.models.communication import OutboxMessage, WhatsAppMessage
from app.models.enums import *  # noqa: F403
from app.models.events import BehavioralEvent, RawEvent
from app.models.goals import Goal
from app.models.imports import ImportJob
from app.models.privacy import DataDeletionJob, DataExportJob, PrivacySetting
from app.models.queue import QueueOutbox
from app.models.sessions import ActivitySession, ActivitySessionEvent, SessionRebuildWindow
from app.models.user import RefreshToken, User, UserSource

__all__ = [
    "ActivitySession",
    "ActivitySessionEvent",
    "BehavioralEvent",
    "ClassificationRule",
    "DataDeletionJob",
    "DataExportJob",
    "Goal",
    "ImportJob",
    "OutboxMessage",
    "PrivacySetting",
    "QueueOutbox",
    "RawEvent",
    "RefreshToken",
    "SessionRebuildWindow",
    "User",
    "UserSource",
    "WhatsAppMessage",
]
