from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import dateparser  # type: ignore[import-untyped]
from rapidfuzz import fuzz, process

from app.models.enums import EventKind, GoalType, Priority

_QUESTION_PREFIXES = (
    "what should",
    "show",
    "how productive",
    "what topics",
    "am i",
    "did i",
    "what did i",
)
_TOPIC_ALIASES = (
    "machine learning",
    "ml",
    "backend",
    "frontend",
    "dsa",
    "dbms",
    "gym",
    "dinner",
    "client",
    "client project",
)
_ACTIVITY_PATTERNS: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"^started\s+(?P<activity>.+)$", re.IGNORECASE), None),
    (re.compile(r"^starting\s+(?P<activity>.+)$", re.IGNORECASE), None),
    (re.compile(r"^studying\s+(?P<topic>.+)$", re.IGNORECASE), "studying"),
    (re.compile(r"^working\s+on\s+(?P<topic>.+)$", re.IGNORECASE), "working"),
    (re.compile(r"^going\s+to\s+(?P<topic>.+)$", re.IGNORECASE), "going"),
    (re.compile(r"^finished\s+(?P<activity>.+)$", re.IGNORECASE), None),
    (re.compile(r"^done\s+with\s+(?P<activity>.+)$", re.IGNORECASE), None),
    (re.compile(r"^sleeping\s+now$", re.IGNORECASE), "sleeping"),
    (re.compile(r"^woke\s+up$", re.IGNORECASE), "woke up"),
    (re.compile(r"^at\s+gym$", re.IGNORECASE), "gym"),
)
_GOAL_PATTERNS: tuple[tuple[re.Pattern[str], GoalType], ...] = (
    (
        re.compile(r"^learn\s+(?P<topic>.+?)\s+by\s+(?P<date>.+)$", re.IGNORECASE),
        GoalType.LEARNING,
    ),
    (
        re.compile(
            r"^exam\s+on\s+(?P<date>(?:today|tomorrow|in\s+\d+\s+days|"
            r"next\s+\w+|[a-z]+(?:\s+\d{1,2})?(?:,\s*\d{4})?|"
            r"\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?))\s+(?P<topic>.+)$",
            re.IGNORECASE,
        ),
        GoalType.EXAM,
    ),
    (
        re.compile(r"^(?P<topic>.+?)\s+exam\s+on\s+(?P<date>.+)$", re.IGNORECASE),
        GoalType.EXAM,
    ),
    (
        re.compile(r"^client\s+deadline\s+(?P<date>.+)$", re.IGNORECASE),
        GoalType.CLIENT_DEADLINE,
    ),
    (
        re.compile(r"^(?P<topic>.+?)\s+deadline\s+(?P<date>.+)$", re.IGNORECASE),
        GoalType.PROJECT,
    ),
    (
        re.compile(r"^complete\s+(?P<topic>.+?)\s+by\s+(?P<date>.+)$", re.IGNORECASE),
        GoalType.PROJECT,
    ),
)
_FILLER_WORDS = re.compile(r"\b(?:a|an|the|my|for|now|today)$", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedGoal:
    title: str
    topic: str | None
    goal_type: GoalType
    target_date: datetime | None
    priority: Priority = Priority.MEDIUM


@dataclass(frozen=True)
class ParsedMessage:
    kind: EventKind | None
    activity_label: str | None = None
    topic: str | None = None
    goal: ParsedGoal | None = None
    confidence: float = 0.5
    is_english: bool = True


class EnglishParsingService:
    """Lightweight deterministic English parser for Task 8.

    The implementation intentionally uses local, cheap tooling: `dateparser` resolves
    English relative dates in the user's timezone, and `rapidfuzz` cleans short topic
    labels without calling an LLM.
    """

    def parse_message(
        self, text: str, *, occurred_at: datetime, timezone_name: str
    ) -> ParsedMessage:
        normalized = normalize_text(text)
        if not normalized or not looks_english(normalized):
            return ParsedMessage(kind=None, is_english=False)
        if is_question(normalized):
            return ParsedMessage(kind=EventKind.QUESTION, confidence=0.9)
        goal = self.parse_goal(normalized, occurred_at=occurred_at, timezone_name=timezone_name)
        if goal is not None:
            return ParsedMessage(
                kind=EventKind.GOAL_INPUT,
                activity_label=goal.title,
                topic=goal.topic,
                goal=goal,
                confidence=0.9,
            )
        activity = self.parse_activity(normalized)
        if activity is not None:
            label, topic = activity
            return ParsedMessage(
                kind=EventKind.MANUAL_ACTIVITY,
                activity_label=label,
                topic=topic,
                confidence=0.9,
            )
        return ParsedMessage(kind=None, confidence=0.5)

    def parse_activity(self, text: str) -> tuple[str, str | None] | None:
        for pattern, fixed_label in _ACTIVITY_PATTERNS:
            match = pattern.match(text)
            if not match:
                continue
            captured = match.groupdict().get("topic") or match.groupdict().get("activity")
            label = fixed_label or captured or text
            topic = captured or fixed_label
            if fixed_label in {"sleeping", "woke up"}:
                topic = "sleep"
            cleaned_topic = normalize_topic(topic)
            return normalize_text(label), cleaned_topic
        return None

    def parse_goal(
        self, text: str, *, occurred_at: datetime, timezone_name: str
    ) -> ParsedGoal | None:
        for pattern, goal_type in _GOAL_PATTERNS:
            match = pattern.match(text)
            if not match:
                continue
            groups = match.groupdict()
            raw_topic = groups.get("topic")
            if goal_type is GoalType.CLIENT_DEADLINE and raw_topic is None:
                raw_topic = "client"
            topic = normalize_topic(raw_topic) if raw_topic else None
            raw_date = groups["date"]
            target_at = parse_english_datetime(
                raw_date,
                base=occurred_at,
                timezone_name=timezone_name,
                prefer_future=True,
            )
            if target_at is None:
                return None
            title = _goal_title(goal_type=goal_type, topic=topic)
            return ParsedGoal(title=title, topic=topic, goal_type=goal_type, target_date=target_at)
        return None


def looks_english(text: str) -> bool:
    # V1 explicitly avoids multilingual/Hinglish interpretation. ASCII text is a
    # conservative English gate; non-ASCII scripts become llm_pending upstream.
    return all(ord(char) < 128 for char in text)


def normalize_text(text: str) -> str:
    return " ".join(text.strip().split()).casefold()


def is_question(text: str) -> bool:
    return text.endswith("?") or any(text.startswith(prefix) for prefix in _QUESTION_PREFIXES)


def normalize_topic(topic: str | None) -> str | None:
    if topic is None:
        return None
    cleaned = normalize_text(topic)
    cleaned = _FILLER_WORDS.sub("", cleaned).strip()
    if not cleaned:
        return None
    if cleaned in _TOPIC_ALIASES:
        return cleaned
    best = process.extractOne(cleaned, _TOPIC_ALIASES, scorer=fuzz.WRatio)
    if best is not None and best[1] >= 88:
        return str(best[0])
    return cleaned


def parse_english_datetime(
    expression: str,
    *,
    base: datetime,
    timezone_name: str,
    prefer_future: bool = False,
) -> datetime | None:
    timezone = _timezone(timezone_name)
    local_base = base.astimezone(timezone) if base.tzinfo else base.replace(tzinfo=timezone)
    settings = {
        "RELATIVE_BASE": local_base,
        "TIMEZONE": timezone_name,
        "RETURN_AS_TIMEZONE_AWARE": True,
        "PREFER_DATES_FROM": "future" if prefer_future else "current_period",
    }
    parsed = dateparser.parse(expression, languages=["en"], settings=settings)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone)
    parsed = parsed.astimezone(timezone)
    if re.fullmatch(r"[a-zA-Z]+", expression.strip()):
        parsed = parsed.replace(day=1)
    return cast(datetime, parsed)


def _timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _goal_title(*, goal_type: GoalType, topic: str | None) -> str:
    if goal_type is GoalType.EXAM:
        return f"{topic or 'exam'} exam"
    if goal_type is GoalType.CLIENT_DEADLINE:
        return "client deadline"
    if goal_type is GoalType.LEARNING:
        return f"learn {topic}" if topic else "learning goal"
    return f"complete {topic}" if topic else "project deadline"
