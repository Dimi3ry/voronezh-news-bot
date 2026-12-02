"""Точка входа командной строки (CLI) для бота новостей Воронежа."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .config import Settings, load_settings, load_sources
from .max_client import MaxClient, MaxError
from .rss_fetcher import RSSFetcher
from .storage import NewsStorage
from .telegram_client import TelegramClient, TelegramError
from .text_utils import format_telegram_post
from .vk_client import (
    VK_DEFAULT_SCOPE,
    VKClient,
    VKError,
    VKIDTokenManager,
    build_vkid_authorize_url,
    exchange_vkid_code,
    parse_vkid_callback,
)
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
    parser.add_argument(
        "--vk-client-id",
        default=None,
        help="ID приложения VK ID (переопределяет VK_CLIENT_ID)",
    )
    parser.add_argument(
        "--vk-redirect-uri",
        default=None,
        help="Redirect URI приложения VK ID (переопределяет VK_REDIRECT_URI)",
    )
    parser.add_argument(
        "--vk-scope",
        default=VK_DEFAULT_SCOPE,
        help=f"Права доступа VK ID через пробел (по умолчанию: {VK_DEFAULT_SCOPE})",
    )
    parser.add_argument(
        "--code-verifier",
        default=None,
        help="PKCE code_verifier для --vk-exchange (если не сохранён предыдущим шагом)",
    )
    parser.add_argument(
        "--device-id",
        default=None,
        help="device_id для --vk-exchange (если не включён в redirect URL)",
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
        "--check-max",
        action="store_true",
        help="Проверить токен бота MAX и показать доступные chat_id каналов/чатов",
    )
    mode.add_argument(
        "--vk-auth-url",
        action="store_true",
        help="Сгенерировать ссылку VK ID OAuth 2.1 (PKCE) для получения VK_REFRESH_TOKEN",
    )
    mode.add_argument(
        "--vk-exchange",
        nargs="?",
        const="-",
        default=None,
        metavar="CALLBACK_URL",
        help="Обменять redirect URL (или code) от VK ID на VK_REFRESH_TOKEN и VK_DEVICE_ID",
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
    mode.add_argument(
        "--holiday-post",
        action="store_true",
        help="Проверить сегодняшнюю праздничную дату и отправить поздравление",
    )
    return parser


def _cmd_check_sources(
    sources_path: Path,
    timeout: int,
    retries: int,
    proxy_url: str | None,
    *,
    vk_token_getter: Callable[[], str] | None = None,
    vk_api_version: str = "5.199",
) -> int:
    sources = load_sources(sources_path)
    fetcher = RSSFetcher(
        timeout=timeout,
        retries=retries,
        proxy_url=proxy_url,
        vk_token_getter=vk_token_getter,
        vk_api_version=vk_api_version,
    )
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


def _build_vk_token_manager(settings: Settings, storage: NewsStorage | None = None) -> VKIDTokenManager | None:
    has_refresh = bool(settings.vk_client_id and settings.vk_refresh_token and settings.vk_device_id)
    if not has_refresh:
        return None
    return VKIDTokenManager(
        client_id=settings.vk_client_id,
        refresh_token=settings.vk_refresh_token,
        device_id=settings.vk_device_id,
        access_token=settings.vk_access_token,
        storage=storage,
        timeout=settings.http_timeout_seconds,
        proxy_url=settings.proxy_url,
    )


def _build_vk_token_getter(settings: Settings, storage: NewsStorage | None = None) -> Callable[[], str] | None:
    manager = _build_vk_token_manager(settings, storage)
    if manager is not None:
        return manager.get_access_token
    if settings.vk_access_token:
        tok = settings.vk_access_token
        return lambda: tok
    return None


def _build_vk_client(settings: Settings, storage: NewsStorage | None = None) -> VKClient | None:
    if settings.vk_community_token:
        return VKClient(
            settings.vk_community_token,
            settings.vk_group_id or "",
            api_version=settings.vk_api_version,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
            token_manager=None,
        )
    token_manager = _build_vk_token_manager(settings, storage)
    if token_manager is not None:
        if not settings.vk_group_id:
            return None
        return VKClient(
            settings.vk_access_token,
            settings.vk_group_id,
            api_version=settings.vk_api_version,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
            token_manager=token_manager,
        )
    if settings.vk_access_token:
        return VKClient(
            settings.vk_access_token,
            settings.vk_group_id or "",
            api_version=settings.vk_api_version,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
            token_manager=None,
        )
    return None


def _cmd_check_vk(settings: Settings, storage: NewsStorage) -> int:
    client = _build_vk_client(settings, storage)
    if client is None:
        print(
            "Не заданы учётные данные ВК "
            "(VK_COMMUNITY_TOKEN / VK_ACCESS_TOKEN либо VK_CLIENT_ID + VK_REFRESH_TOKEN + VK_DEVICE_ID + VK_GROUP_ID).",
            file=sys.stderr,
        )
        return 2
    try:
        info = client.check_connection()
    except VKError as exc:
        print(f"Ошибка проверки ВКонтакте: {exc}", file=sys.stderr)
        return 1

    print(f"Сообщество ВК: {info.get('name', settings.vk_group_id or info.get('id'))} (id={info.get('id')})")
    try:
        has_photo_upload = client.check_photo_upload_permission()
    except VKError as exc:
        if exc.code == 27:
            print(
                "ПРЕДУПРЕЖДЕНИЕ: загрузка фото на стену ВК недоступна с ключом сообщества (код 27) — "
                "при поддержке wall.post посты будут публиковаться текстом."
            )
            return 0
        print(
            f"ПРЕДУПРЕЖДЕНИЕ: загрузка фото на стену ВК недоступна ({exc}). "
            "Проверьте, что при получении токена выдано право photos.",
            file=sys.stderr,
        )
        return 1
    if has_photo_upload:
        print("Загрузка фото на стену ВК: доступна")
    return 0


def _build_max_client(settings: Settings) -> MaxClient | None:
    if not settings.max_bot_token or not settings.max_chat_id:
        return None
    return MaxClient(
        settings.max_bot_token,
        settings.max_chat_id,
        timeout=settings.http_timeout_seconds,
        proxy_url=settings.proxy_url,
        api_base=settings.max_api_base,
    )


def _cmd_check_max(settings: Settings) -> int:
    if not settings.max_bot_token:
        print("Не задан MAX_BOT_TOKEN.", file=sys.stderr)
        return 2
    client = MaxClient(
        settings.max_bot_token,
        settings.max_chat_id or "",
        timeout=settings.http_timeout_seconds,
        proxy_url=settings.proxy_url,
        api_base=settings.max_api_base,
    )
    try:
        me = client.get_me()
    except MaxError as exc:
        print(f"Ошибка проверки MAX: {exc}", file=sys.stderr)
        return 1

    name = me.get("name") or me.get("first_name") or "Бот MAX"
    username = me.get("username") or me.get("user_id") or ""
    print(f"Бот MAX: {name} (@{username})" if username else f"Бот MAX: {name}")

    try:
        chats = client.discover_chats()
    except MaxError:
        chats = []
    if chats:
        print("Найденные в обновлениях чаты/каналы MAX:")
        for chat in chats:
            label = chat.get("title") or chat.get("type") or "чат"
            print(f"  - chat_id={chat['chat_id']} ({label})")
    if settings.max_chat_id:
        try:
            chat_info = client.get_chat(settings.max_chat_id)
            c_title = chat_info.get("title") or settings.max_chat_id
            c_type = chat_info.get("type") or "chat"
            print(f"Канал/чат MAX: {c_title} (chat_id={settings.max_chat_id}, type={c_type})")
        except MaxError as exc:
            print(f"Ошибка доступа к MAX_CHAT_ID={settings.max_chat_id}: {exc}", file=sys.stderr)
            return 1
    else:
        print("MAX_CHAT_ID пока не задан — добавьте бота в канал MAX и укажите chat_id.")
    return 0


def _cmd_vk_auth_url(
    settings: Settings,
    storage: NewsStorage,
    *,
    client_id: str | None,
    redirect_uri: str | None,
    scope: str,
) -> int:
    cid = (client_id or settings.vk_client_id or "").strip()
    if not cid:
        print("Укажите ID приложения через --vk-client-id <ID> или VK_CLIENT_ID в .env.", file=sys.stderr)
        return 2

    try:
        payload = build_vkid_authorize_url(
            cid,
            redirect_uri=(redirect_uri or settings.vk_redirect_uri).strip(),
            scope=scope,
        )
    except VKError as exc:
        print(f"Ошибка генерации ссылки VK ID: {exc}", file=sys.stderr)
        return 2

    storage.set_state("vk_pkce_verifier", payload["code_verifier"])
    storage.set_state("vk_pkce_state", payload["state"])
    storage.set_state("vk_pkce_client_id", cid)
    storage.set_state("vk_pkce_redirect_uri", payload["redirect_uri"])

    print("1. Откройте эту ссылку в браузере и подтвердите доступ ВКонтакте:")
    print(payload["url"])
    print("")
    print("2. После редиректа скопируйте полный URL из адресной строки и выполните:")
    print('python -m voronezh_news_bot --vk-exchange "<ВСТАВЬТЕ_URL>"')
    print("")
    print(f"(Сохранено в БД: client_id={cid}, state={payload['state']})")
    return 0


def _cmd_vk_exchange(
    settings: Settings,
    storage: NewsStorage,
    raw_callback: str,
    *,
    client_id: str | None,
    redirect_uri: str | None,
    code_verifier: str | None,
    device_id: str | None,
) -> int:
    callback_text = raw_callback.strip()
    if callback_text == "-":
        callback_text = input("Вставьте полный URL из адресной строки браузера после входа в ВК: ").strip()

    try:
        parsed = parse_vkid_callback(callback_text)
    except VKError as exc:
        print(f"Ошибка разбора ссылки VK ID: {exc}", file=sys.stderr)
        return 2

    cid = (client_id or settings.vk_client_id or storage.get_state("vk_pkce_client_id") or "").strip()
    ruri = (redirect_uri or storage.get_state("vk_pkce_redirect_uri") or settings.vk_redirect_uri).strip()
    verifier = (code_verifier or storage.get_state("vk_pkce_verifier") or "").strip()
    expected_state = storage.get_state("vk_pkce_state") or None
    dev_id = (device_id or parsed.get("device_id") or settings.vk_device_id or "").strip()

    if not cid or not verifier:
        print(
            "Не найден VK_CLIENT_ID или code_verifier. Сначала выполните --vk-auth-url "
            "или передайте --vk-client-id и --code-verifier вручную.",
            file=sys.stderr,
        )
        return 2

    try:
        tokens = exchange_vkid_code(
            client_id=cid,
            code=parsed["code"],
            device_id=dev_id,
            code_verifier=verifier,
            redirect_uri=ruri,
            state=parsed.get("state") or None,
            expected_state=expected_state,
            timeout=settings.http_timeout_seconds,
            proxy_url=settings.proxy_url,
        )
    except VKError as exc:
        print(f"Ошибка обмена кода VK ID: {exc}", file=sys.stderr)
        return 1

    storage.set_state("vk_pkce_verifier", "")
    storage.set_state("vk_pkce_state", "")

    refresh_tok = tokens.get("refresh_token") or ""
    print("Готово! Добавьте эти значения в GitHub Secrets (или в .env):")
    print(f"VK_CLIENT_ID={cid}")
    if refresh_tok:
        print(f"VK_REFRESH_TOKEN={refresh_tok}")
    else:
        print("# ВНИМАНИЕ: refresh_token не вернулся; используйте access_token только временно:")
        print(f"VK_ACCESS_TOKEN={tokens['access_token']}")
    print(f"VK_DEVICE_ID={dev_id}")
    if tokens.get("scope"):
        print(f"# Выданные права (scope): {tokens['scope']}")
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
            social_links=bot.settings.social_links,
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

    need_telegram = not (
        args.dry_run
        or args.seed
        or args.check_sources
        or args.check_vk
        or args.check_max
        or args.vk_auth_url
        or args.vk_exchange is not None
    )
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
            vk_token_getter=_build_vk_token_getter(settings),
            vk_api_version=settings.vk_api_version,
        )

    if args.check_telegram:
        return _cmd_check_telegram(
            settings.telegram_bot_token,
            settings.telegram_channel_id,
            settings.http_timeout_seconds,
            settings.proxy_url,
        )

    storage = NewsStorage(settings.db_path)
    if args.vk_auth_url:
        try:
            return _cmd_vk_auth_url(
                settings,
                storage,
                client_id=args.vk_client_id,
                redirect_uri=args.vk_redirect_uri,
                scope=args.vk_scope,
            )
        finally:
            storage.close()

    if args.vk_exchange is not None:
        try:
            return _cmd_vk_exchange(
                settings,
                storage,
                args.vk_exchange,
                client_id=args.vk_client_id,
                redirect_uri=args.vk_redirect_uri,
                code_verifier=args.code_verifier,
                device_id=args.device_id,
            )
        finally:
            storage.close()

    if args.check_vk:
        try:
            return _cmd_check_vk(settings, storage)
        finally:
            storage.close()

    if args.check_max:
        storage.close()
        return _cmd_check_max(settings)

    sources = load_sources(settings.sources_path)
    vk_token_getter = _build_vk_token_getter(settings, storage)
    fetcher = RSSFetcher(
        timeout=settings.http_timeout_seconds,
        retries=settings.http_retries,
        proxy_url=settings.proxy_url,
        vk_token_getter=vk_token_getter,
        vk_api_version=settings.vk_api_version,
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
    vk = _build_vk_client(settings, storage) if (not args.dry_run and not args.seed) else None
    max_client = _build_max_client(settings) if (not args.dry_run and not args.seed) else None
    bot = VoronezhNewsBot(settings, sources, storage, fetcher, telegram, vk, max_client=max_client)

    try:
        if args.morning_brief:
            text = bot.send_morning_brief(dry_run=args.dry_run)
            print(text or "Не удалось сформировать утреннюю сводку.")
            return 0 if text else 1

        if args.evening_digest:
            text = bot.send_evening_digest(dry_run=args.dry_run)
            print(text or "Недостаточно новостей за сегодня для вечернего дайджеста.")
            return 0

        if args.holiday_post:
            text = bot.send_holiday_post(dry_run=args.dry_run)
            print(text or "Сегодня праздничных дат нет.")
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
            try:
                bot.process_pending_updates()
            except TelegramError as exc:
                logging.getLogger(__name__).warning("Ошибка обработки входящих сообщений Telegram: %s", exc)
            report = bot.run_once()
            if report.quiet_hours:
                print(
                    f"Тихие часы ({settings.quiet_hours_start:02d}:00–{settings.quiet_hours_end:02d}:00 "
                    f"{settings.timezone}): публикация пропущена."
                )
                return 0
            vk_part = f", в_ВК={report.vk_posted}" if vk is not None else ""
            max_part = f", в_MAX={report.max_posted}" if max_client is not None else ""
            print(
                f"Готово: опубликовано={report.posted}{vk_part}{max_part}, дублей={report.duplicates_skipped}, "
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
