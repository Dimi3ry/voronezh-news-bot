"""Клиент Telegram Bot API с загрузкой/конвертацией изображений и обработкой 429/ретраев."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any

import requests

from .media_utils import download_and_prepare_image as _prepare_image
from .models import NewsItem
from .text_utils import addresses_exceed_limit, format_telegram_post

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Ошибка ответа Telegram Bot API."""

    def __init__(
        self,
        description: str,
        *,
        code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(description)
        self.code = code
        self.description = description
        self.retry_after = retry_after


class TelegramClient:
    """Лёгкий синхронный клиент Telegram Bot API на базе requests.Session."""

    def __init__(
        self,
        token: str,
        *,
        timeout: int = 15,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        api_base: str = TELEGRAM_API_BASE,
    ) -> None:
        self.token = token
        self.timeout = timeout
        self.api_base = api_base.rstrip("/")
        self._session = session or requests.Session()
        if proxy_url and session is None:
            self._session.proxies.update({"http": proxy_url, "https": proxy_url})

    def _endpoint(self, method: str) -> str:
        return f"{self.api_base}/bot{self.token}/{method}"

    def _request(
        self,
        method: str,
        *,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        timeout: int | None = None,
        max_attempts: int = 3,
    ) -> Any:
        url = self._endpoint(method)
        req_timeout = timeout or self.timeout
        last_exc: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._session.post(url, data=data, files=files, timeout=req_timeout)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < max_attempts:
                    time.sleep(min(2 * attempt, 5))
                    continue
                raise TelegramError(f"Сетевая ошибка Telegram API ({method}): {exc}") from exc

            try:
                payload = resp.json()
            except ValueError as exc:
                if resp.status_code >= 500 and attempt < max_attempts:
                    time.sleep(min(2 * attempt, 5))
                    continue
                raise TelegramError(
                    f"Некорректный JSON от Telegram API ({method}): HTTP {resp.status_code}",
                    code=resp.status_code,
                ) from exc

            if payload.get("ok"):
                return payload.get("result")

            code = int(payload.get("error_code") or resp.status_code or 0)
            description = str(payload.get("description") or f"HTTP {resp.status_code}")
            params = payload.get("parameters") or {}
            retry_after = params.get("retry_after")

            if code == 429 and retry_after is not None and attempt < max_attempts:
                wait_seconds = min(int(retry_after) + 1, 60)
                logger.warning("Telegram rate limit (429), пауза %s сек.", wait_seconds)
                time.sleep(wait_seconds)
                continue

            if code >= 500 and attempt < max_attempts:
                time.sleep(min(2 * attempt, 5))
                continue

            raise TelegramError(
                description,
                code=code,
                retry_after=int(retry_after) if retry_after is not None else None,
            )

        raise TelegramError(f"Не удалось выполнить {method}: {last_exc}")

    def get_me(self) -> dict[str, Any]:
        return dict(self._request("getMe"))

    def get_chat(self, chat_id: str | int) -> dict[str, Any]:
        return dict(self._request("getChat", data={"chat_id": str(chat_id)}))

    def get_updates(self, *, offset: int | None = None, timeout: int = 20) -> list[dict[str, Any]]:
        data: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": '["message", "callback_query"]',
        }
        if offset is not None:
            data["offset"] = offset
        result = self._request("getUpdates", data=data, timeout=timeout + 10)
        return list(result) if isinstance(result, list) else []

    def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        disable_web_page_preview: bool = False,
        disable_notification: bool = False,
        reply_markup: dict[str, Any] | None = None,
    ) -> int:
        data: dict[str, Any] = {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true" if disable_web_page_preview else "false",
            "disable_notification": "true" if disable_notification else "false",
        }
        if reply_markup is not None:
            data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        result = self._request("sendMessage", data=data)
        return int(result["message_id"])

    def send_photo_bytes(
        self,
        chat_id: str | int,
        photo_bytes: bytes,
        filename: str,
        caption: str,
        *,
        disable_notification: bool = False,
        reply_markup: dict[str, Any] | None = None,
    ) -> int:
        content_type = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
        data: dict[str, Any] = {
            "chat_id": str(chat_id),
            "caption": caption,
            "parse_mode": "HTML",
            "disable_notification": "true" if disable_notification else "false",
        }
        if reply_markup is not None:
            data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        result = self._request(
            "sendPhoto",
            data=data,
            files={"photo": (filename, photo_bytes, content_type)},
        )
        return int(result["message_id"])

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        data: dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "show_alert": "true" if show_alert else "false",
        }
        if text:
            data["text"] = text[:200]
        self._request("answerCallbackQuery", data=data)

    def edit_message_reply_markup(
        self,
        chat_id: str | int,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": message_id,
            "reply_markup": json.dumps(reply_markup or {"inline_keyboard": []}, ensure_ascii=False),
        }
        self._request("editMessageReplyMarkup", data=data)

    def download_file_bytes(self, file_id: str) -> tuple[bytes, str] | None:
        """Скачивает файл из Telegram по file_id для перепубликации в канал и ВК."""
        info = self._request("getFile", data={"file_id": file_id})
        file_path = str(info.get("file_path") or "").strip() if isinstance(info, dict) else ""
        if not file_path:
            return None
        url = f"{self.api_base}/file/bot{self.token}/{file_path.lstrip('/')}"
        try:
            resp = self._session.get(url, timeout=self.timeout)
            resp.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("Не удалось скачать файл %s из Telegram: %s", file_id, exc)
            return None
        filename = file_path.rsplit("/", 1)[-1] or "submission.jpg"
        return resp.content, filename

    def download_and_prepare_image(self, image_url: str, *, brand_badge: bool = False) -> tuple[bytes, str] | None:
        """Скачивает картинку и при необходимости конвертирует WEBP/RGBA в JPEG для Telegram."""
        return _prepare_image(self._session, image_url, timeout=self.timeout, brand_badge=brand_badge)

    def publish_news_item(
        self,
        channel_id: str | int,
        item: NewsItem,
        *,
        send_images: bool = True,
        include_source: bool = False,
        include_timestamp: bool = False,
        disable_notification: bool = False,
        tz_name: str = "Europe/Moscow",
        card_factory: Callable[[], bytes | None] | None = None,
        social_links: tuple[tuple[str, str], ...] | None = None,
        brand_badge: bool = False,
    ) -> int:
        """Публикует новость в канал с картинкой, фирменной карточкой-заглушкой или текстом."""
        prefer_full_text = addresses_exceed_limit(
            item,
            max_length=1024,
            tz_name=tz_name,
            include_source=include_source,
            include_timestamp=include_timestamp,
            social_links=social_links,
        )
        if prefer_full_text:
            logger.info(
                "Полный список улиц/домов не помещается в подпись к фото (1024 симв.) "
                "для %s — отправляю полным текстом.",
                item.url,
            )

        if send_images and not prefer_full_text:
            prepared: tuple[bytes, str] | None = (
                self.download_and_prepare_image(item.image_url, brand_badge=brand_badge) if item.image_url else None
            )
            if prepared is None and card_factory is not None:
                card_bytes = card_factory()
                if card_bytes is not None:
                    prepared = (card_bytes, "news_card.jpg")
            if prepared is not None:
                photo_bytes, filename = prepared
                caption = format_telegram_post(
                    item,
                    max_length=1024,
                    tz_name=tz_name,
                    include_source=include_source,
                    include_timestamp=include_timestamp,
                    social_links=social_links,
                )
                try:
                    return self.send_photo_bytes(
                        channel_id,
                        photo_bytes,
                        filename,
                        caption,
                        disable_notification=disable_notification,
                    )
                except TelegramError as exc:
                    if exc.code == 400:
                        logger.warning(
                            "Telegram отклонил фото для %s (%s), отправляю текстом.",
                            item.url,
                            exc.description,
                        )
                    else:
                        raise

        text = format_telegram_post(
            item,
            max_length=4096,
            tz_name=tz_name,
            include_source=include_source,
            include_timestamp=include_timestamp,
            social_links=social_links,
        )
        return self.send_message(
            channel_id,
            text,
            disable_web_page_preview=not include_source,
            disable_notification=disable_notification,
        )
