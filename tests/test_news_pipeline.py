import asyncio
import json
from datetime import datetime, timezone

from bot import ai as ai_mod
from bot import sources
from bot.ai import AIClient
from bot.models import NewsItem, SteamDetails
from bot.text_utils import (
    is_too_similar,
    similarity_ratio,
    titles_similar,
    trim_to_sentences,
)

NOW = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
LONG_DESCRIPTION = (
    "Подробное описание события из игровой индустрии: разработчики показали трейлер, "
    "раскрыли дату выхода и рассказали об особенностях геймплея."
)


def run(coro):
    return asyncio.run(coro)


def _rss(items: list[tuple[str, str, str, str]]) -> str:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        f"<description><![CDATA[{desc}]]></description><pubDate>{date}</pubDate></item>"
        for title, link, desc, date in items
    )
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>{body}</channel></rss>'


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    async def get_text(self, url, **kwargs):
        self.calls.append(url)
        result = self.routes.get(url, "")
        if isinstance(result, Exception):
            raise result
        return result

    async def post_json(self, url, payload, **kwargs):
        result = self.routes["ai"].pop(0)
        return {"result": {"alternatives": [{"message": {"text": result}}]}}


def test_parse_generic_feed_reads_publication_date_and_cleans_summary():
    xml = _rss(
        [
            (
                "Свежая новость",
                "https://example.com/1",
                "<p>Текст новости.</p> Читать дальше →",
                "Fri, 01 Jan 2027 12:00:00 +0300",
            )
        ]
    )
    items = sources.parse_generic_feed(xml, source="stopgame", limit=5)
    assert len(items) == 1
    item = items[0]
    assert item.summary == "Текст новости."
    assert item.published_at == datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)


def test_get_fresh_news_filters_old_and_noise_and_dedups_clusters():
    dtf_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "dtf")
    stopgame_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "stopgame")
    igromania_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "igromania")

    routes = {
        dtf_url: _rss(
            [
                (
                    "Valve анонсировала новую игру",
                    "https://dtf.ru/games/1",
                    LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 12:00:00 +0300",
                ),
                (
                    "Итоги года 2026 в играх",
                    "https://dtf.ru/games/2",
                    "Подборка лучших игр года.",
                    "Fri, 01 Jan 2027 12:10:00 +0300",
                ),
                (
                    "Очень старая новость",
                    "https://dtf.ru/games/3",
                    LONG_DESCRIPTION,
                    "Thu, 31 Dec 2026 10:00:00 +0300",
                ),
            ]
        ),
        stopgame_url: _rss(
            [
                (
                    "Анонс новой игры от Valve — трейлер",
                    "https://stopgame.ru/newsdata/1",
                    "Другой текст про ту же игру: " + LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 12:05:00 +0300",
                )
            ]
        ),
        igromania_url: _rss(
            [
                (
                    "Sony показала геймплей кооперативного шутера",
                    "https://www.igromania.ru/news/1",
                    "Свежие подробности кооперативного шутера.",
                    "Fri, 01 Jan 2027 12:20:00 +0300",
                )
            ]
        ),
    }
    http = FakeHttp(routes)

    news = run(sources.get_fresh_news(http, max_age_hours=12, now=NOW))
    titles = [item.title for item in news]
    assert not any("Итоги года" in title for title in titles)
    assert not any("Очень старая" in title for title in titles)
    # Дубликат про анонс Valve из двух изданий склеен в одну новость
    assert sum(1 for title in titles if "Valve" in title) == 1
    assert "Sony показала геймплей кооперативного шутера" in titles
    # Оценка свежести проставлена, свежие выше старых
    assert all(item.score > 0 for item in news)
    assert news == sorted(news, key=lambda it: it.score, reverse=True)


def test_get_fresh_news_skips_failed_feed():
    dtf_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "dtf")
    good = _rss(
        [
            (
                "Valve анонсировала новую игру из DTF",
                "https://dtf.ru/games/10",
                LONG_DESCRIPTION,
                "Fri, 01 Jan 2027 12:00:00 +0300",
            )
        ]
    )
    routes = {feed.url: RuntimeError("лента упала") for feed in sources.NEWS_FEEDS}
    routes[dtf_url] = good
    news = run(sources.get_fresh_news(FakeHttp(routes), max_age_hours=12, now=NOW))
    assert [item.title for item in news] == ["Valve анонсировала новую игру из DTF"]


def test_extract_article_text_from_article_and_og_image():
    body = "Разработчики представили новый трейлер игры и раскрыли дату выхода. " * 4
    html_text = (
        '<html><head>'
        '<meta property="og:image" content="https://cdn.example.com/cover.jpg">'
        '<meta property="og:description" content="Краткое описание для соцсетей.">'
        f"</head><body><article><p>{body}</p><p>Второй абзац с подробностями.</p></article></body></html>"
    )
    text, image = sources.extract_article_text(html_text, source="stopgame")
    assert "Разработчики представили новый трейлер" in text
    assert "Второй абзац с подробностями." in text
    assert image == "https://cdn.example.com/cover.jpg"


def test_extract_article_text_handles_nested_divs_and_goha_body():
    first = "Первый абзац новости с подробностями события и датами релиза."
    second = "Второй абзац с дополнительными деталями для читателей канала."
    html_text = (
        '<html><head><meta property="og:image" content="https://images.goha.ru/cover.jpg"></head><body>'
        '<div class="editor-body entry-article__article-body">'
        '<div class="editor-body-image"><img src="https://images.goha.ru/cover.jpg"></div>'
        f'<p class="editor-body-paragraph">{first}</p>'
        f'<p class="editor-body-paragraph">{second}</p>'
        "</div></body></html>"
    )
    text, image = sources.extract_article_text(html_text, source="goha")
    assert first in text and second in text
    assert image == "https://images.goha.ru/cover.jpg"


def test_get_fresh_news_limits_dominance_of_one_source():
    dtf_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "dtf")
    goha_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "goha")
    titles = [
        "Skyrim получила обновление с новыми локациями",
        "Valve показала статистику продаж Steam Deck",
        "Sony снизила цену PlayStation 5",
        "Nintendo анонсировала Direct",
        "CD Projekt рассказала о Ведьмаке",
        "Microsoft добавила игры в Game Pass",
    ]
    goha_items = [
        (
            title,
            f"https://www.goha.ru/news-{index}",
            LONG_DESCRIPTION,
            f"Fri, 01 Jan 2027 12:0{index}:00 +0300",
        )
        for index, title in enumerate(titles)
    ]
    routes = {
        goha_url: _rss(goha_items),
        dtf_url: _rss(
            [
                (
                    "Valve анонсировала новую игру",
                    "https://dtf.ru/games/1",
                    LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 11:00:00 +0300",
                )
            ]
        ),
    }
    news = run(sources.get_fresh_news(FakeHttp(routes), max_age_hours=12, limit=10, now=NOW))
    assert sum(1 for item in news if item.source == "goha") == 4
    assert any(item.source == "dtf" for item in news)


def test_extract_article_text_uses_jsonld_article_body():
    article_body = "Полный текст статьи из разметки JSON-LD. " * 6
    html_text = (
        '<html><head><script type="application/ld+json">'
        '{"@type": "NewsArticle", "articleBody": "' + article_body + '"}'
        "</script></head><body></body></html>"
    )
    text, image = sources.extract_article_text(html_text, source="3dnews")
    assert "Полный текст статьи из разметки JSON-LD." in text
    assert image is None


def test_extract_article_text_falls_back_to_og_description():
    html_text = (
        '<html><head>'
        '<meta property="og:description" content="Описание статьи, которого хватит для пересказа новости.">'
        "</head><body></body></html>"
    )
    text, image = sources.extract_article_text(html_text, source="unknown")
    assert text == "Описание статьи, которого хватит для пересказа новости."
    assert image is None


def test_title_similarity_and_copy_similarity_helpers():
    assert titles_similar("Valve анонсировала новую игру", "Анонс новой игры от Valve")
    assert titles_similar(
        "Skyblivion выйдет 20 марта",
        "Skyblivion выйдет 20 марта — смотрим новый видеодневник",
    )
    assert not titles_similar("Valve анонсировала новую игру", "CD Projekt показала новый трейлер Ведьмака")
    assert similarity_ratio("текст", "текст") == 0.0
    source = "Valve анонсировала новую игру. Подробное описание события из игровой индустрии: " + LONG_DESCRIPTION
    assert is_too_similar(source, source)
    assert not is_too_similar(
        "Компания Valve готовит сюрприз: анонс состоялся, но детали пока держатся в секрете.",
        source,
    )


AI_SETTINGS = type("S", (), {
    "yandex_model_uri": "gpt://folder/yandexgpt-lite",
    "yandex_temperature": 0.7,
    "yandex_max_tokens": 800,
    "yandex_api_key": "key",
})()


def test_ai_client_retries_when_news_text_too_close_to_source():
    source_material = "Valve анонсировала новую игру. " + LONG_DESCRIPTION
    copied = source_material
    facts = (
        "- Valve представила новую игру.\n"
        "- В ролике показали дату выхода и особенности геймплея.\n"
        "- Другие подробности обещают раскрыть позже."
    )
    original = (
        "Компания Valve удивила фанатов: разработчики показали ролик, "
        "назвали сроки и объяснили, чего ждать от проекта. Подробности обещают позже."
    )
    item = NewsItem(title="Valve анонсировала новую игру", summary=source_material, link="https://example.com")
    http = FakeHttp({"ai": [copied, facts, original]})
    client = AIClient(http, AI_SETTINGS)
    text = run(client.generate_news(item))
    assert text == original
    assert len(http.routes["ai"]) == 0


def test_ai_client_refuses_news_when_all_attempts_are_copies():
    source_material = "Valve анонсировала новую игру. " + LONG_DESCRIPTION
    facts = (
        "- Valve представила новую игру.\n"
        "- В ролике показали дату выхода и особенности геймплея.\n"
        "- Другие подробности обещают раскрыть позже."
    )
    item = NewsItem(title="Valve анонсировала новую игру", summary=source_material, link="https://example.com")
    http = FakeHttp({"ai": [source_material, facts, source_material, source_material]})
    client = AIClient(http, AI_SETTINGS)
    assert run(client.generate_news(item)) is None
    assert len(http.routes["ai"]) == 0


def test_ai_client_uses_facts_without_passing_source_to_final_prompt():
    source_material = "Valve анонсировала новую игру. " + LONG_DESCRIPTION
    facts = (
        "- Valve представила новую игру.\n"
        "- В ролике показали дату выхода и особенности геймплея.\n"
        "- Другие подробности обещают раскрыть позже."
    )
    original = (
        "Компания Valve удивила фанатов: разработчики показали ролик, "
        "назвали сроки и объяснили, чего ждать от проекта. Подробности обещают позже."
    )

    class RecordingHttp(FakeHttp):
        def __init__(self, routes):
            super().__init__(routes)
            self.payloads = []

        async def post_json(self, url, payload, **kwargs):
            self.payloads.append(payload)
            return await super().post_json(url, payload, **kwargs)

    item = NewsItem(title="Valve анонсировала новую игру", summary=source_material, link="https://example.com")
    http = RecordingHttp({"ai": [source_material, facts, original]})
    client = AIClient(http, AI_SETTINGS)
    assert run(client.generate_news(item)) == original
    # В финальном запросе есть факты, но нет исходного текста статьи
    final_user_prompt = http.payloads[-1]["messages"][1]["text"]
    assert "Valve представила новую игру" in final_user_prompt
    assert LONG_DESCRIPTION not in final_user_prompt
    # На попытке по фактам температура повышена
    assert http.payloads[-1]["completionOptions"]["temperature"] > AI_SETTINGS.yandex_temperature


def test_news_facts_prompts_are_safe_and_use_facts_only():
    from bot import prompts

    item = NewsItem(title="Заголовок", summary="Описание", link="https://example.com", full_text="Полный текст статьи.")
    facts_system, facts_user = prompts.build_news_facts_prompt(item)
    assert "3–5 пунктов" in facts_system
    assert "не копируй" in facts_system.lower()
    assert "Полный текст статьи." in facts_user

    post_system, post_user = prompts.build_news_from_facts_prompt(
        "Заголовок", "- Факт первый\n- Факт второй"
    )
    assert "только факты" in post_system.lower() or "только факты из списка" in post_system.lower()
    assert "45–70" in post_system
    assert "2–3 коротких абзаца" in post_system
    assert "Не добавляй @grifonerloot" in post_system
    assert "Полный текст статьи." not in post_user
    assert "- Факт первый" in post_user
    strict_system, _ = prompts.build_news_from_facts_prompt("Заголовок", "- Факт", strict_rewrite=True)
    assert "слишком похож" in strict_system


def _news(title: str, summary: str = "Подробности события из мира игр.") -> NewsItem:
    return NewsItem(title=title, summary=summary, link="https://example.com/news")


def test_is_interesting_news_keeps_major_topics_and_filters_unknown_and_niche():
    assert sources.is_interesting_news(_news("Valve анонсировала новую игру"))
    assert sources.is_interesting_news(_news("Sony снизила цену PlayStation 5"))
    assert sources.is_interesting_news(_news("CD Projekt показала новый трейлер Ведьмака"))
    assert not sources.is_interesting_news(_news("Студия X выпустила маленькую инди-игру"))
    assert not sources.is_interesting_news(_news("Warhammer 40,000: Space Marine 2 получила патч"))
    assert not sources.is_interesting_news(_news("Skyrim получил мод с новыми локациями"))
    assert not sources.is_interesting_news(
        _news("Почему раньше до этого не додумались? Рендер для Blender ускоряет трассировку")
    )
    # Платформа в описании обычного релиза не делает новость широко интересной
    assert not sources.is_interesting_news(
        _news("Неизвестная инди-игра вышла в Steam", "Небольшая студия выпустила проект в Steam.")
    )
    assert sources.is_interesting_news(_news("Steam изменил региональные цены в России"))


def test_get_fresh_news_skips_unknown_games_and_warhammer():
    dtf_url = next(feed.url for feed in sources.NEWS_FEEDS if feed.name == "dtf")
    routes = {
        dtf_url: _rss(
            [
                (
                    "Valve анонсировала новую игру",
                    "https://dtf.ru/games/1",
                    LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 12:00:00 +0300",
                ),
                (
                    "Неизвестная студия выпустила маленькую игру",
                    "https://dtf.ru/games/2",
                    LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 12:05:00 +0300",
                ),
                (
                    "Warhammer 40,000: новая игра по вселенной",
                    "https://dtf.ru/games/3",
                    LONG_DESCRIPTION,
                    "Fri, 01 Jan 2027 12:10:00 +0300",
                ),
            ]
        )
    }
    news = run(sources.get_fresh_news(FakeHttp(routes), max_age_hours=12, now=NOW))
    assert [item.title for item in news] == ["Valve анонсировала новую игру"]


def test_parse_steam_search_specials_extracts_discounts():
    row = (
        '<a data-ds-appid="1245620" class="search_result_row ds_collapse_flag" '
        'href="https://store.steampowered.com/app/1245620/ELDEN_RING/">'
        '<span class="title">ELDEN RING</span>'
        '<div class="discount_original_price">3 999 руб.</div>'
        '<div class="discount_final_price">2 599 руб.</div>'
        '<div class="discount_pct" data-discount="35">-35%</div></a>'
    )
    no_discount = (
        '<a data-ds-appid="10" class="search_result_row" href="https://store.steampowered.com/app/10/">'
        '<span class="title">Без скидки</span></a>'
    )
    raw = json.dumps({"results_html": row + no_discount})
    discounts = sources.parse_steam_search_specials(raw)
    assert len(discounts) == 1
    item = discounts[0]
    assert item.app_id == "1245620"
    assert item.title == "ELDEN RING"
    assert item.discount_percent == 35
    assert item.normal_price == "3 999"
    assert item.sale_price == "2 599"
    assert item.steam_link.endswith("/app/1245620/")


def test_is_popular_discount_filters_unknown_games_and_warhammer():
    def details(**overrides):
        data = dict(meta=88, genres="Экшены", release="2025", developers="Студия", recommendations=5000)
        data.update(overrides)
        return SteamDetails(**data)

    assert sources.is_popular_discount("ELDEN RING", details(meta=94))
    assert not sources.is_popular_discount(
        "Warhammer 40,000: Space Marine 2", details(meta=82, recommendations=50000)
    )
    assert not sources.is_popular_discount("Tiny Unknown Game", details(meta=None, recommendations=50))
    assert not sources.is_popular_discount("Tiny Unknown Game", details(meta=80, recommendations=300))
    assert not sources.is_popular_discount("Tiny Unknown Game", details(meta=60, recommendations=5000))
    assert sources.is_popular_discount("Tiny Unknown Game", details(meta=None, recommendations=5000))


def test_trim_to_sentences_keeps_complete_sentences():
    text = "Первое предложение про игру. " * 20
    trimmed = trim_to_sentences(text, 60)
    assert len(trimmed) <= 60
    assert trimmed.endswith(".")
    assert not trimmed.endswith("…")


def test_ai_client_limits_news_post_length():
    source_material = "Valve анонсировала новую игру. " + LONG_DESCRIPTION
    long_text = "Компания Valve готовит сюрприз для фанатов и раскрывает детали. " * 30
    item = NewsItem(title="Valve анонсировала новую игру", summary=source_material, link="https://example.com")
    http = FakeHttp({"ai": [long_text]})
    text = run(AIClient(http, AI_SETTINGS).generate_news(item))
    assert text
    assert len(text) <= ai_mod.NEWS_MAX_CHARS
    assert text.endswith(".")
