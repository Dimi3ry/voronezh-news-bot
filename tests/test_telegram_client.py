"""Тесты TelegramClient: конвертация WEBP -> JPEG, фолбэк на текст, 429 retry-after."""

from __future__ import annotations

import io
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from PIL import Image

from voronezh_news_bot.models import NewsItem
from voronezh_news_bot.telegram_client import TelegramClient


class _FakeResponse:
    def __init__(self, status_code: int, *, json_data=None, content: bytes = b"") -> None:
        self.status_code = status_code
        self._json = json_data
        self.content = content

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, get_responses, post_responses) -> None:
        self.get_responses = list(get_responses)
        self.post_responses = list(post_responses)
        self.post_calls: list[tuple[str, dict | None, dict | None]] = []
        self.proxies: dict[str, str] = {}

    def get(self, url, **kwargs):
        return self.get_responses.pop(0)

    def post(self, url, data=None, files=None, timeout=None):
        self.post_calls.append((url, data, files))
        return self.post_responses.pop(0)


def _make_webp_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), color=(20, 120, 220)).save(buf, format="WEBP")
    return buf.getvalue()


class TelegramClientTests(unittest.TestCase):
    def test_webp_converted_to_jpeg_and_uploaded(self) -> None:
        webp_bytes = _make_webp_bytes()
        session = _FakeSession(
            get_responses=[_FakeResponse(200, content=webp_bytes)],
            post_responses=[_FakeResponse(200, json_data={"ok": True, "result": {"message_id": 77}})],
        )
        client = TelegramClient("123:ABC", session=session)
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже обновили набережную",
            url="https://riavrn.ru/news/77",
            canonical_url="https://riavrn.ru/news/77",
            guid="77",
            image_url="https://riavrn.ru/i/pic.webp",
            published_at=datetime.now(timezone.utc),
        )
        msg_id = client.publish_news_item("@voronezh_test", item)
        self.assertEqual(msg_id, 77)
        url, _, files = session.post_calls[0]
        self.assertTrue(url.endswith("/sendPhoto"))
        filename, _, mime = files["photo"]
        self.assertEqual(filename, "news.jpg")
        self.assertEqual(mime, "image/jpeg")

    def test_falls_back_to_text_when_send_photo_returns_400(self) -> None:
        webp_bytes = _make_webp_bytes()
        session = _FakeSession(
            get_responses=[_FakeResponse(200, content=webp_bytes)],
            post_responses=[
                _FakeResponse(
                    400,
                    json_data={"ok": False, "error_code": 400, "description": "Bad Request: wrong photo"},
                ),
                _FakeResponse(200, json_data={"ok": True, "result": {"message_id": 88}}),
            ],
        )
        client = TelegramClient("123:ABC", session=session)
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже открыли парк",
            url="https://riavrn.ru/news/88",
            canonical_url="https://riavrn.ru/news/88",
            guid="88",
            image_url="https://riavrn.ru/i/pic.webp",
        )
        msg_id = client.publish_news_item("@voronezh_test", item)
        self.assertEqual(msg_id, 88)
        self.assertTrue(session.post_calls[0][0].endswith("/sendPhoto"))
        self.assertTrue(session.post_calls[1][0].endswith("/sendMessage"))

    def test_retries_on_429_rate_limit(self) -> None:
        session = _FakeSession(
            get_responses=[],
            post_responses=[
                _FakeResponse(
                    429,
                    json_data={
                        "ok": False,
                        "error_code": 429,
                        "description": "Too Many Requests",
                        "parameters": {"retry_after": 1},
                    },
                ),
                _FakeResponse(200, json_data={"ok": True, "result": {"message_id": 99}}),
            ],
        )
        client = TelegramClient("123:ABC", session=session)
        with patch("voronezh_news_bot.telegram_client.time.sleep") as sleep_mock:
            msg_id = client.send_message("@voronezh_test", "Привет, Воронеж!")
        self.assertEqual(msg_id, 99)
        sleep_mock.assert_called_once_with(2)

    def test_uses_branded_card_factory_when_no_image_url(self) -> None:
        session = _FakeSession(
            get_responses=[],
            post_responses=[_FakeResponse(200, json_data={"ok": True, "result": {"message_id": 105}})],
        )
        client = TelegramClient("123:ABC", session=session)
        item = NewsItem(
            source_id="rvk_voronezh",
            source_name="РВК-Воронеж",
            title="В Воронеже отключили холодную воду на улице Минской",
            url="https://example.org/105",
            canonical_url="https://example.org/105",
            guid="105",
            image_url=None,
        )
        msg_id = client.publish_news_item(
            "@voronezh_test",
            item,
            card_factory=lambda: b"FAKE_CARD_JPEG",
        )
        self.assertEqual(msg_id, 105)
        url, _, files = session.post_calls[0]
        self.assertTrue(url.endswith("/sendPhoto"))
        self.assertEqual(files["photo"][0], "news_card.jpg")

    def test_sends_full_text_instead_of_truncating_long_street_list_in_photo_caption(self) -> None:
        long_streets = "По следующим адресам отключат воду:\n" + "\n".join(
            f"· улица Тестовая-{idx}: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20;"
            for idx in range(1, 16)
        ) + "\n· улица Крайняя: 95, 97, 99."
        session = _FakeSession(
            get_responses=[],
            post_responses=[_FakeResponse(200, json_data={"ok": True, "result": {"message_id": 202}})],
        )
        client = TelegramClient("123:ABC", session=session)
        item = NewsItem(
            source_id="gorcom36",
            source_name="Горком36",
            title="Из-за аварии без холодной воды остаются 16 улиц Воронежа",
            url="https://gorcom36.ru/news/202",
            canonical_url="https://gorcom36.ru/news/202",
            guid="202",
            summary="Специалисты ведут ремонтные работы.",
            full_text=long_streets,
            image_url="https://gorcom36.ru/photo.jpg",
            is_urgent=True,
        )
        msg_id = client.publish_news_item("@voronezh_test", item)
        self.assertEqual(msg_id, 202)
        self.assertEqual(len(session.post_calls), 1)
        url, data, _ = session.post_calls[0]
        self.assertTrue(url.endswith("/sendMessage"))
        self.assertIn("улица Тестовая-15:", data["text"])
        self.assertIn("улица Крайняя: 95, 97, 99.", data["text"])


if __name__ == "__main__":
    unittest.main()
