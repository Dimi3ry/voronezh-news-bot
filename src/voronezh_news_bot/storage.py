"""SQLite-хранилище опубликованных и просмотренных новостей, состояния бота и здоровья лент."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import NewsItem

PUBLICATION_RETRY_DELAYS_SECONDS = (60, 300, 1800, 7200)
MAX_PUBLICATION_ATTEMPTS = len(PUBLICATION_RETRY_DELAYS_SECONDS) + 1


def _serialize_news_item(item: NewsItem) -> str:
    payload = {
        "source_id": item.source_id,
        "source_name": item.source_name,
        "title": item.title,
        "url": item.url,
        "canonical_url": item.canonical_url,
        "guid": item.guid,
        "summary": item.summary,
        "full_text": item.full_text,
        "image_url": item.image_url,
        "categories": item.categories,
        "published_at": item.published_at.isoformat() if item.published_at else None,
        "default_tag": item.default_tag,
        "scope": item.scope,
        "importance_score": item.importance_score,
        "importance_reasons": item.importance_reasons,
        "is_urgent": item.is_urgent,
    }
    return json.dumps(payload, ensure_ascii=False)


class NewsStorage:
    """Потокобезопасное хранилище состояния бота в SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        if str(db_path) != ":memory:":
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS seen_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT NOT NULL UNIQUE,
                    canonical_url TEXT NOT NULL,
                    guid TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    published_at TEXT,
                    created_at TEXT NOT NULL,
                    posted INTEGER NOT NULL DEFAULT 0,
                    telegram_message_id INTEGER,
                    telegram_posted INTEGER NOT NULL DEFAULT 0,
                    vk_posted INTEGER NOT NULL DEFAULT 0,
                    vk_post_id TEXT,
                    vk_error TEXT,
                    max_posted INTEGER NOT NULL DEFAULT 0,
                    max_post_id TEXT,
                    max_error TEXT,
                    importance_score INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_seen_canonical ON seen_items(canonical_url);
                CREATE INDEX IF NOT EXISTS idx_seen_guid ON seen_items(source_id, guid);
                CREATE INDEX IF NOT EXISTS idx_seen_created ON seen_items(created_at);

                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS platform_publications (
                    dedup_key TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    posted INTEGER NOT NULL DEFAULT 0,
                    post_id TEXT,
                    error TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT,
                    item_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (dedup_key, platform)
                );

                CREATE TABLE IF NOT EXISTS source_health (
                    source_id TEXT PRIMARY KEY,
                    last_ok_at TEXT,
                    last_error_at TEXT,
                    last_error TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    last_item_count INTEGER NOT NULL DEFAULT 0,
                    total_posted INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender_user_id INTEGER NOT NULL,
                    sender_name TEXT NOT NULL,
                    text TEXT NOT NULL,
                    photo_file_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_submissions_user_time ON submissions(sender_user_id, created_at);
                """
            )
            cols = {
                str(row["name"])
                for row in self._conn.execute("PRAGMA table_info(seen_items)").fetchall()
            }
            if "importance_score" not in cols:
                self._conn.execute(
                    "ALTER TABLE seen_items ADD COLUMN importance_score INTEGER NOT NULL DEFAULT 0"
                )
            if "summary" not in cols:
                self._conn.execute(
                    "ALTER TABLE seen_items ADD COLUMN summary TEXT NOT NULL DEFAULT ''"
                )
            platform_columns = {
                "telegram_posted": "INTEGER NOT NULL DEFAULT 0",
                "vk_posted": "INTEGER NOT NULL DEFAULT 0",
                "vk_post_id": "TEXT",
                "vk_error": "TEXT",
                "max_posted": "INTEGER NOT NULL DEFAULT 0",
                "max_post_id": "TEXT",
                "max_error": "TEXT",
            }
            for name, column_type in platform_columns.items():
                if name not in cols:
                    self._conn.execute(
                        f"ALTER TABLE seen_items ADD COLUMN {name} {column_type}"
                    )
            if "telegram_posted" in platform_columns:
                self._conn.execute(
                    "UPDATE seen_items SET telegram_posted = posted "
                    "WHERE telegram_posted = 0 AND posted = 1"
                )
            publication_cols = {
                str(row["name"])
                for row in self._conn.execute("PRAGMA table_info(platform_publications)").fetchall()
            }
            publication_migrations = {
                "status": "TEXT NOT NULL DEFAULT 'pending'",
                "attempt_count": "INTEGER NOT NULL DEFAULT 0",
                "next_attempt_at": "TEXT",
                "item_json": "TEXT NOT NULL DEFAULT '{}'",
            }
            for name, column_type in publication_migrations.items():
                if name not in publication_cols:
                    self._conn.execute(
                        f"ALTER TABLE platform_publications ADD COLUMN {name} {column_type}"
                    )
            self._conn.execute(
                """
                UPDATE platform_publications
                SET status = CASE WHEN posted = 1 THEN 'sent' ELSE 'exhausted' END
                WHERE item_json = '{}' AND status = 'pending'
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._conn.close()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        return self._get_state(key, default)

    def set_state(self, key: str, value: str) -> None:
        self._set_state(key, value)

    def _get_state(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM bot_state WHERE key = ?",
                (key,),
            ).fetchone()
            return str(row["value"]) if row else default

    def _set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO bot_state(key, value) VALUES(?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
            self._conn.commit()

    def is_initialized(self) -> bool:
        """Возвращает True, если база уже прошла первичный проход (seed)."""
        if self._get_state("initialized") == "1":
            return True
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM seen_items LIMIT 1").fetchone()
            return row is not None

    def mark_initialized(self) -> None:
        self._set_state("initialized", "1")

    def is_paused(self) -> bool:
        return self._get_state("paused", "0") == "1"

    def set_paused(self, paused: bool) -> None:
        self._set_state("paused", "1" if paused else "0")

    def set_last_poll(self, report_summary: dict[str, Any]) -> None:
        self._set_state("last_poll_at", datetime.now(timezone.utc).isoformat())
        self._set_state("last_poll_summary", json.dumps(report_summary, ensure_ascii=False))

    def has_seen(self, item: NewsItem) -> bool:
        """Проверяет, встречалась ли новость ранее по ключу, URL или GUID."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM seen_items
                WHERE dedup_key = ?
                   OR (canonical_url != '' AND canonical_url = ?)
                   OR (guid != '' AND source_id = ? AND guid = ?)
                LIMIT 1
                """,
                (item.dedup_key, item.canonical_url, item.source_id, item.guid),
            ).fetchone()
            return row is not None

    def get_recent_titles(self, lookback_hours: int = 72) -> list[str]:
        """Возвращает заголовки недавно опубликованных новостей для нечёткой дедупликации."""
        return [str(row["title"]) for row in self.get_recent_posted(lookback_hours)]

    def get_recent_posted(self, lookback_hours: int = 72) -> list[dict[str, Any]]:
        """Возвращает недавно опубликованные новости с кратким анонсом для антидублирования."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT title, summary, source_id, published_at, created_at
                FROM seen_items
                WHERE created_at >= ? AND posted = 1
                ORDER BY id DESC
                LIMIT 400
                """,
                (cutoff,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_posted_since(self, hours: int = 20, limit: int = 30) -> list[dict[str, Any]]:
        """Возвращает опубликованные новости за последние N часов для вечернего дайджеста."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT title, summary, importance_score, created_at
                FROM seen_items
                WHERE posted = 1 AND created_at >= ?
                ORDER BY importance_score DESC, id DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_item(
        self,
        item: NewsItem,
        *,
        posted: bool,
        telegram_message_id: int | None = None,
    ) -> None:
        """Сохраняет новость в БД и обновляет счётчик источника при публикации."""
        now_iso = datetime.now(timezone.utc).isoformat()
        pub_iso = item.published_at.isoformat() if item.published_at else None
        sum_part = (item.summary or "").strip()
        full_part = (item.full_text or "").strip()
        if sum_part and full_part and full_part != sum_part and full_part not in sum_part:
            summary_text = f"{sum_part}\n{full_part}"[:1200]
        else:
            summary_text = (sum_part or full_part)[:1200]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO seen_items(
                    dedup_key, canonical_url, guid, source_id, title,
                    published_at, created_at, posted, telegram_message_id, importance_score, summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedup_key) DO UPDATE SET
                    posted = MAX(seen_items.posted, excluded.posted),
                    telegram_message_id = COALESCE(excluded.telegram_message_id, seen_items.telegram_message_id),
                    importance_score = MAX(seen_items.importance_score, excluded.importance_score),
                    summary = CASE WHEN excluded.summary != '' THEN excluded.summary ELSE seen_items.summary END
                """,
                (
                    item.dedup_key,
                    item.canonical_url,
                    item.guid,
                    item.source_id,
                    item.title,
                    pub_iso,
                    now_iso,
                    1 if posted else 0,
                    telegram_message_id,
                    item.importance_score,
                    summary_text,
                ),
            )
            if posted:
                self._conn.execute(
                    """
                    UPDATE seen_items
                    SET telegram_posted = 1
                    WHERE dedup_key = ?
                    """,
                    (item.dedup_key,),
                )
            if posted:
                self._conn.execute(
                    """
                    INSERT INTO source_health(source_id, total_posted)
                    VALUES (?, 1)
                    ON CONFLICT(source_id) DO UPDATE SET
                        total_posted = source_health.total_posted + 1
                    """,
                    (item.source_id,),
                )
            self._conn.commit()

    def record_source_success(self, source_id: str, item_count: int) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO source_health(
                    source_id, last_ok_at, last_error, consecutive_failures, last_item_count
                ) VALUES (?, ?, NULL, 0, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    last_ok_at = excluded.last_ok_at,
                    last_error = NULL,
                    consecutive_failures = 0,
                    last_item_count = excluded.last_item_count
                """,
                (source_id, now_iso, item_count),
            )
            self._conn.commit()

    def record_source_error(self, source_id: str, error: str) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO source_health(
                    source_id, last_error_at, last_error, consecutive_failures
                ) VALUES (?, ?, ?, 1)
                ON CONFLICT(source_id) DO UPDATE SET
                    last_error_at = excluded.last_error_at,
                    last_error = excluded.last_error,
                    consecutive_failures = source_health.consecutive_failures + 1
                """,
                (source_id, now_iso, error[:300]),
            )
            row = self._conn.execute(
                "SELECT consecutive_failures FROM source_health WHERE source_id = ?",
                (source_id,),
            ).fetchone()
            self._conn.commit()
        return int(row["consecutive_failures"]) if row else 1

    def record_platform_status(
        self,
        item: NewsItem,
        platform: str,
        *,
        posted: bool,
        post_id: str | int | None = None,
        error: str | None = None,
    ) -> None:
        """Обновляет статус конкретной платформы, не влияя на другие."""
        if platform not in {"telegram", "vk", "max"}:
            raise ValueError(f"Неизвестная платформа публикации: {platform}")
        post_id_text = str(post_id).strip() if post_id is not None else None
        error_text = str(error).strip()[:300] if error else None
        item_json = _serialize_news_item(item)
        now = datetime.now(timezone.utc)
        with self._lock:
            current = self._conn.execute(
                """
                SELECT attempt_count FROM platform_publications
                WHERE dedup_key = ? AND platform = ?
                """,
                (item.dedup_key, platform),
            ).fetchone()
            attempt_count = (int(current["attempt_count"]) if current else 0) + 1
            if posted:
                status = "sent"
                next_attempt_at = None
            elif attempt_count >= MAX_PUBLICATION_ATTEMPTS:
                status = "exhausted"
                next_attempt_at = None
            else:
                status = "pending"
                retry_delay = PUBLICATION_RETRY_DELAYS_SECONDS[attempt_count - 1]
                next_attempt_at = (now + timedelta(seconds=retry_delay)).isoformat()
            self._conn.execute(
                """
                INSERT INTO platform_publications(
                    dedup_key, platform, posted, post_id, error, status,
                    attempt_count, next_attempt_at, item_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedup_key, platform) DO UPDATE SET
                    posted = excluded.posted,
                    post_id = CASE WHEN excluded.post_id IS NOT NULL
                                   THEN excluded.post_id
                                   ELSE platform_publications.post_id END,
                    error = excluded.error,
                    status = excluded.status,
                    attempt_count = excluded.attempt_count,
                    next_attempt_at = excluded.next_attempt_at,
                    item_json = excluded.item_json,
                    updated_at = excluded.updated_at
                """,
                (
                    item.dedup_key,
                    platform,
                    1 if posted else 0,
                    post_id_text,
                    error_text,
                    status,
                    attempt_count,
                    next_attempt_at,
                    item_json,
                    now.isoformat(),
                ),
            )
            if platform == "telegram":
                self._conn.execute(
                    """
                    UPDATE seen_items
                    SET telegram_posted = ?, telegram_message_id = COALESCE(?, telegram_message_id)
                    WHERE dedup_key = ?
                    """,
                    (1 if posted else 0, int(post_id) if post_id is not None else None, item.dedup_key),
                )
            elif platform == "vk":
                self._conn.execute(
                    """
                    UPDATE seen_items
                    SET vk_posted = ?, vk_post_id = COALESCE(?, vk_post_id), vk_error = ?
                    WHERE dedup_key = ?
                    """,
                    (1 if posted else 0, post_id_text, error_text, item.dedup_key),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE seen_items
                    SET max_posted = ?, max_post_id = COALESCE(?, max_post_id), max_error = ?
                    WHERE dedup_key = ?
                    """,
                    (1 if posted else 0, post_id_text, error_text, item.dedup_key),
                )
            self._conn.commit()

    def prepare_platform_publication(self, item: NewsItem, platform: str) -> None:
        """Persists a retryable attempt before making the external API request."""
        if platform not in {"telegram", "vk", "max"}:
            raise ValueError(f"Неизвестная платформа публикации: {platform}")
        now = datetime.now(timezone.utc)
        with self._lock:
            current = self._conn.execute(
                """
                SELECT status, attempt_count FROM platform_publications
                WHERE dedup_key = ? AND platform = ?
                """,
                (item.dedup_key, platform),
            ).fetchone()
            if current and str(current["status"]) == "sent":
                raise RuntimeError(f"Публикация {item.dedup_key} уже отправлена в {platform}")
            attempt_count = int(current["attempt_count"]) if current else 0
            if attempt_count >= MAX_PUBLICATION_ATTEMPTS:
                self._conn.execute(
                    """
                    UPDATE platform_publications
                    SET status = 'exhausted', next_attempt_at = NULL, updated_at = ?
                    WHERE dedup_key = ? AND platform = ?
                    """,
                    (now.isoformat(), item.dedup_key, platform),
                )
                self._conn.commit()
                raise RuntimeError(f"Исчерпаны попытки публикации {item.dedup_key} в {platform}")
            retry_delay = PUBLICATION_RETRY_DELAYS_SECONDS[attempt_count]
            self._conn.execute(
                """
                INSERT INTO platform_publications(
                    dedup_key, platform, posted, error, status, attempt_count,
                    next_attempt_at, item_json, updated_at
                ) VALUES (?, ?, 0, NULL, 'pending', ?, ?, ?, ?)
                ON CONFLICT(dedup_key, platform) DO UPDATE SET
                    status = 'pending',
                    next_attempt_at = excluded.next_attempt_at,
                    item_json = excluded.item_json,
                    updated_at = excluded.updated_at
                """,
                (
                    item.dedup_key,
                    platform,
                    attempt_count,
                    (now + timedelta(seconds=retry_delay)).isoformat(),
                    _serialize_news_item(item),
                    now.isoformat(),
                ),
            )
            self._conn.commit()

    def get_due_platform_publications(
        self,
        *,
        now_utc: datetime | None = None,
        limit: int = 100,
    ) -> list[tuple[NewsItem, str]]:
        """Возвращает сохранённые публикации, ожидающие повтора."""
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT platform, item_json
                FROM platform_publications
                WHERE status = 'pending'
                  AND next_attempt_at IS NOT NULL
                  AND next_attempt_at <= ?
                ORDER BY next_attempt_at, updated_at
                LIMIT ?
                """,
                (now.astimezone(timezone.utc).isoformat(), max(1, limit)),
            ).fetchall()
        due: list[tuple[NewsItem, str]] = []
        for row in rows:
            payload = json.loads(str(row["item_json"]))
            published_at = payload.get("published_at")
            if published_at:
                payload["published_at"] = datetime.fromisoformat(str(published_at))
            due.append((NewsItem(**payload), str(row["platform"])))
        return due

    def get_publication_status(self, item: NewsItem) -> dict[str, Any] | None:
        """Возвращает независимые статусы публикации новости по платформам."""
        with self._lock:
            platform_rows = self._conn.execute(
                """
                SELECT platform, posted, post_id, error, status, attempt_count, next_attempt_at
                FROM platform_publications
                WHERE dedup_key = ?
                """,
                (item.dedup_key,),
            ).fetchall()
            row = self._conn.execute(
                """
                SELECT posted, telegram_posted, telegram_message_id,
                       vk_posted, vk_post_id, vk_error,
                       max_posted, max_post_id, max_error
                FROM seen_items
                WHERE dedup_key = ?
                """,
                (item.dedup_key,),
            ).fetchone()
        status = dict(row) if row else {
            "posted": 0,
            "telegram_posted": 0,
            "telegram_message_id": None,
            "vk_posted": 0,
            "vk_post_id": None,
            "vk_error": None,
            "max_posted": 0,
            "max_post_id": None,
            "max_error": None,
            "telegram_status": None,
            "telegram_attempt_count": 0,
            "telegram_next_attempt_at": None,
            "vk_status": None,
            "vk_attempt_count": 0,
            "vk_next_attempt_at": None,
            "max_status": None,
            "max_attempt_count": 0,
            "max_next_attempt_at": None,
        }
        for key in ("telegram", "vk", "max"):
            status[f"{key}_status"] = None
            status[f"{key}_attempt_count"] = 0
            status[f"{key}_next_attempt_at"] = None
        for platform_row in platform_rows:
            platform = str(platform_row["platform"])
            posted = int(platform_row["posted"])
            post_id = platform_row["post_id"]
            error = platform_row["error"]
            status[f"{platform}_posted"] = posted
            status[f"{platform}_status"] = platform_row["status"]
            status[f"{platform}_attempt_count"] = int(platform_row["attempt_count"])
            status[f"{platform}_next_attempt_at"] = platform_row["next_attempt_at"]
            if platform == "telegram":
                status["telegram_message_id"] = post_id
            elif platform == "vk":
                status["vk_post_id"] = post_id
                status["vk_error"] = error
            else:
                status["max_post_id"] = post_id
                status["max_error"] = error
        return status if platform_rows or row else None

    def get_stats(self) -> dict[str, Any]:
        """Возвращает общую статистику и состояние источников."""
        with self._lock:
            counts = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_seen,
                    COALESCE(SUM(CASE WHEN posted = 1 THEN 1 ELSE 0 END), 0) AS total_posted,
                    COALESCE(SUM(CASE WHEN telegram_posted = 1 THEN 1 ELSE 0 END), 0) AS telegram_posted,
                    COALESCE(SUM(CASE WHEN vk_posted = 1 THEN 1 ELSE 0 END), 0) AS vk_posted,
                    COALESCE(SUM(CASE WHEN max_posted = 1 THEN 1 ELSE 0 END), 0) AS max_posted
                FROM seen_items
                """
            ).fetchone()
            health_rows = self._conn.execute(
                """
                SELECT source_id, last_ok_at, last_error_at, last_error,
                       consecutive_failures, last_item_count, total_posted
                FROM source_health
                ORDER BY source_id
                """
            ).fetchall()
            retry_counts = self._conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending,
                    COALESCE(SUM(CASE WHEN status = 'exhausted' THEN 1 ELSE 0 END), 0) AS exhausted
                FROM platform_publications
                """
            ).fetchone()

        return {
            "total_seen": int(counts["total_seen"]) if counts else 0,
            "total_posted": int(counts["total_posted"]) if counts else 0,
            "telegram_posted": int(counts["telegram_posted"]) if counts else 0,
            "vk_posted": int(counts["vk_posted"]) if counts else 0,
            "max_posted": int(counts["max_posted"]) if counts else 0,
            "pending_retries": int(retry_counts["pending"]) if retry_counts else 0,
            "exhausted_retries": int(retry_counts["exhausted"]) if retry_counts else 0,
            "paused": self.is_paused(),
            "last_poll_at": self._get_state("last_poll_at"),
            "sources": [dict(row) for row in health_rows],
        }

    def get_latest_posted_at(self) -> datetime | None:
        """Возвращает UTC-время последнего реально опубликованного поста (posted = 1)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(created_at) AS latest FROM seen_items WHERE posted = 1"
            ).fetchone()
        if not row or not row["latest"]:
            return None
        try:
            dt = datetime.fromisoformat(str(row["latest"]))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None

    def can_submit_from_user(self, sender_user_id: int, *, min_interval_seconds: int = 60) -> bool:
        """Проверяет антиспам-интервал для предложки от одного подписчика."""
        if min_interval_seconds <= 0:
            return True
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(created_at) AS latest FROM submissions WHERE sender_user_id = ?",
                (sender_user_id,),
            ).fetchone()
        if not row or not row["latest"]:
            return True
        try:
            last_dt = datetime.fromisoformat(str(row["latest"]))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - last_dt).total_seconds() >= min_interval_seconds
        except ValueError:
            return True

    def create_submission(
        self,
        sender_user_id: int,
        sender_name: str,
        text: str,
        photo_file_id: str | None = None,
    ) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO submissions(sender_user_id, sender_name, text, photo_file_id, status, created_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (sender_user_id, sender_name, text, photo_file_id, now_iso),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_submission(self, sub_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM submissions WHERE id = ?",
                (sub_id,),
            ).fetchone()
        return dict(row) if row else None

    def resolve_submission(self, sub_id: int, status: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE submissions
                SET status = ?, decided_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (status, now_iso, sub_id),
            )
            self._conn.commit()
            return cur.rowcount > 0
