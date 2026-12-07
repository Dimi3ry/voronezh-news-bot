"""Тесты утилит очистки текста, гео-фильтрации, антидублирования и форматирования."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from voronezh_news_bot.config import DEFAULT_EXCLUDE_KEYWORDS
from voronezh_news_bot.models import NewsItem
from voronezh_news_bot.text_utils import (
    build_social_links_html,
    clean_editorial_title,
    clean_media_boilerplate,
    encode_media_url,
    extract_first_image_url,
    extract_street_snippet,
    format_telegram_post,
    format_vk_post,
    has_street_details,
    is_national_relevant,
    is_urgent_news,
    is_voronezh_relevant,
    items_are_similar,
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
        url = "HTTPS://www.riavrn.ru/news/test/?utm_source=tg&utm_medium=post&id=42#frag"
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
        # По умолчанию источник и дата/время скрыты, но подвал со ссылками на каналы присутствует
        caption = format_telegram_post(item, max_length=1024, tz_name="Europe/Moscow")
        self.assertLessEqual(len(caption), 1024)
        self.assertNotIn("РИА", caption)
        self.assertNotIn("riavrn.ru", caption)
        self.assertNotIn("Источник:", caption)
        self.assertIn('<a href="https://t.me/chestno_vrn">Telegram</a>', caption)
        self.assertIn('<a href="https://max.ru/channel_chestno_vrn">MAX</a>', caption)
        self.assertIn('<a href="https://vk.ru/chesno_vrn">ВК</a>', caption)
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
        self.assertTrue(is_urgent_news("Две улицы в центре Воронежа остались без горячей воды и отопления"))
        hot_water_score, _ = score_news_importance("Горячую воду и отопление отключили в центре Воронежа")
        self.assertGreaterEqual(hot_water_score, 4)
        holiday_score, _ = score_news_importance("Опубликована программа мероприятий на День города в Воронеже")
        self.assertGreaterEqual(holiday_score, 2)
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
        self.assertTrue(post.startswith("🚨 <b>"))
        self.assertNotIn("СРОЧНО", post)
        self.assertNotIn("Подробнее читайте", post)
        self.assertNotIn("Источник:", post)

        vk_post = format_vk_post(item)
        self.assertTrue(vk_post.startswith("🚨 "))
        self.assertNotIn("<b>", vk_post)
        self.assertNotIn("СРОЧНО", vk_post)
        self.assertNotIn("Подробнее читайте", vk_post)
        self.assertNotIn("Источник:", vk_post)
        self.assertIn(
            "📲 Наши каналы:\nTelegram: https://t.me/chestno_vrn\nMAX: https://max.ru/channel_chestno_vrn",
            vk_post,
        )
        self.assertNotIn("https://vk.ru/chesno_vrn", vk_post)
        self.assertEqual(
            telegram_html_to_vk_text(f"☀️ <b>Доброе утро!</b>\n\n• Пункт 1\n\n{build_social_links_html()}"),
            (
                "☀️ Доброе утро!\n\n• Пункт 1\n\n"
                "📲 Наши каналы:\nTelegram: https://t.me/chestno_vrn\nMAX: https://max.ru/channel_chestno_vrn"
            ),
        )

    def test_street_detection_and_formatting_in_telegram_and_vk(self) -> None:
        self.assertTrue(has_street_details("Подачу воды ограничат на ул. 9 Января и Московском проспекте"))
        self.assertTrue(has_street_details("Движение закроют на Чернавском мосту и улице Минской"))
        self.assertFalse(has_street_details("На ряде улиц города специалисты ведут плановые работы"))

        # Из full_text подтягиваются конкретные улицы, если их нет в заголовке и кратком анонсе
        outage_item = NewsItem(
            source_id="rvk_voronezh",
            source_name="РВК-Воронеж",
            title="В Воронеже отключили холодную воду в части Коминтерновского района",
            url="https://voronezh.rosvodokanal.ru/pressroom/news/555/",
            canonical_url="https://voronezh.rosvodokanal.ru/pressroom/news/555",
            guid="555",
            summary="Специалисты приступили к аварийно-восстановительным работам.",
            full_text=(
                "Работы займут несколько часов. "
                "Холодной воды нет по адресам: ул. Лизюкова, 12, 14; ул. Хользунова, 38; бульвар Победы, 20."
            ),
            is_urgent=True,
        )
        tg_outage = format_telegram_post(outage_item, max_length=1024)
        self.assertIn("📍 Холодной воды нет по адресам:", tg_outage)
        self.assertIn("ул. Лизюкова, 12, 14", tg_outage)
        self.assertIn("бульвар Победы, 20", tg_outage)
        self.assertLessEqual(len(tg_outage), 1024)

        vk_outage = format_vk_post(outage_item)
        self.assertIn("📍 Холодной воды нет по адресам:", vk_outage)
        self.assertIn("ул. Хользунова, 38", vk_outage)

        # Если улицы уже явно показаны в анонсе, блок адресов не дублируется
        already_clear = NewsItem(
            source_id="rvk_voronezh",
            source_name="РВК-Воронеж",
            title="На улице Минской в Воронеже отключили отопление",
            url="https://example.org/2",
            canonical_url="https://example.org/2",
            guid="2",
            summary="Тепло вернут к 18:00 на ул. Минской.",
            full_text="Тепло вернут к 18:00 на ул. Минской.",
        )
        tg_clear = format_telegram_post(already_clear)
        self.assertNotIn("📍 ", tg_clear)
        self.assertEqual(
            extract_street_snippet("Работы на ул. Остужева, 5.", title="", exclude_seen_text=""),
            "Работы на ул. Остужева, 5.",
        )

    def test_smart_emoji_hashtags_dedup_sentence_and_paragraphs(self) -> None:
        bus_item = NewsItem(
            source_id="moe",
            source_name="МОЁ! Online",
            title="В Воронеже запустили новые автобусы на маршрут №90",
            url="https://example.org/bus",
            canonical_url="https://example.org/bus",
            guid="bus1",
            summary=(
                "В Воронеже запустили новые автобусы на маршрут №90. "
                "Первые машины уже вышли на линию утром в субботу и перевозят пассажиров по расписанию. "
                "На всех бортах установили бесконтактные валидаторы и камеры наблюдения в салоне."
            ),
        )
        post = format_telegram_post(bus_item, max_length=1024)
        self.assertTrue(post.startswith("🏙 <b>"))
        self.assertIn("#Транспорт", post)
        # Повторяющееся первое предложение из анонса не дублирует заголовок
        self.assertEqual(post.count("запустили новые автобусы"), 1)
        # Длинный анонс разбивается на 2 абзаца
        self.assertIn("в салоне.", post)
        self.assertIn("\n\nНа всех бортах", post)
        self.assertEqual(
            telegram_html_to_vk_text("<blockquote>📍 <b>Адреса:</b> ул. Мира, 5</blockquote>"),
            "📍 Адреса: ул. Мира, 5",
        )

    def test_multilayer_dedup_catches_paraphrases_and_preserves_distinct_events(self) -> None:
        now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)

        # Реальные дубли с разными формулировками заголовков
        self.assertTrue(
            items_are_similar(
                "Воронежский «Буран» уступил СКА-ВМФ из Санкт-Петербурга",
                "",
                "Воронежский «Буран» уступил на своём льду",
                "",
                time_a=now,
                time_b=now - timedelta(hours=1),
            )
        )
        self.assertTrue(
            titles_are_similar(
                "Две улицы частично остались без тепла в Воронеже",
                "Две улицы в центре Воронежа остались без горячей воды и отопления",
            )
        )
        self.assertTrue(
            titles_are_similar(
                "Две улицы в центре Воронежа остались без горячей воды и отопления",
                "Горячую воду и отопление отключили в центре Воронежа из-за ремонта",
            )
        )
        self.assertTrue(
            items_are_similar(
                "Движение у стадиона «Факел» в Воронеже закроют 30 ноября",
                "",
                "Парковку и движение запретят в Воронеже из-за матча «Факела»",
                "",
                time_a=now,
                time_b=now - timedelta(hours=20),
            )
        )
        self.assertTrue(
            items_are_similar(
                "Морозными станут последние выходные осени для воронежцев",
                "",
                "Последние выходные ноября в Воронеже будут пасмурными и холодными",
                "",
                time_a=now,
                time_b=now - timedelta(hours=1),
            )
        )
        # Совпадение по анонсу/улице при общем заголовке (например, из поста ВК)
        self.assertTrue(
            items_are_similar(
                "На улице Минской отключили отопление",
                "Теплоэнергетики проводят ремонт на участке теплосети.",
                "Уважаемые воронежцы!",
                "Подачу отопления временно ограничили на ул. Минской из-за ремонта на теплосети.",
                time_a=now,
                time_b=now - timedelta(hours=2),
            )
        )

        # Разные события НЕ должны склеиваться
        self.assertFalse(
            items_are_similar(
                "Прогноз погоды в Воронеже на пятницу, 27 ноября",
                "",
                "Прогноз погоды в Воронеже на субботу, 28 ноября",
                "",
                time_a=now,
                time_b=now - timedelta(hours=12),
            )
        )
        self.assertFalse(
            items_are_similar(
                "На улице Минской отключили отопление",
                "",
                "На улице Лизюкова отключили отопление",
                "",
                time_a=now,
                time_b=now - timedelta(hours=2),
            )
        )
        self.assertFalse(
            items_are_similar(
                "На улице Минской отключили отопление",
                "",
                "На улице Минской восстановили подачу отопления",
                "",
                time_a=now,
                time_b=now - timedelta(hours=3),
            )
        )
        self.assertFalse(
            titles_are_similar(
                "В Воронеже запустили новые автобусы на маршрут №90",
                "В Воронеже запустили новые автобусы на маршрут №52",
            )
        )
        self.assertFalse(
            items_are_similar(
                "Воронежский «Буран» уступил СКА-ВМФ",
                "",
                "Воронежский «Буран» уступил на своём льду",
                "",
                time_a=now,
                time_b=now - timedelta(hours=72),
            )
        )

        # Новые реальные кейсы дублей и защита от ложных совпадений
        self.assertTrue(
            items_are_similar(
                "Масштабное отключение воды проведут 1 декабря в Советском районе Воронежа",
                "",
                "Советский район Воронежа останется без воды на семь часов в первый день зимы",
                "",
                time_a=now,
                time_b=now - timedelta(hours=1),
            )
        )
        self.assertTrue(
            items_are_similar(
                "Часть Советского района Воронежа останется без холодной воды на 7 часов",
                "Ограничения связаны с плановыми работами.",
                "🛠Предупреждаем о плановых работах!",
                "1 декабря холодное водоснабжение ограничат в части домов Советского района.",
                time_a=now,
                time_b=now - timedelta(minutes=35),
            )
        )
        self.assertTrue(
            titles_are_similar(
                "В декабре более 4 тыс. домов в Воронежской области планово останутся без света",
                "Более 4 тысяч домов в Воронежской области попадут под плановое отключение света в декабре",
            )
        )
        self.assertTrue(
            titles_are_similar(
                "Воронеж стал шестым городом в стране по высотности новостроек",
                "Воронеж вошёл в топ-6 миллионников России по высотности новостроек: в среднем 17,1 этажа",
            )
        )
        self.assertTrue(
            items_are_similar(
                "Умер Почетный профессор Воронежского медицинского университета",
                "На 88-м году жизни скончался профессор ВГМУ им. Н.Н. Бурденко Вячеслав Провоторов.",
                "Скончался известный воронежский учёный и доктор медицинских наук",
                "Научная деятельность Вячеслава Провоторова была посвящена пульмонологии.",
                time_a=now,
                time_b=now - timedelta(hours=7),
            )
        )
        # Не смешиваются разные районы, разные люди и недельные сводки
        self.assertFalse(
            items_are_similar(
                "На шесть часов отключат воду на трех улицах Воронежа 1 декабря",
                "Во вторник, 1 декабря, в Железнодорожном районе пройдут работы на водоканале.",
                "Масштабное отключение воды проведут 1 декабря в Советском районе Воронежа",
                "",
                time_a=now,
                time_b=now - timedelta(hours=4),
            )
        )
        self.assertFalse(
            items_are_similar(
                "Умер Почетный профессор Воронежского медицинского университета",
                "Скончался профессор ВГМУ им. Н.Н. Бурденко Вячеслав Провоторов.",
                "Легендарный университетский профессор Валентин Рахманин умер в Воронеже",
                "На 97-м году жизни скончался профессор ВГУ Валентин Рахманин.",
                time_a=now,
                time_b=now - timedelta(hours=4),
            )
        )
        self.assertFalse(
            items_are_similar(
                "🛠РВК-Воронеж подвел итоги за неделю",
                "За неделю бригады устранили 36 утечек и промыли более семи километров сетей холодного водоснабжения.",
                "Часть Советского района Воронежа останется без холодной воды на 7 часов",
                "Ограничения связаны с плановыми работами.",
                time_a=now,
                time_b=now - timedelta(hours=3),
            )
        )

        self.assertEqual(
            clean_editorial_title("⚠️ Уважаемые воронежцы! Завтра отключат воду в центре — РИА «Воронеж»"),
            "Завтра отключат воду в центре",
        )
        self.assertEqual(
            clean_editorial_title("Пресс-служба мэрии Воронежа сообщает, что движение на проспекте Революции открыли"),
            "Движение на проспекте Революции открыли",
        )
        self.assertEqual(
            clean_media_boilerplate(
                "По информации пресс-службы ведомства, автобусы вернулись на линию. #Воронеж #Транспорт"
            ),
            "Автобусы вернулись на линию.",
        )

    def test_national_news_filtering_scoring_and_formatting(self) -> None:
        law_title = "Госдума приняла закон об индексации пенсий и повышении МРОТ в России"
        cb_title = "Банк России повысил ключевую ставку до 21% годовых"
        sports_title = "Московский «Спартак» обыграл «Зенит» в матче чемпионата России"
        other_city_title = "Московские аэропорты Внуково и Домодедово временно приостановили работу"
        foreign_fluff = "Мексика страдает из-за чрезмерного потребления газировки"
        roundup_title = "Что произошло за день: среда, 2 декабря"

        self.assertTrue(is_national_relevant(law_title, exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS))
        self.assertTrue(is_national_relevant(cb_title, exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(
            is_national_relevant(sports_title, categories=["Спорт"], exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS)
        )
        self.assertFalse(is_national_relevant(other_city_title, exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(is_national_relevant(foreign_fluff, exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(
            is_national_relevant(
                "В небе над Россией сбили БПЛА",
                exclude_keywords=DEFAULT_EXCLUDE_KEYWORDS,
            )
        )

        law_score, _ = score_news_importance(law_title, item_scope="national")
        cb_score, _ = score_news_importance(cb_title, item_scope="national")
        roundup_score, _ = score_news_importance(roundup_title, item_scope="national")
        comment_score, _ = score_news_importance(
            "Депутат рассказал о возможных ответах РФ на решение Эстонии",
            item_scope="national",
        )
        self.assertGreaterEqual(law_score, 5)
        self.assertGreaterEqual(cb_score, 5)
        self.assertLess(roundup_score, 5)
        self.assertLess(comment_score, 5)

        nat_item = NewsItem(
            source_id="tass",
            source_name="ТАСС",
            title=cb_title,
            url="https://tass.ru/ekonomika/1",
            canonical_url="https://tass.ru/ekonomika/1",
            guid="tass-1",
            default_tag="Россия",
            scope="national",
        )
        tg_post = format_telegram_post(nat_item)
        vk_post = format_vk_post(nat_item)
        self.assertIn("#Россия", tg_post)
        self.assertNotIn("#Воронеж", tg_post)
        self.assertIn("#Россия", vk_post)
        self.assertNotIn("#Воронеж", vk_post)

    def test_preserves_all_streets_and_houses_in_telegram_and_vk(self) -> None:
        address_lines = "\n".join(
            [
                "Ограничение коснётся следующих адресов:",
                "· бульвар Победы: 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30;",
                "· проспект Московский: 117, 119, 121, 123, 125, 127, 129/1, 131;",
                "· улица 60 Армии: 22А, 22Б, 24а, 26, 28, 29, 31, 33, 35, 37;",
                "· улица Владимира Невского: 13, 15, 17, 19, 21, 23, 25/1, 27, 29/1, "
                "31, 33, 35, 38, 40, 44, 48, 55, 73;",
                "· улица Генерала Лизюкова: 66, 70, 72, 74, 76, 78, 80, 97, 99, 101, 103, 105;",
                "· улица Шукшина: 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 40, 44, 46.",
            ]
        )
        # Вариант <= 1024 символов: даже при длинном анонсе адреса целиком помещаются в подпись к фото (ужимая анонс)
        medium_item = NewsItem(
            source_id="gorcom36",
            source_name="Горком36",
            title="Из-за аварии без холодной воды остаются 6 улиц Воронежа",
            url="https://gorcom36.ru/news/1",
            canonical_url="https://gorcom36.ru/news/1",
            guid="g-med",
            summary=(
                "Рабочие водоканала занимаются ликвидацией повреждения на водоводе. " * 6
            ).strip(),
            full_text=address_lines,
            is_urgent=True,
        )
        tg_1024 = format_telegram_post(medium_item, max_length=1024)
        self.assertLessEqual(len(tg_1024), 1024)
        self.assertIn("#ЖКХ", tg_1024)
        self.assertIn("бульвар Победы: 2, 4, 6", tg_1024)
        self.assertIn("улица Шукшина:", tg_1024)
        self.assertIn("44, 46.", tg_1024)

        # Вариант > 1024 символов: в 4096 и ВК вмещаются вообще все улицы и номера домов
        many_streets = address_lines + "\n" + "\n".join(
            f"· улица Тестовая-{idx}: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 22, 24;"
            for idx in range(1, 12)
        ) + "\n· улица Финальная: 101, 103, 105, 107, 109."
        huge_item = NewsItem(
            source_id="gorcom36",
            source_name="Горком36",
            title="Из-за аварии без воды остаются 18 улиц Воронежа",
            url="https://gorcom36.ru/news/2",
            canonical_url="https://gorcom36.ru/news/2",
            guid="g-huge",
            summary="Рабочие устраняют повреждение на водоводе.",
            full_text=many_streets,
            is_urgent=True,
        )
        tg_4096 = format_telegram_post(huge_item, max_length=4096)
        vk_full = format_vk_post(huge_item)
        self.assertIn("улица Тестовая-11:", tg_4096)
        self.assertIn("улица Финальная: 101, 103, 105, 107, 109.", tg_4096)
        self.assertIn("улица Финальная: 101, 103, 105, 107, 109.", vk_full)

    def test_avoids_news_fragments_and_prefers_complete_sentences(self) -> None:
        # 1) Обрывочный подзаголовок в summary при полном тексте в full_text (как в МОЁ/TV Губерния)
        teaser_item = NewsItem(
            source_id="tvgubernia",
            source_name="TV Губерния",
            title="Школьник из Воронежа вошёл в экспертный совет премии",
            url="https://tv-gubernia.ru/news/1",
            canonical_url="https://tv-gubernia.ru/news/1",
            guid="tv-1",
            summary="Он был среди тех, кто оценивал конкурсные работы финалистов",
            full_text=(
                "Итоги юбилейной Всероссийской детской премии подвели в столице. "
                "В экспертный совет вошёл десятиклассник из Воронежа Максим Бобков. "
                "Он был среди тех, кто оценивал работы участников со всей страны."
            ),
        )
        tg_teaser = format_telegram_post(teaser_item, max_length=1024)
        self.assertIn("Итоги юбилейной Всероссийской детской премии подвели в столице.", tg_teaser)
        self.assertNotIn("…", tg_teaser)

        # 2) Оборванное RSS-описание (хвост на полуслове или длинный текст режется только по границе предложения)
        chopped_item = NewsItem(
            source_id="gorcom36",
            source_name="Горком36",
            title="В Воронеже обновили городской парк",
            url="https://gorcom36.ru/news/2",
            canonical_url="https://gorcom36.ru/news/2",
            guid="g-chop",
            summary=(
                "Первое законченное предложение описывает суть события в центре города. "
                "Второе законченное предложение добавляет важные подробности для жителей. "
                "Третье предложение внезапно оборвалось на полусло"
            ),
        )
        tg_chopped = format_telegram_post(chopped_item, max_length=1024)
        self.assertIn("Первое законченное предложение", tg_chopped)
        self.assertIn("Второе законченное предложение", tg_chopped)
        self.assertNotIn("на полусло", tg_chopped)
        self.assertNotIn("…", tg_chopped)

        # 3) Длинный связный текст подрезается по границе целых предложений без «…»
        long_sentences_item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже утвердили программу благоустройства",
            url="https://riavrn.ru/news/3",
            canonical_url="https://riavrn.ru/news/3",
            guid="r-long",
            summary=(
                "Администрация города утвердила обновлённый перечень дворовых территорий на следующий год. "
                "В список вошли сразу сорок два адреса во всех шести районах областного центра. "
                "Подрядчики приступят к замене асфальтового покрытия, бордюров и уличного освещения уже весной. "
                "Дополнительный контроль за сроками и качеством выполненных работ поручили районным управам "
                "совместно с представителями общественной палаты."
            ),
        )
        tg_long = format_telegram_post(long_sentences_item, max_length=1024)
        self.assertNotIn("…", tg_long)
        self.assertIn("уличного освещения уже весной.", tg_long)

    def test_strips_third_party_media_mentions_datelines_and_social_promos(self) -> None:
        item = NewsItem(
            source_id="riavrn",
            source_name="РИА «Воронеж»",
            title="В Воронеже открыли новый корпус школы — РИА «Воронеж»",
            url="https://riavrn.ru/news/77",
            canonical_url="https://riavrn.ru/news/77",
            guid="r-77",
            summary=(
                "МОСКВА, 7 дек - РИА Новости. "
                "Войдите, чтобы добавить в закладки Читайте МОЁ! Online в MAX Дзен VK ОК "
                "Об этом корреспонденту РИА «Воронеж» сообщила директор школы. "
                "Занятия начнутся в понедельник. "
                "Следите за новостями в наших соцсетях: Telegram, ВКонтакте, Одноклассники, Дзен и Max. "
                "Подписывайтесь на наш канал https://t.me/other_media @other_media"
            ),
        )
        tg = format_telegram_post(item, max_length=1024)
        vk = format_vk_post(item)
        for text in (tg, vk):
            self.assertNotIn("РИА «Воронеж»", text)
            self.assertNotIn("РИА Новости", text)
            self.assertNotIn("МОЁ! Online", text)
            self.assertNotIn("Дзен", text)
            self.assertNotIn("Одноклассники", text)
            self.assertNotIn("other_media", text)
            self.assertIn("Об этом сообщила директор школы.", text)
            self.assertIn("Занятия начнутся в понедельник.", text)

        self.assertEqual(
            clean_media_boilerplate(
                "Москва. 7 декабря. INTERFAX.RU - Правительство утвердило новые льготы."
            ),
            "Правительство утвердило новые льготы.",
        )
        self.assertEqual(
            clean_media_boilerplate(
                "Для просмотра видео включите поддержку javascript в браузере, "
                "или используйте браузер, который поддерживает HTML5 видео "
                "Водителя задержали на выезде из города."
            ),
            "Водителя задержали на выезде из города.",
        )


if __name__ == "__main__":
    unittest.main()
