"""Тесты HTML-парсеров официальных сайтов Воронежа (Мэрия, РВК, РИР Энерго)."""

from __future__ import annotations

import unittest

from voronezh_news_bot.html_scrapers import (
    enrich_item_summary,
    parse_gosweb_news,
    parse_rirenergy_news,
    parse_rvk_news,
)
from voronezh_news_bot.models import FeedSource


class _FakeResp:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeSession:
    def __init__(self, text: str) -> None:
        self._text = text

    def get(self, url: str, timeout: int = 12):
        return _FakeResp(self._text)


class HTMLScrapersTests(unittest.TestCase):
    def test_parse_gosweb_merya(self) -> None:
        src = FeedSource(
            id="voronezh_merya",
            name="Мэрия Воронежа",
            url="https://voronezh-city.gosuslugi.ru/dlya-zhiteley/novosti-i-reportazhi/",
            kind="html_gosweb",
            assume_voronezh=True,
        )
        html_doc = """
        <div class='object-item' itemscope itemtype='https://schema.org/NewsArticle'>
          <meta itemprop='datePublished' content='2026-11-27 15:59:32' />
          <div class='item-image'><div class="image">
            <a href='/dlya-zhiteley/novosti-i-reportazhi/novosti_7986.html'>
              <img src='/netcat_files/37/45/3A5A9441.jpg'>
            </a>
          </div></div>
          <div class='item-info'>
            <div class="items-category">
              <span class='item-category'><a href="/cat">Транспорт</a></span>
            </div>
            <h2 class="object-item-title" itemprop="headline">
              <a href='/dlya-zhiteley/novosti-i-reportazhi/novosti_7986.html'>Перекроют движение у стадиона</a>
            </h2>
          </div>
        </div>
        """
        items = parse_gosweb_news(html_doc, src)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Перекроют движение у стадиона")
        self.assertEqual(
            items[0].url,
            "https://voronezh-city.gosuslugi.ru/dlya-zhiteley/novosti-i-reportazhi/novosti_7986.html",
        )
        self.assertEqual(
            items[0].image_url,
            "https://voronezh-city.gosuslugi.ru/netcat_files/37/45/3A5A9441.jpg",
        )
        self.assertEqual(items[0].categories, ["Транспорт"])
        self.assertIsNotNone(items[0].published_at)

    def test_parse_rvk_news_lazy_image_and_date(self) -> None:
        src = FeedSource(
            id="rvk_voronezh",
            name="РВК-Воронеж",
            url="https://voronezh.rosvodokanal.ru/pressroom/news/",
            kind="html_rvk",
            assume_voronezh=True,
        )
        html_doc = """
        <a href="/pressroom/news/35164/" class="std-grid__item news-item">
          <div class="news-item__img-cont">
            <img data-src="/upload/pic.jpg" class="lazy news-item__img">
          </div>
          <div class="news-item__bage"><div class="news-item__info">
            <p class="news-item__title">Ограничение холодного водоснабжения на ул. Минской</p>
            <div class="news-item__row"><p class="news-item__meta">27.11.2026</p></div>
          </div></div>
        </a>
        """
        items = parse_rvk_news(html_doc, src)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Ограничение холодного водоснабжения на ул. Минской")
        self.assertEqual(items[0].image_url, "https://voronezh.rosvodokanal.ru/upload/pic.jpg")
        self.assertIsNotNone(items[0].published_at)

    def test_parse_rirenergy_news(self) -> None:
        src = FeedSource(
            id="rirenergy_voronezh",
            name="РИР Энерго Воронеж",
            url="https://voronezh.rirenergy.ru/press/news/",
            kind="html_rirenergy",
            assume_voronezh=True,
        )
        html_doc = """
        <article class="hentry type-post">
          <div class="post-img">
            <a href="/press/news/otop/"><img src="/upload/iblock/heat.jpeg" /></a>
          </div>
          <div class="post-content">
            <ul class="entry-meta"><li class="post-time"><time class="entry-date">27.11.2026</time></li></ul>
            <h2 class="entry-title">
              <a href="/press/news/otop/">Временное отключение отопления в Коминтерновском районе</a>
            </h2>
          </div>
        </article>
        """
        items = parse_rirenergy_news(html_doc, src)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Временное отключение отопления в Коминтерновском районе")
        self.assertEqual(items[0].image_url, "https://voronezh.rirenergy.ru/upload/iblock/heat.jpeg")

    def test_enrich_item_summary_extracts_meta_description(self) -> None:
        src = FeedSource(id="rvk", name="РВК", url="https://example.org", kind="html_rvk")
        item = parse_rvk_news(
            '<a href="/pressroom/news/1/" class="news-item"><p class="news-item__title">Заголовок</p></a>',
            src,
        )[0]
        enrich_item_summary(
            _FakeSession('<head><meta name="description" content="Воды не будет с 10:00 до 16:00."></head>'),
            item,
        )
        self.assertEqual(item.summary, "Воды не будет с 10:00 до 16:00.")

    def test_enrich_item_fetches_streets_even_when_vague_summary_exists(self) -> None:
        src = FeedSource(id="rvk", name="РВК", url="https://example.org", kind="html_rvk")
        item = parse_rvk_news(
            '<a href="/pressroom/news/2/" class="news-item">'
            '<p class="news-item__title">В Воронеже отключат холодную воду в Коминтерновском районе</p>'
            "</a>",
            src,
        )[0]
        item.summary = "Специалисты проведут плановые ремонтные работы."
        page = """
        <html><body>
          <nav><p>Меню сайта и контакты офисов Воронежа</p></nav>
          <article>
            <p>Специалисты проведут плановые ремонтные работы на сетях водоснабжения.</p>
            <p>Воды не будет 28 ноября с 10:00 до 16:00 по адресам: ул. Лизюкова, 12, 14; ул. Хользунова, 38.</p>
          </article>
          <footer><p>Все права защищены</p></footer>
        </body></html>
        """
        enrich_item_summary(_FakeSession(page), item)
        self.assertIn("ул. Лизюкова, 12, 14", item.full_text)
        self.assertNotIn("Меню сайта", item.full_text)

    def test_enrich_item_summary_handles_void_noise_tags_and_short_teaser(self) -> None:
        src = FeedSource(id="vestivrn", name="Вести Воронеж", url="https://vestivrn.ru/rss/")
        item = parse_rvk_news(
            '<a href="/pressroom/news/3/" class="news-item">'
            '<p class="news-item__title">На улице Циолковского провалился асфальт</p>'
            "</a>",
            src,
        )[0]
        item.summary = "Движение на участке остановили."
        # В HTML есть пустой <img> с noise-классом и обёртка hide-with-menu, не закрытая до <article>
        page = """
        <html><body>
          <img src="/icon.png" class="social-share-icon">
          <div class="hide-with-menu">
            <article>
              <div class="news-text">
                <p>На проезжей части образовалась яма из-за повреждения трубы. Участок уже огородили.
                <p>Специалисты приступили к откачке воды и ремонту коллектора.
              </div>
            </article>
          </div>
        </body></html>
        """
        enrich_item_summary(_FakeSession(page), item)
        self.assertIn("На проезжей части образовалась яма", item.summary)
        self.assertIn("Специалисты приступили к откачке воды", item.summary)


if __name__ == "__main__":
    unittest.main()
