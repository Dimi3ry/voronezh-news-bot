"""Генерация брендированных карточек и фото-бейджей «ЧЕСТНО | ВРН» (Authoritative Editorial)."""

from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .digest import HolidayInfo, WeatherSummary
from .models import NewsItem
from .text_utils import (
    clean_editorial_title,
    extract_complete_news_lead,
    pick_news_topic_label,
    split_complete_sentences,
)

logger = logging.getLogger(__name__)

_BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "fonts"

_FONT_SERIF_BOLD_CANDIDATES: tuple[str, ...] = (
    str(_BUNDLED_FONTS_DIR / "PTSerif-Bold.ttf"),
    r"C:\Windows\Fonts\georgiab.ttf",
    r"C:\Windows\Fonts\timesbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    str(_BUNDLED_FONTS_DIR / "Montserrat-Bold.ttf"),
)

_FONT_SANS_BOLD_CANDIDATES: tuple[str, ...] = (
    str(_BUNDLED_FONTS_DIR / "Montserrat-Bold.ttf"),
    r"C:\Windows\Fonts\Inter-Bold.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

_FONT_REG_CANDIDATES: tuple[str, ...] = (
    str(_BUNDLED_FONTS_DIR / "GolosText-Regular.ttf"),
    r"C:\Windows\Fonts\GolosText-Regular.ttf",
    r"C:\Windows\Fonts\Inter-Regular.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

# Официальная палитра «ЧЕСТНО | ВРН» (Authoritative Editorial)
_NAVY = (15, 52, 96)             # #0F3460 — основной фирменный тёмно-синий
_NAVY_DARK = (11, 30, 54)        # #0B1E36 — ночной синий / градиенты и плашки
_PAPER = (244, 245, 247)         # #F4F5F7 — светлый редакционный фон
_GRAY_LIGHT = (232, 232, 232)    # #E8E8E8 — линии-разделители и текст на тёмном
_WHITE = (255, 255, 255)         # #FFFFFF — заголовки, логотип, тонкие линейки
_INK = (17, 24, 39)              # #111827 — основной текст на светлом фоне
_SLATE = (100, 116, 139)         # #64748B — вторичный текст (даты, источники)
_SLATE_MUTED = (203, 213, 225)   # #CBD5E1 — читаемый вторичный текст на тёмно-синем
_GREEN = (30, 126, 72)           # #1E7E48 — акцент «Подтверждено»
_AMBER = (217, 119, 6)           # #D97706 — акцент «Осторожно» / непогода
_RED = (185, 28, 28)             # #B91C1C — акцент «Происшествия»
_FRAME_LINE = (51, 86, 126)      # Тонкая внутренняя рамка (~15% белого на #0F3460)
_GRID_LINE = (23, 66, 118)       # Едва заметная архитектурная сетка по краям

_INCIDENT_TOPICS = frozenset({"происшествия", "дтп"})
_WARNING_TOPICS = frozenset({"погода", "дороги", "транспорт", "жкх"})
_OFFICIAL_SOURCE_IDS = frozenset({
    "voronezh_merya",
    "rvk_voronezh",
    "rirenergy_voronezh",
    "vk_rvk",
    "vk_merya",
    "vk_rir",
    "vk_vptrans",
    "vk_mchs36",
    "vk_mvd36",
})


def _load_font(
    size: int,
    *,
    bold: bool = False,
    serif: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if serif and bold:
        candidates = _FONT_SERIF_BOLD_CANDIDATES
    elif bold:
        candidates = _FONT_SANS_BOLD_CANDIDATES
    else:
        candidates = _FONT_REG_CANDIDATES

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


def _wrap_complete_sentences(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> list[str]:
    """Вмещает целые предложения в max_lines строк карточки без обрыва с «…»."""
    if max_lines <= 0 or not text.strip():
        return []
    sentences = split_complete_sentences(text)
    if not sentences:
        return _wrap_text(draw, text, font, max_width=max_width, max_lines=max_lines)

    best_lines: list[str] = []
    acc_sentences: list[str] = []
    for sent in sentences:
        candidate = " ".join([*acc_sentences, sent]).strip()
        wrapped = _wrap_text(draw, candidate, font, max_width=max_width, max_lines=max_lines + 1)
        if len(wrapped) <= max_lines and not any(line.endswith("…") for line in wrapped):
            acc_sentences.append(sent)
            best_lines = wrapped
        else:
            break

    if best_lines:
        return best_lines
    return _wrap_text(draw, sentences[0], font, max_width=max_width, max_lines=max_lines)


def _draw_editorial_grid(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    """Рисует сдержанную газетную рамку и слабые архитектурные линии у краёв."""
    margin = 26
    draw.rectangle([margin, margin, width - margin, height - margin], outline=_FRAME_LINE, width=1)
    corner_segs = (
        [(margin, 108), (185, 108)],
        [(width - 185, 108), (width - margin, 108)],
        [(1020, margin), (1020, 185)],
        [(960, height - 165), (960, height - margin)],
    )
    for seg in corner_segs:
        draw.line(seg, fill=_GRID_LINE, width=1)


def _create_navy_canvas(width: int = 1200, height: int = 675) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (width, height), _NAVY)
    draw = ImageDraw.Draw(img)
    _draw_editorial_grid(draw, width, height)
    draw.rectangle([0, height - 8, width, height], fill=_NAVY_DARK)
    return img, draw


def _draw_brand_header(draw: ImageDraw.ImageDraw, date_label: str, *, on_dark: bool = True) -> None:
    font_brand = _load_font(28, bold=True, serif=True)
    font_date = _load_font(21, bold=False)

    x = 72
    y = 48
    draw.text((x, y), "ЧЕСТНО", font=font_brand, fill=_WHITE)
    b1 = draw.textbbox((x, y), "ЧЕСТНО", font=font_brand)
    bar_x = b1[2] + 14
    draw.line([(bar_x, y + 4), (bar_x, y + 30)], fill=_SLATE_MUTED if on_dark else _WHITE, width=2)
    draw.text((bar_x + 14, y), "ВРН", font=font_brand, fill=_WHITE)

    if date_label:
        d_color = _SLATE_MUTED if on_dark else _GRAY_LIGHT
        d_box = draw.textbbox((0, 0), date_label, font=font_date)
        dw = d_box[2] - d_box[0]
        draw.text((1128 - dw, y + 5), date_label, font=font_date, fill=d_color)


def _draw_navy_footer(
    draw: ImageDraw.ImageDraw,
    *,
    source_name: str = "",
) -> None:
    font_foot = _load_font(20, bold=True)
    font_sub = _load_font(20, bold=False)

    draw.line([(72, 594), (1128, 594)], fill=_FRAME_LINE, width=1)
    draw.text((72, 610), "@chestno_vrn", font=font_foot, fill=_WHITE)
    right_text = f"Источник: {source_name}" if source_name else "Новости, которым можно доверять"
    r_box = draw.textbbox((0, 0), right_text, font=font_sub)
    rw = r_box[2] - r_box[0]
    if rw > 760:
        right_text = right_text[:54].rstrip() + "…"
        r_box = draw.textbbox((0, 0), right_text, font=font_sub)
        rw = r_box[2] - r_box[0]
    draw.text((1128 - rw, 610), right_text, font=font_sub, fill=_SLATE_MUTED)


def _draw_weather_glyph(draw: ImageDraw.ImageDraw, code: int, cx: int, cy: int) -> None:
    """Рисует лаконичную векторную иконку погоды в палитре «ЧЕСТНО | ВРН»."""
    if code in {0, 1, 2}:
        sun_cx, sun_cy = (cx - 18, cy - 16) if code in {1, 2} else (cx, cy)
        draw.ellipse([sun_cx - 44, sun_cy - 44, sun_cx + 44, sun_cy + 44], fill=_AMBER)
        draw.ellipse([sun_cx - 28, sun_cy - 28, sun_cx + 28, sun_cy + 28], fill=(245, 166, 35))

    if code == 0:
        return

    cloud_fill = _GRAY_LIGHT if code not in {95, 96, 99} else _SLATE_MUTED
    draw.ellipse([cx - 64, cy - 12, cx - 8, cy + 44], fill=cloud_fill)
    draw.ellipse([cx - 34, cy - 36, cx + 34, cy + 32], fill=cloud_fill)
    draw.ellipse([cx + 10, cy - 10, cx + 64, cy + 44], fill=cloud_fill)
    draw.rectangle([cx - 36, cy + 8, cx + 38, cy + 44], fill=cloud_fill)

    if code in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82}:
        for dx in (-32, 0, 32):
            draw.line([(cx + dx, cy + 54), (cx + dx - 10, cy + 80)], fill=_SLATE_MUTED, width=5)
    elif code in {71, 73, 75, 77, 85, 86}:
        for dx in (-32, 0, 32):
            draw.ellipse([cx + dx - 6, cy + 58, cx + dx + 6, cy + 70], fill=_WHITE)
    elif code in {95, 96, 99}:
        draw.polygon([(cx + 4, cy + 48), (cx - 14, cy + 74), (cx + 2, cy + 74), (cx - 10, cy + 98)], fill=_AMBER)


def _fmt_t(value: int) -> str:
    return f"+{value}°" if value > 0 else f"{value}°"


def render_morning_weather_card(weather: WeatherSummary, date_label: str = "") -> bytes | None:
    """Рендерит утреннюю сводку погоды Воронежа по Макету Б (1200x675 JPEG)."""
    try:
        img, draw = _create_navy_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(20, bold=True)
        font_title = _load_font(42, bold=True, serif=True)
        font_temp = _load_font(120, bold=True, serif=True)
        font_label = _load_font(32, bold=False)
        font_stat = _load_font(24, bold=False)

        badge_text = "ПОГОДА · ВОРОНЕЖ"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 32
        draw.rounded_rectangle([72, 118, 72 + bw, 156], radius=6, fill=_NAVY_DARK)
        draw.text((88, 125), badge_text, font=font_badge, fill=_WHITE)

        draw.text((72, 174), "Утренняя сводка", font=font_title, fill=_WHITE)
        draw.line([(72, 228), (220, 228)], fill=_WHITE, width=2)

        _, label = weather.emoji_and_label
        draw.text((72, 240), _fmt_t(weather.temp_now), font=font_temp, fill=_WHITE)
        draw.text((76, 382), label, font=font_label, fill=_GRAY_LIGHT)

        _draw_weather_glyph(draw, weather.weather_code, 980, 286)

        stats = [
            f"Днём: {_fmt_t(weather.temp_min)} ... {_fmt_t(weather.temp_max)}",
            f"Ощущается: {_fmt_t(weather.feels_like)}",
            f"Ветер: до {weather.wind_max_ms} м/с · Осадки: {weather.precip_prob}%",
        ]
        y_box = 474
        x_box = 72
        for text in stats:
            t_box = draw.textbbox((0, 0), text, font=font_stat)
            sbw = (t_box[2] - t_box[0]) + 34
            draw.rounded_rectangle([x_box, y_box, x_box + sbw, y_box + 52], radius=8, fill=_NAVY_DARK)
            draw.text((x_box + 17, y_box + 12), text, font=font_stat, fill=_WHITE)
            x_box += sbw + 14

        _draw_navy_footer(draw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку погоды: %s", exc)
        return None


def render_holiday_card(holiday: HolidayInfo, date_label: str = "") -> bytes | None:
    """Рендерит праздничную карточку «ЧЕСТНО | ВРН» по Макету Б (1200x675 JPEG)."""
    try:
        img, draw = _create_navy_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(21, bold=True)
        font_title = _load_font(58, bold=True, serif=True)
        font_sub = _load_font(27, bold=False)

        badge_text = "КАЛЕНДАРЬ · ВОРОНЕЖ"
        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 38
        bx = (1200 - bw) // 2
        draw.rounded_rectangle([bx, 174, bx + bw, 218], radius=6, fill=_NAVY_DARK)
        draw.text((bx + 19, 183), badge_text, font=font_badge, fill=_WHITE)

        lines = _wrap_text(draw, holiday.name, font_title, max_width=1020, max_lines=3)
        y = 256 if len(lines) <= 2 else 238
        for line in lines:
            l_box = draw.textbbox((0, 0), line, font=font_title)
            lw = l_box[2] - l_box[0]
            draw.text(((1200 - lw) // 2, y), line, font=font_title, fill=_WHITE)
            y += 72

        draw.line([(490, y + 18), (710, y + 18)], fill=_WHITE, width=3)
        sub_text = "С праздником, Воронеж"
        s_box = draw.textbbox((0, 0), sub_text, font=font_sub)
        sw = s_box[2] - s_box[0]
        draw.text(((1200 - sw) // 2, y + 38), sub_text, font=font_sub, fill=_GRAY_LIGHT)

        _draw_navy_footer(draw)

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
    """Рендерит светлую карточку дайджеста по Макету В (#F4F5F7 + шапка #0F3460)."""
    if not titles:
        return None
    try:
        width, height = 1200, 675
        img = Image.new("RGB", (width, height), _PAPER)
        draw = ImageDraw.Draw(img)

        draw.rectangle([0, 0, width, 152], fill=_NAVY)
        draw.rectangle([0, 152, width, 156], fill=_NAVY_DARK)
        _draw_brand_header(draw, date_label, on_dark=False)

        font_title = _load_font(38, bold=True, serif=True)
        font_num = _load_font(22, bold=True)
        font_item = _load_font(25, bold=False)
        font_foot = _load_font(20, bold=False)

        draw.text((72, 96), "ИТОГИ ДНЯ · ВОРОНЕЖ", font=font_title, fill=_WHITE)

        preview_titles = titles[:3]
        y = 192
        card_left = 72
        card_right = 1128
        for idx, raw_title in enumerate(preview_titles, start=1):
            clean_title = clean_editorial_title(raw_title, max_len=145) or raw_title
            draw.rounded_rectangle(
                [card_left, y, card_right, y + 108],
                radius=8,
                fill=_WHITE,
                outline=_GRAY_LIGHT,
                width=2,
            )
            draw.rounded_rectangle(
                [card_left + 20, y + 28, card_left + 74, y + 80],
                radius=6,
                fill=_NAVY,
            )
            num_label = f"0{idx}"
            n_box = draw.textbbox((0, 0), num_label, font=font_num)
            nw = n_box[2] - n_box[0]
            draw.text((card_left + 47 - nw // 2, y + 40), num_label, font=font_num, fill=_WHITE)

            item_lines = _wrap_text(draw, clean_title, font_item, max_width=930, max_lines=2)
            text_y = y + (39 if len(item_lines) == 1 else 22)
            for line in item_lines:
                draw.text((card_left + 96, text_y), line, font=font_item, fill=_INK)
                text_y += 33
            if idx < len(preview_titles):
                draw.line([(card_left, y + 118), (card_right, y + 118)], fill=_GRAY_LIGHT, width=1)
            y += 128

        draw.text((72, 616), "@chestno_vrn · Новости, которым можно доверять", font=font_foot, fill=_SLATE)
        draw.rectangle([0, height - 8, width, height], fill=_NAVY)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку вечернего дайджеста: %s", exc)
        return None


def _badge_style_for_item(item: NewsItem, topic_label: str) -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
    topic_key = topic_label.casefold()
    is_national = getattr(item, "scope", "local") == "national"
    if is_national:
        label = "РОССИЯ · ГЛАВНОЕ" if topic_key in {"россия", "город"} else f"РОССИЯ · {topic_label.upper()}"
        if item.is_urgent or topic_key in _INCIDENT_TOPICS:
            return label, _RED, _WHITE
        if topic_key in {"власть", "подтверждено"}:
            return label, _GREEN, _WHITE
        if topic_key in _WARNING_TOPICS:
            return label, _AMBER, _WHITE
        return label, _NAVY_DARK, _WHITE
    if item.is_urgent or topic_key in _INCIDENT_TOPICS:
        return "ПРОИСШЕСТВИЯ", _RED, _WHITE
    if item.source_id in _OFFICIAL_SOURCE_IDS or topic_key == "власть":
        return "ОФИЦИАЛЬНО", _GREEN, _WHITE
    if topic_key in _WARNING_TOPICS:
        return topic_label.upper(), _AMBER, _WHITE
    return topic_label.upper(), _NAVY_DARK, _WHITE


def render_news_card(item: NewsItem, date_label: str = "") -> bytes | None:
    """Рендерит тёмно-синюю карточку-факт по Макету Б (1200x675 JPEG)."""
    try:
        img, draw = _create_navy_canvas()
        _draw_brand_header(draw, date_label)

        font_badge = _load_font(20, bold=True)
        font_title = _load_font(44, bold=True, serif=True)
        font_sub = _load_font(25, bold=False)

        topic = pick_news_topic_label(
            item.categories,
            item.title,
            item.summary,
            item_scope=getattr(item, "scope", "local"),
        )
        badge_text, badge_bg, badge_fg = _badge_style_for_item(item, topic)

        b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
        bw = (b_box[2] - b_box[0]) + 34
        draw.rounded_rectangle([72, 128, 72 + bw, 168], radius=6, fill=badge_bg)
        draw.text((89, 136), badge_text, font=font_badge, fill=badge_fg)

        card_title = clean_editorial_title(item.title, max_len=200) or item.title.strip()
        lines = _wrap_text(draw, card_title, font_title, max_width=1050, max_lines=4)
        title_step = 56
        if lines and lines[-1].endswith("…"):
            smaller_title_font = _load_font(38, bold=True, serif=True)
            smaller_lines = _wrap_text(draw, card_title, smaller_title_font, max_width=1050, max_lines=4)
            if smaller_lines and not smaller_lines[-1].endswith("…"):
                font_title = smaller_title_font
                lines = smaller_lines
                title_step = 48

        y = 194
        for line in lines:
            draw.text((72, y), line, font=font_title, fill=_WHITE)
            y += title_step

        line_y = y + 16
        draw.line([(72, line_y), (260, line_y)], fill=_WHITE, width=3)

        ly = line_y + 28
        avail_lead_lines = max(0, (580 - ly) // 34)
        lead = extract_complete_news_lead(item, raw_title=card_title, max_len=520)
        if lead and lead.casefold() != card_title.casefold() and avail_lead_lines >= 1:
            lead_lines = _wrap_complete_sentences(
                draw,
                lead,
                font_sub,
                max_width=1050,
                max_lines=min(5, avail_lead_lines),
            )
            for lead_line in lead_lines:
                if ly + 30 >= 584:
                    break
                draw.text((72, ly), lead_line, font=font_sub, fill=_GRAY_LIGHT)
                ly += 34

        _draw_navy_footer(draw)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Не удалось сгенерировать карточку новости: %s", exc)
        return None


def apply_brand_badge_to_photo(image_bytes: bytes) -> bytes | None:
    """Накладывает в правый верхний угол фото строгий знак «ЧЕСТНО | ВРН» (Макет А)."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as src:
            width, height = src.size
            if min(width, height) < 220:
                return None
            base = src.convert("RGBA")

        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        # Лёгкое тёмно-синее затемнение самой нижней кромки (18% высоты) в тоне #0B1E36
        grad_h = max(36, round(height * 0.18))
        for step in range(grad_h):
            alpha = round((step / grad_h) ** 1.6 * 105)
            y_pos = height - grad_h + step
            draw.line([(0, y_pos), (width, y_pos)], fill=(11, 30, 54, alpha))

        font_size = max(14, min(26, round(width * 0.022)))
        font = _load_font(font_size, bold=True, serif=True)
        left_word = "ЧЕСТНО"
        right_word = "ВРН"
        b_left = draw.textbbox((0, 0), left_word, font=font)
        b_right = draw.textbbox((0, 0), right_word, font=font)
        w1 = b_left[2] - b_left[0]
        w2 = b_right[2] - b_right[0]
        text_h = max(b_left[3] - b_left[1], b_right[3] - b_right[1])

        gap = max(8, round(font_size * 0.45))
        pad_x = max(14, round(font_size * 0.72))
        pad_y = max(8, round(font_size * 0.46))
        margin = max(14, round(min(width, height) * 0.026))

        pill_w = pad_x * 2 + w1 + gap * 2 + 2 + w2
        pill_h = text_h + pad_y * 2
        if pill_w + margin * 2 > width * 0.72:
            return None

        x1 = width - margin
        x0 = x1 - pill_w
        y0 = margin
        y1 = y0 + pill_h

        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=max(6, pill_h // 5),
            fill=(15, 52, 96, 198),
            outline=(255, 255, 255, 96),
            width=1,
        )
        text_y = y0 + (pill_h - text_h) // 2 - b_left[1]
        draw.text((x0 + pad_x - b_left[0], text_y), left_word, font=font, fill=(255, 255, 255, 240))
        bar_x = x0 + pad_x + w1 + gap
        draw.line(
            [(bar_x, y0 + pad_y), (bar_x, y1 - pad_y)],
            fill=(232, 232, 232, 210),
            width=max(1, round(font_size * 0.08)),
        )
        draw.text((bar_x + gap + 2 - b_right[0], text_y), right_word, font=font, fill=(255, 255, 255, 240))

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        out = io.BytesIO()
        merged.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue()
    except Exception as exc:
        logger.debug("Не удалось наложить брендированный знак на фото: %s", exc)
        return None
