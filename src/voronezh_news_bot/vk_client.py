"""Клиент VK API для публикации постов и изображений на стену сообщества ВКонтакте."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from .media_utils import download_and_prepare_image
from .models import FeedSource, NewsItem
from .text_utils import format_vk_post, normalize_url, truncate_text

if TYPE_CHECKING:
    from .storage import NewsStorage

logger = logging.getLogger(__name__)

VK_API_BASE = "https://api.vk.com/method"
VK_ID_AUTHORIZE_URL = "https://id.vk.ru/authorize"
VK_ID_TOKEN_URL = "https://id.vk.ru/oauth2/auth"
VK_DEFAULT_REDIRECT_URI = "https://oauth.vk.com/blank.html"
VK_DEFAULT_SCOPE = "wall photos groups"
_RE_GROUP_NUMERIC = re.compile(r"^-?(?:club|public)?(\d+)$", re.IGNORECASE)


class VKError(RuntimeError):
    """Ошибка ответа VK API."""

    def __init__(self, description: str, *, code: int | None = None) -> None:
        super().__init__(description)
        self.code = code
        self.description = description


def _build_session(proxy_url: str | None = None, session: requests.Session | None = None) -> requests.Session:
    client = session or requests.Session()
    if proxy_url and session is None:
        client.proxies.update({"http": proxy_url, "https": proxy_url})
    return client


def generate_pkce_pair() -> tuple[str, str]:
    """Генерирует пару (code_verifier, code_challenge) для OAuth 2.1 PKCE S256."""
    code_verifier = secrets.token_urlsafe(64)[:86]
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return code_verifier, code_challenge


def generate_state() -> str:
    """Генерирует случайный параметр state (не короче 32 символов)."""
    return secrets.token_urlsafe(32)


def build_vkid_authorize_url(
    client_id: str,
    *,
    redirect_uri: str = VK_DEFAULT_REDIRECT_URI,
    scope: str = VK_DEFAULT_SCOPE,
    code_verifier: str | None = None,
    state: str | None = None,
    authorize_url: str = VK_ID_AUTHORIZE_URL,
) -> dict[str, str]:
    """Формирует ссылку авторизации VK ID OAuth 2.1 с PKCE и возвращает её вместе с параметрами."""
    clean_client_id = client_id.strip()
    if not clean_client_id:
        raise VKError("Не указан VK_CLIENT_ID для генерации ссылки VK ID")

    if code_verifier:
        verifier = code_verifier.strip()
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    else:
        verifier, challenge = generate_pkce_pair()

    auth_state = state.strip() if state else generate_state()
    clean_redirect = redirect_uri.strip() or VK_DEFAULT_REDIRECT_URI
    clean_scope = " ".join(scope.split()) or VK_DEFAULT_SCOPE

    query = urlencode({
        "client_id": clean_client_id,
        "redirect_uri": clean_redirect,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": auth_state,
        "scope": clean_scope,
    })
    return {
        "url": f"{authorize_url.rstrip('/')}?{query}",
        "code_verifier": verifier,
        "code_challenge": challenge,
        "state": auth_state,
        "redirect_uri": clean_redirect,
        "scope": clean_scope,
    }


def parse_vkid_callback(callback_input: str) -> dict[str, str]:
    """Извлекает code, device_id и state из redirect URL или строки параметров VK ID."""
    raw = callback_input.strip()
    if not raw:
        raise VKError("Пустой redirect URL от VK ID")

    if "://" in raw or raw.startswith("?") or "#" in raw:
        parts = urlsplit(raw)
        params: dict[str, list[str]] = {}
        for chunk in (parts.query, parts.fragment):
            for key, values in parse_qs(chunk, keep_blank_values=False).items():
                params.setdefault(key, []).extend(values)
    else:
        params = parse_qs(raw.lstrip("?"), keep_blank_values=False)

    if "error" in params:
        err = params["error"][0]
        desc = params.get("error_description", [""])[0]
        detail = f"{err}: {desc}".strip(": ")
        raise VKError(f"VK ID вернул ошибку авторизации: {detail}")

    code = (params.get("code") or [""])[0].strip()
    device_id = (params.get("device_id") or [""])[0].strip()
    state = (params.get("state") or [""])[0].strip()
    if not code:
        raise VKError("В ссылке VK ID не найден параметр code")
    return {"code": code, "device_id": device_id, "state": state}


def _post_vkid_oauth(
    token_url: str,
    payload: dict[str, str],
    *,
    session: requests.Session | None = None,
    timeout: int = 20,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """Выполняет POST-запрос к OAuth 2.1 endpoint VK ID и валидирует JSON-ответ."""
    client = _build_session(proxy_url=proxy_url, session=session)
    try:
        resp = client.post(token_url, data=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise VKError(f"Сетевая ошибка VK ID OAuth: {exc}") from exc

    try:
        body = resp.json()
    except ValueError as exc:
        raise VKError(f"Некорректный JSON от VK ID OAuth: HTTP {resp.status_code}", code=resp.status_code) from exc

    if not isinstance(body, dict):
        raise VKError("Неожиданный формат ответа от VK ID OAuth")

    if "error" in body:
        err = body.get("error")
        desc = body.get("error_description") or ""
        raise VKError(f"Ошибка VK ID OAuth ({err}): {desc}".strip())

    if resp.status_code >= 400 or not body.get("access_token"):
        raise VKError(f"VK ID OAuth не вернул access_token (HTTP {resp.status_code})", code=resp.status_code)

    expires_raw = body.get("expires_in", 3600)
    try:
        expires_in = max(int(expires_raw), 60)
    except (TypeError, ValueError):
        expires_in = 3600

    return {
        "access_token": str(body["access_token"]).strip(),
        "refresh_token": str(body.get("refresh_token") or "").strip() or None,
        "expires_in": expires_in,
        "user_id": body.get("user_id"),
        "scope": str(body.get("scope") or "").strip(),
        "state": str(body.get("state") or "").strip() or None,
    }


def exchange_vkid_code(
    *,
    client_id: str,
    code: str,
    device_id: str,
    code_verifier: str,
    redirect_uri: str = VK_DEFAULT_REDIRECT_URI,
    state: str | None = None,
    expected_state: str | None = None,
    session: requests.Session | None = None,
    timeout: int = 20,
    proxy_url: str | None = None,
    token_url: str = VK_ID_TOKEN_URL,
) -> dict[str, Any]:
    """Обменивает authorization code + PKCE code_verifier на пару токенов VK ID."""
    if expected_state and state and state != expected_state:
        raise VKError("Параметр state в callback-ссылке не совпадает с исходным")
    if not device_id.strip():
        raise VKError("В callback-ссылке отсутствует device_id; передайте его через --device-id")

    payload = {
        "grant_type": "authorization_code",
        "client_id": client_id.strip(),
        "code": code.strip(),
        "redirect_uri": redirect_uri.strip() or VK_DEFAULT_REDIRECT_URI,
        "code_verifier": code_verifier.strip(),
        "device_id": device_id.strip(),
        "state": (state or expected_state or generate_state()).strip(),
    }
    return _post_vkid_oauth(token_url, payload, session=session, timeout=timeout, proxy_url=proxy_url)


def refresh_vkid_tokens(
    *,
    client_id: str,
    refresh_token: str,
    device_id: str,
    state: str | None = None,
    session: requests.Session | None = None,
    timeout: int = 20,
    proxy_url: str | None = None,
    token_url: str = VK_ID_TOKEN_URL,
) -> dict[str, Any]:
    """Обновляет access_token и refresh_token через VK ID OAuth 2.1."""
    if not client_id.strip() or not refresh_token.strip() or not device_id.strip():
        raise VKError("Для обновления VK ID токена нужны VK_CLIENT_ID, VK_REFRESH_TOKEN и VK_DEVICE_ID")

    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id.strip(),
        "refresh_token": refresh_token.strip(),
        "device_id": device_id.strip(),
        "state": (state or generate_state()).strip(),
    }
    return _post_vkid_oauth(token_url, payload, session=session, timeout=timeout, proxy_url=proxy_url)


class VKIDTokenManager:
    """Хранит и автоматически обновляет VK ID OAuth 2.1 токены в SQLite."""

    STATE_ACCESS_TOKEN = "vk_access_token"
    STATE_REFRESH_TOKEN = "vk_refresh_token"
    STATE_DEVICE_ID = "vk_device_id"
    STATE_EXPIRES_AT = "vk_token_expires_at"
    STATE_SEED_REFRESH_HASH = "vk_seed_refresh_sha256"

    def __init__(
        self,
        *,
        client_id: str | None = None,
        refresh_token: str | None = None,
        device_id: str | None = None,
        access_token: str | None = None,
        storage: NewsStorage | None = None,
        timeout: int = 20,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        token_url: str = VK_ID_TOKEN_URL,
        refresh_margin_seconds: int = 120,
    ) -> None:
        self.client_id = (client_id or "").strip() or None
        self.seed_refresh_token = (refresh_token or "").strip() or None
        self.seed_device_id = (device_id or "").strip() or None
        self.static_access_token = (access_token or "").strip() or None
        self.storage = storage
        self.timeout = timeout
        self._session = _build_session(proxy_url=proxy_url, session=session)
        self.token_url = token_url
        self.refresh_margin_seconds = refresh_margin_seconds

        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._device_id: str | None = None
        self._expires_at: float = 0.0
        self._loaded = False

    @property
    def can_refresh(self) -> bool:
        self._load_state()
        return bool(self.client_id and self._refresh_token and self._device_id)

    def _load_state(self) -> None:
        if self._loaded:
            return
        self._loaded = True

        stored_refresh = self.storage.get_state(self.STATE_REFRESH_TOKEN) if self.storage else None
        stored_device = self.storage.get_state(self.STATE_DEVICE_ID) if self.storage else None
        stored_access = self.storage.get_state(self.STATE_ACCESS_TOKEN) if self.storage else None
        stored_exp = self.storage.get_state(self.STATE_EXPIRES_AT) if self.storage else None
        stored_seed_hash = self.storage.get_state(self.STATE_SEED_REFRESH_HASH) if self.storage else None

        seed_hash = (
            hashlib.sha256(self.seed_refresh_token.encode("utf-8")).hexdigest()
            if self.seed_refresh_token
            else None
        )
        seed_changed = bool(seed_hash and stored_seed_hash and seed_hash != stored_seed_hash)

        if seed_changed or not stored_refresh:
            self._refresh_token = self.seed_refresh_token
            self._device_id = self.seed_device_id or stored_device
            self._access_token = None if seed_changed else (stored_access or None)
            self._expires_at = 0.0
            if not seed_changed and stored_exp:
                try:
                    self._expires_at = float(stored_exp)
                except ValueError:
                    self._expires_at = 0.0
        else:
            self._refresh_token = stored_refresh
            self._device_id = stored_device or self.seed_device_id
            self._access_token = stored_access or None
            if stored_exp:
                try:
                    self._expires_at = float(stored_exp)
                except ValueError:
                    self._expires_at = 0.0

        if self.storage and seed_hash and (seed_changed or stored_seed_hash != seed_hash):
            self.storage.set_state(self.STATE_SEED_REFRESH_HASH, seed_hash)
            if self._refresh_token:
                self.storage.set_state(self.STATE_REFRESH_TOKEN, self._refresh_token)
            if self._device_id:
                self.storage.set_state(self.STATE_DEVICE_ID, self._device_id)
            if seed_changed:
                self.storage.set_state(self.STATE_ACCESS_TOKEN, "")
                self.storage.set_state(self.STATE_EXPIRES_AT, "0")

    def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Возвращает актуальный access_token, при необходимости обновляя его через refresh_token."""
        self._load_state()
        now = time.time()

        if (
            not force_refresh
            and self._access_token
            and self._expires_at > (now + self.refresh_margin_seconds)
        ):
            return self._access_token

        if self.client_id and self._refresh_token and self._device_id:
            logger.info("Обновляю access_token VK ID через refresh_token...")
            tokens = refresh_vkid_tokens(
                client_id=self.client_id,
                refresh_token=self._refresh_token,
                device_id=self._device_id,
                session=self._session,
                timeout=self.timeout,
                token_url=self.token_url,
            )
            self._access_token = str(tokens["access_token"])
            if tokens.get("refresh_token"):
                self._refresh_token = str(tokens["refresh_token"])
            self._expires_at = now + int(tokens["expires_in"])

            if self.storage is not None:
                self.storage.set_state(self.STATE_ACCESS_TOKEN, self._access_token)
                self.storage.set_state(self.STATE_EXPIRES_AT, str(int(self._expires_at)))
                if self._refresh_token:
                    self.storage.set_state(self.STATE_REFRESH_TOKEN, self._refresh_token)
                if self._device_id:
                    self.storage.set_state(self.STATE_DEVICE_ID, self._device_id)

            return self._access_token

        if self.static_access_token and not force_refresh:
            return self.static_access_token

        raise VKError("Не настроен действующий VK_ACCESS_TOKEN или пара VK_CLIENT_ID + VK_REFRESH_TOKEN + VK_DEVICE_ID")


class VKClient:
    """Синхронный клиент VK API для постинга на стену сообщества."""

    def __init__(
        self,
        access_token: str | None,
        group_id: int | str | None = "",
        *,
        api_version: str = "5.199",
        timeout: int = 20,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        api_base: str = VK_API_BASE,
        token_manager: VKIDTokenManager | None = None,
    ) -> None:
        self.access_token = (access_token or "").strip()
        self.raw_group_id = "" if group_id is None else str(group_id).strip()
        self.api_version = api_version.strip() or "5.199"
        self.timeout = timeout
        self.api_base = api_base.rstrip("/")
        self._session = _build_session(proxy_url=proxy_url, session=session)
        self.token_manager = token_manager
        self._resolved_group_id: int | None = None

    def _resolve_token(self, *, force_refresh: bool = False) -> str:
        if self.token_manager is not None:
            return self.token_manager.get_access_token(force_refresh=force_refresh)
        if not self.access_token:
            raise VKError("Не задан VK access_token")
        return self.access_token

    def _call(self, method: str, params: dict[str, Any] | None = None, *, max_attempts: int = 3) -> Any:
        url = f"{self.api_base}/{method}"
        payload_data: dict[str, Any] = dict(params or {})
        payload_data["access_token"] = self._resolve_token()
        payload_data["v"] = self.api_version

        last_exc: Exception | None = None
        refreshed_on_auth_error = False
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

            if code == 5 and not refreshed_on_auth_error and self.token_manager and self.token_manager.can_refresh:
                refreshed_on_auth_error = True
                logger.warning("VK API вернул ошибку авторизации (5), принудительно обновляю VK ID токен...")
                payload_data["access_token"] = self._resolve_token(force_refresh=True)
                continue

            if code in {6, 10} and attempt < max_attempts:
                time.sleep(1.1 * attempt)
                continue

            if code == 27:
                msg = (
                    f"{msg}. Для wall.post и загрузки фото нужен пользовательский токен "
                    "(User Access Token с правами wall, photos, groups), а не токен сообщества."
                )

            raise VKError(f"VK API {method} ({code}): {msg}", code=code)

        raise VKError(f"Не удалось выполнить VK API {method}: {last_exc}")

    def _get_group_via_community_token(self, group_id: int | str | None = None) -> dict[str, Any] | None:
        params = {"group_id": group_id} if group_id else {}
        groups = self._call("groups.getById", params)
        if isinstance(groups, dict) and "groups" in groups:
            items = groups["groups"]
        elif isinstance(groups, list):
            items = groups
        else:
            items = []
        return dict(items[0]) if items else None

    def resolve_group_id(self) -> int:
        """Возвращает положительный числовой ID сообщества ВКонтакте."""
        if self._resolved_group_id is not None:
            return self._resolved_group_id

        raw = self.raw_group_id
        if raw.startswith(("http://", "https://")):
            path = urlsplit(raw).path.strip("/")
            raw = path.split("/", 1)[0]
        raw = raw.lstrip("@").strip()

        if not raw:
            info = self._get_group_via_community_token()
            if not info or not info.get("id"):
                raise VKError("Не удалось определить ID сообщества по ключу доступа ВК; задайте VK_GROUP_ID.")
            self._resolved_group_id = abs(int(info["id"]))
            return self._resolved_group_id

        m = _RE_GROUP_NUMERIC.match(raw)
        if m:
            self._resolved_group_id = int(m.group(1))
            return self._resolved_group_id

        try:
            resolved = self._call("utils.resolveScreenName", {"screen_name": raw})
        except VKError as exc:
            if exc.code != 27:
                raise
            info = self._get_group_via_community_token(raw) or self._get_group_via_community_token()
            if info and info.get("id"):
                self._resolved_group_id = abs(int(info["id"]))
                return self._resolved_group_id
            raise

        if not isinstance(resolved, dict) or resolved.get("type") not in {"group", "page", "event"}:
            raise VKError(f"Не удалось определить ID сообщества ВКонтакте по адресу {self.raw_group_id!r}")
        self._resolved_group_id = abs(int(resolved["object_id"]))
        return self._resolved_group_id

    def check_connection(self) -> dict[str, Any]:
        """Проверяет токен и доступ к целевому сообществу."""
        gid = self.resolve_group_id()
        info = self._get_group_via_community_token(gid)
        return info if info is not None else {"id": gid}

    def check_photo_upload_permission(self) -> bool:
        """Проверяет право токена запрашивать сервер загрузки фото для стены сообщества."""
        gid = self.resolve_group_id()
        server_info = self._call("photos.getWallUploadServer", {"group_id": gid})
        return isinstance(server_info, dict) and bool(server_info.get("upload_url"))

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
        card_factory: Callable[[], bytes | None] | None = None,
        social_links: tuple[tuple[str, str], ...] | None = None,
        brand_badge: bool = False,
    ) -> int:
        """Публикует новость (с фото или карточкой при наличии) на стену сообщества ВКонтакте."""
        gid = self.resolve_group_id()
        message = format_vk_post(
            item,
            tz_name=tz_name,
            include_source=include_source,
            include_timestamp=include_timestamp,
            social_links=social_links,
        )

        attachment: str | None = None
        if send_images:
            prepared = (
                download_and_prepare_image(
                    self._session,
                    item.image_url,
                    timeout=self.timeout,
                    brand_badge=brand_badge,
                )
                if item.image_url
                else None
            )
            if prepared is None and item.image_url:
                logger.warning(
                    "Не удалось скачать/подготовить фото для ВК (%s), пробую запасной вариант.",
                    item.image_url,
                )
            if prepared is None and card_factory is not None:
                card_bytes = card_factory()
                if card_bytes is not None:
                    prepared = (card_bytes, "news_card.jpg")
            if prepared is not None:
                photo_bytes, filename = prepared
                try:
                    attachment = self.upload_wall_photo(photo_bytes, filename, gid)
                except (VKError, requests.RequestException, ValueError, KeyError) as exc:
                    logger.warning("Не удалось загрузить фото в ВК для %s (%s), публикую текстом.", item.url, exc)

        return self.post_text(message, attachments=attachment)

    def post_photo_and_text(self, message: str, photo_bytes: bytes, filename: str = "card.jpg") -> int:
        """Публикует произвольное изображение и текст на стену сообщества (с фоллбэком на текст)."""
        gid = self.resolve_group_id()
        attachment: str | None = None
        try:
            attachment = self.upload_wall_photo(photo_bytes, filename, gid)
        except (VKError, requests.RequestException, ValueError, KeyError) as exc:
            logger.warning("Не удалось загрузить фото в ВК (%s), публикую текстом.", exc)
        return self.post_text(message, attachments=attachment)


def _best_vk_photo_url(photo_obj: dict[str, Any]) -> str | None:
    sizes = photo_obj.get("sizes") or []
    if not isinstance(sizes, list) or not sizes:
        return None
    best = max(
        sizes,
        key=lambda item: int(item.get("width") or 0) * int(item.get("height") or 0),
    )
    url = str(best.get("url") or "").strip()
    return url or None


def _split_vk_wall_text(raw_text: str) -> tuple[str, str]:
    clean_lines = [re.sub(r"\s+", " ", line).strip() for line in raw_text.splitlines()]
    paragraphs = [line for line in clean_lines if line and not line.startswith("#")]
    if not paragraphs:
        return "", ""

    first = paragraphs[0]
    if len(first) <= 150:
        title = first.rstrip(".")
        rest = "\n".join(paragraphs[1:]).strip()
        return title, rest

    sent_m = re.match(r"^(.{25,150}?[.!?])(?:\s+|$)(.*)$", first, re.S)
    if sent_m:
        title = sent_m.group(1).strip().rstrip(".")
        tail = " ".join(part for part in (sent_m.group(2).strip(), *paragraphs[1:]) if part)
        return title, tail

    return truncate_text(first, 150), "\n".join(paragraphs).strip()


def parse_vk_wall_posts(payload: dict[str, Any], source: FeedSource) -> list[NewsItem]:
    """Преобразует JSON-ответ VK wall.get в список NewsItem."""
    if "error" in payload:
        err = payload["error"]
        raise VKError(
            f"VK API wall.get ({err.get('error_code')}): {err.get('error_msg')}",
            code=int(err.get("error_code") or 0),
        )

    response = payload.get("response") or {}
    raw_items = response.get("items") or []
    items: list[NewsItem] = []

    for post in raw_items:
        if not isinstance(post, dict):
            continue
        if post.get("marked_as_ads"):
            continue

        text = str(post.get("text") or "").strip()
        attachments = post.get("attachments") or []
        if not text and isinstance(post.get("copy_history"), list) and post["copy_history"]:
            origin = post["copy_history"][0]
            if isinstance(origin, dict):
                text = str(origin.get("text") or "").strip()
                if not attachments:
                    attachments = origin.get("attachments") or []

        if not text:
            continue

        title, rest = _split_vk_wall_text(text)
        if not title:
            continue

        image_url: str | None = None
        for att in attachments:
            if not isinstance(att, dict):
                continue
            if att.get("type") == "photo" and isinstance(att.get("photo"), dict):
                image_url = _best_vk_photo_url(att["photo"])
                if image_url:
                    break
            if att.get("type") == "link" and isinstance(att.get("link"), dict):
                link_photo = att["link"].get("photo")
                if isinstance(link_photo, dict):
                    image_url = _best_vk_photo_url(link_photo)
                    if image_url:
                        break

        owner_id = post.get("owner_id")
        post_id = post.get("id")
        post_url = f"https://vk.com/wall{owner_id}_{post_id}" if owner_id is not None and post_id else source.url
        published_at = (
            datetime.fromtimestamp(int(post["date"]), tz=timezone.utc)
            if post.get("date")
            else None
        )

        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=post_url,
                canonical_url=normalize_url(post_url),
                guid=f"vk:{owner_id}_{post_id}",
                summary=rest,
                full_text=text,
                image_url=image_url,
                categories=[source.default_tag] if source.default_tag else [],
                published_at=published_at,
                default_tag=source.default_tag,
            )
        )
    return items


def fetch_vk_wall_source(
    session: requests.Session,
    access_token: str,
    source: FeedSource,
    *,
    api_version: str = "5.199",
    timeout: int = 20,
    count: int = 15,
    api_base: str = VK_API_BASE,
) -> list[NewsItem]:
    """Загружает свежие записи со стены публичного сообщества ВКонтакте через wall.get."""
    raw = source.url.strip()
    if raw.startswith(("http://", "https://")):
        raw = urlsplit(raw).path.strip("/").split("/", 1)[0]
    raw = raw.lstrip("@").strip()

    params: dict[str, Any] = {
        "access_token": access_token.strip(),
        "v": api_version,
        "count": count,
        "filter": "owner",
    }
    m = _RE_GROUP_NUMERIC.match(raw)
    if m:
        params["owner_id"] = -int(m.group(1))
    else:
        params["domain"] = raw

    resp = session.post(f"{api_base.rstrip('/')}/wall.get", data=params, timeout=timeout)
    resp.raise_for_status()
    return parse_vk_wall_posts(resp.json(), source)
