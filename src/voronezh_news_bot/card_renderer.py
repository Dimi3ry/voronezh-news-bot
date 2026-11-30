"""Генерация брендированных изображений-карточек в стиле «Пульс Воронеж» (Urban Editorial)."""

from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .digest import HolidayInfo, WeatherSummary
from .models import NewsItem
from .text_utils import clean_editorial_title, clean_media_boilerplate, pick_news_topic_label

logger = logging.getLogger(__name__)

_BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "fonts"

_FONT_BOLD_CANDIDATES: tuple[str, ...] = (
    str(_BUNDLED_FONTS_DIR / "Montserrat-Bold.ttf"),
    r"C:\Windows\Fonts\Montserrat-Bold.ttf",
    r"C:\Windows\Fonts\Inter-Bold.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)

_FONT_REG_CANDIDATES: tuple[str, ...] = (
    str(_BUNDLED_FONTS_DIR / "GolosText-Regular.ttf"),
    r"C:\Windows\Fonts\GolosText-Regular.ttf",
    r"C:\Windows\Fonts\Inter-Regular.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)

# Официальная палитра городского медиабренда «Пульс Воронеж» (Urban Editorial)
_BURGUNDY = (107, 15, 26)        # #6B0F1A — основной фирменный цвет
_BURGUNDY_DEEP = (82, 10, 18)    # #520A12 — мягкое затемнение по краям
_GRAPHITE = (31, 31, 31)         # #1F1F1F — тёмная основа и графит
_PAPER = (245, 243, 242)         # #F5F3F2 — тёплая бумага (светлые карточки)
_WHITE = (255, 255, 255)         # #FFFFFF — чистый белый текст
_INK = (26, 26, 26)              # #1A1A1A — почти чёрный текст на светлом
_GRAY_MUTED = (140, 140, 140)    # #8C8C8C — вторичный серый текст на светлом
_ROSE_MUTED = (224, 206, 208)    # #E0CED0 — читаемый вторичный текст на бордовом
_CRIMSON = (217, 38, 56)         # #D92638 — акцент «СРОЧНО» / «ДТП» / «ВАЖНО»
_AMBER = (229, 154, 0)           # #E59A00 — акцент «Предупреждение» (погода, дороги, ЖКХ)
_GRID_COLOR = (68, 12, 19)       # Сдержанная графитово-бордовая сетка карты на краях
_CARD_BORDER = (224, 219, 217)   # Деликатная граница светлых карточек
_PULSE_ECHO = (88, 13, 22)       # Едва заметная фоновая линия сигнала пульса

_URGENT_TOPICS = frozenset({"происшествия", "дтп"})
_WARNING_TOPICS = frozenset({"погода", "дороги", "транспорт", "жкх"})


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


def _draw_pulse_glyph(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    *,
    width: int = 58,
    height: int = 34,
    color: tuple[int, ...] = _WHITE,
    stroke: int = 4,
) -> None:
    """Рисует лаконичный логотип-сигнал канала «Пульс Воронеж»."""
    mid_y = y + height // 2
    pts = [
        (x, mid_y),
        (x + round(width * 0.22), mid_y),
        (x + round(width * 0.31), mid_y - round(height * 0.28)),
        (x + round(width * 0.40), mid_y + round(height * 0.22)),
        (x + round(width * 0.51), mid_y - round(height * 0.52)),
        (x + round(width * 0.62), mid_y + round(height * 0.48)),
        (x + round(width * 0.72), mid_y - round(height * 0.30)),
        (x + round(width * 0.80), mid_y),
        (x + width, mid_y),
    ]
    draw.line(pts, fill=color, width=stroke, joint="curve")
    r = max(1, stroke // 2)
    for px, py in (pts[0], pts[-1]):
        draw.ellipse([px - r, py - r, px + r, py + r], fill=color)


def _draw_city_grid_backdrop(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    """Рисует едва заметную геометрическую сетку улиц и фоновую линию пульса по краям."""
    # Левый квартал-сетка (оставляет центр свободным для текста)
    left_lines = (
        [(0, 95), (245, 55)],
        [(0, 215), (295, 165)],
        [(0, 355), (250, 325)],
        [(0, 495), (315, 455)],
        [(0, 595), (225, 565)],
        [(65, 0), (145, height)],
        [(165, 0), (235, height)],
        [(235, 110), (315, 505)],
    )
    # Правый квартал-сетка
    right_lines = (
        [(945, 65), (width, 115)],
        [(895, 190), (width, 235)],
        [(935, 340), (width, 375)],
        [(875, 470), (width, 520)],
        [(960, 575), (width, 615)],
        [(970, 0), (895, height)],
        [(1085, 0), (1020, height)],
        [(1155, 0), (1120, height)],
    )
    for seg in left_lines + right_lines:
        draw.line(seg, fill=_GRID_COLOR, width=2)

    # Тонкая фоновая линия пульса вдоль середины, не мешающая тексту
    echo_y = height // 2 + 24
    draw.line([(0, echo_y), (170, echo_y)], fill=_PULSE_ECHO, width=2)
    _draw_pulse_glyph(draw, 1020, echo_y - 26, width=110, height=52, color=_PULSE_ECHO, stroke=3)
    draw.line([(1130, echo_y), (width, echo_y)], fill=_PULSE_ECHO, width=2)


def _create_burgundy_canvas(width: int = 1200, height: int = 675) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (width, height), _BURGUNDY)
    draw = ImageDraw.Draw(img)

    # Лёгкая глубина по вертикали: чистый #6B0F1A в центре, мягкое затемнение к верхнему и нижнему краю
    for y in range(height):
        edge = abs((y / max(1, height - 1)) - 0.5) * 2.0
        blend = (edge ** 1.8) * 0.55
        r = round(_BURGUNDY[0] + (_BURGUNDY_DEEP[0] - _BURGUNDY[0]) * blend)
        g = round(_BURGUNDY[1] + (_BURGUNDY_DEEP[1] - _BURGUNDY[1]) * blend)
        b = round(_BURGUNDY[2] + (_BURGUNDY_DEEP[2] - _BURGUNDY[2]) * blend)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    _draw_city_grid_backdrop(draw, width, height)
    # Строгая графитовая кромка снизу (#1F1F1F)
    draw.rectangle([0, height - 10, width, height], fill=_GRAPHITE)
    return img, draw


def _draw_brand_header(draw: ImageDraw.ImageDraw, date_label: str, *, dark_bg: bool = True) -> None:
    font_brand = _load_font(25, bold=True)
    font_date = _load_font(22, bold=False)

    x = 72
    y = 54
    _draw_pulse_glyph(draw, x, y - 2, width=56, height=28, color=_WHITE, stroke=3)
    draw.text((x + 70, y - 1), "ПУЛЬС ВОРОНЕЖ", font=font_brand, fill=_WHITE)

    if date_label:
        d_color = _ROSE_MUTED if dark_bg else _WHITE
        d_box = draw.textbbox((0, 0), date_label, font=font_date)
        dw = d_box[2] - d_box[0]
        draw.text((1128 - dw, y + 1), date_label, font=font_date, fill=d_color)


def _draw_burgundy_footer(draw: ImageDraw.ImageDraw, left_label: str = "ПУЛЬС ВРН") -> None:
    font_foot = _load_font(21, bold=True)
    font_sub = _load_font(21, bold=False)

    draw.line([(72, 600), (1128, 600)], fill=(154, 62, 74), width=2)
    draw.text((72, 616), left_label, font=font_foot, fill=_WHITE)
    tag_text = "Главное о жизни города"
    t_box = draw.textbbox((0, 0), tag_text, font=font_sub)
    tw = t_box[2] - t_box[0]
    draw.text((1128 - tw, 616), tag_text, font=font_sub, fill=_ROSE_MUTED)


def _draw_weather_glyph(draw: ImageDraw.ImageDraw, code: int, cx: int, cy: int) -> None:
    """Рисует лаконичную векторную иконку погоды в палитре «Пульс Воронеж»."""
    if code in {0, 1, 2}:
        sun_cx, sun_cy = (cx - 18, cy - 16) if code in {1, 2} else (cx, cy)
        draw.ellipse([sun_cx - 44, sun_cy - 44, sun_cx + 44, sun_cy + 44], fill=_AMBER)
        draw.ellipse([sun_cx - 28, sun_cy - 28, sun_cx + 28, sun_cy + 28], fill=(255, 202, 72))

    if code == 0:
        return

    cloud_fill = _PAPER if code not in {95, 96, 99} else _GRAY_MUTED
    draw.ellipse([cx - 64, cy - 12, cx - 8, cy + 44], fill=cloud_fill)
    draw.ellipse([cx - 34, cy - 36, cx + 34, cy + 32], fill=cloud_fill)
    draw.ellipse([cx + 10, cy - 10, cx + 64, cy + 44], fill=cloud_fill)
    draw.rectangle([cx - 36, cy + 8, cx + 38, cy + 44], fill=cloud_fill)

    if code in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82}:
        for dx in (-32, 0, 32):
            draw.line([(cx + dx, cy + 54), (cx + dx - 10, cy + 80)], fill=_ROSE_MUTED, width=6)
    elif code in {71, 73, 75, 77, 85, 86}:
        for dx in (-32, 0, 32):
            draw.ellipse([cx + dx - 6, cy + 58, cx + dx + 6, cy + 70], fill=_WHITE)
    elif code in {95, 96, 99}:
        draw.polygon([(cx + 4, cy + 48), (cx - 14, cy + 74), (cx + 2, cy + 74), (cx - 10, cy + 98)], fill=_AMBER)


def _fmt_t(value: int) -> str:
    return f"+{value}°" if value > 0 else f"{value}°"


def render_morning_weather_card(weather: WeatherSummary, date_label: str = "") -> bytes | None:
    """Рендерит утреннюю карточку погоды Воронежа (1200x675 JPEG)."""
    try:
        img, draw = _create_burgundy_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(22, bold=True)
        font_title = _load_font(42, bold=True)
        font_temp = _load_font(124, bold=True)
        font_label = _load_font(34, bold=True)
        font_stat = _load_font(25, bold=False)

        badge_text = "ПОГОДА"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 34
        draw.rounded_rectangle([72, 122, 72 + bw, 162], radius=8, fill=_AMBER)
        draw.text((89, 129), badge_text, font=font_badge, fill=_INK)

        draw.text((72, 178), "Доброе утро, Воронеж!", font=font_title, fill=_WHITE)

        _, label = weather.emoji_and_label
        draw.text((72, 238), _fmt_t(weather.temp_now), font=font_temp, fill=_WHITE)
        draw.text((76, 386), label, font=font_label, fill=_ROSE_MUTED)

        _draw_weather_glyph(draw, weather.weather_code, 980, 290)

        stats = [
            f"Днём: {_fmt_t(weather.temp_min)} ... {_fmt_t(weather.temp_max)}",
            f"Ощущается: {_fmt_t(weather.feels_like)}",
            f"Ветер: до {weather.wind_max_ms} м/с • Осадки: {weather.precip_prob}%",
        ]
        y_box = 472
        x_box = 72
        for text in stats:
            t_box = draw.textbbox((0, 0), text, font=font_stat)
            sbw = (t_box[2] - t_box[0]) + 36
            draw.rounded_rectangle([x_box, y_box, x_box + sbw, y_box + 54], radius=12, fill=_GRAPHITE)
            draw.text((x_box + 18, y_box + 13), text, font=font_stat, fill=_WHITE)
            x_box += sbw + 16

        _draw_burgundy_footer(draw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку погоды: %s", exc)
        return None


def render_holiday_card(holiday: HolidayInfo, date_label: str = "") -> bytes | None:
    """Рендерит праздничную открытку канала «Пульс Воронеж» (1200x675 JPEG)."""
    try:
        img, draw = _create_burgundy_canvas()
        _draw_brand_header(draw, date_label)

        for sx, sy, r in ((185, 170, 4), (275, 145, 3), (955, 165, 5), (1040, 235, 3), (920, 440, 4)):
            draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_AMBER)

        font_badge = _load_font(23, bold=True)
        font_title = _load_font(60, bold=True)
        font_sub = _load_font(28, bold=False)

        badge_text = "ПРАЗДНИЧНЫЙ ДЕНЬ"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 40
        bx = (1200 - bw) // 2
        draw.rounded_rectangle([bx, 172, bx + bw, 218], radius=8, fill=_GRAPHITE)
        draw.text((bx + 20, 182), badge_text, font=font_badge, fill=_AMBER)

        lines = _wrap_text(draw, holiday.name, font_title, max_width=1020, max_lines=3)
        y = 258 if len(lines) <= 2 else 238
        for line in lines:
            l_box = draw.textbbox((0, 0), line, font=font_title)
            lw = l_box[2] - l_box[0]
            draw.text(((1200 - lw) // 2, y), line, font=font_title, fill=_WHITE)
            y += 74

        draw.line([(480, y + 18), (720, y + 18)], fill=_AMBER, width=4)
        sub_text = "С праздником, Воронеж!"
        s_box = draw.textbbox((0, 0), sub_text, font=font_sub)
        sw = s_box[2] - s_box[0]
        draw.text(((1200 - sw) // 2, y + 38), sub_text, font=font_sub, fill=_ROSE_MUTED)

        _draw_burgundy_footer(draw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать праздничную карточку: %s", exc)
        return None


def render_evening_digest_card(
    titles: list[str],
    date_label: str = "",
) -> bytes | None:
    """Рендерит светлую карточку дайджеста «Итоги дня» по Макету В (#F5F3F2 + шапка #6B0F1A)."""
    if not titles:
        return None
    try:
        width, height = 1200, 675
        img = Image.new("RGB", (width, height), _PAPER)
        draw = ImageDraw.Draw(img)

        # Бордовая шапка-полоса сверху (#6B0F1A)
        draw.rectangle([0, 0, width, 152], fill=_BURGUNDY)
        draw.rectangle([0, 152, width, 158], fill=_GRAPHITE)
        _draw_brand_header(draw, date_label, dark_bg=False)

        font_title = _load_font(40, bold=True)
        font_num = _load_font(24, bold=True)
        font_item = _load_font(25, bold=False)
        font_foot = _load_font(20, bold=False)

        draw.text((72, 96), "ИТОГИ ДНЯ · ВОРОНЕЖ", font=font_title, fill=_WHITE)

        preview_titles = titles[:3]
        y = 196
        card_left = 72
        card_right = 1128
        for idx, raw_title in enumerate(preview_titles, start=1):
            draw.rounded_rectangle(
                [card_left, y, card_right, y + 106],
                radius=14,
                fill=_WHITE,
                outline=_CARD_BORDER,
                width=2,
            )
            draw.rounded_rectangle(
                [card_left + 20, y + 27, card_left + 76, y + 79],
                radius=10,
                fill=_BURGUNDY,
            )
            num_label = f"0{idx}"
            n_box = draw.textbbox((0, 0), num_label, font=font_num)
            nw = n_box[2] - n_box[0]
            draw.text((card_left + 48 - nw // 2, y + 38), num_label, font=font_num, fill=_WHITE)

            item_lines = _wrap_text(draw, raw_title, font_item, max_width=930, max_lines=2)
            text_y = y + (38 if len(item_lines) == 1 else 21)
            for line in item_lines:
                draw.text((card_left + 98, text_y), line, font=font_item, fill=_INK)
                text_y += 33
            y += 128

        draw.text((72, 620), "Пульс Воронеж · Главное за день", font=font_foot, fill=_GRAY_MUTED)
        draw.rectangle([0, height - 10, width, height], fill=_BURGUNDY)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку вечернего дайджеста: %s", exc)
        return None


def _badge_style_for_item(item: NewsItem, topic_label: str) -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
    topic_key = topic_label.casefold()
    if item.is_urgent:
        return "СРОЧНО", _CRIMSON, _WHITE
    if topic_key in _URGENT_TOPICS:
        return topic_label.upper(), _CRIMSON, _WHITE
    if topic_key in _WARNING_TOPICS:
        return topic_label.upper(), _AMBER, _INK
    return topic_label.upper(), _GRAPHITE, _WHITE


def render_news_card(item: NewsItem, date_label: str = "") -> bytes | None:
    """Рендерит бордовую карточку-факт по Макету Б (1200x675 JPEG) для постов без фото."""
    try:
        img, draw = _create_burgundy_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(22, bold=True)
        font_title = _load_font(46, bold=True)
        font_sub = _load_font(26, bold=False)

        topic = pick_news_topic_label(item.categories, item.title, item.summary)
        badge_text, badge_bg, badge_fg = _badge_style_for_item(item, topic)

        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 36
        draw.rounded_rectangle([72, 134, 72 + bw, 176], radius=8, fill=badge_bg)
        draw.text((90, 142), badge_text, font=font_badge, fill=badge_fg)

        card_title = clean_editorial_title(item.title) or item.title.strip()
        lines = _wrap_text(draw, card_title, font_title, max_width=1050, max_lines=4)
        y = 206
        for line in lines:
            draw.text((72, y), line, font=font_title, fill=_WHITE)
            y += 60

        accent_color = badge_bg if badge_bg != _GRAPHITE else _WHITE
        accent_y = y + 18
        draw.line([(72, accent_y), (220, accent_y)], fill=accent_color, width=5)

        lead = clean_media_boilerplate(item.summary.strip())
        if lead and lead.casefold() != card_title.casefold() and accent_y + 42 < 565:
            lead_lines = _wrap_text(draw, lead, font_sub, max_width=1050, max_lines=2)
            ly = accent_y + 34
            for lead_line in lead_lines:
                if ly + 32 >= 585:
                    break
                draw.text((72, ly), lead_line, font=font_sub, fill=_ROSE_MUTED)
                ly += 36

        _draw_burgundy_footer(draw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку новости: %s", exc)
        return None


def apply_brand_badge_to_photo(image_bytes: bytes) -> bytes | None:
    """Накладывает в правый верхний угол фото полупрозрачный мини-бейдж «ПУЛЬС ВОРОНЕЖ»."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as src:
            width, height = src.size
            if min(width, height) < 220:
                return None
            base = src.convert("RGBA")

        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        font_size = max(13, min(26, round(width * 0.022)))
        font = _load_font(font_size, bold=True)
        label = "ПУЛЬС ВОРОНЕЖ"
        bbox = draw.textbbox((0, 0), label, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]

        glyph_w = max(22, round(font_size * 1.45))
        glyph_h = max(14, round(font_size * 0.9))
        pad_x = max(12, round(font_size * 0.72))
        pad_y = max(8, round(font_size * 0.48))
        gap = max(8, round(font_size * 0.42))
        margin = max(14, round(min(width, height) * 0.026))

        pill_w = pad_x * 2 + glyph_w + gap + text_w
        pill_h = max(text_h, glyph_h) + pad_y * 2
        if pill_w + margin * 2 > width * 0.72:
            return None

        x1 = width - margin
        x0 = x1 - pill_w
        y0 = margin
        y1 = y0 + pill_h

        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=max(8, pill_h // 4),
            fill=(107, 15, 26, 178),
            outline=(255, 255, 255, 78),
            width=1,
        )
        glyph_y = y0 + (pill_h - glyph_h) // 2
        _draw_pulse_glyph(
            draw,
            x0 + pad_x,
            glyph_y,
            width=glyph_w,
            height=glyph_h,
            color=(255, 255, 255, 235),
            stroke=max(2, round(font_size * 0.14)),
        )
        text_x = x0 + pad_x + glyph_w + gap - bbox[0]
        text_y = y0 + (pill_h - text_h) // 2 - bbox[1]
        draw.text((text_x, text_y), label, font=font, fill=(255, 255, 255, 235))

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        out = io.BytesIO()
        merged.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue()
    except Exception as exc:
        logger.debug("Не удалось наложить брендированный бейдж на фото: %s", exc)
        return None
