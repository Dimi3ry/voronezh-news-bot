"""Общие утилиты загрузки и подготовки изображений для Telegram и ВКонтакте."""

from __future__ import annotations

import io
import logging

import requests
from PIL import Image, UnidentifiedImageError

from .card_renderer import apply_brand_badge_to_photo

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 9_500_000
MIN_IMAGE_BYTES = 64
MIN_IMAGE_DIMENSION = 64


def download_and_prepare_image(
    session: requests.Session,
    image_url: str,
    *,
    timeout: int = 12,
    brand_badge: bool = False,
) -> tuple[bytes, str] | None:
    """Скачивает картинку, конвертирует при необходимости в JPEG и опционально ставит бейдж."""
    try:
        resp = session.get(
            image_url,
            timeout=min(timeout, 12),
            headers={"User-Agent": "VoronezhNewsBot/0.1"},
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.debug("Не удалось скачать изображение %s: %s", image_url, exc)
        return None

    raw = resp.content
    if len(raw) < MIN_IMAGE_BYTES or len(raw) > MAX_IMAGE_BYTES:
        return None

    try:
        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            if width < MIN_IMAGE_DIMENSION or height < MIN_IMAGE_DIMENSION:
                return None
            ratio = max(width, height) / max(1, min(width, height))
            if ratio > 10:
                return None

            fmt = (img.format or "").upper()
            result_bytes: bytes
            result_name: str
            if fmt in {"JPEG", "JPG"} and len(raw) <= 5_000_000 and max(width, height) <= 1920:
                result_bytes, result_name = raw, "news.jpg"
            elif fmt == "PNG" and len(raw) <= 5_000_000 and max(width, height) <= 1920 and not brand_badge:
                result_bytes, result_name = raw, "news.png"
            else:
                rgb = img.convert("RGB")
                if max(width, height) > 1920:
                    rgb.thumbnail((1920, 1920))
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=88, optimize=True)
                converted = out.getvalue()
                if len(converted) > MAX_IMAGE_BYTES:
                    return None
                result_bytes, result_name = converted, "news.jpg"

            if brand_badge:
                badged = apply_brand_badge_to_photo(result_bytes)
                if badged is not None and len(badged) <= MAX_IMAGE_BYTES:
                    return badged, "news.jpg"
            return result_bytes, result_name
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        logger.debug("Файл %s не является корректным изображением: %s", image_url, exc)
        return None
