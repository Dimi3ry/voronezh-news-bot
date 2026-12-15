"""Независимая оркестрация публикации новости в Telegram, ВК и MAX."""

from __future__ import annotations

import html
import logging
from collections.abc import Callable
from typing import Any

from .max_client import MaxClient, MaxError
from .models import NewsItem, PlatformPublicationResult
from .storage import NewsStorage
from .telegram_client import TelegramClient, TelegramError
from .vk_client import VKClient, VKError

logger = logging.getLogger(__name__)


def publish_across_platforms(
    item: NewsItem,
    *,
    settings: Any,
    storage: NewsStorage,
    telegram: TelegramClient,
    vk: VKClient | None,
    max_client: MaxClient | None,
    card_factory: Callable[[], bytes | None] | None,
    clear_alert: Callable[[str], None],
    notify_admins: Callable[[str, str], None],
    platforms: set[str] | None = None,
) -> PlatformPublicationResult:
    """Публикует новость по каждой платформе независимо и сохраняет её статус."""
    result = PlatformPublicationResult()
    selected_platforms = platforms or {"telegram", "vk", "max"}
    unknown_platforms = selected_platforms - {"telegram", "vk", "max"}
    if unknown_platforms:
        raise ValueError(f"Неизвестные платформы публикации: {sorted(unknown_platforms)}")

    if "telegram" in selected_platforms:
        storage.prepare_platform_publication(item, "telegram")
        storage.record_item(item, posted=False)
        try:
            message_id = telegram.publish_news_item(
                settings.telegram_channel_id,
                item,
                send_images=settings.send_images,
                include_source=settings.include_source,
                include_timestamp=settings.include_timestamp,
                disable_notification=settings.disable_notification,
                tz_name=settings.timezone,
                card_factory=card_factory,
                social_links=settings.social_links,
                brand_badge=settings.enable_photo_watermark,
            )
            result.telegram_posted = True
            result.telegram_message_id = message_id
            storage.record_item(item, posted=True, telegram_message_id=message_id)
            storage.record_platform_status(
                item,
                "telegram",
                posted=True,
                post_id=message_id,
            )
            clear_alert("telegram_auth_err")
        except TelegramError as exc:
            result.telegram_error_code = exc.code
            result.telegram_error_description = exc.description
            error = f"Ошибка отправки '{item.title}': {exc}"
            result.errors.append(error)
            logger.error(error)
            storage.record_platform_status(item, "telegram", posted=False, error=error)
            if exc.code in {401, 403, 404}:
                notify_admins(
                    "telegram_auth_err",
                    f"⚠️ <b>Проблема с публикацией в Telegram (код {exc.code})</b>\n\n"
                    f"<code>{html.escape(exc.description[:260])}</code>",
                )
            return result

    if "vk" in selected_platforms and vk is not None:
        try:
            storage.prepare_platform_publication(item, "vk")
            post_id = vk.publish_news_item(
                item,
                send_images=settings.send_images,
                include_source=settings.include_source,
                include_timestamp=settings.include_timestamp,
                tz_name=settings.timezone,
                card_factory=card_factory,
                social_links=settings.social_links,
                brand_badge=settings.enable_photo_watermark,
            )
            result.vk_posted = True
            result.vk_post_id = str(post_id)
            storage.record_platform_status(item, "vk", posted=True, post_id=post_id)
            clear_alert("vk_auth_err")
            logger.info(
                "Опубликовано в ВК [%s]: %s (post_id=%s)",
                item.source_name,
                item.title,
                post_id,
            )
        except VKError as exc:
            error = f"Ошибка отправки в ВК '{item.title}': {exc}"
            result.errors.append(error)
            storage.record_platform_status(item, "vk", posted=False, error=error)
            logger.error(error)
            if exc.code in {5, 15, 27}:
                notify_admins(
                    "vk_auth_err",
                    f"⚠️ <b>Проблема с публикацией в ВК (код {exc.code})</b>\n\n"
                    f"<code>{html.escape(str(exc)[:260])}</code>\n\n"
                    "Проверьте <code>VK_ACCESS_TOKEN</code> или права токена.",
                )

    if "max" in selected_platforms and max_client is not None:
        try:
            storage.prepare_platform_publication(item, "max")
            message_id = max_client.publish_news_item(
                item,
                send_images=settings.send_images,
                include_source=settings.include_source,
                include_timestamp=settings.include_timestamp,
                tz_name=settings.timezone,
                card_factory=card_factory,
                social_links=settings.social_links,
                brand_badge=settings.enable_photo_watermark,
            )
            result.max_posted = True
            result.max_post_id = str(message_id)
            storage.record_platform_status(item, "max", posted=True, post_id=message_id)
            clear_alert("max_auth_err")
            logger.info(
                "Опубликовано в MAX [%s]: %s (mid=%s)",
                item.source_name,
                item.title,
                message_id,
            )
        except MaxError as exc:
            error = f"Ошибка отправки в MAX '{item.title}': {exc}"
            result.errors.append(error)
            storage.record_platform_status(item, "max", posted=False, error=error)
            logger.error(error)
            if exc.code in {401, 403}:
                notify_admins(
                    "max_auth_err",
                    f"⚠️ <b>Проблема с публикацией в MAX (HTTP {exc.code})</b>\n\n"
                    f"<code>{html.escape(str(exc)[:260])}</code>\n\n"
                    "Проверьте <code>MAX_BOT_TOKEN</code> и права бота в канале.",
                )

    return result
