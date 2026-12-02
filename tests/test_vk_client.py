"""Тесты VKClient и кросс-постинга в сообщество ВКонтакте."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from voronezh_news_bot.bot import VoronezhNewsBot
from voronezh_news_bot.cli import main
from voronezh_news_bot.config import Settings
from voronezh_news_bot.models import FeedSource, NewsItem
from voronezh_news_bot.storage import NewsStorage
from voronezh_news_bot.vk_client import (
    VKClient,
    VKError,
    VKIDTokenManager,
    build_vkid_authorize_url,
    exchange_vkid_code,
    parse_vkid_callback,
    parse_vk_wall_posts,
)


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
        self.post_calls.append((url, dict(data) if data is not None else None, files))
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
                    quiet_hours_start=None,
                    quiet_hours_end=None,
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

    def test_vkid_pkce_url_callback_and_code_exchange(self) -> None:
        auth = build_vkid_authorize_url("51999999", scope="wall photos groups")
        parsed_url = urlsplit(auth["url"])
        qs = parse_qs(parsed_url.query)
        self.assertEqual(qs["client_id"], ["51999999"])
        self.assertEqual(qs["response_type"], ["code"])
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        self.assertEqual(qs["code_challenge"], [auth["code_challenge"]])
        self.assertGreaterEqual(len(auth["code_verifier"]), 43)

        cb = parse_vkid_callback(
            f"https://oauth.vk.com/blank.html?code=vk2.c.abc&device_id=dev-123&state={auth['state']}"
        )
        self.assertEqual(cb["code"], "vk2.c.abc")
        self.assertEqual(cb["device_id"], "dev-123")

        sess = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(
                    json_data={
                        "access_token": "vk2.a.first",
                        "refresh_token": "vk2.r.first",
                        "expires_in": 3600,
                        "user_id": 1001,
                        "scope": "wall photos groups",
                    }
                )
            ],
        )
        tokens = exchange_vkid_code(
            client_id="51999999",
            code=cb["code"],
            device_id=cb["device_id"],
            code_verifier=auth["code_verifier"],
            state=cb["state"],
            expected_state=auth["state"],
            session=sess,
        )
        self.assertEqual(tokens["access_token"], "vk2.a.first")
        self.assertEqual(tokens["refresh_token"], "vk2.r.first")
        _, form_data, _ = sess.post_calls[0]
        self.assertEqual(form_data["grant_type"], "authorization_code")
        self.assertEqual(form_data["code_verifier"], auth["code_verifier"])
        self.assertEqual(form_data["device_id"], "dev-123")

    def test_token_manager_rotates_and_persists_in_storage_and_recovers_on_error_5(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "vk_tokens.db"
            storage = NewsStorage(db_path)
            try:
                oauth_sess = _FakeVKSession(
                    get_responses=[],
                    post_responses=[
                        _FakeResp(
                            json_data={
                                "access_token": "vk2.a.gen1",
                                "refresh_token": "vk2.r.rot1",
                                "expires_in": 3600,
                            }
                        ),
                        _FakeResp(
                            json_data={
                                "access_token": "vk2.a.gen2",
                                "refresh_token": "vk2.r.rot2",
                                "expires_in": 3600,
                            }
                        ),
                    ],
                )
                mgr = VKIDTokenManager(
                    client_id="51999999",
                    refresh_token="vk2.r.seed",
                    device_id="dev-1",
                    storage=storage,
                    session=oauth_sess,
                )
                self.assertEqual(mgr.get_access_token(), "vk2.a.gen1")
                self.assertEqual(storage.get_state(VKIDTokenManager.STATE_REFRESH_TOKEN), "vk2.r.rot1")

                # Новый запуск (секрет прежний, но в SQLite уже свежий access_token и ротированный refresh_token)
                mgr2 = VKIDTokenManager(
                    client_id="51999999",
                    refresh_token="vk2.r.seed",
                    device_id="dev-1",
                    storage=storage,
                    session=oauth_sess,
                )
                self.assertEqual(mgr2.get_access_token(), "vk2.a.gen1")
                self.assertEqual(len(oauth_sess.post_calls), 1)

                # Если VK API вернул ошибку 5 — принудительно обновляем токен и повторяем запрос
                vk_sess = _FakeVKSession(
                    get_responses=[],
                    post_responses=[
                        _FakeResp(json_data={"error": {"error_code": 5, "error_msg": "User authorization failed"}}),
                        _FakeResp(json_data={"response": {"post_id": 777}}),
                    ],
                )
                client = VKClient(None, "12345", session=vk_sess, token_manager=mgr2)
                post_id = client.post_text("Пост после автообновления")
                self.assertEqual(post_id, 777)
                self.assertEqual(vk_sess.post_calls[0][1]["access_token"], "vk2.a.gen1")
                self.assertEqual(vk_sess.post_calls[1][1]["access_token"], "vk2.a.gen2")
                self.assertEqual(oauth_sess.post_calls[1][1]["refresh_token"], "vk2.r.rot1")
                self.assertEqual(storage.get_state(VKIDTokenManager.STATE_REFRESH_TOKEN), "vk2.r.rot2")
            finally:
                storage.close()

    def test_token_manager_adopts_updated_seed_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "seed.db"
            storage = NewsStorage(db_path)
            try:
                sess = _FakeVKSession(
                    get_responses=[],
                    post_responses=[
                        _FakeResp(
                            json_data={
                                "access_token": "vk2.a.old",
                                "refresh_token": "vk2.r.old_rot",
                                "expires_in": 3600,
                            }
                        ),
                        _FakeResp(
                            json_data={
                                "access_token": "vk2.a.new",
                                "refresh_token": "vk2.r.new_rot",
                                "expires_in": 3600,
                            }
                        ),
                    ],
                )
                mgr1 = VKIDTokenManager(
                    client_id="519",
                    refresh_token="vk2.r.seed_v1",
                    device_id="dev-1",
                    storage=storage,
                    session=sess,
                )
                self.assertEqual(mgr1.get_access_token(), "vk2.a.old")

                # Пользователь переавторизовался и обновил VK_REFRESH_TOKEN в GitHub Secrets
                mgr2 = VKIDTokenManager(
                    client_id="519",
                    refresh_token="vk2.r.seed_v2",
                    device_id="dev-2",
                    storage=storage,
                    session=sess,
                )
                self.assertEqual(mgr2.get_access_token(), "vk2.a.new")
                self.assertEqual(sess.post_calls[1][1]["refresh_token"], "vk2.r.seed_v2")
                self.assertEqual(sess.post_calls[1][1]["device_id"], "dev-2")
            finally:
                storage.close()

    def test_cli_vk_auth_url_and_exchange_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli_vk.db"
            missing_env = Path(tmp) / "missing.env"
            with patch.dict(os.environ, {"DB_PATH": str(db_path)}, clear=False):
                out1 = io.StringIO()
                with redirect_stdout(out1):
                    rc1 = main(["--env", str(missing_env), "--vk-auth-url", "--vk-client-id", "51999999"])
                self.assertEqual(rc1, 0)
                text1 = out1.getvalue()
                self.assertIn("https://id.vk.ru/authorize?", text1)

                storage = NewsStorage(db_path)
                try:
                    saved_state = storage.get_state("vk_pkce_state") or ""
                finally:
                    storage.close()

                callback = f"https://oauth.vk.com/blank.html?code=code123&device_id=dev99&state={saved_state}"
                out2 = io.StringIO()
                with (
                    patch(
                        "voronezh_news_bot.cli.exchange_vkid_code",
                        return_value={
                            "access_token": "vk2.a.tok",
                            "refresh_token": "vk2.r.tok",
                            "expires_in": 3600,
                            "scope": "wall photos groups",
                        },
                    ) as mock_ex,
                    redirect_stdout(out2),
                ):
                    rc2 = main(["--env", str(missing_env), "--vk-exchange", callback])
                self.assertEqual(rc2, 0)
                self.assertEqual(mock_ex.call_args.kwargs["client_id"], "51999999")
                self.assertEqual(mock_ex.call_args.kwargs["device_id"], "dev99")
                text2 = out2.getvalue()
                self.assertIn("VK_REFRESH_TOKEN=vk2.r.tok", text2)
                self.assertIn("VK_DEVICE_ID=dev99", text2)

    def test_check_photo_upload_permission_detects_missing_photos_scope(self) -> None:
        sess_ok = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(json_data={"response": {"upload_url": "https://pu.vk.com/c1/upload"}}),
            ],
        )
        client_ok = VKClient("tok", "12345", session=sess_ok)
        self.assertTrue(client_ok.check_photo_upload_permission())

        sess_denied = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(json_data={"error": {"error_code": 15, "error_msg": "Access denied: no photos scope"}}),
            ],
        )
        client_denied = VKClient("tok", "12345", session=sess_denied)
        with self.assertRaises(VKError) as ctx:
            client_denied.check_photo_upload_permission()
        self.assertEqual(ctx.exception.code, 15)

    def test_parse_vk_wall_posts_skips_ads_and_extracts_photo_and_title(self) -> None:
        src = FeedSource(
            id="vk_rvk",
            name="ВК РВК-Воронеж",
            url="https://vk.com/rvkvoronezh",
            kind="vk_wall",
            default_tag="ЖКХ",
            assume_voronezh=True,
        )
        payload = {
            "response": {
                "items": [
                    {"id": 1, "owner_id": -100, "date": 1764330000, "marked_as_ads": 1, "text": "Реклама"},
                    {
                        "id": 2,
                        "owner_id": -100,
                        "date": 1764331000,
                        "text": "В Советском районе ограничат подачу воды.\nРаботы пройдут по ул. Маршака, 12.",
                        "attachments": [
                            {
                                "type": "photo",
                                "photo": {
                                    "sizes": [
                                        {"width": 130, "height": 90, "url": "https://img/small.jpg"},
                                        {"width": 1080, "height": 720, "url": "https://img/big.jpg"},
                                    ]
                                },
                            }
                        ],
                    },
                ]
            }
        }
        items = parse_vk_wall_posts(payload, src)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "В Советском районе ограничат подачу воды")
        self.assertIn("ул. Маршака, 12", items[0].summary)
        self.assertEqual(items[0].image_url, "https://img/big.jpg")
        self.assertEqual(items[0].url, "https://vk.com/wall-100_2")

    def test_community_token_auto_resolves_group_and_skips_vk_wall_error_27(self) -> None:
        from voronezh_news_bot.cli import _build_vk_client
        from voronezh_news_bot.config import Settings
        from voronezh_news_bot.rss_fetcher import RSSFetcher

        sess = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(json_data={"error": {"error_code": 27, "error_msg": "Group auth"}}),
                _FakeResp(json_data={"response": {"groups": [{"id": 555777, "name": "ЧЕСТНО | ВРН"}]}}),
                _FakeResp(json_data={"response": {"post_id": 91}}),
            ],
        )
        client = VKClient("comm_tok", "chesno_vrn", session=sess)
        self.assertEqual(client.resolve_group_id(), 555777)
        self.assertEqual(client.post_text("Пост от сообщества"), 91)

        settings = Settings(
            telegram_bot_token="123:TEST",
            telegram_channel_id="@chestno_vrn",
            vk_community_token="comm_tok",
        )
        built = _build_vk_client(settings)
        self.assertIsNotNone(built)
        assert built is not None
        self.assertEqual(built.access_token, "comm_tok")
        self.assertIsNone(built.token_manager)

        fetcher_sess = _FakeVKSession(
            get_responses=[],
            post_responses=[
                _FakeResp(json_data={"error": {"error_code": 27, "error_msg": "Group auth"}}),
            ],
        )
        fetcher_sess.headers = {}
        fetcher = RSSFetcher(session=fetcher_sess, vk_token_getter=lambda: "comm_tok")
        vk_src = FeedSource(
            id="vk_rvk",
            name="ВК РВК",
            url="https://vk.com/rvkvoronezh",
            kind="vk_wall",
            assume_voronezh=True,
        )
        self.assertEqual(fetcher.fetch_source(vk_src), [])


if __name__ == "__main__":
    unittest.main()
