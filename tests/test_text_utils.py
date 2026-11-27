"""Тесты утилит очистки текста, гео-фильтрации, антидублирования и форматирования."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from voronezh_news_bot.config import DEFAULT_EXCLUDE_KEYWORDS
from voronezh_news_bot.models import NewsItem
from voronezh_news_bot.text_utils import (
    clean_media_boilerplate,
    encode_media_url,
    extract_first_image_url,
    format_telegram_post,
    format_vk_post,
    is_urgent_news,
    is_voronezh_relevant,
    normalize_url,
    score_news_importance,
    strip_html,
    telegram_html_to_vk_text,
    titles_are_similar,
)


class TextUtilsTests(unittest.TestCase):
    def test_strip_html_and_entities(self) -> None:
        raw = (
            "<p>В&nbsp;Воронеже&nbsp;&mdash; дождь.<script>alert(1)</script></p>"
            "<p>Подробности &laquo;здесь&raquo;.</p>"
        )
        cleaned = strip_html(raw)
        self.assertEqual(cleaned, "В Воронеже — дождь.\nПодробности «здесь».")

    def test_extract_first_image_skips_pixel(self) -> None:
        html_body = (
            '<img src="https://example.com/1x1.gif">'
            '<img src="/uploads/voronezh.jpg" alt="Воронеж">'
        )
        self.assertEqual(
            extract_first_image_url(html_body, base_url="https://tv-gubernia.ru/news/1"),
            "https://tv-gubernia.ru/uploads/voronezh.jpg",
        )

    def test_normalize_url_strips_utm(self) -> None:
        url = "HTTPS://riavrn.ru/news/test/?utm_source=tg&utm_medium=post&id=42#frag"
        self.assertEqual(normalize_url(url), "https://riavrn.ru/news/test?id=42")

    def test_encode_media_url_cyrillic_and_spaces(self) -> None:
        raw = "https://www.communa.ru/upload/iblock/Первая полоса (7).jpg"
        encoded = encode_media_url(raw)
        self.assertNotIn(" ", encoded)
        self.assertIn("%D0%9F%D0%B5%D1%80%D0%B2%D0%B0%D1%8F%20", encoded)

    def test_voronezh_scope_city_vs_region(self) -> None:
        city_news = "В Воронеже на улице Тимирязева открыли новый сквер"
        self.assertTrue(is_voronezh_relevant(city_news, scope="city"))
        self.assertTrue(is_voronezh_relevant(city_news, scope="region"))

        district_news = "В Бутурлиновском районе Воронежской области отремонтировали мост"
        self.assertFalse(is_voronezh_relevant(district_news, scope="city"))
        self.assertTrue(is_voronezh_relevant(district_news, scope="region"))

        unrelated = "Минфин предложил новые правила для пивного бизнеса"
        self.assertFalse(is_voronezh_relevant(unrelated, scope="city"))
        self.assertFalse(is_voronezh_relevant(unrelated, scope="region"))
        self.assertTrue(is_voronezh_relevant(unrelated, scope="all"))

        excluded = "В Воронеже опубликовали гороскоп на неделю"
        self.assertFalse(
            is_voronezh_relevant(excluded, scope="city", exclude_keywords=("гороскоп",))
        )

    def test_titles_are_similar_cross_source(self) -> None:
        t1 = "Концессию на реконструкцию трёх подземных переходов в Воронеже расторгнут"
        t2 = "В Воронеже расторгнут концессию на реконструкцию трех подземных переходов"
        t3 = "Воронежский «Факел» обыграл соперника в домашнем матче Кубка России"
        self.assertTrue(titles_are_similar(t1, t2, threshold=0.62))
        self.assertFalse(titles_are_similar(t1, t3, threshold=0.62))

    def test_format_telegram_post_escapes_html_and_respects_limit(self) -> None:
        item = NewsItem(
            source_id="riavrn",
            source_name='РИА <Воронеж>',
            title='На площади Ленина открыли <b>новую</b> выставку & ярмарку',
            url="https://riavrn.ru/news/1?a=1&b=2",
            canonical_url="https://riavrn.ru/news/1?a=1&b=2",
            guid="1",
            summary="Очень подробный текст новости. " * 60,
            categories=["Культура и отдых", "Город"],
            published_at=datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc),
        )
        # По умолчанию источник, ссылка и дата/время скрыты
        caption = format_telegram_post(item, max_length=1024, tz_name="Europe/Moscow")
        self.assertLessEqual(len(caption), 1024)
        self.assertNotIn("РИА", caption)
        self.assertNotIn("riavrn.ru", caption)
        self.assertNotIn("<a href=", caption)
        self.assertNotIn("26.11.2026", caption)
        self.assertNotIn("21:00", caption)
        self.assertIn("&lt;b&gt;новую&lt;/b&gt; выставку &amp; ярмарку", caption)
        self.assertIn("#Воронеж", caption)

        # При явном включении источника и времени они отображаются экранированно
        caption_with_src = format_telegram_post(
            item,
            max_length=1024,
            tz_name="Europe/Moscow",
            include_source=True,
            include_timestamp=True,
        )
        self.assertIn("РИА &lt;Воронеж&gt;", caption_with_src)
        self.assertIn("https://riavrn.ru/news/1?a=1&amp;b=2", caption_with_src)
        self.assertIn("26.11.2026 21:00", caption_with_src)

    def test_score_news_importance_separates_important_from_fluff(self) -> None:
        outage_score, _ = score_news_importance(
            "В Воронеже пятиэтажка на улице Минской осталась без отопления"
        )
        closure_score, _ = score_news_importance(
            "В Воронеже 30 ноября перекроют движение у стадиона «Факел»"
        )
        fluff_bday, _ = score_news_importance(
            "Мэр Воронежа поздравил экс-главу управления культуры с 70-летием"
        )
        fluff_digest, _ = score_news_importance(
            "Топ самых читаемых новостей за 27 ноября, пятница"
        )
        fluff_cat, _ = score_news_importance(
            "В Воронеже сняли на видео зимние забавы кота на лобовом стекле машины"
        )
        cluster_boost, reasons = score_news_importance(
            "В Воронеже обновили набережную у водохранилища",
            cluster_size=2,
        )

        self.assertGreaterEqual(outage_score, 4)
        self.assertGreaterEqual(closure_score, 3)
        self.assertLess(fluff_bday, 2)
        self.assertLess(fluff_digest, 2)
        self.assertLess(fluff_cat, 2)
        self.assertGreaterEqual(cluster_boost, 3)
        self.assertIn("+3:2 СМИ", reasons)

    def test_clean_media_boilerplate_and_urgent_badge(self) -> None:
        raw_summary = (
            "Как ранее сообщало РИА «Воронеж», движение перекроют с 10 утра. "
            "Подробности — в материале на сайте. 16+"
        )
        cleaned = clean_media_boilerplate(raw_summary)
        self.assertEqual(cleaned, "Движение перекроют с 10 утра.")

        urgent = is_urgent_news("В Воронеже отключили отопление в 15 домах")
        self.assertTrue(urgent)
        self.assertFalse(is_urgent_news("В Воронеже открылся книжный клуб"))
        self.assertFalse(is_urgent_news("В Воронеже объявили ракетную опасность и включили сирены"))
        self.assertFalse(
            is_voronezh_relevant(
                "В Воронеже сбили БПЛА ночью",
                scope="city",
                exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS,
            )
        )
        self.assertTrue(
            is_voronezh_relevant(
                "На Сиреневом бульваре в Воронеже починили освещение",
                scope="city",
                exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS,
            )
        )

        item = NewsItem(
            source_id="rvk_voronezh",
            source_name="РВК-Воронеж",
            title="В Воронеже отключили холодную воду на Ленинском проспекте",
            url="https://voronezh.rosvodokanal.ru/pressroom/news/1/",
            canonical_url="https://voronezh.rosvodokanal.ru/pressroom/news/1",
            guid="1",
            summary="Аварийные работы продлятся до вечера. Подробнее читайте на нашем сайте.",
            is_urgent=True,
        )
        post = format_telegram_post(item)
        self.assertTrue(post.startswith("⚡️ <b>СРОЧНО • "))
        self.assertNotIn("Подробнее читайте", post)

        vk_post = format_vk_post(item)
        self.assertTrue(vk_post.startswith("⚡️ СРОЧНО • "))
        self.assertNotIn("<b>", vk_post)
        self.assertNotIn("Подробнее читайте", vk_post)
        self.assertEqual(
            telegram_html_to_vk_text("☀️ <b>Доброе утро!</b>\n\n• Пункт 1"),
            "☀️ Доброе утро!\n\n• Пункт 1",
        )


if __name__ == "__main__":
    unittest.main()
