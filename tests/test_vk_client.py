"""Тесты VKClient и кросс-постинга в сообщество ВКонтакте."""

from __future__ import annotations

import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from voronezh_news_bot.bot import VoronezhNewsBot
from voronezh_news_bot.config import Settings
from voronezh_news_bot.models import FeedSource, NewsItem
from voronezh_news_bot.storage import NewsStorage
from voronezh_news_bot.vk_client import VKClient, VKError


class _FakeResp:
    def __init__(self, *, json_data=None, content: bytes = b"", status_code: int = 200) -> None:
        self._json = json_data
        self.content = content
        self.status_code = status_code

    def json(self):
        return self._json

    def raise_for_status(self) -> None:
        return None


class _FakeVKSession:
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


def _webp_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (140, 100), color=(40, 90, 200)).save(buf, format="WEBP")
    return buf.getvalue()


class VKClientTests(unittest.TestCase):
    def test_publish_news_item_with_webp_photo_and_no_source(self) -> None:
        sess = _FakeVKSession(
            get_responses=[_FakeResp(content=_webp_bytes())],
            post_responses=[
                _FakeResp(json_data={"response": {"upload_url": "https://pu.vk.com/upload"}}),
                _FakeResp(json_data={"server": 1, "photo": "abc", "hash": "xyz"}),
                _FakeResp(json_data={"response": [{"owner_id": -12345, "id": 999}]}),
                _FakeResp(json_data={"response": {"post_id": 42}}),
            ],
        )
        client = VKClient("user_tok", "club12345", session=sess)
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже обновили освещение на проспекте",
            url="https://riavrn.ru/news/55",
            canonical_url="https://riavrn.ru/news/55",
            guid="55",
            summary="Как ранее сообщало РИА «Воронеж», установили 50 фонарей.",
            image_url="https://riavrn.ru/i/light.webp",
            categories=["Город"],
            is_urgent=False,
        )
        post_id = client.publish_news_item(item)
        self.assertEqual(post_id, 42)
        wall_url, wall_data, _ = sess.post_calls[-1]
        self.assertTrue(wall_url.endswith("/wall.post"))
        self.assertEqual(wall_data["owner_id"], -12345)
        self.assertEqual(wall_data["from_group"], 1)
        self.assertEqual(wall_data["attachments"], "photo-12345_999")
        self.assertNotIn("РИА", wall_data["message"])
        self.assertIn("Установили 50 фонарей.", wall_data["message"])

    def test_resolves_screen_name_and_raises_hint_on_error_27(self) -> None:
        sess = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(json_data={"response": {"type": "group", "object_id": 777888}}),
                _FakeResp(json_data={"error": {"error_code": 27, "error_msg": "Group authorization failed"}}),
            ],
        )
        client = VKClient("group_tok", "https://vk.com/voronezh_glavnoe", session=sess)
        with self.assertRaises(VKError) as ctx:
            client.post_text("Тестовый пост")
        self.assertEqual(ctx.exception.code, 27)
        self.assertIn("пользовательский токен", str(ctx.exception))

    def test_bot_posts_to_both_telegram_and_vk_and_isolates_vk_error(self) -> None:
        class _FakeFetcher:
            def fetch_all(self, sources):
                item = NewsItem(
                    source_id="riavrn",
                    source_name="РИА",
                    title="В Воронеже отключили отопление на улице Минской",
                    url="https://riavrn.ru/news/10",
                    canonical_url="https://riavrn.ru/news/10",
                    guid="10",
                    published_at=datetime.now(timezone.utc),
                )
                return [item], {"riavrn": [item]}, {}

        class _FakeTG:
            def publish_news_item(self, channel_id, item, **kwargs) -> int:
                return 321

            def send_message(self, chat_id, text, **kwargs) -> int:
                return 322

        class _FailingVK:
            def publish_news_item(self, item, **kwargs) -> int:
                raise VKError("VK API error", code=5)

            def post_text(self, message, **kwargs) -> int:
                return 1

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "both.db"
            storage = NewsStorage(db_path)
            try:
                settings = Settings(
                    telegram_bot_token="123:TEST",
                    telegram_channel_id="@vrn_test",
                    vk_access_token="tok",
                    vk_group_id="12345",
                    post_delay_seconds=0.0,
                    db_path=db_path,
                )
                bot = VoronezhNewsBot(
                    settings,
                    [FeedSource(id="riavrn", name="РИА", url="https://riavrn.ru/rss/")],
                    storage,
                    _FakeFetcher(),
                    _FakeTG(),
                    _FailingVK(),
                )
                report = bot.run_once()
                self.assertEqual(report.posted, 1)
                self.assertEqual(report.vk_posted, 0)
                self.assertEqual(len(report.errors), 1)
                self.assertEqual(storage.get_stats()["total_posted"], 1)
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()
