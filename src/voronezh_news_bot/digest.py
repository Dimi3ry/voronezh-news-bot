"""Утренняя погодная сводка Воронежа и вечерний дайджест «Главное за день»."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import requests

from .storage import NewsStorage
from .text_utils import score_news_importance, titles_are_similar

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


def build_morning_brief(weather: WeatherSummary | None) -> str | None:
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
    return "\n".join(lines)


def build_evening_digest(
    storage: NewsStorage,
    *,
    hours: int = 20,
    max_items: int = 5,
    min_items: int = 2,
) -> str | None:
    """Формирует вечерний дайджест самых важных новостей Воронежа за день."""
    rows = storage.get_posted_since(hours=hours, limit=40)
    if len(rows) < min_items:
        return None

    scored: list[tuple[int, str]] = []
    for row in rows:
        title = str(row["title"]).strip()
        if not title:
            continue
        if any(titles_are_similar(title, existing, 0.62) for _, existing in scored):
            continue
        db_score = int(row.get("importance_score") or 0)
        if db_score == 0:
            db_score, _ = score_news_importance(title)
        scored.append((db_score, title))

    if len(scored) < min_items:
        return None

    scored.sort(key=lambda item: item[0], reverse=True)
    selected = scored[:max_items]

    lines = ["🌙 <b>Воронеж. Главное за день</b>", ""]
    for _, title in selected:
        lines.append(f"• {html.escape(title, quote=False)}")
    lines.extend(["", "🏷 #Воронеж #ИтогиДня"])
    return "\n".join(lines)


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
