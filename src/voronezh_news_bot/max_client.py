"""Клиент MAX Bot API (platform-api.max.ru) для публикации новостей и карточек в канал MAX."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import requests

from .media_utils import download_and_prepare_image
from .models import NewsItem
from .text_utils import format_telegram_post, truncate_text

logger = logging.getLogger(__name__)

DEFAULT_MAX_API_BASE = "https://platform-api.max.ru"
_MAX_TEXT_LIMIT = 4000
_RE_BLOCKQUOTE_TAG = re.compile(r"</?blockquote>", re.IGNORECASE)


class MaxError(RuntimeError):
    """Ошибка ответа MAX Bot API."""

    def __init__(self, description: str, *, code: int | None = None) -> None:
        super().__init__(description)
        self.code = code
        self.description = description


def telegram_html_to_max_html(html_text: str) -> str:
    """Адаптирует Telegram HTML (убирает неподдерживаемый blockquote) под MAX format=html."""
    cleaned = _RE_BLOCKQUOTE_TAG.sub("", html_text).strip()
    return truncate_text(cleaned, _MAX_TEXT_LIMIT)


def _extract_uploaded_token(cdn_payload: Any, fallback_token: str = "") -> str:
    if isinstance(cdn_payload, dict):
        top = str(cdn_payload.get("token") or "").strip()
        if top:
            return top
        photos = cdn_payload.get("photos")
        if isinstance(photos, dict):
            for entry in photos.values():
                if isinstance(entry, dict):
                    tok = str(entry.get("token") or "").strip()
                    if tok:
                        return tok
    return fallback_token.strip()


def _extract_message_id(payload: Any) -> str:
    if isinstance(payload, dict):
        msg = payload.get("message")
        if isinstance(msg, dict):
            body = msg.get("body")
            if isinstance(body, dict) and body.get("mid"):
                return str(body["mid"])
            if msg.get("mid"):
                return str(msg["mid"])
        for key in ("mid", "message_id", "id"):
            if payload.get(key):
                return str(payload[key])
    return ""


class MaxClient:
    """Синхронный клиент MAX Bot API на базе requests.Session."""

    def __init__(
        self,
        token: str,
        chat_id: str | int = "",
        *,
        timeout: int = 20,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        api_base: str = DEFAULT_MAX_API_BASE,
    ) -> None:
        self.token = token.strip()
        self.chat_id = str(chat_id).strip()
        self.timeout = timeout
        self.api_base = (api_base or DEFAULT_MAX_API_BASE).strip().rstrip("/")
        self._session = session or requests.Session()
        if proxy_url and session is None:
            self._session.proxies.update({"http": proxy_url, "https": proxy_url})

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self.token}

    def _request(
        self,
        http_method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        max_attempts: int = 3,
    ) -> Any:
        url = f"{self.api_base}/{path.lstrip('/')}"
        last_exc: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._session.request(
                    http_method,
                    url,
                    headers=self._headers(),
                    params=params,
                    json=json_body,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < max_attempts:
                    time.sleep(min(1.5 * attempt, 5.0))
                    continue
                raise MaxError(f"Сетевая ошибка MAX API ({path}): {exc}") from exc

            try:
                body: Any = resp.json() if resp.content else {}
            except ValueError as exc:
                if resp.status_code >= 500 and attempt < max_attempts:
                    time.sleep(min(1.5 * attempt, 5.0))
                    continue
                raise MaxError(
                    f"Некорректный JSON от MAX API ({path}): HTTP {resp.status_code}",
                    code=resp.status_code,
                ) from exc

            if resp.status_code < 400 and not (isinstance(body, dict) and body.get("error")):
                return body

            err_code_str = ""
            err_msg = f"HTTP {resp.status_code}"
            if isinstance(body, dict):
                err_code_str = str(body.get("code") or body.get("error") or "")
                err_msg = str(body.get("message") or body.get("error_description") or err_msg)

            should_retry = (
                resp.status_code == 429
                or resp.status_code >= 500
                or "attachment.not.ready" in err_code_str
            )
            if should_retry and attempt < max_attempts:
                time.sleep(min(1.5 * attempt, 5.0))
                continue

            raise MaxError(
                f"MAX API {path} ({resp.status_code}): {err_msg}",
                code=resp.status_code,
            )

        raise MaxError(f"Не удалось выполнить MAX API {path}: {last_exc}")

    def get_me(self) -> dict[str, Any]:
        """Возвращает профиль бота в MAX для проверки токена."""
        res = self._request("GET", "/me")
        return dict(res) if isinstance(res, dict) else {}

    def get_chat(self, chat_id: str | int | None = None) -> dict[str, Any]:
        """Возвращает информацию о канале/чате MAX по его chat_id."""
        target = str(chat_id if chat_id is not None else self.chat_id).strip()
        if not target:
            raise MaxError("Не задан MAX_CHAT_ID")
        res = self._request("GET", f"/chats/{target}")
        return dict(res) if isinstance(res, dict) else {}

    def discover_chats(self, *, limit: int = 100) -> list[dict[str, str]]:
        """Извлекает доступные chat_id каналов и чатов из недавних обновлений бота."""
        res = self._request("GET", "/updates", params={"limit": limit, "timeout": 0})
        updates = res.get("updates") if isinstance(res, dict) else None
        if not isinstance(updates, list):
            return []

        found: dict[str, dict[str, str]] = {}
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            chat_id = upd.get("chat_id")
            title = ""
            chat_type = ""
            msg = upd.get("message")
            if isinstance(msg, dict):
                rec = msg.get("recipient")
                if isinstance(rec, dict):
                    chat_id = chat_id or rec.get("chat_id")
                    chat_type = str(rec.get("chat_type") or "")
            chat_obj = upd.get("chat")
            if isinstance(chat_obj, dict):
                chat_id = chat_id or chat_obj.get("chat_id")
                title = str(chat_obj.get("title") or "")
                chat_type = str(chat_obj.get("type") or chat_type)
            if chat_id is not None:
                cid = str(chat_id)
                existing = found.get(cid)
                if existing is None or (title and not existing.get("title")):
                    found[cid] = {"chat_id": cid, "title": title, "type": chat_type}
        return list(found.values())

    def upload_image(self, photo_bytes: bytes, filename: str = "image.jpg") -> str:
        """Загружает изображение через POST /uploads?type=image и возвращает токен вложения."""
        init_res = self._request("POST", "/uploads", params={"type": "image"})
        if not isinstance(init_res, dict):
            raise MaxError("MAX /uploads вернул некорректный ответ")

        upload_url = str(init_res.get("url") or init_res.get("upload_url") or "").strip()
        init_token = str(init_res.get("token") or "").strip()
        if not upload_url:
            raise MaxError("MAX /uploads не вернул URL для загрузки файла")

        mime = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
        try:
            resp = self._session.post(
                upload_url,
                files={"data": (filename, photo_bytes, mime)},
                timeout=max(self.timeout, 30),
            )
            resp.raise_for_status()
            cdn_payload = resp.json() if resp.content else {}
        except requests.RequestException as exc:
            raise MaxError(f"Ошибка загрузки фото в CDN MAX: {exc}") from exc
        except ValueError:
            cdn_payload = {}

        token = _extract_uploaded_token(cdn_payload, init_token)
        if not token:
            raise MaxError("MAX CDN не вернул token загруженного изображения")
        return token

    def send_message(
        self,
        html_text: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        html_format: bool = True,
    ) -> str:
        """Отправляет сообщение в целевой канал/чат MAX."""
        if not self.chat_id:
            raise MaxError("Не задан MAX_CHAT_ID")
        prepared = telegram_html_to_max_html(html_text) if html_format else truncate_text(html_text, _MAX_TEXT_LIMIT)
        payload: dict[str, Any] = {"text": prepared}
        if html_format:
            payload["format"] = "html"
        if attachments:
            payload["attachments"] = attachments
        res = self._request("POST", "/messages", params={"chat_id": self.chat_id}, json_body=payload)
        return _extract_message_id(res)

    def send_photo_and_text(
        self,
        html_text: str,
        photo_bytes: bytes,
        filename: str = "card.jpg",
    ) -> str:
        """Загружает фото и отправляет пост в MAX с автоматическим фоллбэком на текст при ошибке медиа."""
        try:
            token = self.upload_image(photo_bytes, filename)
            attachments = [{"type": "image", "payload": {"token": token}}]
            return self.send_message(html_text, attachments=attachments)
        except MaxError as exc:
            if exc.code in {401, 403}:
                raise
            logger.warning("Не удалось отправить фото в MAX (%s), отправляю текстом.", exc)
        except requests.RequestException as exc:
            logger.warning("Сетевая ошибка загрузки фото в MAX (%s), отправляю текстом.", exc)
        return self.send_message(html_text)

    def publish_news_item(
        self,
        item: NewsItem,
        *,
        send_images: bool = True,
        include_source: bool = False,
        include_timestamp: bool = False,
        tz_name: str = "Europe/Moscow",
        card_factory: Callable[[], bytes | None] | None = None,
        social_links: tuple[tuple[str, str], ...] | None = None,
        brand_badge: bool = False,
    ) -> str:
        """Публикует новость в канал MAX с фото, брендированной карточкой или текстом."""
        html_text = format_telegram_post(
            item,
            max_length=3900,
            tz_name=tz_name,
            include_source=include_source,
            include_timestamp=include_timestamp,
            social_links=social_links,
        )
        if send_images:
            prepared: tuple[bytes, str] | None = (
                download_and_prepare_image(
                    self._session,
                    item.image_url,
                    timeout=self.timeout,
                    brand_badge=brand_badge,
                )
                if item.image_url
                else None
            )
            if prepared is None and card_factory is not None:
                card_bytes = card_factory()
                if card_bytes:
                    prepared = (card_bytes, "news_card.jpg")
            if prepared is not None:
                return self.send_photo_and_text(html_text, prepared[0], prepared[1])

        return self.send_message(html_text)
