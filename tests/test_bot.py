"""Интеграционные тесты цикла работы VoronezhNewsBot с замоканными сетью и Telegram."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from voronezh_news_bot.bot import VoronezhNewsBot
from voronezh_news_bot.config import Settings
from voronezh_news_bot.models import FeedSource, NewsItem
from voronezh_news_bot.storage import NewsStorage


class _FakeFetcher:
    def __init__(self, by_source: dict[str, list[NewsItem]]) -> None:
        self.by_source = by_source

    def fetch_all(self, sources):
        all_items: list[NewsItem] = []
        result_by_src: dict[str, list[NewsItem]] = {}
        for src in sources:
            if not src.enabled:
                continue
            items = self.by_source.get(src.id, [])
            result_by_src[src.id] = items
            all_items.extend(items)
        all_items.sort(key=lambda x: x.published_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return all_items, result_by_src, {}


class _FakeTelegram:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []
        self.messages: list[tuple[int | str, str, dict | None]] = []
        self.photos: list[tuple[int | str, bytes, str, str, dict | None]] = []
        self.callbacks: list[tuple[str, str | None]] = []
        self.cleared_markups: list[tuple[int | str, int]] = []
        self._next_id = 100

    def publish_news_item(self, channel_id, item, **kwargs) -> int:
        self._next_id += 1
        self.published.append((str(channel_id), item.title))
        return self._next_id

    def send_message(self, chat_id, text, *, reply_markup=None, **kwargs) -> int:
        self._next_id += 1
        self.messages.append((chat_id, text, reply_markup))
        return self._next_id

    def send_photo_bytes(self, chat_id, photo_bytes, filename, caption, *, reply_markup=None, **kwargs) -> int:
        self._next_id += 1
        self.photos.append((chat_id, photo_bytes, filename, caption, reply_markup))
        return self._next_id

    def answer_callback_query(self, callback_query_id, *, text=None, **kwargs) -> None:
        self.callbacks.append((callback_query_id, text))

    def edit_message_reply_markup(self, chat_id, message_id, **kwargs) -> None:
        self.cleared_markups.append((chat_id, message_id))

    def download_file_bytes(self, file_id: str) -> tuple[bytes, str] | None:
        return b"FAKE_JPEG", "tip.jpg"


class BotWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "bot.db"
        self.storage = NewsStorage(self.db_path)
        self.settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            telegram_admin_ids=(42,),
            voronezh_scope="city",
            min_importance_score=0,
            initial_post_limit=2,
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        self.sources = [
            FeedSource(id="riavrn", name="РИА «Воронеж»", url="https://riavrn.ru/rss/"),
            FeedSource(id="moe", name="МОЁ! Online", url="https://moe-online.ru/rss"),
        ]

    def tearDown(self) -> None:
        self.storage.close()
        self.tmpdir.cleanup()

    def test_first_run_seed_limit_dedup_and_chronological_order(self) -> None:
        now = datetime.now(timezone.utc)
        items_ria = [
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже обновили набережную у водохранилища",
                url="https://riavrn.ru/news/1",
                canonical_url="https://riavrn.ru/news/1",
                guid="1",
                published_at=now - timedelta(minutes=10),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="Старая новость о Воронеже",
                url="https://riavrn.ru/news/2",
                canonical_url="https://riavrn.ru/news/2",
                guid="2",
                published_at=now - timedelta(hours=5),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="Федеральный гороскоп на декабрь",
                url="https://riavrn.ru/news/3",
                canonical_url="https://riavrn.ru/news/3",
                guid="3",
                published_at=now - timedelta(minutes=5),
            ),
        ]
        items_moe = [
            NewsItem(
                source_id="moe",
                source_name="МОЁ! Online",
                title="Набережную у водохранилища в Воронеже обновили к зиме",
                url="https://moe-online.ru/news/9",
                canonical_url="https://moe-online.ru/news/9",
                guid="9",
                published_at=now - timedelta(minutes=8),
            ),
            NewsItem(
                source_id="moe",
                source_name="МОЁ! Online",
                title="В Воронеже запустили новые трамваи или автобусы по центру",
                url="https://moe-online.ru/news/10",
                canonical_url="https://moe-online.ru/news/10",
                guid="10",
                published_at=now - timedelta(minutes=3),
            ),
        ]

        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            self.settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": items_ria, "moe": items_moe}),
            tg,
        )

        # Первый запуск: 1 отфильтрована (гороскоп), 1 нечёткий дубль (набережная),
        # осталось 3 кандидата -> initial_post_limit=2 публикует 2 самые свежие (от старой к новой), 1 отложена в seed
        report = bot.run_once()
        self.assertEqual(report.filtered_out, 1)
        self.assertEqual(report.duplicates_skipped, 1)
        self.assertEqual(report.seeded_skipped, 1)
        self.assertEqual(report.posted, 2)
        self.assertEqual(
            [title for _, title in tg.published],
            [
                "Набережную у водохранилища в Воронеже обновили к зиме",
                "В Воронеже запустили новые трамваи или автобусы по центру",
            ],
        )

        # Повторный прогон по тем же лентам не должен ничего дублировать
        report2 = bot.run_once()
        self.assertEqual(report2.posted, 0)

    def test_dry_run_does_not_mutate_database(self) -> None:
        now = datetime.now(timezone.utc)
        bot = VoronezhNewsBot(
            self.settings,
            self.sources[:1],
            self.storage,
            _FakeFetcher({
                "riavrn": [
                    NewsItem(
                        source_id="riavrn",
                        source_name="РИА «Воронеж»",
                        title="В Воронеже открылся зимний фестиваль",
                        url="https://riavrn.ru/news/50",
                        canonical_url="https://riavrn.ru/news/50",
                        guid="50",
                        published_at=now,
                    )
                ]
            }),
            None,
        )
        report = bot.run_once(dry_run=True)
        self.assertEqual(report.posted, 1)
        self.assertFalse(self.storage.is_initialized())
        self.assertEqual(self.storage.get_stats()["total_seen"], 0)

    def test_admin_commands_auth_and_pause(self) -> None:
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            self.settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": [], "moe": []}),
            tg,
        )
        # Посторонний пользователь игнорируется
        res_stranger = bot.handle_admin_update({
            "message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/pause"}
        })
        self.assertIsNone(res_stranger)
        self.assertFalse(self.storage.is_paused())

        # Администратор ставит бота на паузу
        res_admin = bot.handle_admin_update({
            "message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42}, "text": "/pause"}
        })
        self.assertIn("паузу", res_admin or "")
        self.assertTrue(self.storage.is_paused())

        report = bot.run_once()
        self.assertTrue(report.paused)
        self.assertEqual(report.posted, 0)

    def test_importance_filtering_prioritizes_critical_and_drops_fluff(self) -> None:
        now = datetime.now(timezone.utc)
        strict_settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            voronezh_scope="city",
            min_importance_score=2,
            initial_post_limit=2,
            max_posts_per_cycle=2,
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        items_ria = [
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже сняли на видео забавы кота на капоте",
                url="https://riavrn.ru/news/cat",
                canonical_url="https://riavrn.ru/news/cat",
                guid="cat",
                published_at=now - timedelta(minutes=1),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже перекроют движение на проспекте Революции",
                url="https://riavrn.ru/news/road",
                canonical_url="https://riavrn.ru/news/road",
                guid="road",
                published_at=now - timedelta(minutes=10),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже крупный пожар и отключение воды в микрорайоне",
                url="https://riavrn.ru/news/fire",
                canonical_url="https://riavrn.ru/news/fire",
                guid="fire",
                published_at=now - timedelta(minutes=20),
            ),
        ]
        items_moe = [
            NewsItem(
                source_id="moe",
                source_name="МОЁ! Online",
                title="В школах Воронежа прошёл конкурс агитбригад",
                url="https://moe-online.ru/news/pr",
                canonical_url="https://moe-online.ru/news/pr",
                guid="pr",
                published_at=now - timedelta(minutes=2),
            ),
            NewsItem(
                source_id="moe",
                source_name="МОЁ! Online",
                title="Крупный пожар и отключение воды произошли в микрорайоне Воронежа",
                url="https://moe-online.ru/news/fire2",
                canonical_url="https://moe-online.ru/news/fire2",
                guid="fire2",
                image_url="https://moe-online.ru/img/fire.jpg",
                published_at=now - timedelta(minutes=18),
            ),
        ]

        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            strict_settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": items_ria, "moe": items_moe}),
            tg,
        )
        report = bot.run_once()
        self.assertEqual(report.low_importance_skipped, 2)
        self.assertEqual(report.duplicates_skipped, 1)
        self.assertEqual(report.posted, 2)
        # Пожар + отключение воды + 2 СМИ и перекрытие движения опубликованы хронологически, пустяки отсеяны
        self.assertEqual(
            [title for _, title in tg.published],
            [
                "Крупный пожар и отключение воды произошли в микрорайоне Воронежа",
                "В Воронеже перекроют движение на проспекте Революции",
            ],
        )

    def test_quiet_hours_skips_night_posts_and_publishes_at_six_am(self) -> None:
        night_utc = datetime(2026, 11, 28, 0, 15, tzinfo=timezone.utc)  # 03:15 МСК
        morning_utc = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)  # 06:00 МСК
        late_evening_utc = datetime(2026, 11, 27, 20, 59, tzinfo=timezone.utc)  # 23:59 МСК
        midnight_utc = datetime(2026, 11, 27, 21, 0, tzinfo=timezone.utc)  # 00:00 МСК
        pre_six_utc = datetime(2026, 11, 28, 2, 59, tzinfo=timezone.utc)  # 05:59 МСК

        quiet_settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            voronezh_scope="city",
            min_importance_score=0,
            post_delay_seconds=0.0,
            quiet_hours_start=0,
            quiet_hours_end=6,
            db_path=self.db_path,
        )
        items_ria = [
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже ночная новость про транспорт",
                url="https://riavrn.ru/news/night1",
                canonical_url="https://riavrn.ru/news/night1",
                guid="night1",
                published_at=night_utc - timedelta(minutes=10),
            ),
        ]
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            quiet_settings,
            self.sources[:1],
            self.storage,
            _FakeFetcher({"riavrn": items_ria}),
            tg,
        )

        # В 00:00, 03:15 и 05:59 МСК посты не публикуются, а новости не помечаются прочитанными
        for ts in (midnight_utc, night_utc, pre_six_utc):
            rep = bot.run_once(now_utc=ts)
            self.assertTrue(rep.quiet_hours)
            self.assertEqual(rep.posted, 0)
            self.assertEqual(self.storage.get_stats()["total_seen"], 0)

        # В 06:00 МСК ночная новость публикуется
        morning_rep = bot.run_once(now_utc=morning_utc)
        self.assertFalse(morning_rep.quiet_hours)
        self.assertEqual(morning_rep.posted, 1)
        self.assertEqual(len(tg.published), 1)

        # В 23:59 МСК тихие часы ещё не наступили
        items_ria.append(
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже вечерняя новость в 23:59",
                url="https://riavrn.ru/news/eve1",
                canonical_url="https://riavrn.ru/news/eve1",
                guid="eve1",
                published_at=late_evening_utc - timedelta(minutes=5),
            )
        )
        eve_rep = bot.run_once(now_utc=late_evening_utc)
        self.assertFalse(eve_rep.quiet_hours)
        self.assertEqual(eve_rep.posted, 1)

    def test_bot_enriches_outage_streets_even_with_non_empty_vague_summary(self) -> None:
        class _EnrichingFetcher(_FakeFetcher):
            def enrich_summary(self, item: NewsItem) -> None:
                item.full_text = "Отопление отключат по адресам: ул. Остужева, 10, 12; Ленинский проспект, 148."

        now = datetime.now(timezone.utc)
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Железнодорожном районе Воронежа отключили отопление",
            url="https://riavrn.ru/news/heat1",
            canonical_url="https://riavrn.ru/news/heat1",
            guid="heat1",
            summary="На теплотрассе устраняют технологическое нарушение.",
            published_at=now - timedelta(minutes=5),
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            self.settings,
            self.sources[:1],
            self.storage,
            _EnrichingFetcher({"riavrn": [item]}),
            tg,
        )
        report = bot.run_once()
        self.assertEqual(report.posted, 1)
        self.assertIn("ул. Остужева, 10, 12", item.full_text)

    def test_low_importance_fallback_respects_cooldown_and_skips_negative_fluff(self) -> None:
        base_now = datetime.now(timezone.utc)
        fallback_settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            voronezh_scope="city",
            min_importance_score=2,
            enable_low_importance_fallback=True,
            fallback_min_score=0,
            fallback_idle_minutes=120,
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        # Имитируем, что бот уже инициализирован и 30 минут назад была публикация
        seed_item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже ранее вышла важная новость",
            url="https://riavrn.ru/news/prev",
            canonical_url="https://riavrn.ru/news/prev",
            guid="prev",
            published_at=base_now - timedelta(minutes=30),
        )
        self.storage.record_item(seed_item, posted=True, telegram_message_id=1)
        self.storage.mark_initialized()

        neutral_item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже стартует сезон открытых катков",
            url="https://riavrn.ru/news/rink",
            canonical_url="https://riavrn.ru/news/rink",
            guid="rink",
            image_url="https://riavrn.ru/img/rink.jpg",
            published_at=base_now - timedelta(minutes=10),
        )
        junk_item = NewsItem(
            source_id="moe",
            source_name="МОЁ! Online",
            title="Топ самых читаемых новостей недели в Воронеже",
            url="https://moe-online.ru/news/top",
            canonical_url="https://moe-online.ru/news/top",
            guid="top",
            published_at=base_now - timedelta(minutes=5),
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            fallback_settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": [neutral_item], "moe": [junk_item]}),
            tg,
        )

        # С последней публикации не прошло 120 минут -> ничего маловажного не постим
        rep_early = bot.run_once(now_utc=base_now)
        self.assertEqual(rep_early.posted, 0)
        self.assertEqual(rep_early.low_importance_skipped, 2)

        # Прошло больше 120 минут от последнего поста -> публикуем 1 нейтральную (но не дайджест с -6)
        rep_idle = bot.run_once(now_utc=base_now + timedelta(hours=3))
        self.assertEqual(rep_idle.posted, 1)
        self.assertEqual(rep_idle.low_importance_skipped, 1)
        self.assertEqual(tg.published[0][1], "В Воронеже стартует сезон открытых катков")

    def test_admin_alerts_for_vk_auth_error_and_repeated_source_failures(self) -> None:
        from voronezh_news_bot.vk_client import VKError

        class _FailingSourceFetcher(_FakeFetcher):
            def fetch_all(self, sources):
                item = NewsItem(
                    source_id="riavrn",
                    source_name="РИА",
                    title="В Воронеже отключили отопление на улице Минской",
                    url="https://riavrn.ru/news/a1",
                    canonical_url="https://riavrn.ru/news/a1",
                    guid="a1",
                    published_at=datetime.now(timezone.utc),
                )
                return [item], {"riavrn": [item]}, {"moe": "403 Forbidden"}

        class _FailingVK:
            def publish_news_item(self, item, **kwargs) -> int:
                raise VKError("User authorization failed", code=5)

        alert_settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            telegram_admin_ids=(42,),
            voronezh_scope="city",
            min_importance_score=0,
            source_alert_threshold=2,
            alert_on_errors=True,
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            alert_settings,
            self.sources,
            self.storage,
            _FailingSourceFetcher({}),
            tg,
            _FailingVK(),
        )

        # Цикл 1: ошибка VK (5) -> сразу алерт админу; источник упал 1 раз (< 2) -> пока без алерта источника
        bot.run_once()
        self.assertEqual(len(tg.messages), 1)
        self.assertIn("Проблема с публикацией в ВК", tg.messages[0][1])

        # Цикл 2: источник упал 2-й раз подряд (>= 2) -> алерт источника; алерт ВК подавлен кулдауном
        bot.run_once()
        self.assertEqual(len(tg.messages), 2)
        self.assertIn("не отвечает 2 раз подряд", tg.messages[1][1])

    def test_subscriber_submission_approve_and_reject_flow(self) -> None:
        class _FakeVK:
            def __init__(self) -> None:
                self.posts: list[tuple[str, bytes | None]] = []

            def post_photo_and_text(self, message: str, photo_bytes: bytes, filename: str = "card.jpg") -> int:
                self.posts.append((message, photo_bytes))
                return 88

            def post_text(self, message: str, **kwargs) -> int:
                self.posts.append((message, None))
                return 89

        tg = _FakeTelegram()
        vk = _FakeVK()
        bot = VoronezhNewsBot(
            self.settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": [], "moe": []}),
            tg,
            vk,
        )

        # Подписчик 777 присылает новость с фото
        res = bot.handle_update({
            "message": {
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777, "first_name": "Алексей", "username": "alex_vrn"},
                "caption": "На улице Шишкова прорвало трубу, заливает дорогу",
                "photo": [{"file_id": "small_id"}, {"file_id": "big_id"}],
            }
        })
        self.assertEqual(res, "sub:1")
        # Админу ушло фото с inline-кнопками, подписчику — подтверждение
        self.assertEqual(len(tg.photos), 1)
        self.assertEqual(tg.photos[0][0], 42)
        self.assertIn("sub_pub:1", str(tg.photos[0][4]))
        self.assertEqual(tg.messages[0][0], 777)

        # Админ 42 нажимает Опубликовать
        pub_res = bot.handle_update({
            "callback_query": {
                "id": "cb_1",
                "from": {"id": 42},
                "data": "sub_pub:1",
                "message": {"chat": {"id": 42}, "message_id": 101},
            }
        })
        self.assertEqual(pub_res, "approved:1")
        self.assertEqual(len(tg.photos), 2)
        self.assertEqual(tg.photos[1][0], "@voronezh_news")
        self.assertIn("Шишкова", tg.photos[1][3])
        self.assertIn('<a href="https://t.me/chestno_vrn">Telegram</a>', tg.photos[1][3])
        self.assertEqual(len(vk.posts), 1)
        self.assertIn("Шишкова", vk.posts[0][0])
        self.assertIn(
            "📲 Наши каналы:\nTelegram: https://t.me/chestno_vrn\nMAX: https://max.ru/channel_chestno_vrn",
            vk.posts[0][0],
        )
        self.assertNotIn("https://vk.ru/chesno_vrn", vk.posts[0][0])
        self.assertEqual(tg.cleared_markups, [(42, 101)])

        # Повторное нажатие игнорируется без дубля
        again = bot.handle_update({
            "callback_query": {
                "id": "cb_2",
                "from": {"id": 42},
                "data": "sub_pub:1",
                "message": {"chat": {"id": 42}, "message_id": 101},
            }
        })
        self.assertIsNone(again)
        self.assertEqual(len(tg.photos), 2)

    def test_guaranteed_one_post_per_cycle_by_default(self) -> None:
        now = datetime.now(timezone.utc)
        default_settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            voronezh_scope="city",
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        items_ria = [
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже отключили отопление на улице Минской",
                url="https://riavrn.ru/news/imp1",
                canonical_url="https://riavrn.ru/news/imp1",
                guid="imp1",
                published_at=now - timedelta(minutes=20),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В Воронеже открыли новый каток в парке",
                url="https://riavrn.ru/news/calm1",
                canonical_url="https://riavrn.ru/news/calm1",
                guid="calm1",
                published_at=now - timedelta(minutes=10),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="В школах Воронежа прошёл конкурс агитбригад",
                url="https://riavrn.ru/news/soft1",
                canonical_url="https://riavrn.ru/news/soft1",
                guid="soft1",
                published_at=now - timedelta(minutes=5),
            ),
            NewsItem(
                source_id="riavrn",
                source_name="РИА «Воронеж»",
                title="Реклама магазина в Воронеже erid: 12345",
                url="https://riavrn.ru/news/ad1",
                canonical_url="https://riavrn.ru/news/ad1",
                guid="ad1",
                published_at=now - timedelta(minutes=1),
            ),
        ]
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            default_settings,
            self.sources[:1],
            self.storage,
            _FakeFetcher({"riavrn": items_ria}),
            tg,
        )

        # 1-й запуск: выходит 1 важная новость
        r1 = bot.run_once()
        self.assertEqual(r1.posted, 1)
        self.assertEqual(tg.published[0][1], "В Воронеже отключили отопление на улице Минской")

        # 2-й запуск сразу следом: важных нет, выходит 1 спокойная (без 2-часового ожидания)
        r2 = bot.run_once()
        self.assertEqual(r2.posted, 1)
        self.assertEqual(tg.published[1][1], "В Воронеже открыли новый каток в парке")

        # 3-й запуск: спокойных тоже нет, выходит 1 лёгкая городская (-4), реклама всё ещё отбрасывается
        r3 = bot.run_once()
        self.assertEqual(r3.posted, 1)
        self.assertEqual(tg.published[2][1], "В школах Воронежа прошёл конкурс агитбригад")

        # 4-й запуск: осталась только реклама -> не публикуется
        r4 = bot.run_once()
        self.assertEqual(r4.posted, 0)

    def test_cross_run_and_post_enrichment_dedup_picks_next_fresh_news(self) -> None:
        class _EnrichingDuplicateFetcher(_FakeFetcher):
            def enrich_summary(self, item: NewsItem) -> None:
                if item.guid == "vague-outage":
                    item.full_text = (
                        "Специалисты ограничили подачу отопления на ул. Остужева, 10, 12 до вечера."
                    )

        now = datetime.now(timezone.utc)
        first = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже на улице Остужева отключили тепло в домах",
            url="https://riavrn.ru/news/ostuzheva-1",
            canonical_url="https://riavrn.ru/news/ostuzheva-1",
            guid="ostuzheva-1",
            summary="Отопления нет на ул. Остужева, 10 и 12.",
            published_at=now - timedelta(hours=2),
        )
        self.storage.record_item(first, posted=True, telegram_message_id=10)
        self.storage.mark_initialized()

        # 1) Прямой пересказ предыдущей новости из другого источника
        buran_dup = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="Воронежский «Буран» уступил СКА-ВМФ из Санкт-Петербурга",
            url="https://riavrn.ru/news/buran-1",
            canonical_url="https://riavrn.ru/news/buran-1",
            guid="buran-1",
            published_at=now - timedelta(hours=1),
        )
        self.storage.record_item(buran_dup, posted=True, telegram_message_id=11)

        # Кандидаты в новом прогоне:
        # - перефразированный «Буран» (должен отсеяться сразу),
        # - объявление теплосетей без анонса (после enrich_summary совпадёт по ул. Остужева с `first`),
        # - действительно свежая новость (должна опубликоваться вместо дублей).
        vague_outage = NewsItem(
            source_id="rirenergy_voronezh",
            source_name="РИР Энерго",
            title="В Железнодорожном районе Воронежа отключили отопление",
            url="https://voronezh.rirenergy.ru/news/vague",
            canonical_url="https://voronezh.rirenergy.ru/news/vague",
            guid="vague-outage",
            summary="Ограничения связаны с плановыми работами.",
            published_at=now - timedelta(minutes=15),
        )
        buran_reworded = NewsItem(
            source_id="moe",
            source_name="МОЁ! Online",
            title="Воронежский «Буран» уступил на своём льду",
            url="https://moe-online.ru/news/buran-2",
            canonical_url="https://moe-online.ru/news/buran-2",
            guid="buran-2",
            published_at=now - timedelta(minutes=20),
        )
        fresh_news = NewsItem(
            source_id="moe",
            source_name="МОЁ! Online",
            title="В Воронеже запустили новый автобусный маршрут до микрорайона Шилово",
            url="https://moe-online.ru/news/fresh-bus",
            canonical_url="https://moe-online.ru/news/fresh-bus",
            guid="fresh-bus",
            published_at=now - timedelta(minutes=5),
        )

        tg = _FakeTelegram()
        sources = self.sources + [
            FeedSource(
                id="rirenergy_voronezh",
                name="РИР Энерго",
                url="https://voronezh.rirenergy.ru/press/news/",
                assume_voronezh=True,
            ),
        ]
        bot = VoronezhNewsBot(
            self.settings,
            sources,
            self.storage,
            _EnrichingDuplicateFetcher({
                "moe": [buran_reworded, fresh_news],
                "rirenergy_voronezh": [vague_outage],
            }),
            tg,
        )
        report = bot.run_once(now_utc=now)
        self.assertEqual(report.duplicates_skipped, 2)
        self.assertEqual(report.posted, 1)
        self.assertEqual(
            [title for _, title in tg.published],
            ["В Воронеже запустили новый автобусный маршрут до микрорайона Шилово"],
        )

    def test_national_news_published_and_balanced_with_voronezh(self) -> None:
        now = datetime.now(timezone.utc)
        local_sources = [
            FeedSource(id="riavrn", name="РИА «Воронеж»", url="https://riavrn.ru/rss/"),
            FeedSource(
                id="tass",
                name="ТАСС",
                url="https://tass.ru/rss/v2.xml",
                default_tag="Россия",
                scope="national",
            ),
            FeedSource(
                id="rg",
                name="Российская газета",
                url="https://rg.ru/xml/index.xml",
                default_tag="Россия",
                scope="national",
            ),
        ]
        # Уже опубликованы 2 воронежских поста подряд -> теперь должна выйти важная новость страны
        for idx in (1, 2):
            self.storage.record_item(
                NewsItem(
                    source_id="riavrn",
                    source_name="РИА «Воронеж»",
                    title=f"Предыдущая городская новость {idx}",
                    url=f"https://riavrn.ru/news/prev-{idx}",
                    canonical_url=f"https://riavrn.ru/news/prev-{idx}",
                    guid=f"prev-{idx}",
                    published_at=now - timedelta(hours=idx),
                ),
                posted=True,
                telegram_message_id=idx,
            )

        local_news = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже на улице Кольцовской отремонтировали остановку",
            url="https://riavrn.ru/news/bus-stop",
            canonical_url="https://riavrn.ru/news/bus-stop",
            guid="bus-stop",
            published_at=now - timedelta(minutes=10),
        )
        nat_important = NewsItem(
            source_id="tass",
            source_name="ТАСС",
            title="Госдума приняла закон о повышении МРОТ и индексации пенсий в России",
            url="https://tass.ru/ekonomika/99",
            canonical_url="https://tass.ru/ekonomika/99",
            guid="nat-99",
            scope="national",
            default_tag="Россия",
            published_at=now - timedelta(minutes=8),
        )
        nat_fluff = NewsItem(
            source_id="rg",
            source_name="Российская газета",
            title="Синоптики и психологи рассказали о пользе прогулок в Лиссабоне",
            url="https://rg.ru/fluff",
            canonical_url="https://rg.ru/fluff",
            guid="nat-fluff",
            scope="national",
            default_tag="Россия",
            published_at=now - timedelta(minutes=5),
        )

        settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@voronezh_news",
            voronezh_scope="city",
            include_national_news=True,
            national_min_importance_score=5,
            min_importance_score=0,
            max_posts_per_cycle=1,
            post_delay_seconds=0.0,
            quiet_hours_start=None,
            quiet_hours_end=None,
            db_path=self.db_path,
        )
        tg = _FakeTelegram()
        bot = VoronezhNewsBot(
            settings,
            local_sources,
            self.storage,
            _FakeFetcher({"riavrn": [local_news], "tass": [nat_important], "rg": [nat_fluff]}),
            tg,
        )
        report1 = bot.run_once(now_utc=now)
        self.assertEqual(report1.posted, 1)
        self.assertEqual(tg.published, [("@voronezh_news", nat_important.title)])

        # На следующем цикле, раз последний пост был общероссийским, в приоритете городская новость Воронежа
        nat_important_2 = NewsItem(
            source_id="rg",
            source_name="Российская газета",
            title="Путин подписал указ о новых налоговых льготах и выплатах в России",
            url="https://rg.ru/ukaz-2",
            canonical_url="https://rg.ru/ukaz-2",
            guid="nat-100",
            scope="national",
            default_tag="Россия",
            published_at=now - timedelta(minutes=2),
        )
        bot2 = VoronezhNewsBot(
            settings,
            local_sources,
            self.storage,
            _FakeFetcher({"riavrn": [local_news], "rg": [nat_important_2]}),
            tg,
        )
        report2 = bot2.run_once(now_utc=now + timedelta(minutes=1))
        self.assertEqual(report2.posted, 1)
        self.assertEqual(tg.published[-1], ("@voronezh_news", local_news.title))

    def test_publication_failure_is_recorded_independently_of_article_dedup(self) -> None:
        from voronezh_news_bot.publication import publish_across_platforms
        from voronezh_news_bot.telegram_client import TelegramError

        item = NewsItem(
            source_id="riavrn",
            source_name="РИА",
            title="В Воронеже временно отключат воду",
            url="https://riavrn.ru/news/failure",
            canonical_url="https://riavrn.ru/news/failure",
            guid="failure",
            published_at=datetime.now(timezone.utc),
        )

        class _FailingTelegram:
            def publish_news_item(self, *args, **kwargs) -> int:
                raise TelegramError("Unauthorized", code=401)

        result = publish_across_platforms(
            item,
            settings=self.settings,
            storage=self.storage,
            telegram=_FailingTelegram(),
            vk=None,
            max_client=None,
            card_factory=None,
            clear_alert=lambda _key: None,
            notify_admins=lambda _key, _text: None,
        )

        self.assertFalse(result.telegram_posted)
        self.assertEqual(result.telegram_error_code, 401)
        status = self.storage.get_publication_status(item)
        self.assertEqual(status["telegram_posted"], 0)
        self.assertEqual(status["telegram_message_id"], None)
        self.assertTrue(self.storage.has_seen(item))

        retry_telegram = _FakeTelegram()
        retry_bot = VoronezhNewsBot(
            self.settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": [], "moe": []}),
            retry_telegram,
        )
        report = retry_bot.run_once(now_utc=datetime.now(timezone.utc) + timedelta(seconds=61))
        self.assertEqual(report.posted, 1)
        self.assertEqual(retry_telegram.published[0][1], item.title)
        status = self.storage.get_publication_status(item)
        self.assertEqual(status["telegram_status"], "sent")
        self.assertEqual(status["telegram_attempt_count"], 2)

    def test_failed_vk_publication_retries_without_duplicating_telegram(self) -> None:
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА",
            title="В Воронеже откроют новую поликлинику",
            url="https://riavrn.ru/news/vk-retry",
            canonical_url="https://riavrn.ru/news/vk-retry",
            guid="vk-retry",
            published_at=datetime.now(timezone.utc),
        )
        self.storage.record_item(item, posted=True, telegram_message_id=777)
        self.storage.record_platform_status(item, "telegram", posted=True, post_id=777)
        self.storage.record_platform_status(item, "vk", posted=False, error="Temporary outage")

        class _RecoveredVK:
            def publish_news_item(self, _item, **kwargs) -> int:
                return 321

        telegram = _FakeTelegram()
        bot = VoronezhNewsBot(
            self.settings,
            self.sources,
            self.storage,
            _FakeFetcher({"riavrn": [], "moe": []}),
            telegram,
            _RecoveredVK(),
        )
        report = bot.run_once(now_utc=datetime.now(timezone.utc) + timedelta(seconds=61))

        self.assertEqual(report.vk_posted, 1)
        self.assertEqual(telegram.published, [])
        status = self.storage.get_publication_status(item)
        self.assertEqual(status["telegram_posted"], 1)
        self.assertEqual(status["vk_status"], "sent")
        self.assertEqual(status["vk_post_id"], "321")
        self.assertEqual(status["vk_attempt_count"], 2)


if __name__ == "__main__":
    unittest.main()
