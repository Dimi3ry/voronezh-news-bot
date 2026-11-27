"""Тесты парсера RSS 2.0 (включая default namespace) и Atom."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import requests

from voronezh_news_bot.models import FeedSource
from voronezh_news_bot.rss_fetcher import RSSFetcher, parse_feed_xml


class RSSFetcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = FeedSource(
            id="moe",
            name="МОЁ! Online",
            url="https://moe-online.ru/rss",
            default_tag="Воронеж",
        )

    def test_parses_default_namespace_rss_with_yandex_fulltext(self) -> None:
        xml_data = """<?xml version="1.0" encoding="utf-8"?>
        <rss xmlns="http://backend.userland.com/rss2"
             xmlns:yandex="http://news.yandex.ru"
             version="2.0">
          <channel>
            <title>МОЁ! Online</title>
            <item>
              <title>На Адмиралтейской площади открыли каток</title>
              <description>&lt;p&gt;Первые посетители уже вышли на лёд.&lt;/p&gt;</description>
              <guid>https://moe-online.ru/news/123</guid>
              <link>https://moe-online.ru/news/123?utm_source=rss</link>
              <category>Город</category>
              <pubDate>Thu, 26 Nov 2026 20:30:00 +0300</pubDate>
              <yandex:full-text>Подробный текст новости в Воронеже.</yandex:full-text>
              <enclosure url="https://files.moe-online.ru/каток (1).jpg" type="image/jpeg" />
            </item>
          </channel>
        </rss>""".encode("utf-8")

        items = parse_feed_xml(xml_data, self.source)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.title, "На Адмиралтейской площади открыли каток")
        self.assertEqual(item.canonical_url, "https://moe-online.ru/news/123")
        self.assertEqual(item.summary, "Первые посетители уже вышли на лёд.")
        self.assertEqual(item.full_text, "Подробный текст новости в Воронеже.")
        self.assertEqual(item.categories, ["Город"])
        self.assertIsNotNone(item.published_at)
        self.assertEqual(
            item.image_url,
            "https://files.moe-online.ru/%D0%BA%D0%B0%D1%82%D0%BE%D0%BA%20(1).jpg",
        )

    def test_parses_content_encoded_image_when_no_enclosure(self) -> None:
        xml_data = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel>
            <item>
              <title>В Воронеже обновили автобусы</title>
              <link>https://tv-gubernia.ru/novosti/1</link>
              <description>Новые машины вышли на маршрут.</description>
              <content:encoded><![CDATA[
                <p><img src="https://tv-gubernia.ru/img/bus.jpg"/></p><p>Текст.</p>
              ]]></content:encoded>
            </item>
          </channel>
        </rss>""".encode("utf-8")

        items = parse_feed_xml(xml_data, self.source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].image_url, "https://tv-gubernia.ru/img/bus.jpg")

    def test_parses_atom_feed(self) -> None:
        atom_data = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>Воронеж Atom</title>
          <entry>
            <id>tag:example.org,2026:1</id>
            <title>В Воронеже построили школу</title>
            <link rel="alternate" href="https://example.org/news/1" />
            <updated>2026-11-26T18:00:00+03:00</updated>
            <summary>Новая школа примет учеников.</summary>
            <category term="Образование" />
          </entry>
        </feed>""".encode("utf-8")

        items = parse_feed_xml(atom_data, self.source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://example.org/news/1")
        self.assertEqual(items[0].categories, ["Образование"])

    def test_fetch_source_retries_on_timeout(self) -> None:
        class _RetryResp:
            status_code = 200
            headers = {}
            content = (
                b"<rss version='2.0'><channel><item><title>T</title>"
                b"<link>https://x.test/1</link></item></channel></rss>"
            )

            def raise_for_status(self) -> None:
                return None

        class _RetrySession:
            def __init__(self) -> None:
                self.headers = {}
                self.proxies = {}
                self.calls = 0

            def get(self, url, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise requests.ReadTimeout("timed out")
                return _RetryResp()

        sess = _RetrySession()
        fetcher = RSSFetcher(timeout=28, retries=2, session=sess)
        with patch("voronezh_news_bot.rss_fetcher.time.sleep") as sleep_mock:
            items = fetcher.fetch_source(self.source)
        self.assertEqual(sess.calls, 2)
        self.assertEqual(len(items), 1)
        sleep_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
