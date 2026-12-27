"""Тесты SQLite-хранилища новостей и состояния бота."""

from __future__ import annotations

import tempfile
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

    def test_prune_removes_only_old_dated_items(self) -> None:
        def make(guid: str, published_at: datetime | None) -> NewsItem:
            url = f"https://example.org/{guid}"
            return NewsItem(
                source_id="moe", source_name="МОЁ!", title=guid, url=url,
                canonical_url=url, guid=guid, published_at=published_at,
            )

        dated = make("dated", datetime.now(timezone.utc))
        undated = make("undated", None)
        self.storage.record_item(dated, posted=True)
        self.storage.record_item(undated, posted=False)
        later = datetime.now(timezone.utc) + timedelta(days=15)

        self.assertEqual(self.storage.prune(14), 0)
        self.assertEqual(self.storage.prune(14, now=later), 1)
        self.assertFalse(self.storage.has_seen(dated))
        self.assertTrue(self.storage.has_seen(undated))


if __name__ == "__main__":
    unittest.main()
