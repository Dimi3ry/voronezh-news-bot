"""Тесты клиента MAX Bot API и кросс-постинга новостей/рубрик в MAX."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from voronezh_news_bot.bot import VoronezhNewsBot
from voronezh_news_bot.config import Settings
from voronezh_news_bot.max_client import MaxClient, MaxError, telegram_html_to_max_html
from voronezh_news_bot.models import FeedSource, NewsItem
from voronezh_news_bot.storage import NewsStorage


class _MockResponse:
    def __init__(self, status_code: int, payload: Any = None, content: bytes | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.content = content if content is not None else (b"{}" if payload is not None else b"")

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _MockSession:
    def __init__(self, responses: list[_MockResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.proxies: dict[str, str] = {}

    def request(
        self,
        method: str,
        url: str,
        *,
        headers=None,
        params=None,
        json=None,
        timeout=None,
    ):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "params": params,
            "json": json,
        })
        return self.responses.pop(0)

    def post(self, url: str, *, files=None, timeout=None):
        self.calls.append({"method": "POST_FILE", "url": url, "files": files})
        return self.responses.pop(0)

    def get(self, url: str, *, timeout=None):
        self.calls.append({"method": "GET_RAW", "url": url})
        return self.responses.pop(0)


class MaxClientTests(unittest.TestCase):
    def test_telegram_html_to_max_html_strips_blockquote(self) -> None:
        src = "🏠 <b>Отключение воды</b>\n\n<blockquote>📍 <b>Адреса:</b> ул. Мира, 5</blockquote>"
        converted = telegram_html_to_max_html(src)
        self.assertIn("<b>Отключение воды</b>", converted)
        self.assertIn("📍 <b>Адреса:</b> ул. Мира, 5", converted)
        self.assertNotIn("blockquote", converted)

    def test_upload_image_and_send_message_workflow(self) -> None:
        session = _MockSession([
            _MockResponse(200, {"url": "https://cdn.max.ru/up/1"}),
            _MockResponse(200, {"photos": {"abc": {"token": "img_tok_42"}}}),
            _MockResponse(200, {"message": {"body": {"mid": "mid_999"}}}),
        ])
        client = MaxClient("max_secret_tok", "-100555", session=session)
        mid = client.send_photo_and_text("<b>Заголовок</b>\n\nТекст новости", b"JPEG_BYTES", "news.jpg")

        self.assertEqual(mid, "mid_999")
        self.assertEqual(session.calls[0]["headers"]["Authorization"], "max_secret_tok")
        self.assertEqual(session.calls[0]["params"], {"type": "image"})
        self.assertEqual(session.calls[1]["url"], "https://cdn.max.ru/up/1")
        self.assertEqual(session.calls[2]["params"], {"chat_id": "-100555"})
        msg_json = session.calls[2]["json"]
        self.assertEqual(msg_json["format"], "html")
        self.assertEqual(msg_json["attachments"][0]["payload"]["token"], "img_tok_42")

    def test_bot_posts_to_max_and_isolates_max_auth_error(self) -> None:
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА",
            title="В Воронеже отключили отопление на улице Минской",
            url="https://riavrn.ru/news/m1",
            canonical_url="https://riavrn.ru/news/m1",
            guid="m1",
            published_at=datetime.now(timezone.utc),
        )

        class _FakeFetcher:
            def fetch_all(self, sources):
                return [item], {"riavrn": [item]}, {}

        class _FakeTelegram:
            def __init__(self) -> None:
                self.messages: list[tuple[int | str, str]] = []

            def publish_news_item(self, channel_id, item, **kwargs) -> int:
                return 777

            def send_message(self, chat_id, text, **kwargs) -> int:
                self.messages.append((chat_id, text))
                return 778

        class _FailingMax:
            def publish_news_item(self, item, **kwargs) -> str:
                raise MaxError("Unauthorized", code=401)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "max.db"
            storage = NewsStorage(db_path)
            try:
                settings = Settings(
                    telegram_bot_token="123:TEST",
                    telegram_channel_id="@voronezh_news",
                    telegram_admin_ids=(42,),
                    max_bot_token="tok",
                    max_chat_id="-77",
                    voronezh_scope="city",
                    min_importance_score=0,
                    post_delay_seconds=0.0,
                    quiet_hours_start=None,
                    quiet_hours_end=None,
                    db_path=db_path,
                )
                tg = _FakeTelegram()
                bot = VoronezhNewsBot(
                    settings,
                    [FeedSource(id="riavrn", name="РИА", url="https://riavrn.ru/rss/")],
                    storage,
                    _FakeFetcher(),
                    tg,
                    max_client=_FailingMax(),
                )
                report = bot.run_once()
                self.assertEqual(report.posted, 1)
                self.assertEqual(report.max_posted, 0)
                self.assertEqual(len(tg.messages), 1)
                self.assertIn("Проблема с публикацией в MAX", tg.messages[0][1])
                status = storage.get_publication_status(item)
                self.assertEqual(status["telegram_posted"], 1)
                self.assertEqual(status["max_posted"], 0)
                self.assertIn("Unauthorized", status["max_error"])
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()
