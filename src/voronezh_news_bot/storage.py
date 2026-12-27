"""SQLite-хранилище опубликованных и просмотренных новостей, состояния бота и здоровья лент."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import NewsItem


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
                    INSERT INTO source_health(source_id, total_posted)
                    VALUES (?, 1)
                    ON CONFLICT(source_id) DO UPDATE SET
                        total_posted = source_health.total_posted + 1
                    """,
                    (item.source_id,),
                )
            self._conn.commit()

    def prune(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Раз в сутки удаляет старые записи и сжимает файл базы.

        Новости без даты публикации не удаляются: фильтр возраста их не отсекает,
        и после удаления они могли бы выйти повторно.
        """
        now = now or datetime.now(timezone.utc)
        today = now.date().isoformat()
        if retention_days <= 0 or self._get_state("last_prune_date") == today:
            return 0
        cutoff = (now - timedelta(days=retention_days)).isoformat()
        with self._lock:
            deleted = self._conn.execute(
                "DELETE FROM seen_items WHERE created_at < ? AND published_at IS NOT NULL",
                (cutoff,),
            ).rowcount
            deleted += self._conn.execute(
                "DELETE FROM submissions WHERE created_at < ? AND status != 'pending'",
                (cutoff,),
            ).rowcount
            self._conn.commit()
            if deleted:
                self._conn.execute("VACUUM")
        self._set_state("last_prune_date", today)
        return deleted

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

    def get_stats(self) -> dict[str, Any]:
        """Возвращает общую статистику и состояние источников."""
        with self._lock:
            counts = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_seen,
                    COALESCE(SUM(CASE WHEN posted = 1 THEN 1 ELSE 0 END), 0) AS total_posted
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

        return {
            "total_seen": int(counts["total_seen"]) if counts else 0,
            "total_posted": int(counts["total_posted"]) if counts else 0,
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
