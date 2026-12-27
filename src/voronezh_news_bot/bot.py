"""Основная логика оркестрации сбора новостей, дедупликации, публикации и админ-команд."""

from __future__ import annotations

import html
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from zoneinfo import ZoneInfo

from .card_renderer import (
    apply_brand_badge_to_photo,
    render_evening_digest_card,
    render_holiday_card,
    render_morning_weather_card,
    render_news_card,
)
from .config import Settings
from .digest import (
    build_holiday_post,
    build_morning_brief,
    fetch_voronezh_weather,
    format_evening_digest,
    get_holiday_for_date,
    is_evening_digest_window,
    is_holiday_post_window,
    is_morning_brief_window,
    is_quiet_hours,
    local_today_str,
    select_evening_digest_items,
)
from .models import CycleReport, FeedSource, NewsItem
from .rss_fetcher import RSSFetcher
from .storage import NewsStorage
from .telegram_client import TelegramClient, TelegramError
from .text_utils import (
    build_social_links_html,
    has_street_details,
    is_location_sensitive_event,
    is_national_relevant,
    is_urgent_news,
    is_voronezh_relevant,
    items_are_similar,
    score_news_importance,
    telegram_html_to_vk_text,
)
from .vk_client import VKClient, VKError
from .max_client import MaxClient, MaxError

logger = logging.getLogger(__name__)

_RU_MONTHS_GEN: tuple[str, ...] = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def _format_ru_date(local_dt: datetime) -> str:
    return f"{local_dt.day} {_RU_MONTHS_GEN[local_dt.month - 1]}"


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _matches_recent_posted(
    item: NewsItem,
    recent_posted: list[dict[str, object]],
    threshold: float,
) -> bool:
    for prev in recent_posted:
        prev_time = _parse_iso_utc(str(prev.get("published_at") or prev.get("created_at") or ""))
        if items_are_similar(
            item.title,
            item.summary,
            str(prev.get("title") or ""),
            str(prev.get("summary") or ""),
            full_text_a=item.full_text,
            threshold=threshold,
            time_a=item.published_at,
            time_b=prev_time,
        ):
            return True
    return False


def _select_balanced_candidates(
    local_candidates: list[NewsItem],
    national_candidates: list[NewsItem],
    *,
    limit: int,
    recent_posted: list[dict[str, object]],
    national_source_ids: set[str],
    epoch: datetime,
) -> tuple[list[NewsItem], list[NewsItem]]:
    """Балансирует публикацию городских и общероссийских новостей, не вытесняя Воронеж."""
    local_sorted = sorted(
        local_candidates,
        key=lambda item: (item.importance_score, item.published_at or epoch),
        reverse=True,
    )
    national_sorted = sorted(
        national_candidates,
        key=lambda item: (item.importance_score, item.published_at or epoch),
        reverse=True,
    )
    combined_sorted = sorted(
        [*local_sorted, *national_sorted],
        key=lambda item: (item.importance_score, item.published_at or epoch),
        reverse=True,
    )
    if limit <= 0:
        return [], combined_sorted
    if not national_sorted:
        return local_sorted[:limit], local_sorted[limit:]
    if not local_sorted:
        return national_sorted[:limit], national_sorted[limit:]

    last_was_national = bool(
        recent_posted and str(recent_posted[0].get("source_id") or "") in national_source_ids
    )
    local_since_national = 0
    for prev in recent_posted:
        if str(prev.get("source_id") or "") in national_source_ids:
            break
        local_since_national += 1

    selected: list[NewsItem] = []
    local_idx = 0
    nat_idx = 0

    def _can_pick_national_first() -> bool:
        if last_was_national:
            return False
        if local_since_national >= 2:
            return True
        top_nat = national_sorted[0]
        top_loc = local_sorted[0]
        return top_loc.importance_score < 4 and top_nat.importance_score >= top_loc.importance_score + 3

    if limit == 1:
        if _can_pick_national_first():
            selected.append(national_sorted[0])
            nat_idx = 1
        else:
            selected.append(local_sorted[0])
            local_idx = 1
    else:
        if _can_pick_national_first():
            selected.append(national_sorted[0])
            nat_idx = 1
        while len(selected) < limit and local_idx < len(local_sorted):
            selected.append(local_sorted[local_idx])
            local_idx += 1
        while len(selected) < limit and nat_idx < len(national_sorted):
            selected.append(national_sorted[nat_idx])
            nat_idx += 1

    leftover = sorted(
        [*local_sorted[local_idx:], *national_sorted[nat_idx:]],
        key=lambda item: (item.importance_score, item.published_at or epoch),
        reverse=True,
    )
    return selected, leftover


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
        max_client: MaxClient | None = None,
    ) -> None:
        self.settings = settings
        self.sources = sources
        self.storage = storage
        self.fetcher = fetcher
        self.telegram = telegram
        self.vk = vk
        self.max = max_client

    def _is_stale(self, item: NewsItem, now: datetime, *, max_age_hours: int | None = None) -> bool:
        if item.published_at is None:
            return False
        hours = max_age_hours if max_age_hours is not None else self.settings.max_item_age_hours
        age_limit = timedelta(hours=hours)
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
            source_name_map = {src.id: src.name for src in self.sources}
            for source_id, items in by_source.items():
                self.storage.record_source_success(source_id, len(items))
                self._clear_alert(f"src_{source_id}")
            for source_id, err in fetch_errors.items():
                failures = self.storage.record_source_error(source_id, err)
                report.errors.append(f"{source_id}: {err}")
                if failures >= self.settings.source_alert_threshold:
                    src_title = source_name_map.get(source_id, source_id)
                    self._notify_admins(
                        f"src_{source_id}",
                        f"⚠️ <b>Источник «{html.escape(src_title)}» не отвечает {failures} раз подряд</b>\n\n"
                        f"Ошибка: <code>{html.escape(err[:240])}</code>",
                        cooldown_hours=12,
                    )
        else:
            for source_id, err in fetch_errors.items():
                report.errors.append(f"{source_id}: {err}")

        already_initialized = self.storage.is_initialized()
        recent_posted = self.storage.get_recent_posted(self.settings.dedup_lookback_hours)
        seen_cycle_urls: set[str] = set()

        now = utc_now
        epoch = datetime.fromtimestamp(0, tz=timezone.utc)
        source_map = {src.id: src for src in self.sources}
        national_source_ids = {src.id for src in self.sources if src.scope == "national"}
        fresh_relevant: list[NewsItem] = []

        for item in all_items:
            if item.canonical_url and item.canonical_url in seen_cycle_urls:
                report.duplicates_skipped += 1
                continue

            if self.storage.has_seen(item):
                report.duplicates_skipped += 1
                continue

            src_cfg = source_map.get(item.source_id)
            if src_cfg is not None and src_cfg.scope == "national":
                item.scope = "national"
            is_national = item.scope == "national"

            if is_national and not self.settings.include_national_news:
                report.filtered_out += 1
                continue

            max_age = (
                min(self.settings.max_item_age_hours, self.settings.national_max_age_hours)
                if is_national
                else self.settings.max_item_age_hours
            )
            if self._is_stale(item, now, max_age_hours=max_age):
                report.stale_skipped += 1
                continue

            if is_national:
                relevant = is_national_relevant(
                    item.title,
                    item.summary,
                    item.full_text,
                    item.categories,
                    include_keywords=self.settings.include_keywords,
                    exclude_keywords=self.settings.exclude_keywords,
                )
            else:
                relevant = is_voronezh_relevant(
                    item.title,
                    item.summary,
                    item.full_text,
                    item.categories,
                    scope=self.settings.voronezh_scope,
                    include_keywords=self.settings.include_keywords,
                    exclude_keywords=self.settings.exclude_keywords,
                    assume_voronezh=src_cfg.assume_voronezh if src_cfg else False,
                )
            if not relevant:
                report.filtered_out += 1
                continue

            if _matches_recent_posted(item, recent_posted, self.settings.dedup_similarity_threshold):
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
                if any(
                    items_are_similar(
                        item.title,
                        item.summary,
                        member.title,
                        member.summary,
                        full_text_a=item.full_text,
                        full_text_b=member.full_text,
                        threshold=self.settings.dedup_similarity_threshold,
                        time_a=item.published_at,
                        time_b=member.published_at,
                    )
                    for member in members
                ):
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
                    item_scope=member.scope,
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

        local_candidates: list[NewsItem] = []
        national_candidates: list[NewsItem] = []
        fallback_pool: list[NewsItem] = []
        for item in deduped:
            if item.scope == "national":
                min_nat_score = self.settings.national_min_importance_score
                if min_nat_score > 0 and item.importance_score < min_nat_score:
                    report.low_importance_skipped += 1
                    continue
                national_candidates.append(item)
                continue

            if self.settings.min_importance_score > 0 and item.importance_score < self.settings.min_importance_score:
                if (
                    self.settings.enable_low_importance_fallback
                    and item.importance_score >= self.settings.fallback_min_score
                    and not any("реклама" in r for r in item.importance_reasons)
                ):
                    fallback_pool.append(item)
                report.low_importance_skipped += 1
                continue
            local_candidates.append(item)

        backup_queue: list[tuple[NewsItem, bool]] = []
        limit = self.settings.initial_post_limit if not already_initialized else self.settings.max_posts_per_cycle
        to_publish, leftover = _select_balanced_candidates(
            local_candidates,
            national_candidates,
            limit=limit,
            recent_posted=recent_posted,
            national_source_ids=national_source_ids,
            epoch=epoch,
        )
        if not already_initialized:
            if not dry_run:
                for item in leftover:
                    self.storage.record_item(item, posted=False)
            report.seeded_skipped += len(leftover)
        else:
            backup_queue.extend((cand, False) for cand in leftover)

        idle_ok = False
        if self.settings.enable_low_importance_fallback and fallback_pool:
            latest_posted_at = self.storage.get_latest_posted_at() if already_initialized else None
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
                if not to_publish:
                    to_publish = [fallback_pool[0]]
                    report.low_importance_skipped = max(0, report.low_importance_skipped - 1)
                    logger.info(
                        "Важных новостей нет — выбран 1 запасной материал: %s (score=%+d)",
                        fallback_pool[0].title,
                        fallback_pool[0].importance_score,
                    )
                    backup_queue.extend((fb, True) for fb in fallback_pool[1:])
                elif already_initialized:
                    backup_queue.extend((fb, True) for fb in fallback_pool)

        # Публикуем выбранные новости в хронологическом порядке (от старых к новым)
        publish_queue = sorted(
            to_publish,
            key=lambda item: item.published_at or epoch,
        )
        posted_or_attempted = 0
        while publish_queue:
            if stop_event is not None and stop_event.is_set():
                break

            item = publish_queue.pop(0)
            prev_body_len = len(item.summary.strip()) + len(item.full_text.strip())
            sum_s = item.summary.strip()
            full_s = item.full_text.strip()
            full_incomplete = not full_s or full_s.endswith(("…", "..."))
            weak_summary = (
                not sum_s
                or sum_s.endswith(("…", "..."))
                or full_incomplete
                or (len(sum_s) < 150 and len(full_s) < 260)
                or (sum_s[-1] not in ".!?»\")" and len(full_s) < 260)
            )
            if hasattr(self.fetcher, "enrich_summary") and (
                weak_summary
                or (
                    item.scope != "national"
                    and is_location_sensitive_event(item.title, item.summary)
                    and (
                        not has_street_details(f"{item.title}\n{item.summary}\n{item.full_text}")
                        or len(full_s) <= len(sum_s) + 40
                    )
                )
            ):
                self.fetcher.enrich_summary(item)

            has_new_body = (len(item.summary.strip()) + len(item.full_text.strip())) > prev_body_len
            if (has_new_body or posted_or_attempted > 0) and _matches_recent_posted(
                item,
                recent_posted,
                self.settings.dedup_similarity_threshold,
            ):
                report.duplicates_skipped += 1
                if not dry_run:
                    self.storage.record_item(item, posted=False)
                logger.info("Пропущен дубль после загрузки текста: %s", item.title)
                if backup_queue:
                    next_item, is_fb = backup_queue.pop(0)
                    if is_fb:
                        report.low_importance_skipped = max(0, report.low_importance_skipped - 1)
                    publish_queue.append(next_item)
                continue

            item.is_urgent = is_urgent_news(item.title, item.summary)

            if dry_run:
                report.posted += 1
                posted_or_attempted += 1
                report.posted_titles.append(item.title)
                report.posted_items.append(item)
                recent_posted.append({
                    "title": item.title,
                    "summary": (item.summary or item.full_text or "").strip()[:600],
                    "published_at": item.published_at.isoformat() if item.published_at else None,
                    "created_at": now.isoformat(),
                })
                continue

            if self.telegram is None:
                raise RuntimeError("TelegramClient не настроен для боевой публикации")

            try:
                card_factory = None
                if self.settings.enable_branded_cards:
                    local_dt = (item.published_at or now).astimezone(ZoneInfo(self.settings.timezone))
                    card_factory = partial(render_news_card, item, _format_ru_date(local_dt))

                msg_id = self.telegram.publish_news_item(
                    self.settings.telegram_channel_id,
                    item,
                    send_images=self.settings.send_images,
                    include_source=self.settings.include_source,
                    include_timestamp=self.settings.include_timestamp,
                    disable_notification=self.settings.disable_notification,
                    tz_name=self.settings.timezone,
                    card_factory=card_factory,
                    social_links=self.settings.social_links,
                    brand_badge=self.settings.enable_photo_watermark,
                )
                self.storage.record_item(item, posted=True, telegram_message_id=msg_id)
                recent_posted.append({
                    "title": item.title,
                    "summary": (item.summary or item.full_text or "").strip()[:600],
                    "published_at": item.published_at.isoformat() if item.published_at else None,
                    "created_at": now.isoformat(),
                })
                report.posted += 1
                posted_or_attempted += 1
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
                            card_factory=card_factory,
                            social_links=self.settings.social_links,
                            brand_badge=self.settings.enable_photo_watermark,
                        )
                        report.vk_posted += 1
                        self._clear_alert("vk_auth_err")
                        logger.info("Опубликовано в ВК [%s]: %s (post_id=%s)", item.source_name, item.title, vk_post_id)
                    except VKError as exc:
                        vk_err = f"Ошибка отправки в ВК '{item.title}': {exc}"
                        report.errors.append(vk_err)
                        logger.error(vk_err)
                        if exc.code in {5, 15, 27}:
                            self._notify_admins(
                                "vk_auth_err",
                                f"⚠️ <b>Проблема с публикацией в ВК (код {exc.code})</b>\n\n"
                                f"<code>{html.escape(str(exc)[:260])}</code>\n\n"
                                "Проверьте <code>VK_ACCESS_TOKEN</code> или права токена.",
                                cooldown_hours=6,
                            )

                if self.max is not None:
                    try:
                        max_mid = self.max.publish_news_item(
                            item,
                            send_images=self.settings.send_images,
                            include_source=self.settings.include_source,
                            include_timestamp=self.settings.include_timestamp,
                            tz_name=self.settings.timezone,
                            card_factory=card_factory,
                            social_links=self.settings.social_links,
                            brand_badge=self.settings.enable_photo_watermark,
                        )
                        report.max_posted += 1
                        self._clear_alert("max_auth_err")
                        logger.info("Опубликовано в MAX [%s]: %s (mid=%s)", item.source_name, item.title, max_mid)
                    except MaxError as exc:
                        max_err = f"Ошибка отправки в MAX '{item.title}': {exc}"
                        report.errors.append(max_err)
                        logger.error(max_err)
                        if exc.code in {401, 403}:
                            self._notify_admins(
                                "max_auth_err",
                                f"⚠️ <b>Проблема с публикацией в MAX (HTTP {exc.code})</b>\n\n"
                                f"<code>{html.escape(str(exc)[:260])}</code>\n\n"
                                "Проверьте <code>MAX_BOT_TOKEN</code> и права бота в канале.",
                                cooldown_hours=6,
                            )
            except TelegramError as exc:
                err_msg = f"Ошибка отправки '{item.title}': {exc}"
                report.errors.append(err_msg)
                logger.error(err_msg)
                if exc.code in {401, 403, 404}:
                    # Критическая ошибка прав/токена — не тратим остальные новости в этом цикле
                    break

            if publish_queue and self.settings.post_delay_seconds > 0:
                if stop_event is not None:
                    stop_event.wait(self.settings.post_delay_seconds)
                else:
                    time.sleep(self.settings.post_delay_seconds)

        if not dry_run:
            self.storage.mark_initialized()
            self.storage.set_last_poll(self._report_summary(report))
            self.maybe_send_scheduled_rubrics(now_utc=now)
            self._prune_storage(now)

        return report

    def _prune_storage(self, now: datetime) -> None:
        days = self.settings.db_retention_days
        if days <= 0:
            return
        # Храним дольше, чем живут новости в фильтре возраста и антидубле
        window_hours = max(self.settings.max_item_age_hours, self.settings.dedup_lookback_hours)
        try:
            deleted = self.storage.prune(max(days, window_hours // 24 + 1), now=now)
        except sqlite3.Error as exc:
            logger.warning("Не удалось очистить базу: %s", exc)
            return
        if deleted:
            logger.info("Из базы удалено старых записей: %d", deleted)

    def _clear_alert(self, alert_key: str) -> None:
        state_key = f"alert_sent_{alert_key}"
        if self.storage.get_state(state_key):
            self.storage.set_state(state_key, "")

    def _notify_admins(self, alert_key: str, html_text: str, *, cooldown_hours: int = 6) -> None:
        if not self.settings.alert_on_errors or self.telegram is None or not self.settings.telegram_admin_ids:
            return
        state_key = f"alert_sent_{alert_key}"
        prev_iso = self.storage.get_state(state_key)
        now_utc = datetime.now(timezone.utc)
        if prev_iso:
            try:
                prev_dt = datetime.fromisoformat(prev_iso)
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=timezone.utc)
                if (now_utc - prev_dt) < timedelta(hours=cooldown_hours):
                    return
            except ValueError:
                pass

        delivered = False
        for admin_id in self.settings.telegram_admin_ids:
            try:
                self.telegram.send_message(admin_id, html_text, disable_web_page_preview=True)
                delivered = True
            except TelegramError as exc:
                logger.warning("Не удалось отправить алерт админу %s: %s", admin_id, exc)
        if delivered:
            self.storage.set_state(state_key, now_utc.isoformat())

    def _post_rubric_to_vk(
        self,
        html_text: str,
        label: str,
        *,
        photo_bytes: bytes | None = None,
        filename: str = "card.jpg",
    ) -> None:
        if self.vk is None:
            return
        plain = telegram_html_to_vk_text(html_text)
        try:
            if photo_bytes is not None and hasattr(self.vk, "post_photo_and_text"):
                vk_id = self.vk.post_photo_and_text(plain, photo_bytes, filename)
            else:
                vk_id = self.vk.post_text(plain)
            self._clear_alert("vk_auth_err")
            logger.info("%s опубликована в ВК (post_id=%s)", label, vk_id)
        except VKError as exc:
            logger.warning("Ошибка отправки в ВК (%s): %s", label, exc)
            if exc.code in {5, 15, 27}:
                self._notify_admins(
                    "vk_auth_err",
                    f"⚠️ <b>Проблема с публикацией в ВК ({html.escape(label)}, код {exc.code})</b>\n\n"
                    f"<code>{html.escape(str(exc)[:260])}</code>",
                    cooldown_hours=6,
                )

    def _post_rubric_to_max(
        self,
        html_text: str,
        label: str,
        *,
        photo_bytes: bytes | None = None,
        filename: str = "card.jpg",
    ) -> None:
        if self.max is None:
            return
        try:
            if photo_bytes is not None and hasattr(self.max, "send_photo_and_text"):
                max_mid = self.max.send_photo_and_text(html_text, photo_bytes, filename)
            else:
                max_mid = self.max.send_message(html_text)
            self._clear_alert("max_auth_err")
            logger.info("%s опубликована в MAX (mid=%s)", label, max_mid)
        except MaxError as exc:
            logger.warning("Ошибка отправки в MAX (%s): %s", label, exc)
            if exc.code in {401, 403}:
                self._notify_admins(
                    "max_auth_err",
                    f"⚠️ <b>Проблема с публикацией в MAX ({html.escape(label)}, HTTP {exc.code})</b>\n\n"
                    f"<code>{html.escape(str(exc)[:260])}</code>",
                    cooldown_hours=6,
                )

    def _send_telegram_rubric(
        self,
        text: str,
        *,
        photo_bytes: bytes | None = None,
        filename: str = "card.jpg",
    ) -> None:
        if self.telegram is None:
            raise RuntimeError("TelegramClient не настроен для отправки рубрики")
        if photo_bytes is not None and hasattr(self.telegram, "send_photo_bytes"):
            try:
                self.telegram.send_photo_bytes(
                    self.settings.telegram_channel_id,
                    photo_bytes,
                    filename,
                    text[:1024],
                    disable_notification=self.settings.disable_notification,
                )
                return
            except TelegramError as exc:
                if exc.code != 400:
                    raise
                logger.warning("Telegram отклонил карточку %s (%s), отправляю текстом.", filename, exc)
        self.telegram.send_message(
            self.settings.telegram_channel_id,
            text,
            disable_web_page_preview=True,
            disable_notification=self.settings.disable_notification,
        )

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
        text = build_morning_brief(weather, social_links=self.settings.social_links)
        if not text:
            return None
        if dry_run:
            return text
        utc_now = now_utc or datetime.now(timezone.utc)
        local_dt = utc_now.astimezone(ZoneInfo(self.settings.timezone))
        card_bytes = (
            render_morning_weather_card(weather, _format_ru_date(local_dt))
            if self.settings.enable_branded_cards and weather is not None
            else None
        )
        self._send_telegram_rubric(text, photo_bytes=card_bytes, filename="morning_weather.jpg")
        today_str, _ = local_today_str(self.settings.timezone, utc_now)
        self.storage.set_state("last_morning_brief_date", today_str)
        logger.info("Опубликована утренняя сводка Воронежа (%s)", today_str)
        self._post_rubric_to_vk(text, "Утренняя сводка", photo_bytes=card_bytes, filename="morning_weather.jpg")
        self._post_rubric_to_max(text, "Утренняя сводка", photo_bytes=card_bytes, filename="morning_weather.jpg")
        return text

    def send_evening_digest(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> str | None:
        """Формирует и (если не dry_run) отправляет вечерний дайджест «Главное за день»."""
        utc_now = now_utc or datetime.now(timezone.utc)
        local_dt = utc_now.astimezone(ZoneInfo(self.settings.timezone))
        date_label = _format_ru_date(local_dt)

        titles = select_evening_digest_items(self.storage)
        text_tg = format_evening_digest(
            titles,
            date_label=date_label,
            max_length=1024 if self.settings.enable_branded_cards else 3500,
            social_links=self.settings.social_links,
        )
        text_full = format_evening_digest(
            titles,
            date_label=date_label,
            max_length=3500,
            social_links=self.settings.social_links,
        )
        if not text_tg or not text_full:
            return None
        if dry_run:
            return text_full
        card_bytes = (
            render_evening_digest_card(titles, date_label)
            if self.settings.enable_branded_cards
            else None
        )
        self._send_telegram_rubric(text_tg, photo_bytes=card_bytes, filename="evening_digest.jpg")
        today_str, _ = local_today_str(self.settings.timezone, utc_now)
        self.storage.set_state("last_evening_digest_date", today_str)
        logger.info("Опубликован вечерний дайджест Воронежа (%s)", today_str)
        self._post_rubric_to_vk(
            text_full,
            "Вечерний дайджест",
            photo_bytes=card_bytes,
            filename="evening_digest.jpg",
        )
        self._post_rubric_to_max(
            text_full,
            "Вечерний дайджест",
            photo_bytes=card_bytes,
            filename="evening_digest.jpg",
        )
        return text_full

    def send_holiday_post(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> str | None:
        """Публикует поздравление, если на текущую локальную дату выпадает праздник."""
        utc_now = now_utc or datetime.now(timezone.utc)
        local_dt = utc_now.astimezone(ZoneInfo(self.settings.timezone))
        holiday = get_holiday_for_date(local_dt.date())
        if holiday is None:
            return None
        text = build_holiday_post(holiday, social_links=self.settings.social_links)
        if dry_run:
            return text
        card_bytes = (
            render_holiday_card(holiday, _format_ru_date(local_dt))
            if self.settings.enable_branded_cards
            else None
        )
        self._send_telegram_rubric(text, photo_bytes=card_bytes, filename="holiday_card.jpg")
        today_str, _ = local_today_str(self.settings.timezone, utc_now)
        self.storage.set_state("last_holiday_post_date", today_str)
        logger.info("Опубликовано поздравление с праздником '%s' (%s)", holiday.name, today_str)
        self._post_rubric_to_vk(
            text,
            f"Праздник: {holiday.name}",
            photo_bytes=card_bytes,
            filename="holiday_card.jpg",
        )
        self._post_rubric_to_max(
            text,
            f"Праздник: {holiday.name}",
            photo_bytes=card_bytes,
            filename="holiday_card.jpg",
        )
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
            "max_posted": report.max_posted,
            "paused": report.paused,
            "quiet_hours": report.quiet_hours,
        }

    def handle_admin_update(self, update: dict) -> str | None:
        """Совместимая обёртка для обработки входящих обновлений Telegram."""
        return self.handle_update(update)

    def handle_update(self, update: dict) -> str | None:
        """Обрабатывает команды админа, предложку от подписчиков и кнопки одобрения."""
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            return self._handle_callback_query(callback)

        message = update.get("message")
        if not isinstance(message, dict):
            return None

        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            return None

        from_user = message.get("from") or {}
        user_id = from_user.get("id")
        if user_id not in self.settings.telegram_admin_ids:
            if self.settings.enable_submissions and isinstance(user_id, int):
                return self._handle_subscriber_submission(message, from_user, chat["id"])
            return None

        if not self.settings.enable_admin_commands:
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

    def _handle_subscriber_submission(self, message: dict, from_user: dict, chat_id: int) -> str | None:
        raw_text = str(message.get("text") or message.get("caption") or "").strip()
        photos = message.get("photo")
        photo_file_id: str | None = None
        if isinstance(photos, list) and photos:
            last_photo = photos[-1]
            if isinstance(last_photo, dict) and last_photo.get("file_id"):
                photo_file_id = str(last_photo["file_id"])

        if raw_text.startswith(("/start", "/help")):
            if self.telegram is not None:
                self.telegram.send_message(
                    chat_id,
                    "👋 <b>Бот новостей «Воронеж. Главное»</b>\n\n"
                    "Пришлите сюда новость, сообщение о ЧП, перекрытии или отключении "
                    "(можно с фотографией) — редакция рассмотрит и опубликует материал.",
                    disable_web_page_preview=True,
                )
            return "submission_help"

        if not raw_text and not photo_file_id:
            return None

        if not photo_file_id and len(raw_text) < 10:
            if self.telegram is not None:
                self.telegram.send_message(
                    chat_id,
                    "Опишите событие чуть подробнее (от 10 символов) или прикрепите фото.",
                )
            return None

        user_id = int(from_user["id"])
        if not self.storage.can_submit_from_user(user_id, min_interval_seconds=60):
            if self.telegram is not None:
                self.telegram.send_message(chat_id, "⏳ Подождите минуту перед отправкой следующего сообщения.")
            return None

        first_name = str(from_user.get("first_name") or "Подписчик").strip()
        username = str(from_user.get("username") or "").strip()
        sender_name = f"{first_name} (@{username})" if username else first_name

        sub_id = self.storage.create_submission(user_id, sender_name, raw_text, photo_file_id)
        if self.telegram is None:
            return f"sub:{sub_id}"

        preview_body = html.escape(raw_text[:700], quote=False) if raw_text else "<i>(только фото)</i>"
        admin_text = (
            f"📩 <b>Предложка #{sub_id}</b> от {html.escape(sender_name, quote=False)}\n\n"
            f"{preview_body}"
        )
        keyboard = {
            "inline_keyboard": [[
                {"text": "✅ Опубликовать", "callback_data": f"sub_pub:{sub_id}"},
                {"text": "❌ Отклонить", "callback_data": f"sub_rej:{sub_id}"},
            ]]
        }
        photo_payload = (
            self.telegram.download_file_bytes(photo_file_id)
            if photo_file_id and hasattr(self.telegram, "download_file_bytes")
            else None
        )

        for admin_id in self.settings.telegram_admin_ids:
            try:
                if photo_payload is not None and hasattr(self.telegram, "send_photo_bytes"):
                    self.telegram.send_photo_bytes(
                        admin_id,
                        photo_payload[0],
                        photo_payload[1],
                        admin_text[:1024],
                        reply_markup=keyboard,
                    )
                else:
                    self.telegram.send_message(
                        admin_id,
                        admin_text,
                        disable_web_page_preview=True,
                        reply_markup=keyboard,
                    )
            except TelegramError as exc:
                logger.warning("Не удалось переслать предложку #%s админу %s: %s", sub_id, admin_id, exc)

        self.telegram.send_message(
            chat_id,
            "✅ Спасибо! Ваше сообщение отправлено в редакцию канала «Воронеж. Главное».",
        )
        return f"sub:{sub_id}"

    def _handle_callback_query(self, callback: dict) -> str | None:
        cb_id = str(callback.get("id") or "")
        from_user = callback.get("from") or {}
        user_id = from_user.get("id")
        data = str(callback.get("data") or "")
        msg = callback.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        message_id = msg.get("message_id")

        if user_id not in self.settings.telegram_admin_ids:
            if self.telegram and cb_id and hasattr(self.telegram, "answer_callback_query"):
                self.telegram.answer_callback_query(cb_id, text="Недостаточно прав", show_alert=True)
            return None

        if not data.startswith(("sub_pub:", "sub_rej:")):
            return None

        try:
            action, raw_id = data.split(":", 1)
            sub_id = int(raw_id)
        except ValueError:
            return None

        sub = self.storage.get_submission(sub_id)
        if sub is None:
            if self.telegram and cb_id and hasattr(self.telegram, "answer_callback_query"):
                self.telegram.answer_callback_query(cb_id, text="Заявка не найдена")
            return None

        if action == "sub_rej":
            changed = self.storage.resolve_submission(sub_id, "rejected")
            if self.telegram:
                if chat_id and message_id and hasattr(self.telegram, "edit_message_reply_markup"):
                    try:
                        self.telegram.edit_message_reply_markup(chat_id, int(message_id), reply_markup=None)
                    except TelegramError:
                        pass
                if cb_id and hasattr(self.telegram, "answer_callback_query"):
                    self.telegram.answer_callback_query(cb_id, text="Отклонено" if changed else "Уже обработано")
            return f"rejected:{sub_id}"

        if not self.storage.resolve_submission(sub_id, "approved"):
            if self.telegram:
                if chat_id and message_id and hasattr(self.telegram, "edit_message_reply_markup"):
                    try:
                        self.telegram.edit_message_reply_markup(chat_id, int(message_id), reply_markup=None)
                    except TelegramError:
                        pass
                if cb_id and hasattr(self.telegram, "answer_callback_query"):
                    self.telegram.answer_callback_query(cb_id, text="Уже обработано")
            return None

        body_text = str(sub.get("text") or "").strip()
        lines = [line.strip() for line in body_text.splitlines() if line.strip()]
        if lines:
            title_escaped = html.escape(lines[0], quote=False)
            rest_escaped = html.escape("\n".join(lines[1:]), quote=False)
            post_html = f"✅ <b>{title_escaped}</b>"
            if rest_escaped:
                post_html += f"\n\n{rest_escaped}"
        else:
            post_html = "✅ <b>Сообщение от читателя</b>"
        post_html += "\n\n🏷 #Воронеж #ОтПодписчика"
        social_line = build_social_links_html(self.settings.social_links)
        if social_line:
            post_html += f"\n{social_line}"

        photo_bytes: bytes | None = None
        filename = "submission.jpg"
        if sub.get("photo_file_id") and self.telegram and hasattr(self.telegram, "download_file_bytes"):
            downloaded = self.telegram.download_file_bytes(str(sub["photo_file_id"]))
            if downloaded is not None:
                photo_bytes, filename = downloaded
                if self.settings.enable_photo_watermark:
                    badged = apply_brand_badge_to_photo(photo_bytes)
                    if badged is not None:
                        photo_bytes, filename = badged, "submission.jpg"

        if self.telegram is not None:
            self._send_telegram_rubric(post_html, photo_bytes=photo_bytes, filename=filename)
            if chat_id and message_id and hasattr(self.telegram, "edit_message_reply_markup"):
                try:
                    self.telegram.edit_message_reply_markup(chat_id, int(message_id), reply_markup=None)
                except TelegramError:
                    pass
            if cb_id and hasattr(self.telegram, "answer_callback_query"):
                self.telegram.answer_callback_query(cb_id, text="Опубликовано в канал!")
            try:
                self.telegram.send_message(
                    int(sub["sender_user_id"]),
                    "✅ Ваше сообщение проверено и опубликовано в канале «ЧЕСТНО | ВРН». Спасибо за сигнал.",
                )
            except TelegramError:
                pass

        self._post_rubric_to_vk(post_html, f"Предложка #{sub_id}", photo_bytes=photo_bytes, filename=filename)
        self._post_rubric_to_max(post_html, f"Предложка #{sub_id}", photo_bytes=photo_bytes, filename=filename)
        return f"approved:{sub_id}"

    def process_pending_updates(self, *, max_batches: int = 5) -> int:
        """Короткий опрос входящих сообщений/кнопок Telegram (удобно для режима --once)."""
        if self.telegram is None or (not self.settings.enable_admin_commands and not self.settings.enable_submissions):
            return 0
        raw_offset = self.storage.get_state("telegram_update_offset")
        update_offset = int(raw_offset) if raw_offset and raw_offset.isdigit() else None
        processed = 0
        for _ in range(max_batches):
            updates = self.telegram.get_updates(offset=update_offset, timeout=0)
            if not updates:
                break
            for upd in updates:
                upd_id = upd.get("update_id")
                if isinstance(upd_id, int):
                    update_offset = upd_id + 1
                self.handle_update(upd)
                processed += 1
            if update_offset is not None:
                self.storage.set_state("telegram_update_offset", str(update_offset))
        return processed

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
        """Запускает бесконечный цикл опроса RSS и обработки админ-команд и предложки."""
        stopper = stop_event or threading.Event()
        updates_enabled = (
            self.telegram is not None
            and (
                (self.settings.enable_admin_commands and bool(self.settings.telegram_admin_ids))
                or (self.settings.enable_submissions and bool(self.settings.telegram_admin_ids))
            )
        )
        raw_offset = self.storage.get_state("telegram_update_offset")
        update_offset: int | None = int(raw_offset) if raw_offset and raw_offset.isdigit() else None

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

                if updates_enabled and self.telegram is not None:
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
                            self.handle_update(upd)
                        if updates and update_offset is not None:
                            self.storage.set_state("telegram_update_offset", str(update_offset))
                    except TelegramError as exc:
                        logger.warning("Ошибка getUpdates: %s", exc)
                        stopper.wait(min(5.0, max(0.5, remaining)))
                else:
                    stopper.wait(min(1.0, max(0.1, remaining)))
