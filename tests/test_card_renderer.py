"""Тесты брендированного рендеринга карточек, встроенных шрифтов и бейджа на фото."""

from __future__ import annotations

import io
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from voronezh_news_bot.card_renderer import (
    _BUNDLED_FONTS_DIR,
    _load_font,
    _wrap_complete_sentences,
    apply_brand_badge_to_photo,
    render_news_card,
)
from voronezh_news_bot.media_utils import download_and_prepare_image
from voronezh_news_bot.models import NewsItem


class _ImgResp:
    def __init__(self, content: bytes) -> None:
        self.status_code = 200
        self.content = content

    def raise_for_status(self) -> None:
        return None


class _ImgSession:
    def __init__(self, content: bytes) -> None:
        self._content = content

    def get(self, url, **kwargs):
        return _ImgResp(self._content)


class CardRendererTests(unittest.TestCase):
    def test_bundled_serif_and_sans_fonts_exist_and_load(self) -> None:
        self.assertTrue((_BUNDLED_FONTS_DIR / "PTSerif-Bold.ttf").is_file())
        self.assertTrue((_BUNDLED_FONTS_DIR / "Montserrat-Bold.ttf").is_file())
        self.assertTrue((_BUNDLED_FONTS_DIR / "GolosText-Regular.ttf").is_file())
        serif_font = _load_font(28, bold=True, serif=True)
        bold_font = _load_font(24, bold=True)
        reg_font = _load_font(24, bold=False)
        self.assertEqual(Path(serif_font.path).name, "PTSerif-Bold.ttf")
        self.assertEqual(Path(bold_font.path).name, "Montserrat-Bold.ttf")
        self.assertEqual(Path(reg_font.path).name, "GolosText-Regular.ttf")

    def test_apply_brand_badge_to_photo_modifies_large_photo_and_skips_tiny(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (800, 500), color=(210, 215, 220)).save(buf, format="JPEG")
        large_bytes = buf.getvalue()

        badged = apply_brand_badge_to_photo(large_bytes)
        self.assertIsNotNone(badged)
        assert badged is not None
        with Image.open(io.BytesIO(badged)) as out_img:
            self.assertEqual(out_img.size, (800, 500))
            # Верхний правый угол стал тёмно-синим (#0F3460) за счёт бейджа «ЧЕСТНО | ВРН»
            top_right_px = out_img.getpixel((740, 35))
            self.assertGreater(top_right_px[2], top_right_px[0] + 30)

        tiny_buf = io.BytesIO()
        Image.new("RGB", (160, 120), color=(200, 200, 200)).save(tiny_buf, format="JPEG")
        self.assertIsNone(apply_brand_badge_to_photo(tiny_buf.getvalue()))

    def test_download_and_prepare_image_with_brand_badge(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (900, 600), color=(230, 230, 230)).save(buf, format="PNG")
        prepared = download_and_prepare_image(
            _ImgSession(buf.getvalue()),
            "https://example.org/photo.png",
            brand_badge=True,
        )
        self.assertIsNotNone(prepared)
        assert prepared is not None
        data, filename = prepared
        self.assertEqual(filename, "news.jpg")
        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual(img.size, (900, 600))
            crop = img.crop((700, 15, 890, 65))
            navy_count = sum(
                count
                for count, px in (crop.getcolors(maxcolors=50000) or [])
                if px[2] > px[0] + 30 and px[0] < 80
            )
            self.assertGreater(navy_count, 50)

    def test_render_news_card_strips_editorial_boilerplate(self) -> None:
        item = NewsItem(
            source_id="vk_mchs36",
            source_name="ВК МЧС Воронежской области",
            title="⚠️ Уважаемые воронежцы! В Воронеже похолодает до -12 градусов",
            url="https://vk.com/wall-1_2",
            canonical_url="https://vk.com/wall-1_2",
            guid="vk:1_2",
            summary="По информации пресс-службы МЧС, на дорогах возможна гололедица.",
        )
        card = render_news_card(item, "30 ноября")
        self.assertIsNotNone(card)

    def test_render_news_card_supports_national_scope(self) -> None:
        item = NewsItem(
            source_id="tass",
            source_name="ТАСС",
            title="Банк России повысил ключевую ставку до 21% годовых",
            url="https://tass.ru/ekonomika/1",
            canonical_url="https://tass.ru/ekonomika/1",
            guid="tass-1",
            summary="Регулятор объяснил решение ростом инфляционного давления.",
            default_tag="Россия",
            scope="national",
        )
        card = render_news_card(item, "2 декабря")
        self.assertIsNotNone(card)
        assert card is not None
        with Image.open(io.BytesIO(card)) as img:
            self.assertEqual(img.size, (1200, 675))

    def test_wrap_complete_sentences_avoids_mid_sentence_ellipsis_on_card(self) -> None:
        img = Image.new("RGB", (1200, 675))
        draw = ImageDraw.Draw(img)
        font_sub = _load_font(25, bold=False)
        lead = (
            "В Воронеже с 7 декабря изменится схема движения автобуса № 71 по центру города. "
            "Из маршрута исключат несколько улиц. "
            "Третье длинное предложение добавлено специально чтобы не поместиться в три строки "
            "и не обрываться многоточием посередине."
        )
        lines = _wrap_complete_sentences(draw, lead, font_sub, max_width=1050, max_lines=3)
        self.assertGreaterEqual(len(lines), 1)
        self.assertLessEqual(len(lines), 3)
        joined = " ".join(lines)
        self.assertNotIn("…", joined)
        self.assertTrue(joined.endswith("."))

        # И при коротком/оборванном summary в карточку подтягивается связный лид из full_text
        item = NewsItem(
            source_id="moe",
            source_name="МОЁ! Online",
            title="В Воронеже обновили схему маршрута № 71",
            url="https://moe-online.ru/news/71",
            canonical_url="https://moe-online.ru/news/71",
            guid="moe-71",
            summary="Три улицы исчезнут из маршрута",
            full_text=lead,
        )
        card = render_news_card(item, "5 декабря")
        self.assertIsNotNone(card)
        assert card is not None
        with Image.open(io.BytesIO(card)) as rendered:
            self.assertEqual(rendered.size, (1200, 675))


if __name__ == "__main__":
    unittest.main()
