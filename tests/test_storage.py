"""Тесты SQLite-хранилища новостей и состояния бота."""

from __future__ import annotations

import tempfile
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from voronezh_news_bot.models import NewsItem
from voronezh_news_bot.storage import NewsStorage


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.storage = NewsStorage(self.db_path)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmpdir.cleanup()

    def test_record_and_dedup_lookup(self) -> None:
        self.assertFalse(self.storage.is_initialized())

        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже открыли новый мост",
            url="https://riavrn.ru/news/10",
            canonical_url="https://riavrn.ru/news/10",
            guid="guid-10",
            summary="Движение по новому путепроводу уже запущено.",
            full_text="Движение открыто на проспекте Революции и улице Мира.",
            published_at=datetime.now(timezone.utc),
        )
        self.assertFalse(self.storage.has_seen(item))
        self.storage.record_item(item, posted=True, telegram_message_id=555)
        self.assertTrue(self.storage.is_initialized())
        self.assertTrue(self.storage.has_seen(item))
        self.assertEqual(self.storage.get_recent_titles(), ["В Воронеже открыли новый мост"])
        recent_posted = self.storage.get_recent_posted()
        self.assertEqual(len(recent_posted), 1)
        self.assertIn("новому путепроводу", recent_posted[0]["summary"])
        self.assertIn("проспекте Революции", recent_posted[0]["summary"])

        stats = self.storage.get_stats()
        self.assertEqual(stats["total_seen"], 1)
        self.assertEqual(stats["total_posted"], 1)
        self.assertEqual(stats["telegram_posted"], 1)
        self.assertEqual(stats["vk_posted"], 0)
        self.assertEqual(stats["max_posted"], 0)

        self.storage.record_platform_status(item, "vk", posted=True, post_id=900)
        self.storage.record_platform_status(item, "max", posted=False, error="Unauthorized")
        status = self.storage.get_publication_status(item)
        self.assertEqual(status["telegram_posted"], 1)
        self.assertEqual(status["telegram_message_id"], 555)
        self.assertEqual(status["vk_posted"], 1)
        self.assertEqual(status["vk_post_id"], "900")
        self.assertEqual(status["max_posted"], 0)
        self.assertEqual(status["max_error"], "Unauthorized")
        self.assertEqual(status["vk_status"], "sent")
        self.assertEqual(status["max_status"], "pending")
        self.assertEqual(status["max_attempt_count"], 1)

        now = datetime.now(timezone.utc)
        self.assertEqual(self.storage.get_due_platform_publications(now_utc=now + timedelta(seconds=30)), [])
        due = self.storage.get_due_platform_publications(now_utc=now + timedelta(seconds=61))
        self.assertEqual([(queued.guid, platform) for queued, platform in due], [("guid-10", "max")])

    def test_existing_platform_publications_table_is_migrated(self) -> None:
        legacy_path = Path(self.tmpdir.name) / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute(
                """
                CREATE TABLE platform_publications (
                    dedup_key TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    posted INTEGER NOT NULL DEFAULT 0,
                    post_id TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (dedup_key, platform)
                )
                """
            )
            conn.executemany(
                """
                INSERT INTO platform_publications(
                    dedup_key, platform, posted, post_id, error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    ("sent-item", "vk", 1, "123", None, "2026-01-01T00:00:00+00:00"),
                    ("failed-item", "max", 0, None, "old failure", "2026-01-01T00:00:00+00:00"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        migrated = NewsStorage(legacy_path)
        try:
            cols = {
                row["name"]
                for row in migrated._conn.execute("PRAGMA table_info(platform_publications)").fetchall()
            }
            self.assertTrue({"status", "attempt_count", "next_attempt_at", "item_json"}.issubset(cols))
            migrated_rows = migrated._conn.execute(
                "SELECT dedup_key, status FROM platform_publications ORDER BY dedup_key"
            ).fetchall()
            self.assertEqual(
                [(row["dedup_key"], row["status"]) for row in migrated_rows],
                [("failed-item", "exhausted"), ("sent-item", "sent")],
            )
        finally:
            migrated.close()

    def test_prepared_publication_survives_restart_and_retry_budget_is_bounded(self) -> None:
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА",
            title="В Воронеже обновят остановку",
            url="https://riavrn.ru/news/retry-budget",
            canonical_url="https://riavrn.ru/news/retry-budget",
            guid="retry-budget",
        )
        self.storage.prepare_platform_publication(item, "telegram")

        due = self.storage.get_due_platform_publications(
            now_utc=datetime.now(timezone.utc) + timedelta(seconds=61)
        )
        self.assertEqual([(queued.guid, platform) for queued, platform in due], [("retry-budget", "telegram")])

        for attempt in range(5):
            self.storage.record_platform_status(
                item,
                "telegram",
                posted=False,
                error=f"failure {attempt + 1}",
            )
        status = self.storage.get_publication_status(item)
        self.assertEqual(status["telegram_status"], "exhausted")
        self.assertEqual(status["telegram_attempt_count"], 5)
        self.assertEqual(self.storage.get_stats()["pending_retries"], 0)
        self.assertEqual(self.storage.get_stats()["exhausted_retries"], 1)

    def test_pause_and_source_health(self) -> None:
        self.assertFalse(self.storage.is_paused())
        self.storage.set_paused(True)
        self.assertTrue(self.storage.is_paused())

        self.storage.record_source_error("moe", "Timeout")
        self.storage.record_source_error("moe", "Timeout again")
        stats = self.storage.get_stats()
        self.assertEqual(stats["sources"][0]["consecutive_failures"], 2)

        self.storage.record_source_success("moe", 30)
        stats = self.storage.get_stats()
        self.assertEqual(stats["sources"][0]["consecutive_failures"], 0)
        self.assertEqual(stats["sources"][0]["last_item_count"], 30)


if __name__ == "__main__":
    unittest.main()
