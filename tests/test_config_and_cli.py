"""Тесты загрузки конфигурации (.env, sources.json) и CLI-флагов."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voronezh_news_bot.cli import main
from voronezh_news_bot.config import load_settings, load_sources


class ConfigAndCLITests(unittest.TestCase):
    def test_load_settings_from_env_file_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join([
                    'TELEGRAM_BOT_TOKEN="987654:REAL_TOKEN"',
                    "TELEGRAM_CHANNEL_ID=@vrn_channel",
                    "TELEGRAM_ADMIN_IDS=111, 222",
                    "VORONEZH_SCOPE=region",
                    "POLL_INTERVAL_SECONDS=120",
                    "SEND_IMAGES=false",
                ]),
                encoding="utf-8",
            )
            keys = (
                "TELEGRAM_BOT_TOKEN",
                "TELEGRAM_CHANNEL_ID",
                "TELEGRAM_ADMIN_IDS",
                "VORONEZH_SCOPE",
                "POLL_INTERVAL_SECONDS",
                "SEND_IMAGES",
            )
            clean_env = {k: v for k, v in os.environ.items() if k not in keys}
            with patch.dict(os.environ, clean_env, clear=True):
                settings = load_settings(env_file)
                self.assertEqual(settings.telegram_bot_token, "987654:REAL_TOKEN")
                self.assertEqual(settings.telegram_channel_id, "@vrn_channel")
                self.assertEqual(settings.telegram_admin_ids, (111, 222))
                self.assertEqual(settings.voronezh_scope, "region")
                self.assertEqual(settings.min_importance_score, 2)
                self.assertEqual(settings.poll_interval_seconds, 120)
                self.assertFalse(settings.send_images)
                self.assertFalse(settings.include_source)
                self.assertFalse(settings.include_timestamp)
                self.assertTrue(settings.enable_morning_brief)
                self.assertTrue(settings.enable_evening_digest)
                self.assertTrue(settings.enable_holiday_posts)
                self.assertTrue(settings.enable_submissions)
                self.assertTrue(settings.enable_branded_cards)
                self.assertTrue(settings.enable_photo_watermark)
                self.assertTrue(settings.alert_on_errors)
                self.assertEqual(settings.source_alert_threshold, 3)
                self.assertEqual(settings.http_timeout_seconds, 28)
                self.assertEqual(settings.http_retries, 2)
                self.assertEqual(settings.quiet_hours_start, 0)
                self.assertEqual(settings.quiet_hours_end, 6)
                self.assertTrue(settings.enable_low_importance_fallback)
                self.assertEqual(settings.fallback_min_score, 1)
                self.assertEqual(settings.fallback_idle_minutes, 180)
                self.assertEqual(settings.max_posts_per_cycle, 1)
                self.assertTrue(settings.include_national_news)
                self.assertEqual(settings.national_min_importance_score, 5)
                self.assertEqual(settings.national_max_age_hours, 24)

    def test_quiet_hours_can_be_disabled_or_customized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join([
                    "QUIET_HOURS_START=off",
                    "QUIET_HOURS_END=off",
                ]),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                settings = load_settings(env_file, require_telegram=False)
                self.assertIsNone(settings.quiet_hours_start)
                self.assertIsNone(settings.quiet_hours_end)

            env_file.write_text("QUIET_HOURS_START=25\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError):
                    load_settings(env_file, require_telegram=False)

    def test_load_settings_rejects_placeholder_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("TELEGRAM_BOT_TOKEN=\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError):
                    load_settings(env_file, require_telegram=True)

    def test_load_sources_orders_by_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_file = Path(tmp) / "sources.json"
            src_file.write_text(
                json.dumps([
                    {"id": "b", "name": "B", "url": "https://b.test/rss", "priority": 5},
                    {"id": "a", "name": "A", "url": "https://a.test/rss", "priority": 1},
                ]),
                encoding="utf-8",
            )
            loaded = load_sources(src_file)
            self.assertEqual([s.id for s in loaded], ["a", "b"])

    def test_repo_sources_json_includes_expanded_official_and_sport_feeds(self) -> None:
        loaded = load_sources(Path("sources.json"))
        ids = {src.id for src in loaded}
        self.assertTrue({"vk_mchs36", "vk_mvd36", "vk_fakel", "vk_buran"}.issubset(ids))
        national_ids = {src.id for src in loaded if src.scope == "national"}
        self.assertTrue({"tass", "ria", "interfax", "rg", "rbc"}.issubset(national_ids))

    def test_cli_dry_run_with_missing_env_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dry.db"
            sources_path = Path(tmp) / "sources.json"
            sources_path.write_text("[]", encoding="utf-8")
            with patch.dict(os.environ, {"DB_PATH": str(db_path)}, clear=False):
                rc = main(["--dry-run", "--sources", str(sources_path), "--env", str(Path(tmp) / "missing.env")])
            self.assertEqual(rc, 0)
            self.assertTrue(db_path.exists())


if __name__ == "__main__":
    unittest.main()
