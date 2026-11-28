"""Генерация брендированных изображений-карточек для утренней сводки, дайджеста и праздников."""

from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .digest import HolidayInfo, WeatherSummary
from .models import NewsItem
from .text_utils import clean_media_boilerplate, pick_news_topic_label

logger = logging.getLogger(__name__)

_FONT_BOLD_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)

_FONT_REG_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)

_BG_TOP = (12, 22, 40)
_BG_BOTTOM = (20, 36, 62)
_CORAL = (255, 108, 71)
_CORAL_LIGHT = (255, 148, 92)
_GOLD = (255, 206, 108)
_TEAL = (44, 127, 132)
_WHITE = (245, 248, 255)
_MUTED = (182, 198, 220)
_NAVY_DARK = (11, 20, 36)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REG_CANDIDATES
    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    idx = 0
    while idx < len(words):
        word = words[idx]
        candidate = f"{current} {word}".strip() if current else word
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width or not current:
            current = candidate
            idx += 1
        else:
            if len(lines) >= max_lines - 1:
                # Дозаполняем последнюю строку и ставим многоточие, если текст не влез целиком
                trimmed = current
                while trimmed:
                    t_box = draw.textbbox((0, 0), f"{trimmed}…", font=font)
                    if (t_box[2] - t_box[0]) <= max_width or " " not in trimmed:
                        break
                    trimmed = trimmed.rsplit(" ", 1)[0]
                lines.append(f"{trimmed.rstrip(' ,;:-')}…")
                current = ""
                break
            lines.append(current)
            current = word
            idx += 1
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines


def _create_brand_canvas(width: int = 1200, height: int = 675) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (width, height), _BG_TOP)
    draw = ImageDraw.Draw(img)

    # Плавный тёмно-синий градиент фона
    for y in range(height):
        t = y / max(1, height - 1)
        r = round(_BG_TOP[0] + (_BG_BOTTOM[0] - _BG_TOP[0]) * t)
        g = round(_BG_TOP[1] + (_BG_BOTTOM[1] - _BG_TOP[1]) * t)
        b = round(_BG_TOP[2] + (_BG_BOTTOM[2] - _BG_TOP[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    # Мягкий декоративный горизонт и волны внизу в фирменных цветах
    draw.ellipse([780, -140, 1340, 420], fill=(38, 42, 68))
    draw.ellipse([835, -85, 1285, 365], fill=(64, 48, 72))
    draw.rectangle([0, height - 42, width, height], fill=(22, 62, 74))
    draw.rectangle([0, height - 18, width, height], fill=_TEAL)
    return img, draw


def _draw_brand_header(draw: ImageDraw.ImageDraw, date_label: str) -> None:
    font_brand = _load_font(26, bold=True)
    font_sub = _load_font(24, bold=False)

    # Левая плашка "ВОРОНЕЖ." + коралловая капсула "ГЛАВНОЕ"
    x = 72
    y = 58
    draw.text((x, y), "ВОРОНЕЖ.", font=font_brand, fill=_WHITE)
    vrn_box = draw.textbbox((x, y), "ВОРОНЕЖ.", font=font_brand)
    pill_x1 = vrn_box[2] + 14
    pill_text = "ГЛАВНОЕ"
    pill_box = draw.textbbox((0, 0), pill_text, font=font_brand)
    pw = (pill_box[2] - pill_box[0]) + 32
    ph = 44
    draw.rounded_rectangle([pill_x1, y - 5, pill_x1 + pw, y - 5 + ph], radius=22, fill=_CORAL)
    draw.text((pill_x1 + 16, y), pill_text, font=font_brand, fill=_NAVY_DARK)

    if date_label:
        d_box = draw.textbbox((0, 0), date_label, font=font_sub)
        dw = d_box[2] - d_box[0]
        draw.text((1128 - dw, y + 2), date_label, font=font_sub, fill=_MUTED)


def _draw_weather_glyph(draw: ImageDraw.ImageDraw, code: int, cx: int, cy: int) -> None:
    """Рисует лаконичную векторную иконку погоды примитивами Pillow."""
    # Солнце / тёплый диск для ясной или малооблачной погоды
    if code in {0, 1, 2}:
        sun_cx, sun_cy = (cx - 18, cy - 16) if code in {1, 2} else (cx, cy)
        draw.ellipse([sun_cx - 46, sun_cy - 46, sun_cx + 46, sun_cy + 46], fill=_CORAL_LIGHT)
        draw.ellipse([sun_cx - 32, sun_cy - 32, sun_cx + 32, sun_cy + 32], fill=_GOLD)

    if code == 0:
        return

    # Облако
    cloud_fill = (218, 228, 244) if code not in {95, 96, 99} else (142, 156, 180)
    draw.ellipse([cx - 64, cy - 12, cx - 8, cy + 44], fill=cloud_fill)
    draw.ellipse([cx - 34, cy - 36, cx + 34, cy + 32], fill=cloud_fill)
    draw.ellipse([cx + 10, cy - 10, cx + 64, cy + 44], fill=cloud_fill)
    draw.rectangle([cx - 36, cy + 8, cx + 38, cy + 44], fill=cloud_fill)

    # Дождь
    if code in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82}:
        for dx in (-32, 0, 32):
            draw.line([(cx + dx, cy + 54), (cx + dx - 10, cy + 80)], fill=(102, 198, 240), width=6)
    # Снег
    elif code in {71, 73, 75, 77, 85, 86}:
        for dx in (-32, 0, 32):
            draw.ellipse([cx + dx - 6, cy + 58, cx + dx + 6, cy + 70], fill=_WHITE)
    # Гроза
    elif code in {95, 96, 99}:
        draw.polygon([(cx + 4, cy + 48), (cx - 14, cy + 74), (cx + 2, cy + 74), (cx - 10, cy + 98)], fill=_GOLD)


def _fmt_t(value: int) -> str:
    return f"+{value}°" if value > 0 else f"{value}°"


def render_morning_weather_card(weather: WeatherSummary, date_label: str = "") -> bytes | None:
    """Рендерит фирменную карточку погоды в Воронеже (1200x675 JPEG)."""
    try:
        img, draw = _create_brand_canvas()
        _draw_brand_header(draw, date_label)

        font_title = _load_font(42, bold=True)
        font_temp = _load_font(126, bold=True)
        font_label = _load_font(34, bold=True)
        font_stat = _load_font(26, bold=False)

        draw.text((72, 140), "Доброе утро, Воронеж!", font=font_title, fill=_WHITE)
        draw.line([(72, 202), (240, 202)], fill=_CORAL, width=4)

        _, label = weather.emoji_and_label
        draw.text((72, 224), _fmt_t(weather.temp_now), font=font_temp, fill=_CORAL_LIGHT)
        draw.text((76, 382), label, font=font_label, fill=_WHITE)

        _draw_weather_glyph(draw, weather.weather_code, 980, 290)

        # Карточки показателей внизу
        stats = [
            f"Днём: {_fmt_t(weather.temp_min)} ... {_fmt_t(weather.temp_max)}",
            f"Ощущается: {_fmt_t(weather.feels_like)}",
            f"Ветер: до {weather.wind_max_ms} м/с • Осадки: {weather.precip_prob}%",
        ]
        y_box = 472
        x_box = 72
        for text in stats:
            t_box = draw.textbbox((0, 0), text, font=font_stat)
            bw = (t_box[2] - t_box[0]) + 38
            draw.rounded_rectangle([x_box, y_box, x_box + bw, y_box + 56], radius=16, fill=(24, 44, 74))
            draw.text((x_box + 19, y_box + 13), text, font=font_stat, fill=_WHITE)
            x_box += bw + 18

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку погоды: %s", exc)
        return None


def render_holiday_card(holiday: HolidayInfo, date_label: str = "") -> bytes | None:
    """Рендерит праздничную открытку канала «Воронеж. Главное» (1200x675 JPEG)."""
    try:
        img, draw = _create_brand_canvas()
        _draw_brand_header(draw, date_label)

        # Декоративные звёзды/блики для праздничного настроения
        for sx, sy, r in ((170, 175, 5), (260, 145, 3), (960, 165, 6), (1050, 240, 4), (910, 420, 5), (150, 470, 4)):
            draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_GOLD)

        font_badge = _load_font(26, bold=True)
        font_title = _load_font(62, bold=True)
        font_sub = _load_font(30, bold=False)

        badge_text = "ПРАЗДНИЧНЫЙ ДЕНЬ"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 40
        bx = (1200 - bw) // 2
        draw.rounded_rectangle([bx, 184, bx + bw, 232], radius=24, fill=(32, 56, 90))
        draw.text((bx + 20, 193), badge_text, font=font_badge, fill=_GOLD)

        lines = _wrap_text(draw, holiday.name, font_title, max_width=1020, max_lines=3)
        y = 268 if len(lines) <= 2 else 248
        for line in lines:
            l_box = draw.textbbox((0, 0), line, font=font_title)
            lw = l_box[2] - l_box[0]
            draw.text(((1200 - lw) // 2, y), line, font=font_title, fill=_WHITE)
            y += 76

        draw.line([(460, y + 14), (740, y + 14)], fill=_CORAL, width=5)
        sub_text = "С праздником, Воронеж!"
        s_box = draw.textbbox((0, 0), sub_text, font=font_sub)
        sw = s_box[2] - s_box[0]
        draw.text(((1200 - sw) // 2, y + 36), sub_text, font=font_sub, fill=_MUTED)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать праздничную карточку: %s", exc)
        return None


def _draw_evening_moon_glyph(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    """Рисует декоративный полумесяц со звёздами для вечерней карточки дайджеста."""
    # Полумесяц (вырез в цвет внутреннего декоративного круга канвы)
    draw.ellipse([cx - 42, cy - 42, cx + 42, cy + 42], fill=_GOLD)
    draw.ellipse([cx - 18, cy - 52, cx + 60, cy + 26], fill=(64, 48, 72))
    # Небольшие вечерние звёзды рядом
    for sx, sy, r in ((cx - 62, cy - 32, 4), (cx - 50, cy + 34, 3), (cx + 42, cy + 36, 5), (cx - 10, cy - 62, 3)):
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_CORAL_LIGHT)


def _truncate_line_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> str:
    cleaned = " ".join(text.split())
    bbox = draw.textbbox((0, 0), cleaned, font=font)
    if (bbox[2] - bbox[0]) <= max_width:
        return cleaned
    words = cleaned.split()
    acc = ""
    for word in words:
        cand = f"{acc} {word}".strip() if acc else word
        c_box = draw.textbbox((0, 0), f"{cand}…", font=font)
        if (c_box[2] - c_box[0]) <= max_width or not acc:
            acc = cand
        else:
            break
    return f"{acc.rstrip(' ,;:-')}…"


def render_evening_digest_card(
    titles: list[str],
    date_label: str = "",
) -> bytes | None:
    """Рендерит фирменную карточку вечернего дайджеста «Главное за день» (1200x675 JPEG)."""
    if not titles:
        return None
    try:
        img, draw = _create_brand_canvas()
        _draw_brand_header(draw, date_label)
        _draw_evening_moon_glyph(draw, 1025, 192)

        font_badge = _load_font(22, bold=True)
        font_title = _load_font(54, bold=True)
        font_num = _load_font(24, bold=True)
        font_item = _load_font(25, bold=False)

        badge_text = "ИТОГИ ДНЯ"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 34
        draw.rounded_rectangle([72, 134, 72 + bw, 174], radius=20, fill=(32, 56, 90))
        draw.text((89, 141), badge_text, font=font_badge, fill=_GOLD)

        draw.text((72, 188), "Главное за день", font=font_title, fill=_WHITE)
        draw.line([(72, 268), (260, 268)], fill=_CORAL, width=5)

        preview_titles = titles[:3]
        y = 300
        card_left = 72
        card_right = 1128
        for idx, raw_title in enumerate(preview_titles, start=1):
            draw.rounded_rectangle(
                [card_left, y, card_right, y + 84],
                radius=18,
                fill=(22, 40, 68),
            )
            # Коралловый бейдж с номером 01 / 02 / 03
            draw.rounded_rectangle(
                [card_left + 18, y + 20, card_left + 72, y + 64],
                radius=12,
                fill=_CORAL,
            )
            num_label = f"0{idx}"
            n_box = draw.textbbox((0, 0), num_label, font=font_num)
            nw = n_box[2] - n_box[0]
            draw.text((card_left + 45 - nw // 2, y + 27), num_label, font=font_num, fill=_NAVY_DARK)

            fitted = _truncate_line_to_width(draw, raw_title, font_item, max_width=940)
            draw.text((card_left + 92, y + 26), fitted, font=font_item, fill=_WHITE)
            y += 102

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку вечернего дайджеста: %s", exc)
        return None


def render_news_card(item: NewsItem, date_label: str = "") -> bytes | None:
    """Рендерит фирменную новостную карточку (1200x675 JPEG) для постов без фото."""
    try:
        img, draw = _create_brand_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(22, bold=True)
        font_title = _load_font(46, bold=True)
        font_sub = _load_font(26, bold=False)

        if item.is_urgent:
            badge_text = "СРОЧНО"
            badge_bg = _CORAL
            badge_fg = _NAVY_DARK
        else:
            topic = pick_news_topic_label(item.categories, item.title, item.summary)
            badge_text = topic.upper()
            badge_bg = (32, 56, 90)
            badge_fg = _GOLD

        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 36
        draw.rounded_rectangle([72, 146, 72 + bw, 188], radius=21, fill=badge_bg)
        draw.text((90, 154), badge_text, font=font_badge, fill=badge_fg)

        lines = _wrap_text(draw, item.title.strip(), font_title, max_width=1040, max_lines=4)
        y = 218
        for line in lines:
            draw.text((72, y), line, font=font_title, fill=_WHITE)
            y += 60

        accent_y = y + 18
        draw.line([(72, accent_y), (260, accent_y)], fill=_CORAL, width=5)

        lead = clean_media_boilerplate(item.summary.strip())
        if lead and lead.casefold() != item.title.strip().casefold() and accent_y + 42 < 580:
            fitted_lead = _truncate_line_to_width(draw, lead, font_sub, max_width=1040)
            draw.text((72, accent_y + 34), fitted_lead, font=font_sub, fill=_MUTED)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку новости: %s", exc)
        return None
