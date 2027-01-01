from datetime import datetime, timezone

from bot import sources

DTF_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
<channel>
  <item>
    <title>Киношная новость не для канала</title>
    <link>https://dtf.ru/cinema/999?from=rss</link>
    <description>Трейлер фильма</description>
  </item>
  <item>
    <title>Новость первая</title>
    <link>https://dtf.ru/games/1?from=rss</link>
    <description><![CDATA[<p>Текст новости &amp; подробности.</p><img src="https://leonardo.osnova.io/abc/-/resize/1300/">]]></description>
    <enclosure url="https://leonardo.osnova.io/encl.jpg" type="image/jpeg" length="1000"/>
  </item>
  <item>
    <title>Новость вторая</title>
    <link>https://dtf.ru/games/2</link>
    <description>Просто текст без картинки</description>
  </item>
  <item>
    <title>Видео новость</title>
    <link>https://dtf.ru/games/3</link>
    <description>Видео</description>
    <enclosure url="https://leonardo.osnova.io/video/-/format/mp4/" type="image/jpeg" length="1000"/>
  </item>
</channel>
</rss>
"""


def test_parse_dtf_feed_skips_non_gaming_sections():
    items = sources.parse_dtf_feed(DTF_RSS)
    assert len(items) == 3
    assert all("cinema" not in item.link for item in items)
    assert len(sources.parse_dtf_feed(DTF_RSS, limit=2)) == 2
    first = items[0]
    assert first.title == "Новость первая"
    assert first.summary == "Текст новости & подробности."
    assert first.image == "https://leonardo.osnova.io/encl.jpg"
    assert first.key == "новость первая"
    assert first.source == "dtf"

    second = items[1]
    assert second.image is None
    assert second.summary == "Просто текст без картинки"

    # mp4-ссылки не считаем картинкой
    assert items[2].image is None


def test_select_breaking_candidates():
    items = sources.parse_dtf_feed(DTF_RSS)
    items[0].title = "Анонс новой игры Valve"
    items[1].title = "Рецепт яблочного пирога"
    breaking = sources.select_breaking_candidates(items)
    assert [item.title for item in breaking] == ["Анонс новой игры Valve"]


def test_parse_steam_specials():
    payload = {
        "specials": {
            "items": [
                {"id": 10, "name": "Game One", "final_price": 149900, "original_price": 299900, "discount_percent": 50},
                {"id": 11, "name": "Free Game", "final_price": 0, "original_price": 0, "discount_percent": 0},
                {"id": 12, "name": "No Discount", "final_price": 50000, "original_price": 50000, "discount_percent": 0},
            ]
        }
    }
    discounts = sources.parse_steam_specials(payload)
    assert len(discounts) == 1
    item = discounts[0]
    assert item.app_id == "10"
    assert item.title == "Game One"
    assert item.sale_price == "1 499"
    assert item.normal_price == "2 999"
    assert item.discount_percent == 50
    assert item.steam_link == "https://store.steampowered.com/app/10/"
    assert item.image.endswith("/steam/apps/10/header.jpg")


def test_parse_steam_appdetails_and_missing():
    payload = {
        "10": {
            "success": True,
            "data": {
                "type": "game",
                "is_free": False,
                "metacritic": {"score": 88},
                "genres": [{"description": "Экшены"}, {"description": "Ролевые игры"}],
                "release_date": {"date": "1 янв. 2025"},
                "developers": ["Студия"],
                "screenshots": [{"path_full": "https://img/1.jpg"}, {"path_full": "https://img/2.jpg"}],
                "recommendations": {"total": 1234},
                "short_description": "Кратко",
            },
        }
    }
    details = sources.parse_steam_appdetails(payload, "10")
    assert details is not None
    assert details.meta == 88
    assert details.genres == "Экшены, Ролевые игры"
    assert details.release == "1 янв. 2025"
    assert details.developers == "Студия"
    assert details.screenshots == ["https://img/1.jpg", "https://img/2.jpg"]
    assert details.type == "game"
    assert details.recommendations == 1234
    assert details.is_free is False
    assert sources.parse_steam_appdetails({"10": {"success": False}}, "10") is None
    assert sources.parse_steam_appdetails({}, "10") is None


def test_parse_epic_free_games():
    payload = {
        "data": {
            "Catalog": {
                "searchStore": {
                    "elements": [
                        {
                            "title": "PAYDAY 3",
                            "description": "Кооперативный шутер",
                            "productSlug": "payday-3",
                            "seller": {"name": "Test Studio"},
                            "keyImages": [
                                {"type": "OfferImageTall", "url": "https://cdn/tall.jpg"},
                                {"type": "DieselStoreFrontWide", "url": "https://cdn/wide.jpg"},
                            ],
                            "categories": [{"path": "games/action"}, {"path": "games/shooter"}, {"path": "freegames"}],
                            "promotions": {
                                "promotionalOffers": [
                                    {
                                        "promotionalOffers": [
                                            {
                                                "startDate": "2026-12-31T16:00:00.000Z",
                                                "endDate": "2027-01-07T16:00:00.000Z",
                                                "discountSetting": {"discountPercentage": 0},
                                            }
                                        ]
                                    }
                                ]
                            },
                        },
                        {
                            "title": "Истёкшая игра",
                            "productSlug": "expired",
                            "promotions": {
                                "promotionalOffers": [
                                    {
                                        "promotionalOffers": [
                                            {
                                                "startDate": "2026-12-20T16:00:00.000Z",
                                                "endDate": "2026-12-27T16:00:00.000Z",
                                                "discountSetting": {"discountPercentage": 0},
                                            }
                                        ]
                                    }
                                ]
                            },
                        },
                        {
                            "title": "Просто скидка",
                            "productSlug": "sale",
                            "promotions": {
                                "promotionalOffers": [
                                    {
                                        "promotionalOffers": [
                                            {
                                                "startDate": "2026-12-20T16:00:00.000Z",
                                                "endDate": "2027-02-27T16:00:00.000Z",
                                                "discountSetting": {"discountPercentage": 50},
                                            }
                                        ]
                                    }
                                ]
                            },
                        },
                    ]
                }
            }
        }
    }
    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    games = sources.parse_epic_free_games(payload, now=now)
    assert len(games) == 1
    game = games[0]
    assert game.title == "PAYDAY 3"
    assert game.game_url == "https://store.epicgames.com/ru/p/payday-3"
    assert game.image == "https://cdn/wide.jpg"
    assert game.genres == "Action, Shooter"
    assert game.developer == "Test Studio"
    assert game.days_left == 7
    assert game.key == "payday 3"


def test_epic_uses_offer_mapping_slug_when_product_slug_missing():
    payload = {
        "data": {
            "Catalog": {
                "searchStore": {
                    "elements": [
                        {
                            "title": "Игра",
                            "description": "Описание",
                            "offerMappings": [{"pageSlug": "cool-game/home"}],
                            "promotions": {
                                "promotionalOffers": [
                                    {
                                        "promotionalOffers": [
                                            {
                                                "startDate": "2026-12-01T00:00:00Z",
                                                "endDate": "2027-01-10T00:00:00Z",
                                                "discountSetting": {"discountPercentage": 0},
                                            }
                                        ]
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        }
    }
    games = sources.parse_epic_free_games(payload, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert len(games) == 1
    assert games[0].game_url == "https://store.epicgames.com/ru/p/cool-game"


REDDIT_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>New RPG announced by studio</title>
    <link href="https://example.com/news"/>
    <content type="html">&lt;p&gt;Подробности новости&lt;/p&gt;&lt;img src="https://example.com/img.jpg"/&gt;</content>
  </entry>
  <entry>
    <title>What do you think about this game?</title>
    <link href="https://www.reddit.com/r/Games/comments/abc1/title/"/>
    <content type="html">Текст</content>
  </entry>
  <entry>
    <title>Discussion: best games of the year</title>
    <link href="https://www.reddit.com/r/Games/comments/abc2/title/"/>
    <content type="html">Текст</content>
  </entry>
  <entry>
    <title>My thoughts on the remake</title>
    <link href="https://www.reddit.com/r/Games/comments/abc3/title/"/>
    <content type="html">&lt;p&gt;Длинный текст поста про ремейк&lt;/p&gt;</content>
  </entry>
</feed>
"""


def test_parse_reddit_feed_filters_and_order():
    items = sources.parse_reddit_feed(REDDIT_RSS, limit=5)
    assert len(items) == 2
    assert items[0].title == "New RPG announced by studio"
    assert items[0].image == "https://example.com/img.jpg"
    assert items[0].summary == "Подробности новости"
    assert items[0].link == "https://example.com/news"
    # self-пост идёт после внешней новости
    assert items[1].title == "My thoughts on the remake"
    assert items[1].source == "reddit"
    assert all("What do you think" not in item.title for item in items)
    assert all("Discussion" not in item.title for item in items)


GENERIC_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
<channel>
  <item>
    <title>Studio announces new RPG</title>
    <link>https://example.com/news/rpg</link>
    <description><![CDATA[<p>Подробности новости &amp; детали.</p><img src="https://example.com/inline.jpg"/>]]></description>
    <enclosure url="https://example.com/cover.jpg" type="image/jpeg" length="1000"/>
  </item>
  <item>
    <title>Patch notes released</title>
    <link>https://example.com/news/patch</link>
    <description>Короткое описание патча. Read more</description>
    <media:content url="https://example.com/patch.png" medium="image"/>
  </item>
</channel>
</rss>
"""


def test_parse_generic_feed():
    items = sources.parse_generic_feed(GENERIC_RSS, source="pcgamer", limit=5)
    assert len(items) == 2
    first = items[0]
    assert first.title == "Studio announces new RPG"
    assert first.link == "https://example.com/news/rpg"
    assert first.image == "https://example.com/cover.jpg"
    assert first.summary == "Подробности новости & детали."
    assert first.source == "pcgamer"
    assert first.key == "studio announces new rpg"

    second = items[1]
    assert second.image == "https://example.com/patch.png"
    assert second.summary == "Короткое описание патча."
    assert len(sources.parse_generic_feed(GENERIC_RSS, source="pcgamer", limit=1)) == 1


def test_parse_telegram_page():
    block1 = """
<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message text_not_supported_wrap js-widget_message" data-post="igromania/100" data-view="x">
  <a class="tgme_widget_message_photo_wrap 1 2" href="https://t.me/igromania/100" style="width:800px;background-image:url('https://cdn4.telesco.pe/file/photo1.jpg')">
    <div class="tgme_widget_message_photo"></div>
  </a>
  <div class="tgme_widget_message_text js-message_text" dir="auto">Первая строка новости&#33;<br/><br/>Вторая строка с <a href="https://example.com">подробностями</a>.</div>
</div></div>
"""
    block_short = """
<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" data-post="igromania/101">
  <div class="tgme_widget_message_text js-message_text">Коротко</div>
</div></div>
"""
    block2 = """
<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" data-post="igromania/102">
  <div class="tgme_widget_message_text js-message_text" dir="auto">Свежая новость дня без картинки, но с достаточно длинным текстом для публикации в канале.</div>
</div></div>
"""
    html_text = "<html><body>" + block1 + block_short + block2 + "</body></html>"
    items = sources.parse_telegram_page(html_text, "igromania", limit=5)
    assert len(items) == 2
    # новые посты первыми
    assert items[0].link == "https://t.me/igromania/102"
    assert items[0].image is None
    assert items[1].link == "https://t.me/igromania/100"
    assert items[1].image == "https://cdn4.telesco.pe/file/photo1.jpg"
    assert "Первая строка новости!" in items[1].summary
    assert "\n" in items[1].summary
    assert items[1].key == "t.me/igromania/100"


def test_channel_rotation():
    assert sources.channel_for_weekday(0) == "igromania"
    assert sources.channel_for_weekday(1) == "playground_ru"
    assert sources.channel_for_weekday(2) == "igromania"
    assert sources.channel_for_weekday(3) == "playground_ru"
    assert sources.channel_for_weekday(4) == "igromania"
    assert sources.channel_for_weekday(5) == "steam_news_ru"
    assert sources.channel_for_weekday(6) == "steam_news_ru"
