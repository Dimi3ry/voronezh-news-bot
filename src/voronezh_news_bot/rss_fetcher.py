"""Загрузка и безопасный парсинг RSS 2.0 / Atom лент воронежских СМИ."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as DET
import requests

from .html_scrapers import enrich_item_summary, parse_html_source
from .models import FeedSource, NewsItem
from .text_utils import (
    encode_media_url,
    extract_first_image_url,
    normalize_url,
    strip_html,
)
from .vk_client import VKError, fetch_vk_wall_source

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "VoronezhNewsBot/0.1 (+https://t.me; Python RSS aggregator)"
)


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass

    try:
        iso = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _child_text(elem: Element, *names: str) -> str:
    target = set(names)
    for child in elem:
        if _local_tag(child.tag) in target and child.text:
            return child.text.strip()
    return ""


def _extract_image_from_entry(entry: Element, base_url: str, raw_html_blocks: list[str]) -> str | None:
    for child in entry:
        tag = _local_tag(child.tag)
        if tag in {"enclosure", "content", "thumbnail"}:
            url = (child.attrib.get("url") or "").strip()
            media_type = (child.attrib.get("type") or "").lower()
            if not url:
                continue
            if media_type and not media_type.startswith("image/") and tag == "enclosure":
                continue
            return encode_media_url(url)
        if tag == "link" and (child.attrib.get("rel") or "").lower() == "enclosure":
            url = (child.attrib.get("href") or "").strip()
            media_type = (child.attrib.get("type") or "").lower()
            if url and (not media_type or media_type.startswith("image/")):
                return encode_media_url(url)

    for html_block in raw_html_blocks:
        found = extract_first_image_url(html_block, base_url=base_url)
        if found:
            return encode_media_url(found)
    return None


def _parse_rss_item(item_el: Element, source: FeedSource) -> NewsItem | None:
    title = strip_html(_child_text(item_el, "title"))
    url = _child_text(item_el, "link", "pdalink")
    guid = _child_text(item_el, "guid") or url
    if not title or not url:
        return None

    raw_desc = _child_text(item_el, "description")
    raw_encoded = _child_text(item_el, "encoded")
    raw_full = _child_text(item_el, "full-text")

    summary = strip_html(raw_desc) or strip_html(raw_encoded)
    full_text = strip_html(raw_full or raw_encoded or raw_desc)
    categories = [
        strip_html(child.text)
        for child in item_el
        if _local_tag(child.tag) == "category" and child.text and strip_html(child.text)
    ]
    published_at = _parse_datetime(_child_text(item_el, "pubdate", "date"))
    image_url = _extract_image_from_entry(
        item_el,
        base_url=url,
        raw_html_blocks=[raw_encoded, raw_desc],
    )

    return NewsItem(
        source_id=source.id,
        source_name=source.name,
        title=title,
        url=url,
        canonical_url=normalize_url(url),
        guid=guid,
        summary=summary,
        full_text=full_text,
        image_url=image_url,
        categories=categories,
        published_at=published_at,
        default_tag=source.default_tag,
    )


def _parse_atom_entry(entry_el: Element, source: FeedSource) -> NewsItem | None:
    title = strip_html(_child_text(entry_el, "title"))
    url = ""
    for child in entry_el:
        if _local_tag(child.tag) == "link":
            rel = (child.attrib.get("rel") or "alternate").lower()
            href = (child.attrib.get("href") or "").strip()
            if href and rel in {"alternate", ""}:
                url = href
                break
            if href and not url:
                url = href

    guid = _child_text(entry_el, "id") or url
    if not title or not url:
        return None

    raw_summary = _child_text(entry_el, "summary")
    raw_content = _child_text(entry_el, "content")
    summary = strip_html(raw_summary) or strip_html(raw_content)
    full_text = strip_html(raw_content or raw_summary)

    categories: list[str] = []
    for child in entry_el:
        if _local_tag(child.tag) == "category":
            term = (child.attrib.get("label") or child.attrib.get("term") or child.text or "").strip()
            if term:
                categories.append(strip_html(term))

    published_at = _parse_datetime(_child_text(entry_el, "published", "updated"))
    image_url = _extract_image_from_entry(
        entry_el,
        base_url=url,
        raw_html_blocks=[raw_content, raw_summary],
    )

    return NewsItem(
        source_id=source.id,
        source_name=source.name,
        title=title,
        url=url,
        canonical_url=normalize_url(url),
        guid=guid,
        summary=summary,
        full_text=full_text,
        image_url=image_url,
        categories=categories,
        published_at=published_at,
        default_tag=source.default_tag,
    )


def parse_feed_xml(xml_bytes: bytes, source: FeedSource) -> list[NewsItem]:
    """Парсит байты RSS 2.0 или Atom документа в список NewsItem."""
    if not xml_bytes or not xml_bytes.strip():
        return []

    root = DET.fromstring(xml_bytes)
    root_tag = _local_tag(root.tag)

    items: list[NewsItem] = []
    if root_tag == "feed":
        for child in root:
            if _local_tag(child.tag) == "entry":
                parsed = _parse_atom_entry(child, source)
                if parsed is not None:
                    items.append(parsed)
    else:
        for elem in root.iter():
            if _local_tag(elem.tag) == "item":
                parsed = _parse_rss_item(elem, source)
                if parsed is not None:
                    items.append(parsed)

    return items


class RSSFetcher:
    """HTTP-клиент для параллельного получения и парсинга RSS/HTML-источников."""

    def __init__(
        self,
        *,
        timeout: int = 28,
        retries: int = 2,
        proxy_url: str | None = None,
        session: requests.Session | None = None,
        vk_token_getter: Callable[[], str] | None = None,
        vk_api_version: str = "5.199",
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self._session = session or requests.Session()
        self._session.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
        if proxy_url and session is None:
            self._session.proxies.update({"http": proxy_url, "https": proxy_url})
        self._cache_headers: dict[str, dict[str, str]] = {}
        self._vk_token_getter = vk_token_getter
        self._vk_api_version = vk_api_version

    def fetch_source(self, source: FeedSource) -> list[NewsItem]:
        """Загружает и парсит один источник новостей с повторами при таймаутах."""
        if source.kind == "vk_wall":
            if self._vk_token_getter is None:
                logger.debug("Пропускаю VK-источник %s: не настроен VK токен", source.id)
                return []
            token = self._vk_token_getter()
            try:
                return fetch_vk_wall_source(
                    self._session,
                    token,
                    source,
                    api_version=self._vk_api_version,
                    timeout=self.timeout,
                )
            except VKError as exc:
                if exc.code == 27:
                    logger.warning(
                        "Пропускаю VK-источник %s: ключ сообщества не может читать чужие стены (код 27).",
                        source.id,
                    )
                    return []
                raise
        req_headers: dict[str, str] = {}
        cached = self._cache_headers.get(source.url)
        if cached:
            if cached.get("etag"):
                req_headers["If-None-Match"] = cached["etag"]
            if cached.get("last_modified"):
                req_headers["If-Modified-Since"] = cached["last_modified"]

        response: requests.Response | None = None
        last_exc: Exception | None = None
        attempts = max(1, self.retries + 1)

        for attempt in range(1, attempts + 1):
            try:
                response = self._session.get(source.url, headers=req_headers, timeout=self.timeout)
                if response.status_code == 304:
                    logger.debug("Источник %s не изменился (HTTP 304)", source.id)
                    return []
                if response.status_code >= 500 and attempt < attempts:
                    time.sleep(1.5 * attempt)
                    continue
                response.raise_for_status()
                break
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt < attempts:
                    logger.debug(
                        "Повтор запроса %s (попытка %s/%s): %s",
                        source.id,
                        attempt + 1,
                        attempts,
                        exc,
                    )
                    time.sleep(1.5 * attempt)
                    continue
                raise

        if response is None:
            raise RuntimeError(f"Не удалось получить {source.url}: {last_exc}")

        etag = response.headers.get("ETag")
        last_modified = response.headers.get("Last-Modified")
        if etag or last_modified:
            self._cache_headers[source.url] = {
                "etag": etag or "",
                "last_modified": last_modified or "",
            }

        if source.kind != "rss":
            return parse_html_source(response.content, source)
        return parse_feed_xml(response.content, source)

    def enrich_summary(self, item: NewsItem) -> None:
        """При необходимости догружает краткое описание со страницы HTML-источника."""
        enrich_item_summary(self._session, item, timeout=self.timeout)

    def fetch_all(
        self,
        sources: list[FeedSource],
        *,
        max_workers: int = 5,
    ) -> tuple[list[NewsItem], dict[str, list[NewsItem]], dict[str, str]]:
        """Параллельно опрашивает включённые источники.

        Возвращает:
            - общий список новостей, отсортированный от новых к старым
            - словарь source_id -> список новостей этого источника
            - словарь source_id -> текст ошибки для упавших источников
        """
        enabled_sources = [src for src in sources if src.enabled]
        by_source: dict[str, list[NewsItem]] = {}
        errors: dict[str, str] = {}
        all_items: list[NewsItem] = []

        if not enabled_sources:
            return all_items, by_source, errors

        workers = min(max_workers, len(enabled_sources))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(self.fetch_source, src): src
                for src in enabled_sources
            }
            for future in as_completed(future_map):
                src = future_map[future]
                try:
                    items = future.result()
                    by_source[src.id] = items
                    all_items.extend(items)
                except Exception as exc:
                    errors[src.id] = str(exc)
                    logger.warning("Ошибка получения ленты %s (%s): %s", src.name, src.url, exc)

        epoch = datetime.fromtimestamp(0, tz=timezone.utc)
        all_items.sort(key=lambda item: item.published_at or epoch, reverse=True)
        return all_items, by_source, errors
