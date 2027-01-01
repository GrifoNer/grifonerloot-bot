"""Парсеры источников: DTF, Steam, Epic Games, Reddit, Telegram-каналы, мемы."""

from __future__ import annotations

import asyncio
import calendar
import html as html_lib
import json
import logging
import math
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import feedparser

from .http import HttpClient, HttpError
from .models import DiscountItem, FreeGameItem, MemeItem, NewsItem, SteamDetails
from .text_utils import (
    clean_html,
    format_number,
    normalize_key,
    normalize_url,
    title_tokens,
    titles_similar,
    truncate_text,
)

logger = logging.getLogger(__name__)

DTF_RSS_URL = "https://dtf.ru/rss"
# DTF публикует в общем RSS не только игры (кино, музыка и т.д.) — берём только игровой раздел
DTF_GAMING_SECTIONS = {"games"}


@dataclass(frozen=True, slots=True)
class NewsFeed:
    name: str
    url: str
    weight: float


# Свежие русскоязычные игровые новости. Каждый опрос собирает все ленты параллельно.
NEWS_FEEDS: tuple[NewsFeed, ...] = (
    NewsFeed("dtf", "https://dtf.ru/rss", 1.0),
    NewsFeed("stopgame", "https://stopgame.ru/rss/rss_news.xml", 1.0),
    NewsFeed("igromania", "https://www.igromania.ru/rss/news.xml", 0.95),
    NewsFeed("3dnews", "https://3dnews.ru/games/rss", 0.9),
    NewsFeed("goha", "https://www.goha.ru/rss/news", 0.85),
    NewsFeed("app2top", "https://app2top.ru/feed/", 0.55),
)
FEED_WEIGHTS = {feed.name: feed.weight for feed in NEWS_FEEDS}

# Что не считаем актуальной новостью для канала (поздравления, итоги, подборки, интервью).
LOW_VALUE_NEWS_RE = re.compile(
    r"(?:"
    r"с\s+новым\s+годом|с\s+наступающим|поздравля(?:ет|ют|ем)|новогодн\w*\s+открытк"
    r"|подводя\s+итоги|подв[её]л[аи]?\s+итоги|итоги\s+года|итоги\s+20\d\d"
    r"|лучших\s+игр|лучшие\s+игры|игра\s+года|топ[-\s]?\d|подборк[аи]"
    r"|рейтинг\s+лучших|выбор\s+читателей|самые\s+популярные|фаворит\w*\s+читателей"
    r"|\bколонка\b|\bмнение\b|\bинтервью\b|\bопрос\b"
    r")",
    re.IGNORECASE,
)

# Ключевые слова, из-за которых новость интереснее для широкой аудитории.
IMPORTANT_NEWS_RE = re.compile(
    r"(?:анонс|релиз|вышел|вышла|выйдет|дата\s+выхода|трейлер|патч|обновлен|"
    r"бесплатн|раздач|скидк|распродаж|утечк|слив|отмен|перенос|закрыл|запрет|"
    r"взлом|эксклюзив|гта|gta|valve|rockstar|playstation|xbox|nintendo|steam|epic)",
    re.IGNORECASE,
)

ARTICLE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Ключевые слова для «срочных» новостей DTF
HOT_KEYWORDS = [
    "gta",
    "анонс",
    "релиз",
    "запретили",
    "взлом",
    "закрыли",
    "valve",
    "playstation",
    "xbox",
    "nintendo",
    "эксклюзив",
    "отменили",
    "перенесли",
    "скандал",
    "утечка",
    "слив",
    "бесплатно",
    "раздача",
    "конец поддержки",
    "вышла",
    "вышел",
    "обновление",
    "патч",
    "скидка",
    "распродажа",
]

REDDIT_FEEDS = [
    "https://www.reddit.com/r/Games/.rss",
    "https://old.reddit.com/r/Games/.rss",
    "https://www.reddit.com/r/Games/new/.rss",
    "https://old.reddit.com/r/Games/hot/.rss",
]

# Если Reddit недоступен (блокирует IP хостинга, 429/403) — берём мировые новости из этих RSS
GLOBAL_FALLBACK_FEEDS: tuple[tuple[str, str], ...] = (
    ("pcgamer", "https://www.pcgamer.com/rss/"),
    ("eurogamer", "https://www.eurogamer.net/feed"),
    ("gamesindustry", "https://www.gamesindustry.biz/feed"),
    ("rps", "https://www.rockpapershotgun.com/feed"),
)

FEED_HEADERS = {"Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"}

REDDIT_HEADERS = {
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Connection": "keep-alive",
}

REDDIT_SPAM_KEYWORDS = [
    "daily",
    "weekly",
    "discussion",
    "megathread",
    "meta",
    "sunday",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "suggest me",
    "rate my",
    "what do you think",
    "ama",
    "simple question",
    "weekend",
    "monthly",
]

STEAM_SPECIALS_URL = "https://store.steampowered.com/api/featuredcategories?cc=ru&l=russian"
STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"

EPIC_ENDPOINTS = [
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US",
    "https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US",
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions",
]

TELEGRAM_CHANNELS_ROTATION = {
    0: "igromania",  # Пн
    1: "playground_ru",  # Вт
    2: "igromania",  # Ср
    3: "playground_ru",  # Чт
    4: "igromania",  # Пт
    5: "steam_news_ru",  # Сб
    6: "steam_news_ru",  # Вс
}

STEAM_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Referer": "https://store.steampowered.com/",
}

# Только проверенные категории meme-api (pcgaming периодически отдаёт 400/503)
MEME_CATEGORIES = ("gaming", "dankmemes", "memes")


# ====================================================================== DTF
def _is_dtf_gaming_link(link: str) -> bool:
    """True, если ссылка DTF ведёт в игровой раздел (или ссылка не DTF)."""
    if not link:
        return True
    try:
        parsed = urllib.parse.urlparse(link)
    except ValueError:
        return True
    if "dtf.ru" not in parsed.netloc.lower():
        return True
    section = parsed.path.strip("/").split("/", 1)[0].lower()
    return section in DTF_GAMING_SECTIONS


def _entry_published_at(entry: Any) -> datetime | None:
    """Дата публикации записи RSS/Atom в UTC (feedparser уже парсит большинство форматов)."""
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if parsed:
            try:
                return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    for key in ("published", "updated", "created"):
        raw = str(entry.get(key) or "").strip()
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return None


def parse_dtf_feed(xml_text: str, limit: int = 6) -> list[NewsItem]:
    """Парсит RSS DTF в список игровых новостей (кино/музыка отфильтровываются)."""
    feed = feedparser.parse(xml_text)
    items: list[NewsItem] = []
    for entry in feed.entries:
        if len(items) >= limit:
            break
        link = (entry.get("link") or "").strip()
        if not _is_dtf_gaming_link(link):
            continue
        title = clean_html(entry.get("title", "")).strip()
        if not title:
            continue

        summary_html = entry.get("summary", "") or entry.get("description", "") or ""
        image_url: str | None = None
        for enc in entry.get("enclosures", []) or []:
            enc_type = str(enc.get("type", "")).lower()
            href = enc.get("href") or enc.get("url")
            if href and "image" in enc_type:
                image_url = href
                break
        if not image_url:
            for media in entry.get("media_content", []) or []:
                url = media.get("url")
                medium = str(media.get("medium", "")).lower()
                mime = str(media.get("type", "")).lower()
                if url and (medium == "image" or mime.startswith("image/")):
                    image_url = url
                    break
        if not image_url and summary_html:
            match = re.search(r"<img[^>]+src=[\"']([^\"']+)[\"']", summary_html)
            if match:
                image_url = match.group(1)
        if image_url:
            image_url = html_lib.unescape(image_url)
            if re.search(r"(?:\.|/)(?:mp4|webm|m3u8|mov)(?:[/?]|$)", image_url, re.IGNORECASE):
                image_url = None

        summary = clean_html(summary_html)
        summary = truncate_text(summary, 700)
        items.append(
            NewsItem(
                title=title,
                summary=summary,
                link=link,
                image=image_url,
                source="dtf",
                dedup_key=normalize_key(title),
                published_at=_entry_published_at(entry),
            )
        )
    return items


async def get_dtf_news(client: HttpClient, limit: int = 8) -> list[NewsItem]:
    xml_text = await client.get_text(
        DTF_RSS_URL,
        headers={"Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"},
    )
    return parse_dtf_feed(xml_text, limit=limit)


def select_breaking_candidates(items: list[NewsItem]) -> list[NewsItem]:
    result = []
    for item in items:
        low = item.title.lower()
        if any(keyword in low for keyword in HOT_KEYWORDS):
            result.append(item)
    return result


async def get_breaking_candidates(client: HttpClient, limit: int = 8) -> list[NewsItem]:
    items = await get_dtf_news(client, limit=limit)
    return select_breaking_candidates(items)


# ====================================================================== Steam
def parse_steam_specials(payload: dict[str, Any], limit: int = 30) -> list[DiscountItem]:
    """Парсит список скидок из featuredcategories."""
    specials = (payload.get("specials") or {}).get("items") or []
    result: list[DiscountItem] = []
    for item in specials[:limit]:
        try:
            app_id = str(item["id"])
            final_price = int(item.get("final_price") or 0)
            original_price = int(item.get("original_price") or 0)
            discount_percent = int(item.get("discount_percent") or 0)
            name = str(item.get("name") or "").strip()
            if not name or original_price <= 0 or final_price < 0 or discount_percent <= 0:
                continue
            result.append(
                DiscountItem(
                    app_id=app_id,
                    title=name,
                    sale_price=format_number(final_price / 100),
                    normal_price=format_number(original_price / 100),
                    discount_percent=discount_percent,
                    steam_link=f"https://store.steampowered.com/app/{app_id}/",
                    image=f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return result


async def get_discounts(client: HttpClient, limit: int = 30) -> list[DiscountItem]:
    payload = await client.get_json(STEAM_SPECIALS_URL, headers=STEAM_HEADERS)
    if not isinstance(payload, dict):
        return []
    return parse_steam_specials(payload, limit=limit)


def parse_steam_appdetails(payload: dict[str, Any], app_id: str) -> SteamDetails | None:
    entry = payload.get(str(app_id)) if isinstance(payload, dict) else None
    if not isinstance(entry, dict) or not entry.get("success"):
        return None
    info = entry.get("data") or {}
    if not isinstance(info, dict):
        return None

    screenshots: list[str] = []
    for shot in info.get("screenshots") or []:
        url = shot.get("path_full")
        if url:
            screenshots.append(url)

    meta_raw = (info.get("metacritic") or {}).get("score")
    try:
        meta = int(meta_raw) if meta_raw is not None else None
    except (TypeError, ValueError):
        meta = None

    genres = ", ".join(
        str(g.get("description")).strip() for g in (info.get("genres") or []) if g.get("description")
    )
    release = str((info.get("release_date") or {}).get("date") or "Нет данных")
    developers = ", ".join(str(d).strip() for d in (info.get("developers") or []) if d)
    recommendations = int(((info.get("recommendations") or {}).get("total")) or 0)

    return SteamDetails(
        meta=meta,
        genres=genres or "Нет данных",
        release=release or "Нет данных",
        developers=developers or "Нет данных",
        screenshots=screenshots,
        type=str(info.get("type") or ""),
        recommendations=recommendations,
        is_free=bool(info.get("is_free")),
        short_description=str(info.get("short_description") or ""),
    )


async def get_steam_details(client: HttpClient, app_id: str) -> SteamDetails | None:
    url = f"{STEAM_APPDETAILS_URL}?appids={app_id}&cc=ru&l=russian"
    payload = await client.get_json(url, headers=STEAM_HEADERS, retries=2)
    return parse_steam_appdetails(payload, app_id)


# ====================================================================== Epic Games
def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _epic_image_url(element: dict[str, Any]) -> str | None:
    images = element.get("keyImages") or []
    priority = ("DieselStoreFrontWide", "OfferImageWide", "DieselStoreFrontTall", "OfferImageTall", "Thumbnail")
    for image_type in priority:
        for image in images:
            if image.get("type") == image_type and image.get("url"):
                return str(image["url"])
    for image in images:
        if image.get("url"):
            return str(image["url"])
    return None


def _epic_slug(element: dict[str, Any]) -> str:
    slug = str(element.get("productSlug") or "").strip()
    if not slug:
        for mapping in element.get("offerMappings") or []:
            page_slug = str(mapping.get("pageSlug") or "").strip()
            if page_slug:
                slug = page_slug
                break
    if not slug:
        for mapping in (element.get("catalogNs") or {}).get("mappings") or []:
            page_slug = str(mapping.get("pageSlug") or "").strip()
            if page_slug:
                slug = page_slug
                break
    if not slug:
        slug = str(element.get("urlSlug") or "").strip()
    if slug.endswith("/home"):
        slug = slug[: -len("/home")]
    return slug


def _epic_genres(element: dict[str, Any]) -> str:
    genres: list[str] = []
    for category in element.get("categories") or []:
        path = str(category.get("path") or "")
        if path.startswith("games/") and path.count("/") >= 1:
            genre = path.split("/", 1)[1].replace("-", " ").replace("_", " ").strip()
            if genre and genre not in {"vaulted"}:
                genres.append(genre.capitalize())
    for tag in element.get("tags") or []:
        name = str(tag.get("name") or "").strip()
        if name and name.lower() in {
            "action",
            "rpg",
            "shooter",
            "strategy",
            "adventure",
            "puzzle",
            "horror",
            "racing",
            "simulation",
            "indie",
            "platformer",
        }:
            genres.append(name.capitalize())
    # Убираем дубли, сохраняя порядок
    unique = list(dict.fromkeys(genres))
    return ", ".join(unique[:4]) if unique else "Не указано"


def parse_epic_free_games(payload: dict[str, Any], now: datetime | None = None) -> list[FreeGameItem]:
    """Возвращает игры, которые прямо сейчас бесплатны в Epic Games Store."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    elements = (((payload.get("data") or {}).get("Catalog") or {}).get("searchStore") or {}).get("elements") or []
    result: list[FreeGameItem] = []
    seen: set[str] = set()

    for element in elements:
        if not isinstance(element, dict):
            continue
        promotions = element.get("promotions") or {}
        offers: list[dict[str, Any]] = []
        for group in promotions.get("promotionalOffers") or []:
            offers.extend(group.get("promotionalOffers") or [])

        active_offer: dict[str, Any] | None = None
        for offer in offers:
            discount_setting = offer.get("discountSetting") or {}
            if discount_setting.get("discountPercentage") != 0:
                continue
            start_dt = _parse_dt(offer.get("startDate"))
            end_dt = _parse_dt(offer.get("endDate"))
            if end_dt and end_dt > now and (start_dt is None or start_dt <= now):
                active_offer = offer
                break
        if not active_offer:
            continue

        title = str(element.get("title") or "").strip()
        if not title or normalize_key(title) in seen:
            continue
        seen.add(normalize_key(title))

        slug = _epic_slug(element)
        game_url = f"https://store.epicgames.com/ru/p/{slug}" if slug else "https://store.epicgames.com/ru/free-games"
        description = clean_html(str(element.get("description") or "")) or title

        developer = str(element.get("developer") or "").strip()
        if not developer:
            seller = str((element.get("seller") or {}).get("name") or "").strip()
            if seller and "test account" not in seller.lower():
                developer = seller
        developer = developer or "Не указан"

        end_dt = _parse_dt(active_offer.get("endDate"))
        days_left = None
        if end_dt:
            days_left = max(0, math.ceil((end_dt - now).total_seconds() / 86400))

        result.append(
            FreeGameItem(
                title=title,
                description=truncate_text(description, 400),
                game_url=game_url,
                image=_epic_image_url(element),
                genres=_epic_genres(element),
                developer=developer,
                days_left=days_left,
                end_date=end_dt.isoformat() if end_dt else None,
            )
        )
    return result


async def get_epic_free_games(client: HttpClient) -> list[FreeGameItem]:
    last_error: Exception | None = None
    for url in EPIC_ENDPOINTS:
        try:
            payload = await client.get_json(url, headers={"Accept": "application/json"}, retries=2, timeout=20)
            if isinstance(payload, dict):
                games = parse_epic_free_games(payload)
                if games:
                    return games
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("Epic Games endpoint не ответил (%s): %s", url, exc)
    if last_error:
        logger.info("Бесплатные игры Epic не получены: %s", last_error)
    return []


# ====================================================================== Memes
def _looks_like_image_url(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    path = url.split("?", 1)[0].lower()
    if path.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
        return True
    host = url.split("/", 3)[2].lower() if url.count("/") >= 3 else ""
    return any(domain in host for domain in ("i.redd.it", "i.imgur.com", "preview.redd.it", "imgur.com"))


async def get_memes(
    client: HttpClient,
    *,
    categories: tuple[str, ...] = MEME_CATEGORIES,
    exclude_keys: set[str] | None = None,
    attempts: int = 8,
) -> list[MemeItem]:
    """Возвращает несколько случайных мемов, исключая уже опубликованные."""
    exclude = set(exclude_keys or ())
    found: list[MemeItem] = []
    for i in range(attempts):
        category = categories[i % len(categories)]
        try:
            payload = await client.get_json(f"https://meme-api.com/gimme/{category}", retries=2, timeout=15)
        except Exception as exc:  # noqa: BLE001
            logger.warning("meme-api (%s) не ответил: %s", category, exc)
            continue
        if not isinstance(payload, dict) or payload.get("nsfw") or payload.get("spoiler"):
            continue
        image_url = str(payload.get("url") or "")
        if not _looks_like_image_url(image_url):
            continue
        title = str(payload.get("title") or "Игровой мем").strip()
        link = str(payload.get("postLink") or image_url).strip()
        item = MemeItem(title=title[:200], link=link, image=image_url)
        if item.key in exclude or any(existing.key == item.key for existing in found):
            continue
        found.append(item)
    return found


# ====================================================================== Reddit
def _is_reddit_self_link(link: str) -> bool:
    low = (link or "").lower()
    return "reddit.com/r/games/comments" in low or "redd.it/" in low


def parse_reddit_feed(xml_text: str, limit: int = 5) -> list[NewsItem]:
    """Парсит RSS r/Games. Внешние новости идут раньше self-постов."""
    feed = feedparser.parse(xml_text)
    external: list[NewsItem] = []
    self_posts: list[NewsItem] = []

    for entry in feed.entries[:30]:
        title = clean_html(entry.get("title", "")).strip()
        if not title:
            continue
        low = title.lower()
        if any(keyword in low for keyword in REDDIT_SPAM_KEYWORDS):
            continue
        if title.rstrip().endswith("?"):
            continue

        link = (entry.get("link") or "").strip()
        content_html = ""
        content_entries = entry.get("content") or []
        if content_entries and isinstance(content_entries, list):
            content_html = str(content_entries[0].get("value") or "")
        if not content_html:
            content_html = str(entry.get("summary") or "")

        image_url: str | None = None
        img_match = re.search(r"<img[^>]+src=[\"']([^\"']+)[\"']", content_html)
        if img_match:
            image_url = html_lib.unescape(img_match.group(1))

        summary = clean_html(content_html)
        # Reddit часто отдаёт в summary только служебное "submitted by ... [link] [comments]"
        low_summary = summary.lower()
        if (
            "[link]" in low_summary
            or "[comments]" in low_summary
            or low_summary.startswith("submitted by")
            or len(summary) < 10
        ):
            summary = ""
        summary = truncate_text(summary, 600) if summary else ""

        item = NewsItem(
            title=title,
            summary=summary,
            link=link,
            image=image_url,
            source="reddit",
            dedup_key=normalize_key(title),
        )
        if _is_reddit_self_link(link):
            self_posts.append(item)
        else:
            external.append(item)

    return (external + self_posts)[:limit]


async def get_reddit_news(client: HttpClient, limit: int = 5) -> list[NewsItem]:
    last_error: Exception | None = None
    for url in REDDIT_FEEDS:
        try:
            xml_text = await client.get_text(url, headers=REDDIT_HEADERS, retries=1, timeout=20)
            items = parse_reddit_feed(xml_text, limit=limit)
            if items:
                return items
        except HttpError as exc:
            last_error = exc
            logger.warning("Reddit RSS %s: %s", url, exc)
    if last_error:
        logger.warning("r/Games недоступен: %s", last_error)
    return []


def _feed_image_url(entry: Any, content_html: str = "") -> str | None:
    """Ищет картинку новости в enclosures / media:content / media:thumbnail / HTML."""
    image_re = re.compile(r"https?://[^\s\"'<>]+?\.(?:jpe?g|png|webp|gif)(?:\?[^\s\"'<>]*)?", re.IGNORECASE)
    candidates: list[str] = []

    for enc in entry.get("enclosures", []) or []:
        href = enc.get("href") or enc.get("url")
        enc_type = str(enc.get("type", "")).lower()
        if href and ("image" in enc_type or image_re.match(str(href))):
            candidates.append(str(href))
    for media in entry.get("media_content", []) or []:
        url = media.get("url")
        medium = str(media.get("medium", "")).lower()
        mime = str(media.get("type", "")).lower()
        if url and (medium == "image" or mime.startswith("image/") or image_re.match(str(url))):
            candidates.append(str(url))
    for thumb in entry.get("media_thumbnail", []) or []:
        url = thumb.get("url")
        if url:
            candidates.append(str(url))
    if content_html:
        for match in re.finditer(r"<img[^>]+src=[\"']([^\"']+)[\"']", content_html):
            candidates.append(match.group(1))

    for candidate in candidates:
        url = html_lib.unescape(candidate.strip())
        if not url.startswith(("http://", "https://")):
            continue
        if re.search(r"(?:\.|/)(?:mp4|webm|m3u8|mov)(?:[/?]|$)", url, re.IGNORECASE):
            continue
        return url
    return None


def parse_generic_feed(xml_text: str, source: str, limit: int = 5) -> list[NewsItem]:
    """Парсит обычную RSS/Atom-ленту игровых изданий в список новостей."""
    feed = feedparser.parse(xml_text)
    items: list[NewsItem] = []
    for entry in feed.entries:
        if len(items) >= limit:
            break
        title = clean_html(entry.get("title", "")).strip()
        if not title:
            continue
        link = (entry.get("link") or "").strip()
        content_html = ""
        content_entries = entry.get("content") or []
        if isinstance(content_entries, list) and content_entries:
            content_html = str(content_entries[0].get("value") or "")
        if not content_html:
            content_html = str(entry.get("summary") or entry.get("description") or "")

        summary = _clean_feed_summary(clean_html(content_html))
        if len(summary) < 10:
            summary = ""
        else:
            summary = truncate_text(summary, 700)

        items.append(
            NewsItem(
                title=title,
                summary=summary,
                link=link,
                image=_feed_image_url(entry, content_html),
                source=source,
                dedup_key=normalize_key(title),
                published_at=_entry_published_at(entry),
            )
        )
    return items


def _clean_feed_summary(summary: str) -> str:
    """Убирает из RSS-описания служебный мусор вроде «[…]», «Читать дальше →» и обрезков."""
    text = (summary or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s*(?:Read more|Continue reading|Читать далее|Читать дальше)\s*[→.]*\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\[\s*(?:…|\.\.\.|&hellip;)\s*\]\s*$", "", text)
    text = re.sub(r"\s*Читать дальше\s*→?\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    # Описание из одного многоточия/обрезка не несёт смысла
    if re.fullmatch(r"[\[\]().…\s]+", text) or len(text) < 10:
        return ""
    return text


async def get_global_news(client: HttpClient, limit: int = 5) -> list[NewsItem]:
    """Мировые новости: сначала r/Games, при недоступности — резервные игровые RSS."""
    items = await get_reddit_news(client, limit=limit)
    if items:
        return items
    for source, url in GLOBAL_FALLBACK_FEEDS:
        try:
            xml_text = await client.get_text(url, headers=FEED_HEADERS, retries=1, timeout=20)
            items = parse_generic_feed(xml_text, source=source, limit=limit)
            if items:
                logger.info("Reddit недоступен — мировая новость берётся из резервного RSS (%s)", source)
                return items
        except Exception as exc:  # noqa: BLE001
            logger.warning("Резервный RSS %s не ответил: %s", url, exc)
    logger.warning("Не удалось получить мировые новости ни из Reddit, ни из резервных RSS")
    return []


# ====================================================================== Свежие новости
def is_low_value_news(item: NewsItem) -> bool:
    """Отсекает поздравления, итоги года, подборки, интервью и прочий не-новостной шум."""
    return bool(LOW_VALUE_NEWS_RE.search(f"{item.title} {item.summary}"))


def score_news_item(
    item: NewsItem,
    *,
    now: datetime,
    max_age_hours: int,
    source_weight: float | None = None,
) -> float:
    """Оценка кандидата: свежесть важнее всего, затем источник, картинка и инфоповод."""
    published = item.published_at or now
    age_hours = max(0.0, (now - published).total_seconds() / 3600)
    freshness = max(0.0, 1.0 - age_hours / max(int(max_age_hours), 1))
    weight = FEED_WEIGHTS.get(item.source, 0.5) if source_weight is None else source_weight
    score = freshness * 3.0 + weight
    if item.image:
        score += 0.35
    if len(item.summary) >= 100:
        score += 0.2
    if IMPORTANT_NEWS_RE.search(f"{item.title} {item.summary}"):
        score += 0.25
    return round(score, 4)


def cluster_news_items(items: list[NewsItem]) -> list[list[NewsItem]]:
    """Группирует материалы разных изданий об одном событии по похожести заголовков."""
    clusters: list[list[NewsItem]] = []
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    ordered = sorted(
        items,
        key=lambda it: (it.score, it.published_at or epoch, len(it.summary), len(it.title)),
        reverse=True,
    )
    for item in ordered:
        for cluster in clusters:
            if any(
                other.key == item.key
                or (other.link and other.link == item.link)
                or titles_similar(item.title, other.title)
                for other in cluster
            ):
                cluster.append(item)
                break
        else:
            clusters.append([item])
    return clusters


async def _fetch_feed_items(client: HttpClient, feed: NewsFeed, limit: int) -> list[NewsItem]:
    xml_text = await client.get_text(feed.url, headers=FEED_HEADERS, retries=1, timeout=20)
    if feed.name == "dtf":
        return parse_dtf_feed(xml_text, limit=limit)
    return parse_generic_feed(xml_text, source=feed.name, limit=limit)


async def get_fresh_news(
    client: HttpClient,
    *,
    max_age_hours: int = 12,
    per_source: int = 12,
    per_source_limit: int = 4,
    limit: int = 40,
    now: datetime | None = None,
) -> list[NewsItem]:
    """Собирает свежие новости из всех лент, убирает шум и дубли, сортирует по оценке."""
    now = (now or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)

    results = await asyncio.gather(
        *(_fetch_feed_items(client, feed, per_source) for feed in NEWS_FEEDS),
        return_exceptions=True,
    )

    collected: list[NewsItem] = []
    for feed, result in zip(NEWS_FEEDS, results):
        if isinstance(result, BaseException):
            logger.warning("Лента новостей %s не ответила: %s", feed.name, result)
            continue
        for item in result:
            if item.published_at is None:
                continue
            age_seconds = (now - item.published_at).total_seconds()
            # Слишком старые и явно «из будущего» записи пропускаем
            if age_seconds > max_age_hours * 3600 or age_seconds < -6 * 3600:
                continue
            if is_low_value_news(item):
                continue
            item.score = score_news_item(item, now=now, max_age_hours=max_age_hours, source_weight=feed.weight)
            collected.append(item)

    # Точные дубли внутри одного источника
    by_key: dict[str, NewsItem] = {}
    for item in collected:
        existing = by_key.get(item.key)
        if existing is None or item.score > existing.score:
            by_key[item.key] = item

    clusters = cluster_news_items(list(by_key.values()))
    representatives: list[NewsItem] = []
    for cluster in clusters:
        cluster.sort(
            key=lambda it: (it.score, it.published_at or datetime(1970, 1, 1, tzinfo=timezone.utc)),
            reverse=True,
        )
        representatives.append(cluster[0])

    representatives.sort(
        key=lambda it: (it.score, it.published_at or datetime(1970, 1, 1, tzinfo=timezone.utc)),
        reverse=True,
    )
    # Ограничиваем число кандидатов от одной ленты, чтобы одна плодовитая лента не вытесняла остальные
    selected: list[NewsItem] = []
    source_counts: dict[str, int] = {}
    for item in representatives:
        if per_source_limit > 0 and source_counts.get(item.source, 0) >= per_source_limit:
            continue
        selected.append(item)
        source_counts[item.source] = source_counts.get(item.source, 0) + 1
        if len(selected) >= limit:
            break
    return selected


# ---------------------------------------------------------------------- Текст статьи
def _meta_content(html_text: str, names: tuple[str, ...]) -> str | None:
    for name in names:
        patterns = (
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']+)["\']',
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(name)}["\']',
        )
        for pattern in patterns:
            match = re.search(pattern, html_text, re.IGNORECASE)
            if match:
                value = html_lib.unescape(match.group(1)).strip()
                if value:
                    return value
    return None


def _clean_article_text(text: str) -> str:
    lines: list[str] = []
    for raw_line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line.replace("\xa0", " ")).strip()
        if not line:
            continue
        if re.match(
            r"^(?:Читайте также|Читать также|Смотрите также|Подписывайтесь|Подписаться|"
            r"Реклама|Поделиться|Комментарии|Теги:|Источник:|Фото:|Обложка:)",
            line,
            re.IGNORECASE,
        ):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _strip_article_fragment(fragment: str) -> str:
    fragment = re.sub(
        r"<(script|style|noscript|figure|figcaption|aside|nav|footer|header)\b[\s\S]*?</\1>",
        " ",
        fragment,
        flags=re.IGNORECASE,
    )
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    fragment = re.sub(r"</(?:p|div|h[1-6]|li|blockquote|article|section)>", "\n", fragment, flags=re.IGNORECASE)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    text = html_lib.unescape(fragment).replace("\xa0", " ")
    return _clean_article_text(text)


def _jsonld_article_bodies(html_text: str) -> list[str]:
    bodies: list[str] = []
    for raw in re.findall(
        r'<script[^>]+application/ld\+json[^>]*>([\s\S]*?)</script>', html_text, re.IGNORECASE
    ):
        try:
            data = json.loads(raw.strip())
        except (ValueError, TypeError):
            continue
        stack: list[Any] = [data]
        while stack:
            obj = stack.pop()
            if isinstance(obj, dict):
                body = obj.get("articleBody")
                if isinstance(body, str) and len(body.strip()) >= 100:
                    bodies.append(_clean_article_text(body))
                stack.extend(obj.values())
            elif isinstance(obj, list):
                stack.extend(obj)
    return bodies


def _div_blocks_by_class(html_text: str, class_pattern: str) -> list[str]:
    """Возвращает внутренний HTML блоков <div>, у которых class подходит под шаблон.

    Учитывает вложенные <div>, чтобы не обрезать текст статьи на первом закрывающем теге.
    """
    class_re = re.compile(class_pattern, re.IGNORECASE)
    open_re = re.compile(r'<div\b[^>]*\bclass=["\']([^"\']*)["\'][^>]*>', re.IGNORECASE)
    tag_re = re.compile(r"<div\b|</div>", re.IGNORECASE)
    blocks: list[str] = []
    pos = 0
    while True:
        match = open_re.search(html_text, pos)
        if not match:
            break
        if not class_re.search(match.group(1)):
            pos = match.end()
            continue
        depth = 1
        scan = match.end()
        end = len(html_text)
        while depth > 0:
            tag = tag_re.search(html_text, scan)
            if not tag:
                end = len(html_text)
                break
            if tag.group(0).startswith("</"):
                depth -= 1
                if depth == 0:
                    end = tag.start()
                    break
            else:
                depth += 1
            scan = tag.end()
        blocks.append(html_text[match.end() : end])
        pos = end + 1
    return blocks


def extract_article_text(html_text: str, source: str = "", title: str = "") -> tuple[str, str | None]:
    """Достаёт основной текст статьи и og:image из HTML. Возвращает (текст, картинка)."""
    if not html_text:
        return "", None
    og_image = _meta_content(html_text, ("og:image:secure_url", "og:image", "twitter:image"))
    og_description = _meta_content(html_text, ("og:description", "twitter:description", "description")) or ""

    candidates: list[str] = []
    candidates.extend(_jsonld_article_bodies(html_text))

    if source in ("dtf", "stopgame"):
        for match in re.finditer(r"<article\b[^>]*>([\s\S]*?)</article>", html_text, re.IGNORECASE):
            text = _strip_article_fragment(match.group(1))
            if len(text) >= 120:
                candidates.append(text)

    # Универсальный вариант: теги <article> и типовые блоки текста (DTF, Игромания, Goha, App2Top и др.)
    for match in re.finditer(r"<article\b[^>]*>([\s\S]*?)</article>", html_text, re.IGNORECASE):
        text = _strip_article_fragment(match.group(1))
        if len(text) >= 160:
            candidates.append(text)
    # Сначала узкие блоки именно с телом статьи, чтобы не захватить навигацию и «другие новости»
    primary_blocks: list[str] = []
    for block in _div_blocks_by_class(
        html_text,
        r"(?:editor[-_]body|article[-_]body|article__body|material-content|post[-_]content|article[-_]text)",
    ):
        text = _strip_article_fragment(block)
        if len(text) >= 100:
            primary_blocks.append(text)
    if primary_blocks:
        candidates.extend(primary_blocks)
    else:
        for block in _div_blocks_by_class(
            html_text, r"(?:article[-_]content|article__content|entry[-_]content|news[-_]content)"
        ):
            text = _strip_article_fragment(block)
            if len(text) >= 100:
                candidates.append(text)

    candidates = [c for c in candidates if len(c) >= 100]
    if candidates:
        text = max(candidates, key=len)
    else:
        text = _clean_article_text(og_description)
    if og_description and len(og_description) > len(text) and len(og_description) >= 100:
        text = _clean_article_text(og_description)
    return text[:5000], og_image


async def fetch_article_content(client: HttpClient, item: NewsItem) -> tuple[str, str | None]:
    """Загружает страницу новости и возвращает полный текст статьи и картинку (если есть)."""
    if not item.link.startswith(("http://", "https://")):
        return "", None
    try:
        html_text = await client.get_text(item.link, headers=ARTICLE_HEADERS, retries=1, timeout=15)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Не удалось загрузить статью %s: %s", item.link, exc)
        return "", None
    return extract_article_text(html_text, source=item.source, title=item.title)


# ====================================================================== Telegram channels
def parse_telegram_page(html_text: str, channel: str, limit: int = 3) -> list[NewsItem]:
    """Парсит публичную страницу t.me/s/<channel>. Возвращает новые посты первыми."""
    blocks = html_text.split('<div class="tgme_widget_message_wrap')
    items: list[NewsItem] = []

    for block in blocks[1:]:
        post_match = re.search(r'data-post="([^"]+)"', block)
        if not post_match:
            continue
        post_path = html_lib.unescape(post_match.group(1)).strip("/")
        link = f"https://t.me/{post_path}"

        text_match = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            block,
            flags=re.DOTALL,
        )
        if not text_match:
            continue
        raw_text = re.sub(r"<br\s*/?>", "\n", text_match.group(1), flags=re.IGNORECASE)
        text = clean_html(raw_text, keep_newlines=True)
        if len(text) < 40:
            continue

        image_url: str | None = None
        photo_match = re.search(
            r"tgme_widget_message_photo_wrap[^>]*background-image:url\(['\"]([^'\"]+)['\"]\)",
            block,
        )
        if not photo_match:
            photo_match = re.search(
                r'<a class="tgme_widget_message_photo_wrap[\s\S]{0,1200}?background-image:url\([\'"]([^\'"]+)[\'"]\)',
                block,
            )
        if photo_match:
            image_url = html_lib.unescape(photo_match.group(1))
            if image_url.startswith("//"):
                image_url = "https:" + image_url

        first_line = text.split("\n", 1)[0].strip()
        title = truncate_text(first_line, 100) if first_line else truncate_text(text, 100)

        items.append(
            NewsItem(
                title=title,
                summary=truncate_text(text, 700),
                link=link,
                image=image_url,
                source=f"tg:{channel}",
                dedup_key=normalize_url(link),
            )
        )

    # На странице посты идут от старых к новым — разворачиваем
    items.reverse()
    return items[:limit]


async def get_telegram_news(client: HttpClient, channel: str, limit: int = 3) -> list[NewsItem]:
    url = f"https://t.me/s/{channel}"
    html_text = await client.get_text(url, headers={"Accept": "text/html,application/xhtml+xml"}, timeout=20)
    return parse_telegram_page(html_text, channel, limit=limit)


def channel_for_weekday(weekday: int) -> str:
    return TELEGRAM_CHANNELS_ROTATION.get(weekday, "igromania")
