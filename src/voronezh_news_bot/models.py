"""Модели данных для новостного бота Воронежа."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class FeedSource:
    """Описание одного RSS/Atom источника новостей."""

    id: str
    name: str
    url: str
    enabled: bool = True
    default_tag: str = "Воронеж"
    priority: int = 10
    kind: str = "rss"
    assume_voronezh: bool = False
    scope: str = "local"


@dataclass(slots=True)
class NewsItem:
    """Нормализованная новость из RSS/Atom ленты."""

    source_id: str
    source_name: str
    title: str
    url: str
    canonical_url: str
    guid: str
    summary: str = ""
    full_text: str = ""
    image_url: str | None = None
    categories: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    default_tag: str = "Воронеж"
    scope: str = "local"
    importance_score: int = 0
    importance_reasons: list[str] = field(default_factory=list)
    is_urgent: bool = False

    @property
    def dedup_key(self) -> str:
        """Уникальный ключ для точной дедупликации внутри БД."""
        if self.canonical_url:
            return f"url:{self.canonical_url}"
        if self.guid:
            return f"guid:{self.source_id}:{self.guid}"
        return f"title:{self.source_id}:{self.title.casefold()}"


@dataclass(slots=True)
class CycleReport:
    """Сводный отчёт за один проход сбора и публикации новостей."""

    fetched_sources: int = 0
    failed_sources: int = 0
    total_items: int = 0
    filtered_out: int = 0
    low_importance_skipped: int = 0
    duplicates_skipped: int = 0
    stale_skipped: int = 0
    seeded_skipped: int = 0
    posted: int = 0
    vk_posted: int = 0
    max_posted: int = 0
    paused: bool = False
    quiet_hours: bool = False
    errors: list[str] = field(default_factory=list)
    posted_titles: list[str] = field(default_factory=list)
    posted_items: list[NewsItem] = field(default_factory=list)


@dataclass(slots=True)
class PlatformPublicationResult:
    """Результат независимой публикации новости в Telegram, ВК и MAX."""

    telegram_posted: bool = False
    telegram_message_id: int | None = None
    vk_posted: bool = False
    vk_post_id: str | None = None
    max_posted: bool = False
    max_post_id: str | None = None
    telegram_error_code: int | None = None
    telegram_error_description: str = ""
    errors: list[str] = field(default_factory=list)
