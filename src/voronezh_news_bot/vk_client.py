"""Клиент VK API для публикации постов и изображений на стену сообщества ВКонтакте."""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

import requests

from .media_utils import download_and_prepare_image
from .models import NewsItem
from .text_utils import format_vk_post

logger = logging.getLogger(__name__)

VK_API_BASE = "https://api.vk.com/method"
_RE_GROUP_NUMERIC = re.compile(r"^-?(?:club|public)?(\d+)$", re.IGNORECASE)


class VKError(RuntimeError):
    """Ошибка ответа VK API."""

    def __init__(self, description: str, *, code: int | None = None) -> None:
        super().__init__(description)
        self.code = code
        self.description = description


class VKClient:
    """Синхронный клиент VK API для постинга на стену сообщества."""

    def __init__(
        self,
        access_token: str,
        group_id: int | str,
        *,
        api_version: str = "5.199",
        timeout: int = 20,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        api_base: str = VK_API_BASE,
    ) -> None:
        self.access_token = access_token.strip()
        self.raw_group_id = str(group_id).strip()
        self.api_version = api_version.strip() or "5.199"
        self.timeout = timeout
        self.api_base = api_base.rstrip("/")
        self._session = session or requests.Session()
        if proxy_url and session is None:
            self._session.proxies.update({"http": proxy_url, "https": proxy_url})
        self._resolved_group_id: int | None = None

    def _call(self, method: str, params: dict[str, Any] | None = None, *, max_attempts: int = 3) -> Any:
        url = f"{self.api_base}/{method}"
        payload_data: dict[str, Any] = dict(params or {})
        payload_data["access_token"] = self.access_token
        payload_data["v"] = self.api_version

        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._session.post(url, data=payload_data, timeout=self.timeout)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < max_attempts:
                    time.sleep(min(2 * attempt, 5))
                    continue
                raise VKError(f"Сетевая ошибка VK API ({method}): {exc}") from exc

            try:
                body = resp.json()
            except ValueError as exc:
                if resp.status_code >= 500 and attempt < max_attempts:
                    time.sleep(min(2 * attempt, 5))
                    continue
                raise VKError(
                    f"Некорректный JSON от VK API ({method}): HTTP {resp.status_code}",
                    code=resp.status_code,
                ) from exc

            if "error" not in body:
                return body.get("response")

            err = body["error"]
            code = int(err.get("error_code") or 0)
            msg = str(err.get("error_msg") or "Unknown VK error")

            if code in {6, 10} and attempt < max_attempts:
                time.sleep(1.1 * attempt)
                continue

            if code == 27:
                msg = (
                    f"{msg}. Для wall.post и загрузки фото нужен пользовательский токен "
                    "(User Access Token с правами wall, photos, offline, groups), а не токен сообщества."
                )

            raise VKError(f"VK API {method} ({code}): {msg}", code=code)

        raise VKError(f"Не удалось выполнить VK API {method}: {last_exc}")

    def resolve_group_id(self) -> int:
        """Возвращает положительный числовой ID сообщества ВКонтакте."""
        if self._resolved_group_id is not None:
            return self._resolved_group_id

        raw = self.raw_group_id
        if raw.startswith(("http://", "https://")):
            path = urlsplit(raw).path.strip("/")
            raw = path.split("/", 1)[0]
        raw = raw.lstrip("@").strip()

        m = _RE_GROUP_NUMERIC.match(raw)
        if m:
            self._resolved_group_id = int(m.group(1))
            return self._resolved_group_id

        resolved = self._call("utils.resolveScreenName", {"screen_name": raw})
        if not isinstance(resolved, dict) or resolved.get("type") not in {"group", "page", "event"}:
            raise VKError(f"Не удалось определить ID сообщества ВКонтакте по адресу {self.raw_group_id!r}")
        self._resolved_group_id = abs(int(resolved["object_id"]))
        return self._resolved_group_id

    def check_connection(self) -> dict[str, Any]:
        """Проверяет токен и доступ к целевому сообществу."""
        gid = self.resolve_group_id()
        groups = self._call("groups.getById", {"group_id": gid})
        if isinstance(groups, dict) and "groups" in groups:
            items = groups["groups"]
        elif isinstance(groups, list):
            items = groups
        else:
            items = []
        return dict(items[0]) if items else {"id": gid}

    def upload_wall_photo(self, photo_bytes: bytes, filename: str, group_id: int) -> str:
        """Загружает фото на стену сообщества и возвращает вложение вида photo<owner>_<id>."""
        server_info = self._call("photos.getWallUploadServer", {"group_id": group_id})
        upload_url = str(server_info["upload_url"])
        mime = "image/png" if filename.lower().endswith(".png") else "image/jpeg"

        resp = self._session.post(
            upload_url,
            files={"photo": (filename, photo_bytes, mime)},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        uploaded = resp.json()
        if not uploaded.get("photo") or uploaded.get("photo") == "[]":
            raise VKError("Сервер загрузки фото ВК вернул пустой результат")

        saved = self._call(
            "photos.saveWallPhoto",
            {
                "group_id": group_id,
                "server": uploaded["server"],
                "photo": uploaded["photo"],
                "hash": uploaded["hash"],
            },
        )
        photo_obj = saved[0]
        return f"photo{photo_obj['owner_id']}_{photo_obj['id']}"

    def post_text(self, message: str, *, attachments: str | None = None) -> int:
        """Публикует текстовый пост (и опциональные вложения) от имени сообщества."""
        gid = self.resolve_group_id()
        params: dict[str, Any] = {
            "owner_id": -gid,
            "from_group": 1,
            "message": message,
        }
        if attachments:
            params["attachments"] = attachments
        result = self._call("wall.post", params)
        return int(result["post_id"])

    def publish_news_item(
        self,
        item: NewsItem,
        *,
        send_images: bool = True,
        include_source: bool = False,
        include_timestamp: bool = False,
        tz_name: str = "Europe/Moscow",
    ) -> int:
        """Публикует новость (с фото при наличии) на стену сообщества ВКонтакте."""
        gid = self.resolve_group_id()
        message = format_vk_post(
            item,
            tz_name=tz_name,
            include_source=include_source,
            include_timestamp=include_timestamp,
        )

        attachment: str | None = None
        if send_images and item.image_url:
            prepared = download_and_prepare_image(self._session, item.image_url, timeout=self.timeout)
            if prepared is not None:
                photo_bytes, filename = prepared
                try:
                    attachment = self.upload_wall_photo(photo_bytes, filename, gid)
                except (VKError, requests.RequestException, ValueError, KeyError) as exc:
                    if isinstance(exc, VKError) and exc.code == 27:
                        raise
                    logger.warning("Не удалось загрузить фото в ВК для %s (%s), публикую текстом.", item.url, exc)

        return self.post_text(message, attachments=attachment)
