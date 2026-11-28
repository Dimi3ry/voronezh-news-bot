"""Основная логика оркестрации сбора новостей, дедупликации, публикации и админ-команд."""

from __future__ import annotations

import html
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Settings
from .digest import (
    build_evening_digest,
    build_holiday_post,
    build_morning_brief,
    fetch_voronezh_weather,
    get_holiday_for_date,
    is_evening_digest_window,
    is_holiday_post_window,
    is_morning_brief_window,
    is_quiet_hours,
    local_today_str,
)
from .models import CycleReport, FeedSource, NewsItem
from .rss_fetcher import RSSFetcher
from .storage import NewsStorage
from .telegram_client import TelegramClient, TelegramError
from .text_utils import (
    has_street_details,
    is_location_sensitive_event,
    is_urgent_news,
    is_voronezh_relevant,
    score_news_importance,
    telegram_html_to_vk_text,
    titles_are_similar,
)
from .vk_client import VKClient, VKError

logger = logging.getLogger(__name__)


class VoronezhNewsBot:
    """Новостной бот Воронежа для Telegram-канала."""

    def __init__(
        self,
        settings: Settings,
        sources: list[FeedSource],
        storage: NewsStorage,
        fetcher: RSSFetcher,
        telegram: TelegramClient | None = None,
        vk: VKClient | None = None,
    ) -> None:
        self.settings = settings
        self.sources = sources
        self.storage = storage
        self.fetcher = fetcher
        self.telegram = telegram
        self.vk = vk

    def _is_stale(self, item: NewsItem, now: datetime) -> bool:
        if item.published_at is None:
            return False
        age_limit = timedelta(hours=self.settings.max_item_age_hours)
        return (now - item.published_at) > age_limit

    def run_once(
        self,
        *,
        dry_run: bool = False,
        seed_only: bool = False,
        ignore_pause: bool = False,
        stop_event: threading.Event | None = None,
        now_utc: datetime | None = None,
    ) -> CycleReport:
        """Выполняет один полный цикл опроса лент и публикации свежих новостей."""
        report = CycleReport()
        utc_now = now_utc or datetime.now(timezone.utc)

        if not dry_run and not seed_only and not ignore_pause and self.storage.is_paused():
            report.paused = True
            logger.info("Бот на паузе — цикл публикации пропущен.")
            return report

        _, local_t = local_today_str(self.settings.timezone, utc_now)
        if (
            not dry_run
            and not seed_only
            and not ignore_pause
            and is_quiet_hours(local_t, self.settings.quiet_hours_start, self.settings.quiet_hours_end)
        ):
            report.quiet_hours = True
            logger.info(
                "Тихие часы (%02d:00–%02d:00 %s) — публикация пропущена.",
                self.settings.quiet_hours_start,
                self.settings.quiet_hours_end,
                self.settings.timezone,
            )
            return report

        all_items, by_source, fetch_errors = self.fetcher.fetch_all(self.sources)
        report.fetched_sources = len(by_source)
        report.failed_sources = len(fetch_errors)
        report.total_items = len(all_items)

        if not dry_run:
            for source_id, items in by_source.items():
                self.storage.record_source_success(source_id, len(items))
            for source_id, err in fetch_errors.items():
                self.storage.record_source_error(source_id, err)
                report.errors.append(f"{source_id}: {err}")
        else:
            for source_id, err in fetch_errors.items():
                report.errors.append(f"{source_id}: {err}")

        already_initialized = self.storage.is_initialized()
        recent_titles = self.storage.get_recent_titles(self.settings.dedup_lookback_hours)
        seen_cycle_urls: set[str] = set()

        now = utc_now
        epoch = datetime.fromtimestamp(0, tz=timezone.utc)
        source_map = {src.id: src for src in self.sources}
        fresh_relevant: list[NewsItem] = []

        for item in all_items:
            if item.canonical_url and item.canonical_url in seen_cycle_urls:
                report.duplicates_skipped += 1
                continue

            if self.storage.has_seen(item):
                report.duplicates_skipped += 1
                continue

            if self._is_stale(item, now):
                report.stale_skipped += 1
                continue

            src_cfg = source_map.get(item.source_id)
            if not is_voronezh_relevant(
                item.title,
                item.summary,
                item.full_text,
                item.categories,
                scope=self.settings.voronezh_scope,
                include_keywords=self.settings.include_keywords,
                exclude_keywords=self.settings.exclude_keywords,
                assume_voronezh=src_cfg.assume_voronezh if src_cfg else False,
            ):
                report.filtered_out += 1
                continue

            if any(
                titles_are_similar(item.title, prev, self.settings.dedup_similarity_threshold)
                for prev in recent_titles
            ):
                report.duplicates_skipped += 1
                if not dry_run:
                    self.storage.record_item(item, posted=False)
                continue

            fresh_relevant.append(item)
            if item.canonical_url:
                seen_cycle_urls.add(item.canonical_url)

        # Группируем похожие новости в рамках текущего прогона:
        # число независимых СМИ в кластере повышает итоговый балл важности
        clusters: list[tuple[NewsItem, set[str], list[NewsItem]]] = []
        for item in fresh_relevant:
            matched_cluster = None
            for rep, src_ids, members in clusters:
                if titles_are_similar(item.title, rep.title, self.settings.dedup_similarity_threshold):
                    matched_cluster = (rep, src_ids, members)
                    break
            if matched_cluster is not None:
                _, src_ids, members = matched_cluster
                src_ids.add(item.source_id)
                members.append(item)
            else:
                clusters.append((item, {item.source_id}, [item]))

        deduped: list[NewsItem] = []
        for _, src_ids, members in clusters:
            cluster_size = len(src_ids)
            best_item: NewsItem | None = None
            best_rank = (-999, 0, epoch)
            for member in members:
                score, reasons = score_news_importance(
                    member.title,
                    member.summary,
                    member.categories,
                    cluster_size=cluster_size,
                )
                member.importance_score = score
                member.importance_reasons = reasons
                rank = (score, 1 if member.image_url else 0, member.published_at or epoch)
                if best_item is None or rank > best_rank:
                    best_item = member
                    best_rank = rank
            assert best_item is not None
            for member in members:
                if member is not best_item:
                    report.duplicates_skipped += 1
                    if not dry_run:
                        self.storage.record_item(member, posted=False)
            deduped.append(best_item)

        if seed_only:
            for item in deduped:
                self.storage.record_item(item, posted=False)
                report.seeded_skipped += 1
            self.storage.mark_initialized()
            self.storage.set_last_poll(self._report_summary(report))
            return report

        candidates: list[NewsItem] = []
        fallback_pool: list[NewsItem] = []
        for item in deduped:
            if self.settings.min_importance_score > 0 and item.importance_score < self.settings.min_importance_score:
                if (
                    self.settings.enable_low_importance_fallback
                    and item.importance_score >= self.settings.fallback_min_score
                ):
                    fallback_pool.append(item)
                report.low_importance_skipped += 1
                continue
            candidates.append(item)

        # Сначала выбираем самые важные новости, при равенстве — самые свежие
        candidates.sort(
            key=lambda item: (item.importance_score, item.published_at or epoch),
            reverse=True,
        )

        if not already_initialized:
            limit = self.settings.initial_post_limit
            to_publish = candidates[:limit]
            to_seed = candidates[limit:]
            if not dry_run:
                for item in to_seed:
                    self.storage.record_item(item, posted=False)
            report.seeded_skipped += len(to_seed)
        else:
            to_publish = candidates[: self.settings.max_posts_per_cycle]
            if (
                not to_publish
                and self.settings.enable_low_importance_fallback
                and fallback_pool
            ):
                latest_posted_at = self.storage.get_latest_posted_at()
                idle_ok = (
                    self.settings.fallback_idle_minutes <= 0
                    or latest_posted_at is None
                    or (now - latest_posted_at) >= timedelta(minutes=self.settings.fallback_idle_minutes)
                )
                if idle_ok:
                    fallback_pool.sort(
                        key=lambda item: (
                            item.importance_score,
                            1 if item.image_url else 0,
                            item.published_at or epoch,
                        ),
                        reverse=True,
                    )
                    to_publish = [fallback_pool[0]]
                    report.low_importance_skipped = max(0, report.low_importance_skipped - 1)
                    logger.info(
                        "Важных новостей нет — выбран 1 спокойный материал для поддержания ленты: %s (score=%+d)",
                        fallback_pool[0].title,
                        fallback_pool[0].importance_score,
                    )

        # Публикуем выбранные новости в хронологическом порядке (от старых к новым)
        publish_ordered = sorted(
            to_publish,
            key=lambda item: item.published_at or epoch,
        )
        for idx, item in enumerate(publish_ordered):
            if stop_event is not None and stop_event.is_set():
                break

            if hasattr(self.fetcher, "enrich_summary") and (
                not item.summary.strip()
                or (
                    is_location_sensitive_event(item.title, item.summary)
                    and not has_street_details(f"{item.title}\n{item.summary}\n{item.full_text}")
                )
            ):
                self.fetcher.enrich_summary(item)
            item.is_urgent = is_urgent_news(item.title, item.summary)

            if dry_run:
                report.posted += 1
                report.posted_titles.append(item.title)
                report.posted_items.append(item)
                continue

            if self.telegram is None:
                raise RuntimeError("TelegramClient не настроен для боевой публикации")

            try:
                msg_id = self.telegram.publish_news_item(
                    self.settings.telegram_channel_id,
                    item,
                    send_images=self.settings.send_images,
                    include_source=self.settings.include_source,
                    include_timestamp=self.settings.include_timestamp,
                    disable_notification=self.settings.disable_notification,
                    tz_name=self.settings.timezone,
                )
                self.storage.record_item(item, posted=True, telegram_message_id=msg_id)
                report.posted += 1
                report.posted_titles.append(item.title)
                report.posted_items.append(item)
                logger.info("Опубликовано [%s]: %s (msg_id=%s)", item.source_name, item.title, msg_id)

                if self.vk is not None:
                    try:
                        vk_post_id = self.vk.publish_news_item(
                            item,
                            send_images=self.settings.send_images,
                            include_source=self.settings.include_source,
                            include_timestamp=self.settings.include_timestamp,
                            tz_name=self.settings.timezone,
                        )
                        report.vk_posted += 1
                        logger.info("Опубликовано в ВК [%s]: %s (post_id=%s)", item.source_name, item.title, vk_post_id)
                    except VKError as exc:
                        vk_err = f"Ошибка отправки в ВК '{item.title}': {exc}"
                        report.errors.append(vk_err)
                        logger.error(vk_err)
            except TelegramError as exc:
                err_msg = f"Ошибка отправки '{item.title}': {exc}"
                report.errors.append(err_msg)
                logger.error(err_msg)
                if exc.code in {401, 403, 404}:
                    # Критическая ошибка прав/токена — не тратим остальные новости в этом цикле
                    break

            if idx + 1 < len(publish_ordered) and self.settings.post_delay_seconds > 0:
                if stop_event is not None:
                    stop_event.wait(self.settings.post_delay_seconds)
                else:
                    time.sleep(self.settings.post_delay_seconds)

        if not dry_run:
            self.storage.mark_initialized()
            self.storage.set_last_poll(self._report_summary(report))
            self.maybe_send_scheduled_rubrics(now_utc=now)

        return report

    def _post_rubric_to_vk(self, html_text: str, label: str) -> None:
        if self.vk is None:
            return
        try:
            vk_id = self.vk.post_text(telegram_html_to_vk_text(html_text))
            logger.info("%s опубликована в ВК (post_id=%s)", label, vk_id)
        except VKError as exc:
            logger.warning("Ошибка отправки в ВК (%s): %s", label, exc)

    def send_morning_brief(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> str | None:
        """Формирует и (если не dry_run) отправляет утреннюю сводку погоды Воронежа."""
        weather = fetch_voronezh_weather(
            timeout=self.settings.http_timeout_seconds,
            proxy_url=self.settings.proxy_url,
        )
        text = build_morning_brief(weather)
        if not text:
            return None
        if dry_run:
            return text
        if self.telegram is None:
            raise RuntimeError("TelegramClient не настроен для отправки утренней сводки")
        self.telegram.send_message(
            self.settings.telegram_channel_id,
            text,
            disable_web_page_preview=True,
            disable_notification=self.settings.disable_notification,
        )
        today_str, _ = local_today_str(self.settings.timezone, now_utc)
        self.storage.set_state("last_morning_brief_date", today_str)
        logger.info("Опубликована утренняя сводка Воронежа (%s)", today_str)
        self._post_rubric_to_vk(text, "Утренняя сводка")
        return text

    def send_evening_digest(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> str | None:
        """Формирует и (если не dry_run) отправляет вечерний дайджест «Главное за день»."""
        text = build_evening_digest(self.storage)
        if not text:
            return None
        if dry_run:
            return text
        if self.telegram is None:
            raise RuntimeError("TelegramClient не настроен для отправки вечернего дайджеста")
        self.telegram.send_message(
            self.settings.telegram_channel_id,
            text,
            disable_web_page_preview=True,
            disable_notification=self.settings.disable_notification,
        )
        today_str, _ = local_today_str(self.settings.timezone, now_utc)
        self.storage.set_state("last_evening_digest_date", today_str)
        logger.info("Опубликован вечерний дайджест Воронежа (%s)", today_str)
        self._post_rubric_to_vk(text, "Вечерний дайджест")
        return text

    def send_holiday_post(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> str | None:
        """Публикует поздравление, если на текущую локальную дату выпадает праздник."""
        utc_now = now_utc or datetime.now(timezone.utc)
        local_date = utc_now.astimezone(ZoneInfo(self.settings.timezone)).date()
        holiday = get_holiday_for_date(local_date)
        if holiday is None:
            return None
        text = build_holiday_post(holiday)
        if dry_run:
            return text
        if self.telegram is None:
            raise RuntimeError("TelegramClient не настроен для отправки праздничного поста")
        self.telegram.send_message(
            self.settings.telegram_channel_id,
            text,
            disable_web_page_preview=True,
            disable_notification=self.settings.disable_notification,
        )
        today_str, _ = local_today_str(self.settings.timezone, utc_now)
        self.storage.set_state("last_holiday_post_date", today_str)
        logger.info("Опубликовано поздравление с праздником '%s' (%s)", holiday.name, today_str)
        self._post_rubric_to_vk(text, f"Праздник: {holiday.name}")
        return text

    def maybe_send_scheduled_rubrics(self, *, now_utc: datetime | None = None) -> None:
        """Отправляет утреннюю сводку, праздничное поздравление и вечерний дайджест по расписанию."""
        if self.telegram is None:
            return
        today_str, local_t = local_today_str(self.settings.timezone, now_utc)
        if (
            self.settings.enable_morning_brief
            and is_morning_brief_window(local_t)
            and self.storage.get_state("last_morning_brief_date") != today_str
        ):
            try:
                self.send_morning_brief(dry_run=False, now_utc=now_utc)
            except Exception as exc:
                logger.warning("Ошибка отправки утренней сводки: %s", exc)

        if (
            self.settings.enable_holiday_posts
            and is_holiday_post_window(local_t)
            and self.storage.get_state("last_holiday_post_date") != today_str
        ):
            try:
                self.send_holiday_post(dry_run=False, now_utc=now_utc)
            except Exception as exc:
                logger.warning("Ошибка отправки праздничного поста: %s", exc)

        if (
            self.settings.enable_evening_digest
            and is_evening_digest_window(local_t)
            and self.storage.get_state("last_evening_digest_date") != today_str
        ):
            try:
                self.send_evening_digest(dry_run=False, now_utc=now_utc)
            except Exception as exc:
                logger.warning("Ошибка отправки вечернего дайджеста: %s", exc)

    def _report_summary(self, report: CycleReport) -> dict[str, int | bool]:
        return {
            "fetched_sources": report.fetched_sources,
            "failed_sources": report.failed_sources,
            "total_items": report.total_items,
            "filtered_out": report.filtered_out,
            "low_importance_skipped": report.low_importance_skipped,
            "duplicates_skipped": report.duplicates_skipped,
            "stale_skipped": report.stale_skipped,
            "seeded_skipped": report.seeded_skipped,
            "posted": report.posted,
            "vk_posted": report.vk_posted,
            "paused": report.paused,
            "quiet_hours": report.quiet_hours,
        }

    def handle_admin_update(self, update: dict) -> str | None:
        """Обрабатывает команду администратора из личного чата с ботом."""
        message = update.get("message")
        if not isinstance(message, dict):
            return None

        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            return None

        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if user_id not in self.settings.telegram_admin_ids:
            return None

        text = str(message.get("text") or "").strip()
        if not text.startswith("/"):
            return None

        cmd = text.split()[0].split("@")[0].lower()
        reply = self._dispatch_admin_command(cmd)
        if reply and self.telegram is not None:
            try:
                self.telegram.send_message(
                    chat["id"],
                    reply,
                    disable_web_page_preview=True,
                )
            except TelegramError as exc:
                logger.warning("Не удалось ответить администратору %s: %s", user_id, exc)
        return reply

    def _dispatch_admin_command(self, cmd: str) -> str:
        if cmd in {"/start", "/help"}:
            return (
                "🤖 <b>Бот новостей Воронежа</b>\n\n"
                f"Канал: <code>{html.escape(self.settings.telegram_channel_id)}</code>\n"
                f"Охват: <code>{html.escape(self.settings.voronezh_scope)}</code>\n"
                f"Интервал: <code>{self.settings.poll_interval_seconds} сек</code>\n\n"
                "Доступные команды:\n"
                "/status — статистика и состояние бота\n"
                "/fetch — немедленно проверить ленты и опубликовать новости\n"
                "/sources — состояние RSS-источников\n"
                "/pause — поставить автопубликацию на паузу\n"
                "/resume — возобновить автопубликацию"
            )

        if cmd == "/pause":
            self.storage.set_paused(True)
            return "⏸ Автопубликация поставлена на паузу."

        if cmd == "/resume":
            self.storage.set_paused(False)
            return "▶️ Автопубликация возобновлена."

        if cmd == "/fetch":
            report = self.run_once(ignore_pause=True)
            return (
                "🔄 <b>Проверка завершена</b>\n"
                f"• Опубликовано: <b>{report.posted}</b>\n"
                f"• Дубликатов пропущено: {report.duplicates_skipped}\n"
                f"• Отфильтровано по охвату/словам: {report.filtered_out}\n"
                f"• Пропущено маловажных: {report.low_importance_skipped}\n"
                f"• Ошибок источников: {report.failed_sources}"
            )

        if cmd == "/status":
            stats = self.storage.get_stats()
            state_label = "⏸ На паузе" if stats["paused"] else "🟢 Работает"
            last_poll = stats["last_poll_at"] or "ещё не выполнялся"
            quiet_line = ""
            if self.settings.quiet_hours_start is not None and self.settings.quiet_hours_end is not None:
                quiet_line = (
                    f"\n• Тихие часы: <code>{self.settings.quiet_hours_start:02d}:00–"
                    f"{self.settings.quiet_hours_end:02d}:00</code>"
                )
            return (
                f"📊 <b>Статус бота</b>: {state_label}\n"
                f"• Канал: <code>{html.escape(self.settings.telegram_channel_id)}</code>\n"
                f"• Охват: <code>{html.escape(self.settings.voronezh_scope)}</code>\n"
                f"• Всего опубликовано: <b>{stats['total_posted']}</b>\n"
                f"• Всего в базе: {stats['total_seen']}"
                f"{quiet_line}\n"
                f"• Последняя проверка (UTC): <code>{html.escape(str(last_poll))}</code>"
            )

        if cmd == "/sources":
            stats = self.storage.get_stats()
            health_map = {row["source_id"]: row for row in stats["sources"]}
            lines = ["🗞 <b>Источники новостей</b>:"]
            for src in self.sources:
                status_icon = "✅" if src.enabled else "⚪"
                info = health_map.get(src.id)
                details = ""
                if info:
                    if info.get("consecutive_failures"):
                        status_icon = "⚠️"
                        details = f" — ошибка ({info['consecutive_failures']}x)"
                    else:
                        details = f" — опубликовано: {info.get('total_posted', 0)}"
                lines.append(f"{status_icon} <b>{html.escape(src.name)}</b>{html.escape(details)}")
            return "\n".join(lines)

        return "Неизвестная команда. Используйте /help для списка команд."

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        """Запускает бесконечный цикл опроса RSS и обработки админ-команд."""
        stopper = stop_event or threading.Event()
        admin_enabled = (
            self.settings.enable_admin_commands
            and bool(self.settings.telegram_admin_ids)
            and self.telegram is not None
        )
        update_offset: int | None = None

        logger.info(
            "Старт бота новостей Воронежа -> канал=%s, scope=%s, интервал=%s сек.",
            self.settings.telegram_channel_id,
            self.settings.voronezh_scope,
            self.settings.poll_interval_seconds,
        )

        while not stopper.is_set():
            cycle_start = time.monotonic()
            try:
                report = self.run_once(stop_event=stopper)
                logger.info(
                    "Цикл завершён: posted=%s, filtered=%s, duplicates=%s, seeded=%s, errors=%s",
                    report.posted,
                    report.filtered_out,
                    report.duplicates_skipped,
                    report.seeded_skipped,
                    len(report.errors),
                )
            except Exception:
                logger.exception("Неожиданная ошибка в цикле опроса")

            next_poll_at = cycle_start + self.settings.poll_interval_seconds
            while not stopper.is_set():
                remaining = next_poll_at - time.monotonic()
                if remaining <= 0:
                    break

                if admin_enabled and self.telegram is not None:
                    poll_timeout = max(1, min(20, int(remaining)))
                    try:
                        updates = self.telegram.get_updates(
                            offset=update_offset,
                            timeout=poll_timeout,
                        )
                        for upd in updates:
                            upd_id = upd.get("update_id")
                            if isinstance(upd_id, int):
                                update_offset = upd_id + 1
                            self.handle_admin_update(upd)
                    except TelegramError as exc:
                        logger.warning("Ошибка getUpdates: %s", exc)
                        stopper.wait(min(5.0, max(0.5, remaining)))
                else:
                    stopper.wait(min(1.0, max(0.1, remaining)))
