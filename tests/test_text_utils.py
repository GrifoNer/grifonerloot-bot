import html

from bot.text_utils import (
    append_tag,
    clean_ai_text,
    clean_html,
    escape_html,
    escaped_prefix,
    fit_with_tag,
    format_number,
    normalize_key,
    normalize_url,
    truncate_text,
)

TAG = "@grifonerloot"


def test_clean_html_strips_tags_and_entities():
    raw = "<p>Привет &amp; пока<br/>вторая строка</p>"
    assert clean_html(raw) == "Привет & пока вторая строка"
    assert clean_html(raw, keep_newlines=True) == "Привет & пока\nвторая строка"


def test_clean_ai_text_removes_links_markdown_hashtags_and_prefixes():
    raw = "СРОЧНО: **Valve** анонсировала игру! Подробности: https://dtf.ru/123 #Valve #Gaming\n\n@grifonerloot"
    assert clean_ai_text(raw) == "Valve анонсировала игру! Подробности:"
    assert clean_ai_text("ВАЖНО! ТОЛЬКО ЧТО: вышел патч") == "вышел патч"
    assert clean_ai_text("🔥❗ ВАЖНО: вышла игра", breaking=True) == "вышла игра"


def test_clean_ai_text_removes_source_lines_and_extra_blank_lines():
    raw = "Текст новости.\n\n\n\nИсточник: https://example.com\n\nКонец."
    assert clean_ai_text(raw) == "Текст новости.\n\nКонец."


def test_clean_ai_text_removes_share_bait_but_keeps_content():
    raw = "Вышла новая часть популярной серии. Поделись с друзьями! Подписывайтесь на канал!\n\nПодробности уже в игре."
    assert clean_ai_text(raw) == "Вышла новая часть популярной серии.\n\nПодробности уже в игре."
    # Если весь пост — только призыв, текст становится пустым (сработает fallback)
    assert clean_ai_text("Подпишись на канал и перешли друзьям!") == ""
    # Обычные слова не задеваются
    assert clean_ai_text("Разработчики выпустили подписку на сервис.") == "Разработчики выпустили подписку на сервис."


def test_clean_ai_text_breaking_removes_fire_and_exclamation_emojis():
    raw = "Вышла новая игра 🔥❗ Подробности внутри ❗"
    assert clean_ai_text(raw, breaking=True) == "Вышла новая игра Подробности внутри"
    # В обычных новостях эмодзи не трогаем
    assert "🔥" in clean_ai_text(raw)


def test_append_tag_is_idempotent():
    assert append_tag("Текст", TAG) == "Текст\n\n@grifonerloot"
    once = append_tag("Текст", TAG)
    assert append_tag(once, TAG) == once
    assert append_tag("", TAG) == TAG


def test_truncate_text_respects_limit_and_prefers_sentence():
    text = "Первое предложение. Второе предложение очень длинное и не помещается."
    result = truncate_text(text, 30)
    assert len(result) <= 30
    assert result == "Первое предложение. …" or result.startswith("Первое предложение.")


def test_fit_with_tag_fits_limit():
    text = "Очень длинный текст " * 20
    result = fit_with_tag(text, TAG, 100)
    assert len(result) <= 100
    assert result.endswith(TAG)


def test_normalize_key_and_url():
    assert normalize_key("Ёлка: Тест! 123") == "елка тест 123"
    assert normalize_url("https://DTF.ru/news/1/?from=rss#top") == "dtf.ru/news/1"
    assert normalize_url("") == ""


def test_format_number():
    assert format_number(1499) == "1 499"
    assert format_number("1499") == "1 499"
    assert format_number(1499.5) == "1 499,50"
    assert format_number("abc") == "abc"


def test_escape_html():
    assert escape_html('<a href="x">&') == "&lt;a href=\"x\"&gt;&amp;"


def test_escaped_prefix_fits_limit_and_keeps_entities_intact():
    assert escaped_prefix("Привет", 100) == "Привет"
    assert escaped_prefix("", 10) == ""
    assert escaped_prefix("abc", 0) == ""
    assert escaped_prefix("abc", 1) == "…"

    text = "a & b < c > d " * 60
    result = escaped_prefix(text, 40)
    assert len(result) <= 40
    assert result.endswith("…")
    # Никаких оборванных HTML-сущностей вроде "&am…" или "&…"
    assert "&am…" not in result
    assert "&…" not in result
    # После снятия экранирования получается осмысленный префикс исходного текста
    plain = html.unescape(result)
    assert plain.startswith("a & b < c > d")
    assert text.startswith(plain.rstrip("…").rstrip(" ,;:—-"))


def test_escaped_prefix_does_not_split_entity():
    result = escaped_prefix("<b>&", 8)
    assert len(result) <= 8
    assert result.endswith("…")
    assert not result.rstrip("…").endswith("&")
