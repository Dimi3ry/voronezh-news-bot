"""Тесты утренней сводки, вечернего дайджеста и расписания рубрик."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path
from unittest.mock import patch

from voronezh_news_bot.bot import VoronezhNewsBot
from voronezh_news_bot.config import Settings
from voronezh_news_bot.digest import (
    WeatherSummary,
    build_evening_digest,
    build_holiday_post,
    build_morning_brief,
    format_evening_digest,
    get_holiday_for_date,
    is_evening_digest_window,
    is_holiday_post_window,
    is_morning_brief_window,
    is_quiet_hours,
    orthodox_easter_date,
)
from voronezh_news_bot.models import FeedSource, NewsItem
from voronezh_news_bot.storage import NewsStorage


class _EmptyFetcher:
    def fetch_all(self, sources):
        return [], {s.id: [] for s in sources if s.enabled}, {}


class _FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.photos: list[tuple[str, bytes, str, str]] = []

    def send_message(self, chat_id, text, **kwargs) -> int:
        self.sent.append((str(chat_id), text))
        return len(self.sent)

    def send_photo_bytes(self, chat_id, photo_bytes, filename, caption, **kwargs) -> int:
        self.photos.append((str(chat_id), photo_bytes, filename, caption))
        self.sent.append((str(chat_id), caption))
        return len(self.sent)


class DigestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "digest.db"
        self.storage = NewsStorage(self.db_path)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmpdir.cleanup()

    def test_build_morning_brief_with_ice_and_wind_warnings(self) -> None:
        weather = WeatherSummary(
            temp_now=-2,
            feels_like=-7,
            temp_min=-5,
            temp_max=1,
            wind_max_ms=15,
            precip_prob=75,
            weather_code=71,
        )
        text = build_morning_brief(weather) or ""
        self.assertIn("ЧЕСТНО | ВРН · Утренняя сводка", text)
        self.assertIn("-5°", text)
        self.assertIn("+1°", text)
        self.assertIn("гололёд", text)
        self.assertIn("сильный ветер", text)
        self.assertNotIn("Источник:", text)
        self.assertIn("#Погода", text)
        self.assertIn('<a href="https://t.me/chestno_vrn">Telegram</a>', text)
        self.assertIn('<a href="https://max.ru/channel_chestno_vrn">MAX</a>', text)
        self.assertIn('<a href="https://vk.ru/chesno_vrn">ВК</a>', text)

    def test_build_evening_digest_dedups_and_orders_by_importance(self) -> None:
        self.storage.record_item(
            NewsItem(
                source_id="riavrn",
                source_name="РИА",
                title="В Воронеже обновили светофоры на Плехановской",
                url="https://example.org/1",
                canonical_url="https://example.org/1",
                guid="1",
                importance_score=3,
            ),
            posted=True,
            telegram_message_id=1,
        )
        self.storage.record_item(
            NewsItem(
                source_id="moe",
                source_name="МОЁ",
                title="В Воронеже отключили отопление на улице Минской",
                url="https://example.org/2",
                canonical_url="https://example.org/2",
                guid="2",
                importance_score=7,
            ),
            posted=True,
            telegram_message_id=2,
        )
        digest = build_evening_digest(self.storage, date_label="28 ноября") or ""
        self.assertIn("ЧЕСТНО | ВРН · Итоги дня · 28 ноября", digest)
        self.assertIn("Подтверждённые и ключевые события города к этому часу:", digest)
        self.assertIn("🚨 <b>1.</b>", digest)
        self.assertIn("🏙 <b>2.</b>", digest)
        self.assertIn("#ИтогиДня", digest)
        self.assertLessEqual(len(digest), 1024)
        self.assertLess(
            digest.index("отключили отопление"),
            digest.index("обновили светофоры"),
        )

        # Проверка жёсткого лимита caption (<= 1024) при очень длинных заголовках
        long_digest = format_evening_digest(
            [f"Очень длинная новость №{i} в Воронеже " + ("подробности " * 25) for i in range(1, 6)],
            date_label="28 ноября",
        ) or ""
        self.assertLessEqual(len(long_digest), 1024)
        self.assertIn("#ИтогиДня", long_digest)
        self.assertIn('<a href="https://max.ru/channel_chestno_vrn">MAX</a>', long_digest)

        # Отправка вечернего дайджеста через бота прикрепляет фирменную карточку
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            Settings(
                telegram_bot_token="123:TEST",
                telegram_channel_id="@vrn_test",
                enable_morning_brief=False,
                enable_evening_digest=True,
                db_path=self.db_path,
            ),
            [FeedSource(id="riavrn", name="РИА", url="https://riavrn.ru/rss/")],
            self.storage,
            _EmptyFetcher(),
            tg,
        )
        # Отправка вечернего дайджеста через бота прикрепляет светлую карточку (Макет В)
        evening_utc = datetime(2026, 11, 28, 18, 15, tzinfo=timezone.utc)  # 21:15 МСК
        bot.maybe_send_scheduled_rubrics(now_utc=evening_utc)
        self.assertEqual(len(tg.photos), 1)
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("ЧЕСТНО | ВРН · Итоги дня", tg.sent[0][1])

    def test_windows_and_once_per_day_guard(self) -> None:
        self.assertTrue(is_morning_brief_window(time(7, 30)))
        self.assertFalse(is_morning_brief_window(time(12, 0)))
        self.assertTrue(is_evening_digest_window(time(21, 15)))
        self.assertFalse(is_evening_digest_window(time(19, 0)))
        self.assertTrue(is_quiet_hours(time(0, 0), 0, 6))
        self.assertTrue(is_quiet_hours(time(5, 59), 0, 6))
        self.assertFalse(is_quiet_hours(time(6, 0), 0, 6))
        self.assertFalse(is_quiet_hours(time(23, 59), 0, 6))
        self.assertTrue(is_quiet_hours(time(23, 30), 23, 6))
        self.assertFalse(is_quiet_hours(time(3, 0), None, None))

        settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@vrn_test",
            enable_morning_brief=True,
            enable_evening_digest=False,
            db_path=self.db_path,
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            settings,
            [FeedSource(id="riavrn", name="РИА", url="https://riavrn.ru/rss/")],
            self.storage,
            _EmptyFetcher(),
            tg,
        )
        morning_utc = datetime(2026, 11, 27, 4, 45, tzinfo=timezone.utc)  # 07:45 МСК
        weather = WeatherSummary(
            temp_now=0,
            feels_like=-3,
            temp_min=-2,
            temp_max=3,
            wind_max_ms=5,
            precip_prob=10,
            weather_code=2,
        )
        with patch("voronezh_news_bot.bot.fetch_voronezh_weather", return_value=weather):
            bot.maybe_send_scheduled_rubrics(now_utc=morning_utc)
            bot.maybe_send_scheduled_rubrics(now_utc=morning_utc)

        self.assertEqual(len(tg.sent), 1)
        self.assertIn("ЧЕСТНО | ВРН · Утренняя сводка", tg.sent[0][1])

    def test_holidays_fixed_movable_and_once_per_day_guard(self) -> None:
        self.assertEqual(orthodox_easter_date(2026), date(2026, 4, 12))
        self.assertEqual(orthodox_easter_date(2027), date(2027, 5, 2))
        self.assertIsNone(get_holiday_for_date(date(2026, 11, 28)))

        # 29 ноября 2026 — последнее воскресенье ноября (День матери)
        mothers = get_holiday_for_date(date(2026, 11, 29))
        self.assertIsNotNone(mothers)
        assert mothers is not None
        self.assertEqual(mothers.name, "День матери")
        holiday_text = build_holiday_post(mothers)
        self.assertIn("День матери", holiday_text)
        self.assertIn('<a href="https://vk.ru/chesno_vrn">ВК</a>', holiday_text)

        # 19 сентября 2026 — 3-я суббота сентября (День города Воронежа)
        city_day = get_holiday_for_date(date(2026, 9, 19))
        self.assertIsNotNone(city_day)
        assert city_day is not None
        self.assertEqual(city_day.name, "День города Воронежа")

        # 12 апреля 2026 совпадают День космонавтики и Светлая Пасха
        combined = get_holiday_for_date(date(2026, 4, 12))
        self.assertIsNotNone(combined)
        assert combined is not None
        self.assertIn("День космонавтики", combined.name)
        self.assertIn("Светлая Пасха", combined.name)

        self.assertTrue(is_holiday_post_window(time(9, 0)))
        self.assertFalse(is_holiday_post_window(time(7, 30)))

        settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@vrn_test",
            enable_morning_brief=False,
            enable_evening_digest=False,
            enable_holiday_posts=True,
            db_path=self.db_path,
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            settings,
            [FeedSource(id="riavrn", name="РИА", url="https://riavrn.ru/rss/")],
            self.storage,
            _EmptyFetcher(),
            tg,
        )
        # 2026-11-29 06:15 UTC = 09:15 МСК (День матери)
        holiday_utc = datetime(2026, 11, 29, 6, 15, tzinfo=timezone.utc)
        bot.maybe_send_scheduled_rubrics(now_utc=holiday_utc)
        bot.maybe_send_scheduled_rubrics(now_utc=holiday_utc)
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("День матери", tg.sent[0][1])
        self.assertEqual(len(tg.photos), 1)

    def test_branded_cards_render_valid_1200x675_jpegs(self) -> None:
        import io
        from PIL import Image
        from voronezh_news_bot.card_renderer import (
            render_evening_digest_card,
            render_holiday_card,
            render_morning_weather_card,
            render_news_card,
        )

        weather = WeatherSummary(
            temp_now=-1,
            feels_like=-5,
            temp_min=-3,
            temp_max=2,
            wind_max_ms=6,
            precip_prob=20,
            weather_code=2,
        )
        w_bytes = render_morning_weather_card(weather, "28 ноября")
        self.assertIsNotNone(w_bytes)
        assert w_bytes is not None
        with Image.open(io.BytesIO(w_bytes)) as im:
            self.assertEqual(im.size, (1200, 675))

        holiday = get_holiday_for_date(date(2026, 11, 29))
        assert holiday is not None
        h_bytes = render_holiday_card(holiday, "29 ноября")
        self.assertIsNotNone(h_bytes)
        assert h_bytes is not None
        with Image.open(io.BytesIO(h_bytes)) as im2:
            self.assertEqual(im2.size, (1200, 675))

        d_bytes = render_evening_digest_card(
            [
                "В Воронеже отключили отопление на улице Минской из-за аварии на теплосети",
                "На Плехановской обновили светофоры и схему движения транспорта",
                "Воронежский «Факел» одержал победу в домашнем матче Кубка России",
            ],
            "28 ноября",
        )
        self.assertIsNotNone(d_bytes)
        assert d_bytes is not None
        with Image.open(io.BytesIO(d_bytes)) as im3:
            self.assertEqual(im3.size, (1200, 675))
            # Светлая основа #F4F5F7 в основной области и тёмно-синяя шапка #0F3460
            body_px = im3.getpixel((600, 600))
            self.assertGreater(body_px[0], 230)
            self.assertGreater(body_px[2], 235)
            head_px = im3.getpixel((20, 20))
            self.assertGreater(head_px[2], head_px[0] + 40)
            self.assertLess(head_px[0], 30)

        news_bytes = render_news_card(
            NewsItem(
                source_id="rvk_voronezh",
                source_name="РВК-Воронеж",
                title="В Коминтерновском районе Воронежа отключили холодную воду на нескольких улицах",
                url="https://example.org/n1",
                canonical_url="https://example.org/n1",
                guid="n1",
                summary="Аварийные бригады уже приступили к ремонту на трубопроводе.",
                is_urgent=True,
            ),
            "28 ноября",
        )
        self.assertIsNotNone(news_bytes)
        assert news_bytes is not None
        with Image.open(io.BytesIO(news_bytes)) as im4:
            self.assertEqual(im4.size, (1200, 675))
            # Фирменный тёмно-синий фон #0F3460 (синий канал преобладает над красным и зелёным)
            bg_px = im4.getpixel((600, 340))
            self.assertGreater(bg_px[2], 80)
            self.assertLess(bg_px[0], 30)
            self.assertGreater(bg_px[2], bg_px[0] + 55)


if __name__ == "__main__":
    unittest.main()
