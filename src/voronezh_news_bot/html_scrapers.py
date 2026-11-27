"""HTML-сборщики официальных сайтов Воронежа (Мэрия, РВК-Воронеж, РИР Энерго)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests

from .models import FeedSource, NewsItem
from .text_utils import encode_media_url, normalize_url, strip_html

logger = logging.getLogger(__name__)

_MSK_TZ = ZoneInfo("Europe/Moscow")

_RE_GOSWEB_BLOCK = re.compile(
    r"<div\s+class=['\"]object-item['\"][^>]*>(.*?)"
    r"(?=<div\s+class=['\"]object-item['\"]|"
    r"</div>\s*</div>\s*<div\s+class=['\"]tpl-block-pagination|$)",
    re.I | re.S,
)
_RE_GOSWEB_DATE = re.compile(r"itemprop=['\"]datePublished['\"][^>]*content=['\"]([^'\"]+)['\"]", re.I)
_RE_GOSWEB_CAT = re.compile(r"<span\s+class=['\"]item-category[^>]*>.*?<a[^>]*>(.*?)</a>", re.I | re.S)
_RE_GOSWEB_LINK = re.compile(
    r"<h2[^>]*class=['\"][^'\"]*object-item-title[^'\"]*['\"][^>]*>\s*<a[^>]+href=['\"]([^'\"]+)['\"][^>]*>(.*?)</a>",
    re.I | re.S,
)

_RE_RVK_CARD = re.compile(
    r"<a\s+href=[\"'](/pressroom/news/[^\"']+)[\"'][^>]*class=[\"'][^\"']*news-item[^\"']*[\"'][^>]*>(.*?)</a>",
    re.I | re.S,
)
_RE_RVK_TITLE = re.compile(r"<p\s+class=[\"']news-item__title[\"'][^>]*>(.*?)</p>", re.I | re.S)
_RE_RVK_DATE = re.compile(r"<p\s+class=[\"']news-item__meta[\"'][^>]*>(.*?)</p>", re.I | re.S)

_RE_RIR_ARTICLE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.I | re.S)
_RE_RIR_TIME = re.compile(r"<time[^>]*>(.*?)</time>", re.I | re.S)
_RE_RIR_LINK = re.compile(
    r"<h2[^>]*class=[\"'][^\"']*entry-title[^\"']*[\"'][^>]*>\s*<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
    re.I | re.S,
)

_RE_IMG_SRC = re.compile(r"<img[^>]+(?:data-src|src)=[\"']([^\"']+)[\"']", re.I)
_RE_META_DESC = re.compile(
    r"<meta[^>]+(?:name=[\"']description[\"']|property=[\"']og:description[\"'])[^>]+content=[\"']([^\"']+)[\"']",
    re.I,
)
_RE_META_DESC_REV = re.compile(
    r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]+(?:name=[\"']description[\"']|property=[\"']og:description[\"'])",
    re.I,
)


def _parse_msk_datetime(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=_MSK_TZ)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime(year, month, day, 12, 0, tzinfo=_MSK_TZ)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _extract_card_image(block: str, base_url: str) -> str | None:
    m = _RE_IMG_SRC.search(block)
    if not m:
        return None
    src = m.group(1).strip()
    if not src or src.startswith("data:") or ".svg" in src.lower():
        return None
    return encode_media_url(urljoin(base_url, src))


def parse_gosweb_news(html_text: str, source: FeedSource) -> list[NewsItem]:
    """Парсит ленту новостей официального портала мэрии Воронежа (Gosweb)."""
    items: list[NewsItem] = []
    seen_urls: set[str] = set()
    for block in _RE_GOSWEB_BLOCK.findall(html_text):
        link_m = _RE_GOSWEB_LINK.search(block)
        if not link_m:
            continue
        url = urljoin(source.url, link_m.group(1).strip())
        canonical = normalize_url(url)
        if not canonical or canonical in seen_urls:
            continue
        title = strip_html(link_m.group(2))
        if not title:
            continue
        seen_urls.add(canonical)

        date_m = _RE_GOSWEB_DATE.search(block)
        published_at = _parse_msk_datetime(date_m.group(1)) if date_m else None

        categories: list[str] = []
        cat_m = _RE_GOSWEB_CAT.search(block)
        if cat_m:
            cat = strip_html(cat_m.group(1))
            if cat:
                categories.append(cat)

        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=url,
                canonical_url=canonical,
                guid=canonical,
                image_url=_extract_card_image(block, source.url),
                categories=categories,
                published_at=published_at,
                default_tag=source.default_tag,
            )
        )
    return items


def parse_rvk_news(html_text: str, source: FeedSource) -> list[NewsItem]:
    """Парсит новости и сообщения об отключениях с сайта РВК-Воронеж."""
    items: list[NewsItem] = []
    seen_urls: set[str] = set()
    for href, inner in _RE_RVK_CARD.findall(html_text):
        url = urljoin(source.url, href.strip())
        canonical = normalize_url(url)
        if not canonical or canonical in seen_urls:
            continue

        title_m = _RE_RVK_TITLE.search(inner)
        title = strip_html(title_m.group(1)) if title_m else ""
        if not title:
            continue
        seen_urls.add(canonical)

        date_m = _RE_RVK_DATE.search(inner)
        published_at = _parse_msk_datetime(strip_html(date_m.group(1))) if date_m else None

        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=url,
                canonical_url=canonical,
                guid=canonical,
                image_url=_extract_card_image(inner, source.url),
                categories=["ЖКХ"],
                published_at=published_at,
                default_tag=source.default_tag,
            )
        )
    return items


def parse_rirenergy_news(html_text: str, source: FeedSource) -> list[NewsItem]:
    """Парсит новости воронежского филиала РИР Энерго (теплосети)."""
    items: list[NewsItem] = []
    seen_urls: set[str] = set()
    for block in _RE_RIR_ARTICLE.findall(html_text):
        link_m = _RE_RIR_LINK.search(block)
        if not link_m:
            continue
        url = urljoin(source.url, link_m.group(1).strip())
        canonical = normalize_url(url)
        if not canonical or canonical in seen_urls:
            continue
        title = strip_html(link_m.group(2))
        if not title:
            continue
        seen_urls.add(canonical)

        time_m = _RE_RIR_TIME.search(block)
        published_at = _parse_msk_datetime(strip_html(time_m.group(1))) if time_m else None

        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=url,
                canonical_url=canonical,
                guid=canonical,
                image_url=_extract_card_image(block, source.url),
                categories=["ЖКХ"],
                published_at=published_at,
                default_tag=source.default_tag,
            )
        )
    return items


def parse_html_source(html_bytes: bytes, source: FeedSource) -> list[NewsItem]:
    """Выбирает HTML-парсер по типу источника."""
    html_text = html_bytes.decode("utf-8", "ignore")
    if source.kind == "html_gosweb":
        return parse_gosweb_news(html_text, source)
    if source.kind == "html_rvk":
        return parse_rvk_news(html_text, source)
    if source.kind == "html_rirenergy":
        return parse_rirenergy_news(html_text, source)
    raise ValueError(f"Неизвестный тип HTML-источника: {source.kind!r}")


def enrich_item_summary(
    session: requests.Session,
    item: NewsItem,
    *,
    timeout: int = 15,
) -> None:
    """Подтягивает краткое описание со страницы статьи, если его не было в карточке списка."""
    if item.summary.strip():
        return
    try:
        resp = session.get(item.url, timeout=min(timeout, 12))
        resp.raise_for_status()
        page_html = resp.text[:40000]
        m = _RE_META_DESC.search(page_html) or _RE_META_DESC_REV.search(page_html)
        if m:
            desc = strip_html(m.group(1))
            if desc and desc.lower() != item.title.lower():
                item.summary = desc
    except Exception as exc:
        logger.debug("Не удалось получить описание страницы %s: %s", item.url, exc)
