"""HTML-сборщики официальных сайтов Воронежа (Мэрия, РВК-Воронеж, РИР Энерго)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests

from .models import FeedSource, NewsItem
from .text_utils import (
    clean_media_boilerplate,
    encode_media_url,
    has_street_details,
    is_location_sensitive_event,
    normalize_url,
    strip_html,
)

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


_SKIP_RAW_TAGS = frozenset({"script", "style", "noscript", "svg"})
_SKIP_PAGE_TAGS = frozenset({"nav", "header", "footer", "aside", "form"})
_BODY_BLOCK_TAGS = frozenset({"p", "li"})
_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_NOISE_ATTR_RE = re.compile(
    r"(?:^|[\s_=:-]|__)(?:nav|navbar|menu|footer|sidebar|comment|comments|related|"
    r"recommend|share|cookie|breadcrum\w*|modal|popup|alert|auth|login|register)(?:$|[\s_-]|__)",
    re.IGNORECASE,
)
_ARTICLE_DIV_RE = re.compile(r"\b(?:article__text|news-text|article-text|entry-content)\b", re.IGNORECASE)
_DANGLING_PARA_RE = re.compile(
    r"^(?:он|она|оно|они|его|ее|её|их|об\s+этом|по\s+(?:его|ее|её|их)\s+словам|при\s+этом|также)\b",
    re.IGNORECASE,
)
_BYLINE_OR_META_PARA_RE = re.compile(
    r"(?:\bтекст\s*[—–-]\s*|\bфото\s*[—–-]\s*|\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}|"
    r"\bновости\s+сми2\b|\bв\s+telegram\b.*\bв\s+vk\b|"
    r"войдите,\s*чтобы\s+добавить\s+в\s+закладки|"
    r"читай(?:те)?\s+.*?\s+в\s+(?:max|макс|дзен|vk|вк|ок|telegram|телеграм)|"
    r"подписывай(?:тесь|ся)\s+на\s+наш|"
    r"в\s+наших\s+соцсетях\s*:|"
    r"включите\s+поддержку\s+javascript)",
    re.IGNORECASE,
)


class _ArticleBodyExtractor(HTMLParser):
    """Извлекает абзацы и списки из тела статьи (предпочитая <article>/<main>)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._raw_skip_depth = 0
        self._skip_depth = 0
        self._tag_stack: list[tuple[str, bool, bool, bool, bool]] = []
        self._main_depth = 0
        self._capture_in_main = False
        self._capture_buf: list[str] = []
        self._main_blocks: list[str] = []
        self._body_blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _VOID_HTML_TAGS:
            return
        is_raw_skip = t in _SKIP_RAW_TAGS
        if is_raw_skip:
            self._raw_skip_depth += 1
            self._tag_stack.append((t, True, False, False, False))
            return
        if self._raw_skip_depth > 0:
            self._tag_stack.append((t, False, False, False, False))
            return

        attr_text = " ".join(f"{v or ''}" for k, v in attrs if k.lower() in {"class", "id", "role"})
        is_article_div = t == "div" and bool(_ARTICLE_DIV_RE.search(attr_text))
        is_main_container = t in {"article", "main"} or is_article_div
        if is_main_container and self._skip_depth > 0:
            self._skip_depth = 0

        is_noise = False if is_main_container else (t in _SKIP_PAGE_TAGS or bool(_NOISE_ATTR_RE.search(attr_text)))
        is_main = is_main_container and not is_noise and self._skip_depth == 0
        is_block = (t in _BODY_BLOCK_TAGS or is_article_div) and not is_noise and self._skip_depth == 0

        if is_block:
            self._flush_block()
            self._capture_in_main = self._main_depth > 0 or is_article_div
            if t == "p":
                return

        self._tag_stack.append((t, False, is_noise, is_main, is_block))
        if is_noise:
            self._skip_depth += 1
        if is_main:
            self._main_depth += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_HTML_TAGS:
            return
        if t in _BODY_BLOCK_TAGS and self._raw_skip_depth == 0 and self._skip_depth == 0:
            self._flush_block()
            if not any(item[0] == t for item in reversed(self._tag_stack)):
                return

        match_idx = -1
        for idx in range(len(self._tag_stack) - 1, -1, -1):
            if self._tag_stack[idx][0] == t:
                match_idx = idx
                break
        if match_idx == -1:
            return

        while len(self._tag_stack) > match_idx:
            _, was_raw_skip, was_noise, was_main, was_block = self._tag_stack.pop()
            if was_block and self._raw_skip_depth == 0 and self._skip_depth == 0:
                self._flush_block()
            if was_main and self._main_depth > 0:
                self._main_depth -= 1
            if was_noise and self._skip_depth > 0:
                self._skip_depth -= 1
            if was_raw_skip and self._raw_skip_depth > 0:
                self._raw_skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._raw_skip_depth == 0 and self._skip_depth == 0 and data:
            self._capture_buf.append(data)

    def _flush_block(self) -> None:
        raw = re.sub(r"\s+", " ", "".join(self._capture_buf)).strip()
        self._capture_buf.clear()
        if len(raw) < 20 and not has_street_details(raw):
            return
        cleaned = clean_media_boilerplate(raw)
        if not cleaned or (len(cleaned) < 15 and not has_street_details(cleaned)):
            return
        target = self._main_blocks if self._capture_in_main else self._body_blocks
        if not target or target[-1] != cleaned:
            target.append(cleaned)

    def get_paragraphs(self) -> list[str]:
        self._flush_block()
        main_total = sum(len(p) for p in self._main_blocks)
        if main_total >= 80 or any(has_street_details(p) for p in self._main_blocks):
            return self._main_blocks
        return self._main_blocks + self._body_blocks


def extract_article_paragraphs(page_html: str) -> list[str]:
    """Достаёт содержательные абзацы и пункты списков с HTML-страницы новости."""
    if not page_html:
        return []
    parser = _ArticleBodyExtractor()
    parser.feed(page_html)
    parser.close()
    return parser.get_paragraphs()


def _is_weak_summary(summary: str) -> bool:
    s = (summary or "").strip()
    if not s:
        return True
    if s.endswith(("…", "...")):
        return True
    if len(s) < 150:
        return True
    if s[-1] not in ".!?»\")":
        return True
    return False


def enrich_item_summary(
    session: requests.Session,
    item: NewsItem,
    *,
    timeout: int = 15,
) -> None:
    """Догружает описание и полный текст со страницы новости (включая адреса/улицы)."""
    if not item.url.startswith(("http://", "https://")):
        return
    if item.source_id.startswith("vk_") or "://vk.com/" in item.url or "://vk.ru/" in item.url:
        return

    need_summary = _is_weak_summary(item.summary)
    full_s = item.full_text.strip()
    is_short_rss_body = len(full_s) <= max(200, len(item.summary.strip()) + 40) or full_s.endswith(("…", "..."))
    need_streets = (
        is_location_sensitive_event(item.title, item.summary)
        and (
            (not full_s and not has_street_details(f"{item.title}\n{item.summary}"))
            or is_short_rss_body
        )
    )
    if (not need_summary or (len(full_s) >= 260 and not full_s.endswith(("…", "...")))) and not need_streets:
        return

    try:
        resp = session.get(item.url, timeout=min(timeout, 12))
        resp.raise_for_status()
        page_html = resp.text[:250000]

        raw_paragraphs = extract_article_paragraphs(page_html)
        title_cf = item.title.strip().casefold()
        paragraphs = [
            p
            for p in raw_paragraphs
            if p.strip().casefold() != title_cf and not _BYLINE_OR_META_PARA_RE.search(p)
        ]
        old_sum = item.summary.strip()
        if (
            paragraphs
            and old_sum
            and len(old_sum) >= 25
            and not old_sum.endswith(("…", "..."))
            and old_sum.casefold() != title_cf
            and _DANGLING_PARA_RE.match(paragraphs[0])
            and old_sum.casefold() not in paragraphs[0].casefold()
        ):
            lead_old = old_sum if old_sum[-1] in ".!?»\")" else f"{old_sum}."
            paragraphs.insert(0, lead_old)
        if paragraphs:
            joined_paragraphs = "\n".join(paragraphs[:40])
            if not item.full_text.strip() or (
                (need_streets or need_summary) and len(joined_paragraphs) > len(item.full_text.strip())
            ):
                item.full_text = joined_paragraphs

        if need_summary:
            if paragraphs:
                lead_parts: list[str] = []
                for para in paragraphs:
                    lead_parts.append(para)
                    if len(" ".join(lead_parts)) >= 220 or len(lead_parts) >= 2:
                        break
                item.summary = " ".join(lead_parts)
            else:
                m = _RE_META_DESC.search(page_html[:50000]) or _RE_META_DESC_REV.search(page_html[:50000])
                if m:
                    desc = clean_media_boilerplate(strip_html(m.group(1)))
                    if (
                        desc
                        and desc.lower() != item.title.lower()
                        and not desc.lower().startswith("узнайте главные новости")
                        and not desc.endswith(("…", "..."))
                        and len(desc) > len(item.summary.strip())
                    ):
                        item.summary = desc
    except Exception as exc:
        logger.debug("Не удалось получить описание страницы %s: %s", item.url, exc)
