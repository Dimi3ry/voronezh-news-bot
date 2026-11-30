"""Утренняя погодная сводка Воронежа и вечерний дайджест «Главное за день»."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from .storage import NewsStorage
from .text_utils import (
    _fold_yo,
    build_social_links_html,
    items_are_similar,
    score_news_importance,
    truncate_text,
)

logger = logging.getLogger(__name__)

VORONEZH_LAT = 51.672
VORONEZH_LON = 39.1843
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

_WMO_WEATHER_MAP: dict[int, tuple[str, str]] = {
    0: ("☀️", "Ясно"),
    1: ("🌤", "Малооблачно"),
    2: ("⛅️", "Переменная облачность"),
    3: ("☁️", "Пасмурно"),
    45: ("🌫", "Туман"),
    48: ("🌫", "Изморозь и туман"),
    51: ("🌦", "Небольшая морось"),
    53: ("🌦", "Морось"),
    55: ("🌧", "Сильная морось"),
    56: ("🌧", "Ледяная морось"),
    57: ("🌧", "Сильная ледяная морось"),
    61: ("🌦", "Небольшой дождь"),
    63: ("🌧", "Дождь"),
    65: ("🌧", "Сильный дождь"),
    66: ("🌧", "Ледяной дождь"),
    67: ("🌧", "Сильный ледяной дождь"),
    71: ("🌨", "Небольшой снег"),
    73: ("❄️", "Снег"),
    75: ("❄️", "Сильный снег"),
    77: ("❄️", "Снежные зёрна"),
    80: ("🌦", "Небольшой ливень"),
    81: ("🌧", "Ливень"),
    82: ("⛈", "Сильный ливень"),
    85: ("🌨", "Снегопад"),
    86: ("❄️", "Сильный снегопад"),
    95: ("⛈", "Гроза"),
    96: ("⛈", "Гроза с градом"),
    99: ("⛈", "Сильная гроза с градом"),
}


@dataclass(frozen=True, slots=True)
class WeatherSummary:
    """Краткая сводка погоды в Воронеже на день."""

    temp_now: int
    feels_like: int
    temp_min: int
    temp_max: int
    wind_max_ms: int
    precip_prob: int
    weather_code: int

    @property
    def emoji_and_label(self) -> tuple[str, str]:
        return _WMO_WEATHER_MAP.get(self.weather_code, ("🌤", "Облачно"))


def fetch_voronezh_weather(
    *,
    timeout: int = 15,
    proxy_url: str | None = None,
    session: requests.Session | None = None,
) -> WeatherSummary | None:
    """Получает прогноз погоды в Воронеже через бесплатный Open-Meteo API."""
    sess = session or requests.Session()
    if proxy_url and session is None:
        sess.proxies.update({"http": proxy_url, "https": proxy_url})
    params = {
        "latitude": VORONEZH_LAT,
        "longitude": VORONEZH_LON,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
        "wind_speed_unit": "ms",
        "timezone": "Europe/Moscow",
        "forecast_days": 1,
    }
    try:
        resp = sess.get(OPEN_METEO_URL, params=params, timeout=min(timeout, 15))
        resp.raise_for_status()
        data = resp.json()
        current = data["current"]
        daily = data["daily"]
        return WeatherSummary(
            temp_now=round(float(current["temperature_2m"])),
            feels_like=round(float(current["apparent_temperature"])),
            temp_min=round(float(daily["temperature_2m_min"][0])),
            temp_max=round(float(daily["temperature_2m_max"][0])),
            wind_max_ms=round(float(daily["wind_speed_10m_max"][0])),
            precip_prob=round(float((daily.get("precipitation_probability_max") or [0])[0] or 0)),
            weather_code=int((daily.get("weather_code") or [current["weather_code"]])[0]),
        )
    except Exception as exc:
        logger.warning("Не удалось получить погоду Open-Meteo: %s", exc)
        return None


def _fmt_temp(value: int) -> str:
    return f"+{value}°" if value > 0 else f"{value}°"


def build_morning_brief(
    weather: WeatherSummary | None,
    *,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str | None:
    """Формирует текст утренней сводки Воронежа."""
    if weather is None:
        return None

    emoji, label = weather.emoji_and_label
    lines = [
        f"{emoji} <b>Доброе утро, Воронеж!</b>",
        "",
        (
            f"🌡 Погода сегодня: от <b>{_fmt_temp(weather.temp_min)}</b> до "
            f"<b>{_fmt_temp(weather.temp_max)}</b> "
            f"(сейчас {_fmt_temp(weather.temp_now)}, ощущается как {_fmt_temp(weather.feels_like)})"
        ),
        (
            f"{emoji} {html.escape(label)} • ветер до {weather.wind_max_ms} м/с • "
            f"вероятность осадков {weather.precip_prob}%"
        ),
    ]

    alerts: list[str] = []
    if weather.temp_min <= -12:
        alerts.append("❄️ Морозно — одевайтесь теплее.")
    elif weather.temp_min <= 1 and weather.precip_prob >= 45:
        alerts.append("⚠️ Возможен гололёд и мокрый снег — будьте внимательнее на дорогах.")
    if weather.wind_max_ms >= 13:
        alerts.append("💨 Ожидается сильный ветер.")

    if alerts:
        lines.append("")
        lines.extend(alerts)

    lines.extend(["", "🏷 #Воронеж #Погода"])
    social_line = build_social_links_html(social_links)
    if social_line:
        lines.append(social_line)
    return "\n".join(lines)


_DIGEST_EMOJI_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("бпла", "ракетн", "пво", "беспилот", "сирен"), "⚠️"),
    (("пожар", "взрыв", "обруш", "эвакуац", "чп", "погиб", "пострад", "уголовн", "суд"), "🚨"),
    (("отоплен", "водоснаб", "котельн", "тепло", "без воды", "без света", "отключ", "жкх", "жк"), "🏠"),
    (("дтп", "авар", "столкнов", "перекры", "пробк"), "🚗"),
    (("автобус", "маршрут", "транспорт", "трамва", "троллейбус", "вокзал", "поезд"), "🚌"),
    (("дорог", "мост", "ремонт", "благоустр", "сквер", "парк", "набережн", "светофор"), "🏙"),
    (("мэр", "губернатор", "дума", "правительств", "бюджет", "закон", "администрац"), "🏛"),
    (("школ", "университ", "вгу", "вгту", "студент", "ученик", "детск"), "🎓"),
    (("больниц", "врач", "медицин", "поликлиник", "здрав"), "🏥"),
    (("погод", "мороз", "снег", "гололед", "дожд", "ветер", "температур"), "🌦"),
    (("факел", "буран", "матч", "спорт", "турнир", "чемпион"), "⚽"),
    (("театр", "концерт", "выставк", "фестивал", "музе"), "🎭"),
    (("экономик", "завод", "бизнес", "инвестиц", "цен", "рубл"), "💼"),
)


def _pick_digest_emoji(title: str) -> str:
    folded = _fold_yo(title)
    for keywords, emoji in _DIGEST_EMOJI_RULES:
        if any(kw in folded for kw in keywords):
            return emoji
    return "🔹"


def select_evening_digest_items(
    storage: NewsStorage,
    *,
    hours: int = 20,
    max_items: int = 5,
    min_items: int = 2,
) -> list[str]:
    """Отбирает самые важные неповторяющиеся заголовки Воронежа за последние N часов."""
    rows = storage.get_posted_since(hours=hours, limit=40)
    if len(rows) < min_items:
        return []

    scored: list[tuple[int, str, str]] = []
    for row in rows:
        title = str(row["title"]).strip()
        summary = str(row.get("summary") or "").strip()
        if not title:
            continue
        if any(
            items_are_similar(title, summary, ex_title, ex_summary, threshold=0.62)
            for _, ex_title, ex_summary in scored
        ):
            continue
        db_score = int(row.get("importance_score") or 0)
        if db_score == 0:
            db_score, _ = score_news_importance(title, summary)
        scored.append((db_score, title, summary))

    if len(scored) < min_items:
        return []

    scored.sort(key=lambda item: item[0], reverse=True)
    return [title for _, title, _ in scored[:max_items]]


def format_evening_digest(
    titles: list[str],
    *,
    date_label: str = "",
    max_length: int = 1024,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str | None:
    """Красиво оформляет вечерний дайджест «Главное за день» в HTML-формате Telegram."""
    if not titles:
        return None

    date_suffix = f" • {html.escape(date_label, quote=False)}" if date_label else ""
    header = (
        f"🌙 <b>Воронеж. Главное за день{date_suffix}</b>\n"
        "<i>Ключевые события города к этому часу:</i>"
    )
    footer_lines = [
        "Спокойного вечера, Воронеж! ✨",
        "🏷 #Воронеж #ГлавноеЗаДень #ИтогиДня",
    ]
    social_line = build_social_links_html(social_links)
    if social_line:
        footer_lines.append(social_line)
    footer = "\n".join(footer_lines)

    def _render_entries(items: list[str], title_limit: int) -> str:
        blocks: list[str] = [header]
        for idx, raw_title in enumerate(items, start=1):
            emoji = _pick_digest_emoji(raw_title)
            short = truncate_text(raw_title, title_limit)
            blocks.append(f"{emoji} <b>{idx}.</b> {html.escape(short, quote=False)}")
        blocks.append(footer)
        return "\n\n".join(blocks)

    for title_limit in (180, 140, 110, 85):
        rendered = _render_entries(titles, title_limit)
        if len(rendered) <= max_length:
            return rendered

    # Если пунктов всё равно слишком много для лимита caption, сокращаем список с конца
    trimmed = list(titles)
    while len(trimmed) > 2:
        trimmed.pop()
        rendered = _render_entries(trimmed, 95)
        if len(rendered) <= max_length:
            return rendered

    return _render_entries(trimmed, 75)[:max_length]


def build_evening_digest(
    storage: NewsStorage,
    *,
    hours: int = 20,
    max_items: int = 5,
    min_items: int = 2,
    date_label: str = "",
    max_length: int = 1024,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str | None:
    """Формирует вечерний дайджест самых важных новостей Воронежа за день."""
    selected = select_evening_digest_items(
        storage,
        hours=hours,
        max_items=max_items,
        min_items=min_items,
    )
    if not selected:
        return None
    return format_evening_digest(
        selected,
        date_label=date_label,
        max_length=max_length,
        social_links=social_links,
    )


def local_today_str(tz_name: str = "Europe/Moscow", now_utc: datetime | None = None) -> tuple[str, time]:
    """Возвращает (YYYY-MM-DD, локальное время) в заданном часовом поясе."""
    utc_now = now_utc or datetime.now(timezone.utc)
    local_dt = utc_now.astimezone(ZoneInfo(tz_name))
    return local_dt.strftime("%Y-%m-%d"), local_dt.time()


def is_morning_brief_window(local_t: time) -> bool:
    return time(7, 20) <= local_t <= time(9, 30)


def is_evening_digest_window(local_t: time) -> bool:
    return time(20, 50) <= local_t <= time(22, 45)


def is_quiet_hours(local_t: time, start_hour: int | None, end_hour: int | None) -> bool:
    """Проверяет, попадает ли локальное время в ночное окно тишины [start_hour, end_hour)."""
    if start_hour is None or end_hour is None or start_hour == end_hour:
        return False
    hour = local_t.hour
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


@dataclass(frozen=True, slots=True)
class HolidayInfo:
    """Описание праздничной даты для поздравления в канале."""

    name: str
    emoji: str
    greeting: str
    tag: str = "Праздник"


_FIXED_HOLIDAYS: dict[tuple[int, int], HolidayInfo] = {
    (1, 1): HolidayInfo(
        "Новый год",
        "🎄",
        "С наступившим Новым годом, Воронеж! Пусть год принесёт мир, здоровье, тепло в дома и хорошие перемены.",
        tag="НовыйГод",
    ),
    (1, 7): HolidayInfo(
        "Рождество Христово",
        "✨",
        "Светлого Рождества, воронежцы! Мира, уюта, согласия и добра вашим семьям.",
        tag="Рождество",
    ),
    (1, 14): HolidayInfo(
        "Старый Новый год",
        "❄️",
        "Со Старым Новым годом! Пусть зима будет уютной, а год — добрым и удачным.",
    ),
    (1, 25): HolidayInfo(
        "День освобождения Воронежа и День российского студенчества",
        "🎗",
        "25 января 1943 года Воронеж был полностью освобождён от немецко-фашистских захватчиков. "
        "Вечная память защитникам города! А всех воронежских студентов и Татьян — с праздником!",
        tag="Воронеж1943",
    ),
    (2, 23): HolidayInfo(
        "День защитника Отечества",
        "⭐️",
        "С 23 Февраля! Благодарим всех, кто защищает страну и близких. "
        "Крепкого здоровья, стойкости и мирного неба.",
    ),
    (3, 8): HolidayInfo(
        "Международный женский день",
        "🌷",
        "С 8 Марта, прекрасные жительницы Воронежа! Весеннего настроения, радости, тепла и заботы близких.",
    ),
    (4, 12): HolidayInfo(
        "День космонавтики",
        "🚀",
        "С Днём космонавтики! Воронеж внёс большой вклад в отечественную ракетно-космическую отрасль — "
        "гордимся нашими инженерами и предприятиями.",
    ),
    (5, 1): HolidayInfo(
        "Праздник Весны и Труда",
        "🌸",
        "С Первомаем, Воронеж! Солнечных выходных, сил, вдохновения и успехов во всех делах.",
    ),
    (5, 9): HolidayInfo(
        "День Победы",
        "🎗",
        "С Днём Великой Победы! Низкий поклон ветеранам и труженикам тыла. "
        "Помним и гордимся подвигом поколения победителей.",
        tag="ДеньПобеды",
    ),
    (6, 1): HolidayInfo(
        "День защиты детей",
        "🎈",
        "С Днём защиты детей! Пусть у каждого ребёнка в Воронеже будет счастливое, безопасное и светлое детство.",
    ),
    (6, 12): HolidayInfo(
        "День России",
        "🇷🇺",
        "С Днём России! Мира, процветания и благополучия нашей стране и родному Воронежу.",
        tag="ДеньРоссии",
    ),
    (6, 13): HolidayInfo(
        "День образования Воронежской области",
        "🏙",
        "Поздравляем с Днём Воронежской области! Любимому региону — развития, уюта и добрых новостей.",
        tag="ВоронежскаяОбласть",
    ),
    (7, 8): HolidayInfo(
        "День семьи, любви и верности",
        "🌼",
        "С Днём семьи, любви и верности! Берегите родных и чаще проводите время вместе.",
    ),
    (8, 22): HolidayInfo(
        "День Государственного флага России",
        "🇷🇺",
        "С Днём Государственного флага Российской Федерации!",
    ),
    (9, 1): HolidayInfo(
        "День знаний",
        "📚",
        "С 1 Сентября! Поздравляем школьников, студентов, родителей и педагогов с началом учебного года.",
    ),
    (10, 5): HolidayInfo(
        "День учителя",
        "💐",
        "С Днём учителя! Спасибо воронежским педагогам за терпение, знания и душевную теплоту.",
    ),
    (11, 4): HolidayInfo(
        "День народного единства",
        "🤝",
        "С Днём народного единства! Взаимовыручки, уважения, мира и согласия каждому дому.",
    ),
    (12, 12): HolidayInfo(
        "День Конституции Российской Федерации",
        "📜",
        "С Днём Конституции Российской Федерации!",
    ),
}


def orthodox_easter_date(year: int) -> date:
    """Вычисляет дату Православной Пасхи по григорианскому календарю (1900–2099)."""
    a = year % 4
    b = year % 7
    c = year % 19
    d = (19 * c + 15) % 30
    e = (2 * a + 4 * b - d + 34) % 7
    month = (d + e + 114) // 31
    day = ((d + e + 114) % 31) + 1
    return date(year, month, day) + timedelta(days=13)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def get_holiday_for_date(target_date: date) -> HolidayInfo | None:
    """Возвращает праздник России или Воронежа на заданную дату (фиксированный или переходящий)."""
    matches: list[HolidayInfo] = []
    fixed = _FIXED_HOLIDAYS.get((target_date.month, target_date.day))
    if fixed is not None:
        matches.append(fixed)

    easter = orthodox_easter_date(target_date.year)
    maslenitsa = easter - timedelta(days=49)
    navy_day = _last_weekday_of_month(target_date.year, 7, 6)  # последнее воскресенье июля
    voronezh_city_day = _nth_weekday_of_month(target_date.year, 9, 5, 3)  # 3-я суббота сентября
    fathers_day = _nth_weekday_of_month(target_date.year, 10, 6, 3)  # 3-е воскресенье октября
    mothers_day = _last_weekday_of_month(target_date.year, 11, 6)  # последнее воскресенье ноября

    movable_map: dict[date, HolidayInfo] = {
        easter: HolidayInfo(
            "Светлая Пасха",
            "🐣",
            "Со Светлым праздником Пасхи! Мира, добра, душевного тепла и благополучия вашему дому.",
            tag="Пасха",
        ),
        maslenitsa: HolidayInfo(
            "Широкая Масленица и Прощёное воскресенье",
            "🥞",
            "С Прощёным воскресеньем и окончанием Масленицы! Вкусных блинов, мира и светлого настроения.",
            tag="Масленица",
        ),
        navy_day: HolidayInfo(
            "День Военно-Морского Флота",
            "⚓️",
            "С Днём ВМФ! Для Воронежа — колыбели русского регулярного флота — "
            "это особенный праздник. Гордимся!",
            tag="ДеньВМФ",
        ),
        voronezh_city_day: HolidayInfo(
            "День города Воронежа",
            "🏛",
            "С Днём города, любимый Воронеж! Пусть наш город становится всё красивее, "
            "удобнее и уютнее для жизни.",
            tag="ДеньГорода",
        ),
        fathers_day: HolidayInfo(
            "День отца",
            "👨‍👧‍👦",
            "С Днём отца! Здоровья, сил и гордости за своих детей всем папам Воронежа.",
        ),
        mothers_day: HolidayInfo(
            "День матери",
            "💐",
            "С Днём матери! Спасибо всем мамам за любовь, заботу и тепло. "
            "Не забудьте позвонить и обнять самых близких!",
            tag="ДеньМатери",
        ),
    }
    if target_date in movable_map:
        matches.append(movable_map[target_date])

    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    return HolidayInfo(
        name=" и ".join(m.name for m in matches),
        emoji=matches[0].emoji,
        greeting="\n\n".join(m.greeting for m in matches),
        tag=matches[0].tag,
    )


def build_holiday_post(
    holiday: HolidayInfo,
    *,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str:
    """Формирует HTML-поздравление с праздником для канала."""
    title = html.escape(holiday.name, quote=False)
    body = html.escape(holiday.greeting, quote=False)
    footer_lines = [f"🏷 #Воронеж #{holiday.tag}"]
    social_line = build_social_links_html(social_links)
    if social_line:
        footer_lines.append(social_line)
    return "\n\n".join([
        f"{holiday.emoji} <b>Сегодня — {title}!</b>",
        body,
        "\n".join(footer_lines),
    ])


def is_holiday_post_window(local_t: time) -> bool:
    return time(8, 0) <= local_t <= time(13, 0)
