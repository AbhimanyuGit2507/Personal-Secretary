from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from rapidfuzz import fuzz

from app.models.classification import ClassificationRule
from app.models.enums import ActivityCategory, ClassificationMethod, RuleType, SourceType
from app.services.parsing_service import normalize_text, normalize_topic


@dataclass(frozen=True)
class ClassificationInput:
    source_type: SourceType
    domain: str | None = None
    url: str | None = None
    title: str | None = None
    activity_label: str | None = None
    topic: str | None = None


@dataclass(frozen=True)
class ClassificationResult:
    category: ActivityCategory
    topic: str | None
    productivity_score: int | None
    confidence: Decimal
    method: ClassificationMethod
    matched_rule: ClassificationRule | None = None


class ClassificationRuleRepositoryProtocol(Protocol):
    async def active_rules(self) -> list[ClassificationRule]: ...


_SEED_RULES = (
    (RuleType.DOMAIN, "leetcode", ActivityCategory.DSA, "dsa", 90, 10),
    (RuleType.DOMAIN, "github", ActivityCategory.DEVELOPMENT, "development", 80, 20),
    (RuleType.DOMAIN, "udemy", ActivityCategory.LEARNING, "learning", 75, 30),
    (RuleType.URL_CONTAINS, "youtube.com/shorts", ActivityCategory.DISTRACTION, "shorts", 5, 35),
    (RuleType.DOMAIN, "instagram", ActivityCategory.DISTRACTION, "social media", 5, 36),
    (RuleType.TITLE_CONTAINS, "docs", ActivityCategory.STUDY, "docs", 70, 38),
    (RuleType.DOMAIN, "chatgpt", ActivityCategory.LEARNING, "ai", 75, 40),
)

_TOPIC_CATEGORY_HINTS: tuple[tuple[str, ActivityCategory, int, str], ...] = (
    ("gym", ActivityCategory.FITNESS, 85, "fitness"),
    ("sleep", ActivityCategory.REST, 40, "rest"),
    ("dinner", ActivityCategory.LIFE_ADMIN, 45, "life"),
    ("client", ActivityCategory.DEVELOPMENT, 80, "client project"),
    ("project", ActivityCategory.DEVELOPMENT, 80, "project"),
    ("backend", ActivityCategory.DEVELOPMENT, 85, "backend"),
    ("frontend", ActivityCategory.DEVELOPMENT, 85, "frontend"),
    ("dbms", ActivityCategory.STUDY, 80, "dbms"),
    ("dsa", ActivityCategory.DSA, 90, "dsa"),
    ("ml", ActivityCategory.LEARNING, 80, "machine learning"),
    ("machine learning", ActivityCategory.LEARNING, 80, "machine learning"),
)


class ClassificationService:
    def __init__(self, *, rules: ClassificationRuleRepositoryProtocol | None = None) -> None:
        self.rules = rules

    async def classify(self, value: ClassificationInput) -> ClassificationResult:
        rules = await self._rules()
        matched = first_matching_rule(value, rules)
        base_confidence = _base_confidence(value.source_type)
        if matched is not None:
            return ClassificationResult(
                category=matched.category,
                topic=normalize_topic(matched.topic) or normalize_topic(value.topic),
                productivity_score=matched.productivity_score,
                confidence=min(base_confidence + Decimal("0.030"), Decimal("0.980")),
                method=ClassificationMethod.RULE,
                matched_rule=matched,
            )
        hint = classify_by_topic(value.topic or value.activity_label or value.title)
        if hint is not None:
            category, score, topic = hint
            return ClassificationResult(
                category=category,
                topic=topic,
                productivity_score=score,
                confidence=min(base_confidence + Decimal("0.030"), Decimal("0.980")),
                method=ClassificationMethod.RULE,
            )
        return ClassificationResult(
            category=ActivityCategory.UNKNOWN,
            topic=normalize_topic(value.topic),
            productivity_score=None,
            confidence=Decimal("0.500"),
            method=ClassificationMethod.LLM_PENDING,
        )

    async def _rules(self) -> list[ClassificationRule]:
        if self.rules is not None:
            return await self.rules.active_rules()
        return seed_classification_rules()


def seed_classification_rules() -> list[ClassificationRule]:
    rules: list[ClassificationRule] = []
    for rule_type, pattern, category, topic, score, priority in _SEED_RULES:
        rules.append(
            ClassificationRule(
                rule_type=rule_type,
                pattern=pattern,
                category=category,
                topic=topic,
                productivity_score=score,
                priority=priority,
                is_active=True,
            )
        )
    return rules


def first_matching_rule(
    value: ClassificationInput, rules: list[ClassificationRule]
) -> ClassificationRule | None:
    active_rules = sorted(
        (rule for rule in rules if rule.is_active), key=lambda rule: rule.priority
    )
    for rule in active_rules:
        if rule_matches(rule, value):
            return rule
    return None


def rule_matches(rule: ClassificationRule, value: ClassificationInput) -> bool:
    pattern = normalize_text(rule.pattern)
    domain = normalize_text(value.domain or "")
    url = normalize_text(value.url or "")
    title = normalize_text(value.title or "")
    if rule.rule_type is RuleType.DOMAIN:
        return bool(domain and pattern in domain)
    if rule.rule_type is RuleType.URL_CONTAINS:
        return bool(url and pattern in url)
    if rule.rule_type is RuleType.TITLE_CONTAINS:
        return bool(title and (pattern in title or fuzz.partial_ratio(pattern, title) >= 90))
    if rule.rule_type is RuleType.REGEX:
        return bool(re.search(rule.pattern, " ".join([domain, url, title]), flags=re.IGNORECASE))


def classify_by_topic(text: str | None) -> tuple[ActivityCategory, int, str] | None:
    topic = normalize_topic(text)
    if not topic:
        return None
    for needle, category, score, normalized_topic in _TOPIC_CATEGORY_HINTS:
        if needle in topic or fuzz.partial_ratio(needle, topic) >= 92:
            return category, score, normalized_topic
    return None


def _base_confidence(source_type: SourceType) -> Decimal:
    if source_type is SourceType.CHROME_EXTENSION:
        return Decimal("0.950")
    if source_type in {SourceType.MANUAL, SourceType.WHATSAPP}:
        return Decimal("0.900")
    if source_type is SourceType.GOOGLE_HISTORY:
        return Decimal("0.650")
    return Decimal("0.500")
