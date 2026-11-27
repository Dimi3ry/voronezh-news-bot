"""Точка входа командной строки (CLI) для бота новостей Воронежа."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from dataclasses import replace
from pathlib import Path

from .config import load_settings, load_sources
from .rss_fetcher import RSSFetcher
from .storage import NewsStorage
from .telegram_client import TelegramClient, TelegramError
from .text_utils import format_telegram_post
from .vk_client import VKClient, VKError
from .bot import VoronezhNewsBot


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voronezh-bot",
        description="Telegram-бот для публикации новостей города Воронежа из RSS-лент",
    )
    parser.add_argument(
        "--env",
        type=Path,
        default=None,
        help="Путь к .env файлу (по умолчанию .env в текущей папке)",
    )
    parser.add_argument(
        "--sources",
        type=Path,
        default=None,
        help="Путь к JSON-файлу со списком RSS-источников",
    )
    parser.add_argument(
        "--scope",
        choices=("city", "region", "all"),
        default=None,
        help="Переопределить VORONEZH_SCOPE (city, region, all)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Включить подробное логирование (DEBUG)",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Не отправлять сообщения в Telegram и не изменять БД (работает и с --morning-brief / --evening-digest)",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--once",
        action="store_true",
        help="Выполнить один цикл проверки и публикации, затем выйти",
    )
    mode.add_argument(
        "--seed",
        action="store_true",
        help="Сохранить все текущие новости в БД как прочитанные без публикации в канал",
    )
    mode.add_argument(
        "--check-sources",
        action="store_true",
        help="Проверить доступность всех настроенных лент и сайтов",
    )
    mode.add_argument(
        "--check-telegram",
        action="store_true",
        help="Проверить токен бота и доступ к целевому Telegram-каналу",
    )
    mode.add_argument(
        "--check-vk",
        action="store_true",
        help="Проверить токен ВКонтакте и доступ к целевому сообществу",
    )
    mode.add_argument(
        "--morning-brief",
        action="store_true",
        help="Сформировать и отправить утреннюю погодную сводку Воронежа",
    )
    mode.add_argument(
        "--evening-digest",
        action="store_true",
        help="Сформировать и отправить вечерний дайджест «Главное за день»",
    )
    return parser


def _cmd_check_sources(sources_path: Path, timeout: int, retries: int, proxy_url: str | None) -> int:
    sources = load_sources(sources_path)
    fetcher = RSSFetcher(timeout=timeout, retries=retries, proxy_url=proxy_url)
    _, by_source, errors = fetcher.fetch_all(sources)

    print(f"Проверка источников ({len(sources)}):")
    for src in sources:
        if not src.enabled:
            print(f"  [OFF] {src.name} ({src.url})")
            continue
        if src.id in errors:
            print(f"  [ERR] {src.name} ({src.url}) -> {errors[src.id]}")
            continue
        items = by_source.get(src.id, [])
        latest = items[0].title if items else "нет записей"
        print(f"  [OK ] {src.name}: {len(items)} записей | последняя: {latest}")
    return 1 if errors else 0


def _cmd_check_telegram(token: str, channel_id: str, timeout: int, proxy_url: str | None) -> int:
    client = TelegramClient(token, timeout=timeout, proxy_url=proxy_url)
    try:
        me = client.get_me()
        chat = client.get_chat(channel_id)
    except TelegramError as exc:
        print(f"Ошибка проверки Telegram: {exc}", file=sys.stderr)
        return 1

    print(f"Бот: @{me.get('username')} (id={me.get('id')})")
    print(f"Канал: {chat.get('title') or chat.get('username')} (id={chat.get('id')}, type={chat.get('type')})")
    return 0


def _cmd_check_vk(
    token: str | None,
    group_id: str | None,
    api_version: str,
    timeout: int,
    proxy_url: str | None,
) -> int:
    if not token or not group_id:
        print("Не заданы VK_ACCESS_TOKEN и/или VK_GROUP_ID.", file=sys.stderr)
        return 2
    client = VKClient(
        token,
        group_id,
        api_version=api_version,
        timeout=timeout,
        proxy_url=proxy_url,
    )
    try:
        info = client.check_connection()
    except VKError as exc:
        print(f"Ошибка проверки ВКонтакте: {exc}", file=sys.stderr)
        return 1

    print(f"Сообщество ВК: {info.get('name', group_id)} (id={info.get('id')})")
    return 0


def _cmd_dry_run(bot: VoronezhNewsBot) -> int:
    report = bot.run_once(dry_run=True)

    print(
        f"Dry-run: источников={report.fetched_sources}, всего={report.total_items}, "
        f"отфильтровано={report.filtered_out}, маловажных={report.low_importance_skipped}, "
        f"дублей={report.duplicates_skipped}, устаревших={report.stale_skipped}, "
        f"отложено_seed={report.seeded_skipped}, к_публикации={report.posted}"
    )
    if report.errors:
        print("Ошибки источников:", "; ".join(report.errors))
    print("-" * 60)
    for idx, item in enumerate(report.posted_items, start=1):
        limit = 1024 if (bot.settings.send_images and item.image_url) else 4096
        rendered = format_telegram_post(
            item,
            max_length=limit,
            tz_name=bot.settings.timezone,
            include_source=bot.settings.include_source,
            include_timestamp=bot.settings.include_timestamp,
        )
        reasons = ", ".join(item.importance_reasons) or "нет"
        print(
            f"[{idx}] urgent={item.is_urgent} | score={item.importance_score:+d} ({reasons}) "
            f"| image={item.image_url or 'нет'}"
        )
        print(rendered)
        print("-" * 60)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    need_telegram = not (args.dry_run or args.seed or args.check_sources or args.check_vk)
    try:
        settings = load_settings(args.env, require_telegram=need_telegram)
    except ValueError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2

    if args.sources is not None:
        settings = replace(settings, sources_path=args.sources)
    if args.scope is not None:
        settings = replace(settings, voronezh_scope=args.scope)
    if args.verbose:
        settings = replace(settings, log_level="DEBUG")

    _configure_logging(settings.log_level)

    if args.check_sources:
        return _cmd_check_sources(
            settings.sources_path,
            settings.http_timeout_seconds,
            settings.http_retries,
            settings.proxy_url,
        )

    if args.check_telegram:
        return _cmd_check_telegram(
            settings.telegram_bot_token,
            settings.telegram_channel_id,
            settings.http_timeout_seconds,
            settings.proxy_url,
        )

    if args.check_vk:
        return _cmd_check_vk(
            settings.vk_access_token,
            settings.vk_group_id,
            settings.vk_api_version,
            settings.http_timeout_seconds,
            settings.proxy_url,
        )

    sources = load_sources(settings.sources_path)
    storage = NewsStorage(settings.db_path)
    fetcher = RSSFetcher(
        timeout=settings.http_timeout_seconds,
        retries=settings.http_retries,
        proxy_url=settings.proxy_url,
    )
    telegram = (
        TelegramClient(
            settings.telegram_bot_token,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
        )
        if need_telegram
        else None
    )
    vk = (
        VKClient(
            settings.vk_access_token,
            settings.vk_group_id,
            api_version=settings.vk_api_version,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
        )
        if (settings.vk_access_token and settings.vk_group_id and not args.dry_run and not args.seed)
        else None
    )
    bot = VoronezhNewsBot(settings, sources, storage, fetcher, telegram, vk)

    try:
        if args.morning_brief:
            text = bot.send_morning_brief(dry_run=args.dry_run)
            print(text or "Не удалось сформировать утреннюю сводку.")
            return 0 if text else 1

        if args.evening_digest:
            text = bot.send_evening_digest(dry_run=args.dry_run)
            print(text or "Недостаточно новостей за сегодня для вечернего дайджеста.")
            return 0

        if args.dry_run:
            return _cmd_dry_run(bot)

        if args.seed:
            report = bot.run_once(seed_only=True)
            print(
                f"Seed завершён: сохранено={report.seeded_skipped}, "
                f"отфильтровано={report.filtered_out}, ошибок={report.failed_sources}"
            )
            return 0

        if args.once:
            report = bot.run_once()
            vk_part = f", в_ВК={report.vk_posted}" if vk is not None else ""
            print(
                f"Готово: опубликовано={report.posted}{vk_part}, дублей={report.duplicates_skipped}, "
                f"отфильтровано={report.filtered_out}, маловажных={report.low_importance_skipped}, "
                f"ошибок={len(report.errors)}"
            )
            return 1 if report.errors and report.posted == 0 and report.failed_sources == len(
                [s for s in sources if s.enabled]
            ) else 0

        stop_event = threading.Event()

        def _handle_signal(_signum: int, _frame: object) -> None:
            logging.getLogger(__name__).info("Получен сигнал остановки, завершаю работу...")
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_signal)

        bot.run_forever(stop_event=stop_event)
        return 0
    finally:
        storage.close()
