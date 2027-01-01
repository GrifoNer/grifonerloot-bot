import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from bot import publisher as publisher_mod
from bot.config import Settings
from bot.models import DiscountItem, FreeGameItem, MemeItem, NewsItem, SteamDetails
from bot.publisher import Publisher
from bot.storage import Storage

CHANNEL = "@grifonerloot"
ADMIN = 42
MSK = ZoneInfo("Europe/Moscow")
JPEG = b"\xff\xd8\xff" + b"0" * 100


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self, members: int = 150):
        self.id = 1
        self.members = members
        self.calls: list[tuple[str, dict]] = []

    async def send_message(self, **kwargs):
        self.calls.append(("send_message", kwargs))

    async def send_photo(self, **kwargs):
        self.calls.append(("send_photo", kwargs))

    async def send_media_group(self, **kwargs):
        self.calls.append(("send_media_group", kwargs))

    async def send_poll(self, **kwargs):
        self.calls.append(("send_poll", kwargs))

    async def get_chat_member_count(self, chat_id):
        self.calls.append(("get_chat_member_count", {"chat_id": chat_id}))
        return self.members

    async def get_chat(self, chat_id):
        self.calls.append(("get_chat", {"chat_id": chat_id}))
        return SimpleNamespace(title="GrifoNer Loot")

    def calls_of(self, name: str) -> list[dict]:
        return [kwargs for call_name, kwargs in self.calls if call_name == name]


class FakeAI:
    def __init__(self, news="Текст новости для канала.", breaking="Короткая срочная новость.", **texts):
        self.news = news
        self.breaking = breaking
        self.texts = texts

    async def generate_news(self, item):
        return self.news

    async def generate_breaking(self, item):
        return self.breaking

    async def generate_discount(self, item):
        return self.texts.get("discount", "Выгодная скидка на игру.")

    async def generate_free_game(self, item):
        return self.texts.get("free", "Игру можно забрать бесплатно.")

    async def generate_meme(self, item):
        return self.texts.get("meme", "Смешной мем про игры.")


def make_settings(**overrides) -> Settings:
    data = dict(
        bot_token="123:TEST",
        channel_id=CHANNEL,
        admin_id=ADMIN,
        yandex_api_key="test-key",
        yandex_folder_id="folder",
    )
    data.update(overrides)
    return Settings(**data)


def make_publisher(tmp_path, monkeypatch, ai=None, bot=None):
    settings = make_settings()
    bot = bot or FakeBot()
    storage = Storage(tmp_path)
    pub = Publisher(bot=bot, settings=settings, http=object(), storage=storage, ai=ai or FakeAI())
    return pub, bot, storage


def patch_download(monkeypatch, result=JPEG):
    async def fake_download(http, url, *, referer="", **kwargs):
        if callable(result):
            return result(url)
        return result

    monkeypatch.setattr(publisher_mod, "download_image", fake_download)


# ------------------------------------------------------------------ news
LONG_SUMMARY = (
    "Подробное описание события из игровой индустрии: студия показала новый трейлер, "
    "раскрыла дату выхода и особенности геймплея."
)


def patch_news(monkeypatch, items, article_text="", og_image=None):
    async def fake_get_fresh_news(client, **kwargs):
        return list(items)

    async def fake_fetch_article(client, item):
        return article_text, og_image

    monkeypatch.setattr(publisher_mod.sources, "get_fresh_news", fake_get_fresh_news)
    monkeypatch.setattr(publisher_mod.sources, "fetch_article_content", fake_fetch_article)


def _news_item(**overrides) -> NewsItem:
    data = dict(
        title="Новость дня",
        summary=LONG_SUMMARY,
        link="https://dtf.ru/games/1",
        image="https://img/1.jpg",
        source="dtf",
    )
    data.update(overrides)
    return NewsItem(**data)


def test_news_photo_caption_tag_no_buttons_and_dedup(tmp_path, monkeypatch):
    item = _news_item()
    patch_news(monkeypatch, [item])
    patch_download(monkeypatch)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_news())
    assert result.status == "published"
    assert result.post_type == "news"
    photos = bot.calls_of("send_photo")
    assert len(photos) == 1
    assert photos[0]["chat_id"] == CHANNEL
    assert photos[0]["parse_mode"] == "HTML"
    assert photos[0]["caption"] == "Текст новости для канала.\n\n@grifonerloot"
    assert photos[0].get("reply_markup") is None  # у новостей нет inline-кнопок
    assert run(storage.is_published("news", item.key)) is True

    # Повторный запуск не публикует ту же новость
    result2 = run(pub.publish_news())
    assert result2.status == "skipped"
    assert len(bot.calls_of("send_photo")) == 1
    assert len(bot.calls_of("send_message")) == 0


def test_news_long_text_sent_as_photo_plus_message(tmp_path, monkeypatch):
    item = _news_item(title="Длинная новость", link="https://dtf.ru/games/2", image="https://img/2.jpg")
    patch_news(monkeypatch, [item])
    patch_download(monkeypatch)
    ai = FakeAI(news="Очень длинный текст новости. " * 80)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_news())
    assert result.status == "published"
    photos = bot.calls_of("send_photo")
    messages = bot.calls_of("send_message")
    assert len(photos) == 1 and len(messages) == 1
    assert "caption" not in photos[0]  # фото без подписи
    text = messages[0]["text"]
    assert len(text) <= 4096
    assert text.endswith("@grifonerloot")
    assert messages[0].get("reply_markup") is None
    assert messages[0]["parse_mode"] == "HTML"


def test_news_dry_run_goes_to_admin_and_does_not_write_history(tmp_path, monkeypatch):
    item = _news_item(title="Черновик", link="https://dtf.ru/games/3", image=None)
    patch_news(monkeypatch, [item])
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_news(dry_run=True))
    assert result.status == "published"
    assert len(bot.calls_of("send_photo")) == 0
    messages = bot.calls_of("send_message")
    assert len(messages) == 1
    assert messages[0]["chat_id"] == ADMIN  # dry-run — только админу в личку
    assert run(storage.is_published("news", item.key)) is False


def test_news_error_is_reported_to_admin(tmp_path, monkeypatch):
    async def failing_get_fresh_news(client, **kwargs):
        raise RuntimeError("источник упал")

    monkeypatch.setattr(publisher_mod.sources, "get_fresh_news", failing_get_fresh_news)
    pub, bot, _ = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_news())
    assert result.status == "error"
    messages = bot.calls_of("send_message")
    assert len(messages) == 1
    assert messages[0]["chat_id"] == ADMIN
    assert "Ошибка бота" in messages[0]["text"]
    assert "источник упал" in messages[0]["text"]


def test_news_ai_failure_does_not_publish_fallback_and_notifies_admin(tmp_path, monkeypatch):
    item = _news_item(title="Заголовок", link="https://dtf.ru/games/4", image=None)
    patch_news(monkeypatch, [item])
    ai = FakeAI(news=None)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_news())
    assert result.status == "skipped"
    assert len(bot.calls_of("send_photo")) == 0
    assert len(bot.calls_of("send_message")) == 1  # только уведомление админу, без поста
    assert bot.calls_of("send_message")[0]["chat_id"] == ADMIN
    assert "YandexGPT" in bot.calls_of("send_message")[0]["text"]
    assert run(storage.is_published("news", item.key)) is False


def test_news_copied_from_source_is_rejected(tmp_path, monkeypatch):
    item = _news_item(title="Valve анонсировала новую игру", link="https://dtf.ru/games/5", image=None)
    copied = (
        "Valve анонсировала новую игру. Подробное описание события из игровой индустрии: "
        "студия показала новый трейлер, раскрыла дату выхода и особенности геймплея."
    )
    patch_news(monkeypatch, [item], article_text=item.summary)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch, ai=FakeAI(news=copied))

    result = run(pub.publish_news())
    assert result.status == "skipped"
    assert len(bot.calls_of("send_photo")) == 0
    messages = bot.calls_of("send_message")
    assert len(messages) == 1
    assert messages[0]["chat_id"] == ADMIN
    assert "похож на источник" in messages[0]["text"]
    assert not run(storage.is_published("news", item.key))


def test_news_skips_too_short_source_and_picks_next_candidate(tmp_path, monkeypatch):
    short = _news_item(title="Короткая", summary="Мало", link="https://dtf.ru/games/6", image=None)
    ok = _news_item(title="Нормальная новость", link="https://dtf.ru/games/7", image=None)
    patch_news(monkeypatch, [short, ok])
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_news())
    assert result.status == "published"
    assert result.title == "Нормальная новость"
    assert run(storage.is_published("news", ok.key)) is True
    assert run(storage.is_published("news", short.key)) is False


def test_news_skips_title_similar_to_already_published(tmp_path, monkeypatch):
    old = _news_item(title="Valve анонсировала новую игру", link="https://dtf.ru/games/8", image=None)
    duplicate = _news_item(
        title="Анонс новой игры от Valve", summary=LONG_SUMMARY, link="https://stopgame.ru/newsdata/9", image=None
    )
    patch_news(monkeypatch, [duplicate])
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    run(storage.mark_published("news", old.key, old.title))

    result = run(pub.publish_news())
    assert result.status == "skipped"
    assert len(bot.calls_of("send_photo")) == 0
    assert len(bot.calls_of("send_message")) == 0


def test_scheduled_news_quiet_hours_and_interval_and_daily_limit(tmp_path, monkeypatch):
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    item = _news_item(image=None)
    patch_news(monkeypatch, [item])

    # Тихие часы
    monkeypatch.setattr(pub, "_now_local", lambda: datetime(2027, 1, 1, 2, 30, tzinfo=MSK))
    result = run(pub.publish_news(scheduled=True))
    assert result.status == "skipped"
    assert "тихие часы" in result.detail
    assert len(bot.calls_of("send_message")) == 0

    # В рабочее время публикуем
    monkeypatch.setattr(pub, "_now_local", lambda: datetime(2027, 1, 1, 10, 0, tzinfo=MSK))
    result = run(pub.publish_news(scheduled=True))
    assert result.status == "published"

    # Слишком рано для следующей
    monkeypatch.setattr(pub, "_now_local", lambda: datetime(2027, 1, 1, 10, 10, tzinfo=MSK))
    result = run(pub.publish_news(scheduled=True))
    assert result.status == "skipped"
    assert "слишком рано" in result.detail

    # Ручной запуск игнорирует тихие часы и интервал, но не дневной лимит
    second = _news_item(title="Вторая новость", link="https://dtf.ru/games/2", image=None)
    patch_news(monkeypatch, [second])
    result = run(pub.publish_news(scheduled=False))
    assert result.status == "published"


def test_scheduled_news_respects_daily_limit(tmp_path, monkeypatch):
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    settings = make_settings(news_max_per_day=1, news_min_interval_minutes=0)
    pub.settings = settings
    item = _news_item(image=None)
    patch_news(monkeypatch, [item])
    run(storage.mark_published("news", "старая", "Старая новость"))

    today_noon = datetime.now(MSK).replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(pub, "_now_local", lambda: today_noon)
    result = run(pub.publish_news(scheduled=True))
    assert result.status == "skipped"
    assert "дневной лимит" in result.detail


# ------------------------------------------------------------------ memes
def test_memes_skip_failed_image_and_post_next(tmp_path, monkeypatch):
    first = MemeItem(title="Мем 1", link="https://redd.it/a", image="https://i.redd.it/a.png")
    second = MemeItem(title="Мем 2", link="https://redd.it/b", image="https://i.redd.it/b.png")

    async def fake_get_memes(client, **kwargs):
        return [first, second]

    monkeypatch.setattr(publisher_mod.sources, "get_memes", fake_get_memes)
    patch_download(monkeypatch, result=lambda url: None if url.endswith("a.png") else JPEG)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_memes())
    assert result.status == "published"
    assert result.title == "Мем 2"
    photos = bot.calls_of("send_photo")
    assert len(photos) == 1
    assert photos[0]["caption"] == "Смешной мем про игры.\n\n@grifonerloot"
    assert run(storage.is_published("memes", second.key)) is True
    assert run(storage.is_published("memes", first.key)) is False


# ------------------------------------------------------------------ discounts
def _discount(app_id: str = "10", title: str = "Game One") -> DiscountItem:
    return DiscountItem(
        app_id=app_id,
        title=title,
        sale_price="1 499",
        normal_price="2 999",
        discount_percent=50,
        steam_link=f"https://store.steampowered.com/app/{app_id}/",
        image=f"https://cdn/header_{app_id}.jpg",
    )


def _details(**overrides) -> SteamDetails:
    data = dict(
        meta=88,
        genres="Экшены, Ролевые игры",
        release="1 янв. 2025",
        developers="Студия",
        screenshots=["https://cdn/s1.jpg", "https://cdn/s2.jpg", "https://cdn/s3.jpg"],
        type="game",
        recommendations=5000,
        is_free=False,
    )
    data.update(overrides)
    return SteamDetails(**data)


def test_discount_album_card_buttons_and_history(tmp_path, monkeypatch):
    discount = _discount()
    details = _details()

    async def fake_get_discounts(client, limit=30):
        return [discount]

    async def fake_get_details(client, app_id):
        return details

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch)
    ai = FakeAI(discount="Скидка 50% на игру Game One за 1 499 ₽!")
    pub, bot, storage = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_discounts())
    assert result.status == "published"
    assert result.post_type == "discounts"

    groups = bot.calls_of("send_media_group")
    assert len(groups) == 1
    assert groups[0]["chat_id"] == CHANNEL
    media = groups[0]["media"]
    assert len(media) == 3  # шапка Steam + 2 скриншота (третий скриншот не берём)
    assert media[0].caption == "Скидка 50% на игру Game One за 1 499 ₽!"
    assert len(media[0].caption) <= 1024

    follow = bot.calls_of("send_message")
    assert len(follow) == 1
    text = follow[0]["text"]
    assert follow[0]["chat_id"] == CHANNEL
    assert "<b>📊 Карточка игры:</b>" in text
    assert "Metacritic: 88/100" in text
    assert "Жанр: Экшены, Ролевые игры" in text
    assert "Релиз: 1 янв. 2025" in text
    assert "Разработчик: Студия" in text
    assert text.endswith("@grifonerloot")
    assert "Купить в Steam" in text

    keyboard = follow[0]["reply_markup"]
    rows = keyboard.inline_keyboard
    assert rows[0][0].url == discount.steam_link
    assert rows[1][0].url == "https://t.me/grifonerloot"

    assert run(storage.discounts_snapshot()).keys() == {"10"}

    # Ту же скидку второй раз не публикуем
    result2 = run(pub.publish_discounts())
    assert result2.status == "skipped"
    assert len(bot.calls_of("send_media_group")) == 1


def test_discount_filters_bad_games_and_tries_next(tmp_path, monkeypatch):
    first = _discount("10", "DLC Without Game")
    second = _discount("20", "Good Game")

    async def fake_get_discounts(client, limit=30):
        return [first, second]

    async def fake_get_details(client, app_id):
        if app_id == "10":
            return _details(type="dlc")
        return _details(meta=None, recommendations=5000)

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_discounts())
    assert result.status == "published"
    assert result.title == "Good Game"
    follow = bot.calls_of("send_message")[0]
    assert "Metacritic: Нет данных" in follow["text"]
    snap = run(storage.discounts_snapshot())
    assert "20" in snap and "10" not in snap


def test_discount_skips_unknown_game_without_rating_and_reviews(tmp_path, monkeypatch):
    discount = _discount("30", "Shovelware")

    async def fake_get_discounts(client, limit=30):
        return [discount]

    async def fake_get_details(client, app_id):
        return _details(meta=None, recommendations=10)

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch)
    pub, bot, _ = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_discounts())
    assert result.status == "skipped"
    assert bot.calls == []


def test_discount_skips_warhammer_small_games_and_tiny_discounts(tmp_path, monkeypatch):
    warhammer = _discount("60", "Warhammer 40,000: Space Marine 2")
    small = _discount("61", "Tiny Indie Game")
    tiny_discount = _discount("62", "The Witcher 3")
    tiny_discount.discount_percent = 10
    good = _discount("63", "Zelda")

    async def fake_get_discounts(client, limit=30):
        return [warhammer, small, tiny_discount, good]

    async def fake_get_details(client, app_id):
        if app_id == "61":
            return _details(meta=None, recommendations=20)
        return _details(meta=94, recommendations=50000)

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_discounts())
    assert result.status == "published"
    assert result.title == "Zelda"
    assert set(run(storage.discounts_snapshot())) == {"63"}


def test_discount_skips_when_fewer_than_two_images(tmp_path, monkeypatch):
    discount = _discount("40", "No Screenshots")

    async def fake_get_discounts(client, limit=30):
        return [discount]

    async def fake_get_details(client, app_id):
        return _details(screenshots=[])

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch, result=lambda url: JPEG if "header" in url else None)
    pub, bot, _ = make_publisher(tmp_path, monkeypatch)

    result = run(pub.publish_discounts())
    assert result.status == "skipped"
    assert bot.calls == []


def test_discount_caption_is_escaped_and_limited(tmp_path, monkeypatch):
    discount = _discount("50", "Game & <Co>")

    async def fake_get_discounts(client, limit=30):
        return [discount]

    async def fake_get_details(client, app_id):
        return _details()

    monkeypatch.setattr(publisher_mod.sources, "get_discounts", fake_get_discounts)
    monkeypatch.setattr(publisher_mod.sources, "get_steam_details", fake_get_details)
    patch_download(monkeypatch)
    ai = FakeAI(discount="Скидка <супер> & " * 200)
    pub, bot, _ = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_discounts())
    assert result.status == "published"
    caption = bot.calls_of("send_media_group")[0]["media"][0].caption
    assert len(caption) <= 1024
    assert "<супер>" not in caption
    assert "&lt;супер&gt;" in caption
    assert "&amp;" in caption


# ------------------------------------------------------------------ free games
def _free_game() -> FreeGameItem:
    return FreeGameItem(
        title="PAYDAY 3",
        description="Кооперативный шутер",
        game_url="https://store.epicgames.com/ru/p/payday-3",
        image="https://cdn/epic.jpg",
        genres="Action, Shooter",
        developer="Starbreeze Studios",
        days_left=7,
    )


def test_free_game_post_contains_details_tag_button_and_dedup(tmp_path, monkeypatch):
    game = _free_game()

    async def fake_get_epic(client):
        return [game]

    monkeypatch.setattr(publisher_mod.sources, "get_epic_free_games", fake_get_epic)
    patch_download(monkeypatch)
    ai = FakeAI(free="Игру можно забрать бесплатно до конца недели.")
    pub, bot, storage = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_free_games())
    assert result.status == "published"
    photos = bot.calls_of("send_photo")
    assert len(photos) == 1
    caption = photos[0]["caption"]
    assert caption.startswith("🎁 <b>БЕСПЛАТНО В EPIC GAMES!</b>")
    assert "PAYDAY 3" in caption
    assert "Игру можно забрать бесплатно до конца недели." in caption
    assert "🎭 Жанр: Action, Shooter" in caption
    assert "🛠 Разработчик: Starbreeze Studios" in caption
    assert "⏰ Осталось: 7 дн." in caption
    assert caption.endswith("@grifonerloot")
    keyboard = photos[0]["reply_markup"]
    assert keyboard.inline_keyboard[0][0].url == game.game_url
    assert run(storage.is_free_game_published(game.key)) is True

    # Повторно не публикуем
    result2 = run(pub.publish_free_games())
    assert result2.status == "skipped"
    assert len(bot.calls_of("send_photo")) == 1


def test_free_game_long_ai_text_is_shrunk_to_caption_limit(tmp_path, monkeypatch):
    game = _free_game()

    async def fake_get_epic(client):
        return [game]

    monkeypatch.setattr(publisher_mod.sources, "get_epic_free_games", fake_get_epic)
    patch_download(monkeypatch)
    ai = FakeAI(free="Очень длинная история про игру. " * 120)
    pub, bot, _ = make_publisher(tmp_path, monkeypatch, ai=ai)

    result = run(pub.publish_free_games())
    assert result.status == "published"
    photos = bot.calls_of("send_photo")
    messages = bot.calls_of("send_message")
    assert len(photos) == 1 and len(messages) == 0  # остаёмся в одном сообщении с фото
    caption = photos[0]["caption"]
    assert len(caption) <= 1024
    assert caption.endswith("@grifonerloot")
    assert "⏰ Осталось: 7 дн." in caption


# ------------------------------------------------------------------ breaking
def test_breaking_cross_dedup_with_news(tmp_path, monkeypatch):
    already = NewsItem(title="Анонс игры Valve", summary="...", link="https://dtf.ru/games/10", image=None)
    fresh = NewsItem(title="Релиз патча для игры", summary="...", link="https://dtf.ru/games/11", image=None)

    async def fake_breaking(client, limit=8):
        return [already, fresh]

    monkeypatch.setattr(publisher_mod.sources, "get_breaking_candidates", fake_breaking)
    patch_download(monkeypatch)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    run(storage.mark_published("news", already.key, already.title))

    result = run(pub.check_breaking())
    assert result.status == "published"
    assert result.title == "Релиз патча для игры"
    messages = bot.calls_of("send_message")
    assert len(messages) == 1
    assert messages[0]["chat_id"] == CHANNEL
    assert messages[0]["text"] == "Короткая срочная новость.\n\n@grifonerloot"
    assert messages[0].get("reply_markup") is None
    assert run(storage.is_published("breaking", already.key)) is False
    assert run(storage.is_published("breaking", fresh.key)) is True


# ------------------------------------------------------------------ poll
def test_weekly_poll_is_anonymous_and_saved(tmp_path, monkeypatch):
    poll = {"question": "Вопрос?", "options": ["A", "B", "C"]}
    monkeypatch.setattr(publisher_mod, "pick_poll", lambda recent: poll)
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)

    result = run(pub.send_weekly_poll())
    assert result.status == "published"
    polls = bot.calls_of("send_poll")
    assert len(polls) == 1
    assert polls[0]["chat_id"] == CHANNEL
    assert polls[0]["question"] == "Вопрос?"
    assert polls[0]["options"] == ["A", "B", "C"]
    assert polls[0]["is_anonymous"] is True
    assert polls[0]["type"] == "regular"
    assert run(storage.recent_polls()) == ["Вопрос?"]

    # В dry-run опрос уходит админу и не записывается в историю
    result2 = run(pub.send_weekly_poll(dry_run=True))
    assert result2.status == "published"
    assert bot.calls_of("send_poll")[1]["chat_id"] == ADMIN
    assert run(storage.recent_polls()) == ["Вопрос?"]


# ------------------------------------------------------------------ report
def test_weekly_report_goes_only_to_admin_and_tracks_growth(tmp_path, monkeypatch):
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    run(storage.mark_published("news", "n1", "Новость"))
    run(storage.mark_published("breaking", "b1", "Срочно"))
    run(storage.mark_published("breaking", "b2", "Срочно 2"))
    run(storage.mark_discount("10", "Game"))

    result = run(pub.send_weekly_report())
    assert result.status == "published"
    messages = bot.calls_of("send_message")
    assert len(messages) == 1
    assert messages[0]["chat_id"] == ADMIN  # отчёт никогда не уходит в канал
    first = messages[0]["text"]
    assert "Подписчики:</b> 150" in first
    assert "нет данных" in first
    assert "Свежие новости: 1" in first
    assert "Срочные новости: 2" in first
    assert "Скидки: 1" in first
    assert "GrifoNer Loot" in first
    assert run(storage.stats_history())[-1]["subscribers"] == 150

    bot.members = 162
    result2 = run(pub.send_weekly_report())
    assert result2.status == "published"
    second = bot.calls_of("send_message")[1]["text"]
    assert "Прирост за неделю:</b> +12" in second
    assert "+8.0%" in second
    assert "Было неделю назад:</b> 150" in second
    assert [m["chat_id"] for m in bot.calls_of("send_message")] == [ADMIN, ADMIN]


def test_stats_dry_run_does_not_change_growth_history(tmp_path, monkeypatch):
    pub, bot, storage = make_publisher(tmp_path, monkeypatch)
    run(storage.add_stats(100))
    result = run(pub.send_weekly_report(dry_run=True))
    assert result.status == "published"
    assert len(run(storage.stats_history())) == 1
    assert "Прирост за неделю:</b> +50" in bot.calls_of("send_message")[0]["text"]


def test_unknown_poll_fallback_still_returns_poll(tmp_path, monkeypatch):
    # pick_poll при пустой истории опросов возвращает один из вопросов библиотеки
    from bot import polls

    poll = polls.pick_poll([])
    assert poll in polls.WEEKLY_POLLS
