"""Загрузка конфигурации из .env, переменных окружения и sources.json."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .models import FeedSource

DEFAULT_SOURCES: tuple[FeedSource, ...] = (
    FeedSource(
        id="riavrn",
        name="РИА «Воронеж»",
        url="https://riavrn.ru/rss/",
        enabled=True,
        default_tag="Воронеж",
        priority=1,
    ),
    FeedSource(
        id="moe",
        name="МОЁ! Online",
        url="https://moe-online.ru/rss",
        enabled=True,
        default_tag="Воронеж",
        priority=2,
    ),
    FeedSource(
        id="vestivrn",
        name="Вести Воронеж",
        url="https://vestivrn.ru/rss/",
        enabled=True,
        default_tag="Воронеж",
        priority=3,
    ),
    FeedSource(
        id="gorcom36",
        name="Горком36",
        url="https://gorcom36.ru/rss/",
        enabled=True,
        default_tag="Воронеж",
        priority=4,
    ),
    FeedSource(
        id="tvgubernia",
        name="TV Губерния",
        url="https://tv-gubernia.ru/feed/",
        enabled=True,
        default_tag="Воронеж",
        priority=5,
    ),
    FeedSource(
        id="abireg",
        name="Абирег",
        url="https://abireg.ru/rss/",
        enabled=True,
        default_tag="Бизнес",
        priority=6,
    ),
    FeedSource(
        id="communa",
        name="Коммуна",
        url="https://communa.ru/rss/",
        enabled=True,
        default_tag="Воронеж",
        priority=7,
    ),
    FeedSource(
        id="voronezh_merya",
        name="Мэрия Воронежа",
        url="https://voronezh-city.gosuslugi.ru/dlya-zhiteley/novosti-i-reportazhi/",
        enabled=True,
        default_tag="Воронеж",
        priority=8,
        kind="html_gosweb",
        assume_voronezh=True,
    ),
    FeedSource(
        id="rvk_voronezh",
        name="РВК-Воронеж",
        url="https://voronezh.rosvodokanal.ru/pressroom/news/",
        enabled=False,
        default_tag="ЖКХ",
        priority=9,
        kind="html_rvk",
        assume_voronezh=True,
    ),
    FeedSource(
        id="rirenergy_voronezh",
        name="РИР Энерго Воронеж",
        url="https://voronezh.rirenergy.ru/press/news/",
        enabled=True,
        default_tag="ЖКХ",
        priority=10,
        kind="html_rirenergy",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_rvk",
        name="ВК РВК-Воронеж",
        url="https://vk.com/rvkvoronezh",
        enabled=True,
        default_tag="ЖКХ",
        priority=11,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_merya",
        name="ВК Мэрия Воронежа",
        url="https://vk.com/ru_vrn",
        enabled=True,
        default_tag="Воронеж",
        priority=12,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_rir",
        name="ВК РИР Энерго Воронеж",
        url="https://vk.com/voronezh_rir",
        enabled=True,
        default_tag="ЖКХ",
        priority=13,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_vptrans",
        name="ВК Воронежпассажиртранс",
        url="https://vk.com/vptrans36",
        enabled=True,
        default_tag="Транспорт",
        priority=14,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_mchs36",
        name="ВК МЧС Воронежской области",
        url="https://vk.com/mchs36",
        enabled=True,
        default_tag="Происшествия",
        priority=15,
        kind="vk_wall",
        assume_voronezh=False,
    ),
    FeedSource(
        id="vk_mvd36",
        name="ВК МВД и ГАИ Воронежской области",
        url="https://vk.com/36mvd",
        enabled=True,
        default_tag="Происшествия",
        priority=16,
        kind="vk_wall",
        assume_voronezh=False,
    ),
    FeedSource(
        id="vk_fakel",
        name="ВК ФК «Факел»",
        url="https://vk.com/pfcfakel",
        enabled=True,
        default_tag="Спорт",
        priority=17,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="vk_buran",
        name="ВК ХК «Буран»",
        url="https://vk.com/hcburan_vrn",
        enabled=True,
        default_tag="Спорт",
        priority=18,
        kind="vk_wall",
        assume_voronezh=True,
    ),
    FeedSource(
        id="tass",
        name="ТАСС",
        url="https://tass.ru/rss/v2.xml",
        enabled=True,
        default_tag="Россия",
        priority=20,
        scope="national",
        assume_voronezh=False,
    ),
    FeedSource(
        id="ria",
        name="РИА Новости",
        url="https://ria.ru/export/rss2/archive/index.xml",
        enabled=True,
        default_tag="Россия",
        priority=21,
        scope="national",
        assume_voronezh=False,
    ),
    FeedSource(
        id="interfax",
        name="Интерфакс",
        url="https://www.interfax.ru/rss.asp",
        enabled=True,
        default_tag="Россия",
        priority=22,
        scope="national",
        assume_voronezh=False,
    ),
    FeedSource(
        id="rg",
        name="Российская газета",
        url="https://rg.ru/xml/index.xml",
        enabled=True,
        default_tag="Россия",
        priority=23,
        scope="national",
        assume_voronezh=False,
    ),
    FeedSource(
        id="rbc",
        name="РБК",
        url="https://rssexport.rbc.ru/rbcnews/news/30/full.rss",
        enabled=True,
        default_tag="Россия",
        priority=24,
        scope="national",
        assume_voronezh=False,
    ),
)

VALID_SCOPES = frozenset({"city", "region", "all"})
VALID_SOURCE_SCOPES = frozenset({"local", "national"})


def load_dotenv(path: Path) -> None:
    """Читает файл .env и добавляет отсутствующие переменные в os.environ."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and (
            (value[0] == '"' and value[-1] == '"')
            or (value[0] == "'" and value[-1] == "'")
        ):
            value = value[1:-1]
        elif "#" in value:
            # Срезаем inline-комментарий, если перед # есть пробел
            parts = value.split(" #", 1)
            value = parts[0].strip()
        os.environ.setdefault(key, value)


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on", "да"}:
        return True
    if val in {"0", "false", "no", "off", "нет"}:
        return False
    raise ValueError(f"Некорректное булево значение: {raw!r}")


def _parse_csv(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(item.strip().lower() for item in raw.split(",") if item.strip())


def _parse_admin_ids(raw: str | None) -> tuple[int, ...]:
    if not raw:
        return ()
    ids: list[int] = []
    for chunk in raw.split(","):
        cleaned = chunk.strip()
        if not cleaned:
            continue
        try:
            ids.append(int(cleaned))
        except ValueError as exc:
            raise ValueError(
                f"TELEGRAM_ADMIN_IDS должен содержать целые числа, получено {cleaned!r}"
            ) from exc
    return tuple(ids)


def _parse_optional_hour(raw: str | None, default: int | None, *, name: str) -> int | None:
    if raw is None:
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"", "none", "off", "false", "-1"}:
        return None
    try:
        hour = int(cleaned)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым часом 0–23 или off, получено {raw!r}") from exc
    if not 0 <= hour <= 23:
        raise ValueError(f"{name} должен быть в диапазоне 0–23, получено {hour}")
    return hour


DEFAULT_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    "гороскоп",
    "реклама",
    "erid",
    "бпла",
    "беспилот",
    "ракетн",
    "сирена",
    "сирены",
    "дроны",
    "дронов",
    "пво",
)


@dataclass(frozen=True, slots=True)
class Settings:
    """Настройки работы новостного бота."""

    telegram_bot_token: str
    telegram_channel_id: str
    telegram_admin_ids: tuple[int, ...] = ()
    enable_admin_commands: bool = True
    enable_submissions: bool = True
    enable_branded_cards: bool = True
    enable_photo_watermark: bool = True
    alert_on_errors: bool = True
    source_alert_threshold: int = 3
    vk_access_token: str | None = None
    vk_group_id: str | None = None
    vk_api_version: str = "5.199"
    vk_client_id: str | None = None
    vk_refresh_token: str | None = None
    vk_device_id: str | None = None
    vk_redirect_uri: str = "https://oauth.vk.com/blank.html"
    max_bot_token: str | None = None
    max_chat_id: str | None = None
    max_api_base: str = "https://platform-api.max.ru"
    social_telegram_url: str = "https://t.me/chestno_vrn"
    social_max_url: str = "https://max.ru/channel_chestno_vrn"
    social_vk_url: str = "https://vk.ru/chesno_vrn"
    poll_interval_seconds: int = 600
    voronezh_scope: str = "city"
    include_national_news: bool = True
    national_min_importance_score: int = 5
    national_max_age_hours: int = 24
    min_importance_score: int = 2
    enable_low_importance_fallback: bool = True
    fallback_min_score: int = 1
    fallback_idle_minutes: int = 180
    include_keywords: tuple[str, ...] = ()
    exclude_keywords: tuple[str, ...] = DEFAULT_EXCLUDE_KEYWORDS
    dedup_similarity_threshold: float = 0.62
    dedup_lookback_hours: int = 72
    initial_post_limit: int = 1
    max_posts_per_cycle: int = 1
    max_item_age_hours: int = 48
    db_retention_days: int = 14
    post_delay_seconds: float = 2.5
    send_images: bool = True
    include_source: bool = False
    include_timestamp: bool = False
    enable_morning_brief: bool = True
    enable_evening_digest: bool = True
    enable_holiday_posts: bool = True
    quiet_hours_start: int | None = 0
    quiet_hours_end: int | None = 6
    disable_notification: bool = False
    timezone: str = "Europe/Moscow"
    db_path: Path = Path("data/news_bot.db")
    sources_path: Path = Path("sources.json")
    http_timeout_seconds: int = 28
    http_retries: int = 2
    proxy_url: str | None = None
    log_level: str = "INFO"

    @property
    def social_links(self) -> tuple[tuple[str, str], ...]:
        """Ссылки «Мы в: Telegram • MAX • ВК» для вставки в конец публикаций."""
        items: list[tuple[str, str]] = []
        if self.social_telegram_url:
            items.append(("Telegram", self.social_telegram_url))
        if self.social_max_url:
            items.append(("MAX", self.social_max_url))
        if self.social_vk_url:
            items.append(("ВК", self.social_vk_url))
        return tuple(items)


def load_settings(
    env_path: Path | None = None,
    *,
    require_telegram: bool = True,
) -> Settings:
    """Загружает и валидирует настройки приложения."""
    target_env = env_path if env_path is not None else Path(".env")
    load_dotenv(target_env)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()

    if require_telegram:
        if not token or token.startswith("123456789:AABB"):
            raise ValueError(
                "Не задан TELEGRAM_BOT_TOKEN. Укажите токен от @BotFather в файле .env или переменных окружения."
            )
        if not channel_id or channel_id == "@voronezh_news_example":
            raise ValueError(
                "Не задан TELEGRAM_CHANNEL_ID. Укажите @username канала или его ID (-100...) в файле .env."
            )

    scope = os.environ.get("VORONEZH_SCOPE", "city").strip().lower()
    if scope not in VALID_SCOPES:
        raise ValueError(
            f"VORONEZH_SCOPE должен быть одним из {sorted(VALID_SCOPES)}, получено {scope!r}"
        )

    poll_interval = max(30, int(os.environ.get("POLL_INTERVAL_SECONDS", "600")))
    dedup_threshold = float(os.environ.get("DEDUP_SIMILARITY_THRESHOLD", "0.62"))
    if not 0.0 <= dedup_threshold <= 1.0:
        raise ValueError("DEDUP_SIMILARITY_THRESHOLD должен быть от 0.0 до 1.0")

    exclude_raw = os.environ.get("EXCLUDE_KEYWORDS")
    exclude_keywords = (
        _parse_csv(exclude_raw)
        if exclude_raw is not None
        else DEFAULT_EXCLUDE_KEYWORDS
    )

    proxy = os.environ.get("PROXY_URL", "").strip() or None

    return Settings(
        telegram_bot_token=token,
        telegram_channel_id=channel_id,
        telegram_admin_ids=_parse_admin_ids(os.environ.get("TELEGRAM_ADMIN_IDS")),
        enable_admin_commands=_parse_bool(os.environ.get("ENABLE_ADMIN_COMMANDS"), True),
        enable_submissions=_parse_bool(os.environ.get("ENABLE_SUBMISSIONS"), True),
        enable_branded_cards=_parse_bool(os.environ.get("ENABLE_BRANDED_CARDS"), True),
        enable_photo_watermark=_parse_bool(os.environ.get("ENABLE_PHOTO_WATERMARK"), True),
        alert_on_errors=_parse_bool(os.environ.get("ALERT_ON_ERRORS"), True),
        source_alert_threshold=max(1, int(os.environ.get("SOURCE_ALERT_THRESHOLD", "3"))),
        vk_access_token=os.environ.get("VK_ACCESS_TOKEN", "").strip() or None,
        vk_group_id=os.environ.get("VK_GROUP_ID", "").strip() or None,
        vk_api_version=os.environ.get("VK_API_VERSION", "5.199").strip() or "5.199",
        vk_client_id=os.environ.get("VK_CLIENT_ID", "").strip() or None,
        vk_refresh_token=os.environ.get("VK_REFRESH_TOKEN", "").strip() or None,
        vk_device_id=os.environ.get("VK_DEVICE_ID", "").strip() or None,
        vk_redirect_uri=os.environ.get("VK_REDIRECT_URI", "https://oauth.vk.com/blank.html").strip()
        or "https://oauth.vk.com/blank.html",
        max_bot_token=os.environ.get("MAX_BOT_TOKEN", "").strip() or None,
        max_chat_id=os.environ.get("MAX_CHAT_ID", "").strip() or None,
        max_api_base=os.environ.get("MAX_API_BASE", "https://platform-api.max.ru").strip()
        or "https://platform-api.max.ru",
        social_telegram_url=(
            os.environ["SOCIAL_TELEGRAM_URL"].strip()
            if "SOCIAL_TELEGRAM_URL" in os.environ
            else "https://t.me/chestno_vrn"
        ),
        social_max_url=(
            os.environ["SOCIAL_MAX_URL"].strip()
            if "SOCIAL_MAX_URL" in os.environ
            else "https://max.ru/channel_chestno_vrn"
        ),
        social_vk_url=(
            os.environ["SOCIAL_VK_URL"].strip()
            if "SOCIAL_VK_URL" in os.environ
            else "https://vk.ru/chesno_vrn"
        ),
        poll_interval_seconds=poll_interval,
        voronezh_scope=scope,
        include_national_news=_parse_bool(os.environ.get("INCLUDE_NATIONAL_NEWS"), True),
        national_min_importance_score=max(0, int(os.environ.get("NATIONAL_MIN_IMPORTANCE_SCORE", "5"))),
        national_max_age_hours=max(1, int(os.environ.get("NATIONAL_MAX_AGE_HOURS", "24"))),
        min_importance_score=max(0, int(os.environ.get("MIN_IMPORTANCE_SCORE", "2"))),
        enable_low_importance_fallback=_parse_bool(os.environ.get("ENABLE_LOW_IMPORTANCE_FALLBACK"), True),
        fallback_min_score=int(os.environ.get("FALLBACK_MIN_SCORE", "1")),
        fallback_idle_minutes=max(0, int(os.environ.get("FALLBACK_IDLE_MINUTES", "180"))),
        include_keywords=_parse_csv(os.environ.get("INCLUDE_KEYWORDS")),
        exclude_keywords=exclude_keywords,
        dedup_similarity_threshold=dedup_threshold,
        dedup_lookback_hours=max(1, int(os.environ.get("DEDUP_LOOKBACK_HOURS", "72"))),
        initial_post_limit=max(0, int(os.environ.get("INITIAL_POST_LIMIT", "1"))),
        max_posts_per_cycle=max(1, int(os.environ.get("MAX_POSTS_PER_CYCLE", "1"))),
        max_item_age_hours=max(1, int(os.environ.get("MAX_ITEM_AGE_HOURS", "48"))),
        db_retention_days=max(0, int(os.environ.get("DB_RETENTION_DAYS", "14"))),
        post_delay_seconds=max(0.0, float(os.environ.get("POST_DELAY_SECONDS", "2.5"))),
        send_images=_parse_bool(os.environ.get("SEND_IMAGES"), True),
        include_source=_parse_bool(os.environ.get("INCLUDE_SOURCE"), False),
        include_timestamp=_parse_bool(os.environ.get("INCLUDE_TIMESTAMP"), False),
        enable_morning_brief=_parse_bool(os.environ.get("ENABLE_MORNING_BRIEF"), True),
        enable_evening_digest=_parse_bool(os.environ.get("ENABLE_EVENING_DIGEST"), True),
        enable_holiday_posts=_parse_bool(os.environ.get("ENABLE_HOLIDAY_POSTS"), True),
        quiet_hours_start=_parse_optional_hour(
            os.environ.get("QUIET_HOURS_START"),
            0,
            name="QUIET_HOURS_START",
        ),
        quiet_hours_end=_parse_optional_hour(
            os.environ.get("QUIET_HOURS_END"),
            6,
            name="QUIET_HOURS_END",
        ),
        disable_notification=_parse_bool(os.environ.get("DISABLE_NOTIFICATION"), False),
        timezone=os.environ.get("TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow",
        db_path=Path(os.environ.get("DB_PATH", "data/news_bot.db").strip() or "data/news_bot.db"),
        sources_path=Path(os.environ.get("SOURCES_PATH", "sources.json").strip() or "sources.json"),
        http_timeout_seconds=max(3, int(os.environ.get("HTTP_TIMEOUT_SECONDS", "28"))),
        http_retries=max(0, int(os.environ.get("HTTP_RETRIES", "2"))),
        proxy_url=proxy,
        log_level=os.environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )


def load_sources(sources_path: Path | None = None) -> list[FeedSource]:
    """Загружает список источников из JSON-файла или возвращает встроенный список."""
    if sources_path is None or not sources_path.is_file():
        return list(DEFAULT_SOURCES)

    data = json.loads(sources_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Файл источников {sources_path} должен содержать JSON-массив")

    sources: list[FeedSource] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        raw_scope = str(entry.get("scope", "local")).strip().lower() or "local"
        if raw_scope not in VALID_SOURCE_SCOPES:
            raw_scope = "local"
        sources.append(
            FeedSource(
                id=str(entry["id"]).strip(),
                name=str(entry["name"]).strip(),
                url=str(entry["url"]).strip(),
                enabled=bool(entry.get("enabled", True)),
                default_tag=str(entry.get("default_tag", "Воронеж")).strip() or "Воронеж",
                priority=int(entry.get("priority", 10)),
                kind=str(entry.get("kind", "rss")).strip() or "rss",
                assume_voronezh=bool(entry.get("assume_voronezh", False)),
                scope=raw_scope,
            )
        )
    sources.sort(key=lambda item: item.priority)
    return sources
