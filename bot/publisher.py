"""Публикация постов в канал: сборка, отправка, дедупликация, уведомления админу."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from . import fallbacks, sources
from .ai import AIClient
from .config import Settings
from .downloader import download_image
from .http import HttpClient
from .models import FreeGameItem, NewsItem, SteamDetails
from .polls import pick_poll
from .storage import Storage
from .text_utils import (
    append_tag,
    escape_html,
    escape_html_attr,
    escaped_prefix,
    is_too_similar,
    titles_similar,
    truncate_text,
)

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
DISCOUNT_MAX_ATTEMPTS = 24
DISCOUNT_MIN_PERCENT = 25
NEWS_IMAGE_TRIES = 4
NEWS_CANDIDATE_ATTEMPTS = 6
NEWS_MIN_SOURCE_CHARS = 40


@dataclass(slots=True)
class PublishResult:
    status: str  # published | skipped | error
    post_type: str
    title: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "published"

    def short(self) -> str:
        parts = [self.status, self.post_type]
        if self.title:
            parts.append(f"«{truncate_text(self.title, 80)}»")
        if self.detail:
            parts.append(f"— {self.detail}")
        return " ".join(parts)


class Publisher:
    def __init__(
        self,
        *,
        bot: Bot,
        settings: Settings,
        http: HttpClient,
        storage: Storage,
        ai: AIClient,
    ) -> None:
        self.bot = bot
        self.settings = settings
        self.http = http
        self.storage = storage
        self.ai = ai
        self._publish_lock = asyncio.Lock()
        self._notify_times: dict[str, datetime] = {}
        self._last_scheduled_news_at: datetime | None = None
        self._scheduled_dry_news_times: list[datetime] = []
        tag_name = settings.channel_tag.lstrip("@") or "grifonerloot"
        self.channel_url = f"https://t.me/{tag_name}"

    # ------------------------------------------------------------------ helpers
    def _now_local(self) -> datetime:
        return datetime.now(ZoneInfo(self.settings.timezone))

    def _target(self, *, dry_run: bool, chat_id: int | str | None) -> int | str:
        if chat_id is not None:
            return chat_id
        return self.settings.admin_id if dry_run else self.settings.channel_chat_id

    async def _guarded(
        self,
        post_type: str,
        func: Callable[..., Awaitable[PublishResult]],
        **kwargs: Any,
    ) -> PublishResult:
        try:
            return await func(**kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка задачи %s: %s", post_type, exc)
            await self.notify_error(f"{post_type}: {exc}")
            return PublishResult("error", post_type, detail=str(exc))

    async def _notify_admin(self, text_html: str, *, key: str | None = None, cooldown: int = 600) -> None:
        if key:
            now = datetime.now()
            last = self._notify_times.get(key)
            if last and (now - last).total_seconds() < cooldown:
                return
            self._notify_times[key] = now
        try:
            await self.bot.send_message(chat_id=self.settings.admin_id, text=text_html, parse_mode="HTML")
        except TelegramAPIError as exc:
            logger.warning("Не удалось отправить уведомление админу: %s", exc)

    async def notify_error(self, message: str) -> None:
        text = "⚠️ <b>Ошибка бота</b>\n" + escape_html(truncate_text(message, 3500))
        await self._notify_admin(text, key=f"error:{message[:150]}", cooldown=600)

    async def _notify_ai_fallback(self, kind: str) -> None:
        text = (
            "⚠️ <b>YandexGPT недоступен</b>\n"
            f"Для поста «{escape_html(kind)}» использован шаблонный текст. "
            "Проверьте баланс/ключ YandexGPT и логи."
        )
        await self._notify_admin(text, key=f"ai:{kind}", cooldown=1200)

    async def _notify_news_ai_failure(self, title: str) -> None:
        text = (
            "⚠️ <b>YandexGPT не написал новость</b>\n"
            f"Кандидат «{escape_html(truncate_text(title, 200))}» пропущен — копировать текст источника без переработки бот не будет. "
            "Проверьте баланс/ключ YandexGPT и логи."
        )
        await self._notify_admin(text, key="news_ai_fail", cooldown=900)

    async def _notify_news_too_similar(self, title: str) -> None:
        text = (
            "⚠️ <b>Текст ИИ слишком похож на источник</b>\n"
            f"Кандидат «{escape_html(truncate_text(title, 200))}» пропущен, чтобы не публиковать копию. "
            "Бот попробует следующую свежую новость."
        )
        await self._notify_admin(text, key="news_similar", cooldown=900)

    async def send_admin_html(self, text_html: str) -> None:
        await self.bot.send_message(chat_id=self.settings.admin_id, text=text_html, parse_mode="HTML")

    async def _safe_download(self, url: str | None, referer: str) -> bytes | None:
        if not url:
            return None
        try:
            return await download_image(self.http, url, referer=referer)
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка загрузки картинки %s", url)
            return None

    async def _send_post(
        self,
        chat_id: int | str,
        text_html: str,
        image_bytes: bytes | None = None,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
        filename: str = "post.jpg",
    ) -> None:
        """Отправляет пост: с фото-подписью, если текст влезает в 1024 символа, иначе фото + текст."""
        if image_bytes and len(text_html) <= CAPTION_LIMIT:
            await self.bot.send_photo(
                chat_id=chat_id,
                photo=BufferedInputFile(file=image_bytes, filename=filename),
                caption=text_html,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return
        if image_bytes:
            await self.bot.send_photo(
                chat_id=chat_id,
                photo=BufferedInputFile(file=image_bytes, filename=filename),
            )
            await self.bot.send_message(
                chat_id=chat_id,
                text=text_html,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return
        await self.bot.send_message(
            chat_id=chat_id,
            text=text_html,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )

    async def _choose_news_with_image(
        self,
        items: list[NewsItem],
        *,
        referer: str,
        tries: int = NEWS_IMAGE_TRIES,
    ) -> tuple[NewsItem | None, bytes | None]:
        for item in items[:tries]:
            if not item.image:
                continue
            image = await self._safe_download(item.image, referer=referer)
            if image:
                return item, image
        return None, None

    async def _build_news_text(self, item: NewsItem, ai_text: str | None, *, kind: str) -> str:
        if not ai_text:
            await self._notify_ai_fallback(kind)
            ai_text = fallbacks.fallback_breaking(item) if kind == "срочная новость" else fallbacks.fallback_news(item)
        return append_tag(escaped_prefix(ai_text, 2600), self.settings.channel_tag)

    # ------------------------------------------------------------------ fresh news (агрегатор)
    def _is_quiet_hours(self, now: datetime) -> bool:
        start = self.settings.news_quiet_start
        end = self.settings.news_quiet_end
        if start == end:
            return False
        hour = now.hour
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    async def _auto_news_gate_reason(self, *, dry_run: bool, now: datetime) -> str | None:
        """Проверяет ограничения автопубликации новостей (тихие часы, интервал, лимит в день)."""
        if self._is_quiet_hours(now):
            return (
                f"тихие часы ({self.settings.news_quiet_start:02d}:00–"
                f"{self.settings.news_quiet_end:02d}:00)"
            )

        min_interval = self.settings.news_min_interval_minutes
        if min_interval > 0:
            last: datetime | None = None
            if not dry_run:
                last = await self.storage.last_published_at("news")
            if self._last_scheduled_news_at is not None and (
                last is None or self._last_scheduled_news_at > last
            ):
                last = self._last_scheduled_news_at
            if last is not None:
                elapsed_min = (now.astimezone(timezone.utc) - last.astimezone(timezone.utc)).total_seconds() / 60
                if elapsed_min < min_interval:
                    return (
                        f"слишком рано: с прошлой новости прошло {max(0, int(elapsed_min))} мин. "
                        f"(минимум {min_interval})"
                    )

        max_per_day = self.settings.news_max_per_day
        if dry_run:
            today = now.date()
            count = sum(1 for moment in self._scheduled_dry_news_times if moment.date() == today)
        else:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            counts = await self.storage.published_counts_since(day_start.isoformat(timespec="seconds"))
            count = counts.get("news", 0)
        if count >= max_per_day:
            return f"дневной лимит новостей ({max_per_day})"
        return None

    async def publish_news(
        self,
        *,
        dry_run: bool = False,
        chat_id: int | str | None = None,
        scheduled: bool = False,
    ) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded(
                "news", self._publish_news, dry_run=dry_run, chat_id=chat_id, scheduled=scheduled
            )

    async def _publish_news(
        self,
        *,
        dry_run: bool = False,
        chat_id: int | str | None = None,
        scheduled: bool = False,
    ) -> PublishResult:
        if scheduled:
            reason = await self._auto_news_gate_reason(dry_run=dry_run, now=self._now_local())
            if reason:
                logger.info("Автопубликация новости пропущена: %s", reason)
                return PublishResult("skipped", "news", detail=reason)

        items = await sources.get_fresh_news(
            self.http,
            max_age_hours=self.settings.news_max_age_hours,
        )
        if not items:
            return PublishResult("skipped", "news", detail="нет свежих новостей в лентах")

        published_titles = await self.storage.recent_titles()
        candidates: list[NewsItem] = []
        for item in items:
            if await self.storage.is_published("news", item.key):
                continue
            if await self.storage.is_published("breaking", item.key):
                continue
            if any(titles_similar(item.title, title) for title in published_titles):
                continue
            candidates.append(item)
        if not candidates:
            return PublishResult("skipped", "news", detail="все свежие новости уже публиковались")

        target = self._target(dry_run=dry_run, chat_id=chat_id)
        ai_failures = 0
        for item in candidates[:NEWS_CANDIDATE_ATTEMPTS]:
            article_text, og_image = await sources.fetch_article_content(self.http, item)
            if article_text and len(article_text) > len(item.full_text):
                item.full_text = article_text
            if og_image and not item.image:
                item.image = og_image

            source_material = "\n".join(
                part for part in (item.title, item.summary, item.full_text) if part
            ).strip()
            if len(source_material) < NEWS_MIN_SOURCE_CHARS:
                logger.info("Пропускаем новость «%s»: слишком мало данных для пересказа", item.title)
                continue

            ai_text = await self.ai.generate_news(item)
            if not ai_text:
                ai_failures += 1
                await self._notify_news_ai_failure(item.title)
                if ai_failures >= 2:
                    break
                continue

            # Дополнительная страховка: даже если AI-клиент пропустил копию, не публикуем её
            if is_too_similar(ai_text, source_material):
                await self._notify_news_too_similar(item.title)
                continue

            image = (
                await self._safe_download(item.image, referer=item.link or "https://dtf.ru/")
                if item.image
                else None
            )
            text_html = append_tag(escaped_prefix(ai_text, 2600), self.settings.channel_tag)
            await self._send_post(target, text_html, image, filename="news.jpg")

            if not dry_run:
                await self.storage.mark_published("news", item.key, item.title)
            if scheduled:
                now_local = self._now_local()
                self._last_scheduled_news_at = now_local.astimezone(timezone.utc)
                if dry_run:
                    self._scheduled_dry_news_times.append(now_local)
                    self._scheduled_dry_news_times = self._scheduled_dry_news_times[-50:]
            logger.info(
                "Свежая новость опубликована: %s [%s] (%s)",
                item.title,
                item.source,
                "с фото" if image else "без фото",
            )
            return PublishResult(
                "published",
                "news",
                item.title,
                f"источник: {item.source}, {'с картинкой' if image else 'без картинки'}",
            )

        return PublishResult("skipped", "news", detail="не удалось подготовить оригинальный текст свежей новости")

    # ------------------------------------------------------------------ global news (Reddit)
    async def publish_global(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("global", self._publish_global, dry_run=dry_run, chat_id=chat_id)

    async def _publish_global(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        items = await sources.get_global_news(self.http, limit=5)
        if not items:
            return PublishResult("skipped", "global", detail="Reddit и резервные RSS не вернули новостей")

        unseen = [item for item in items if not await self.storage.is_published("global", item.key)]
        if not unseen:
            return PublishResult("skipped", "global", detail="все мировые новости уже публиковались")

        chosen, image = await self._choose_news_with_image(unseen, referer="https://www.reddit.com/", tries=3)
        if chosen is None:
            chosen = unseen[0]

        ai_text = await self.ai.generate_news(chosen)
        text_html = await self._build_news_text(chosen, ai_text, kind="мировая новость")
        target = self._target(dry_run=dry_run, chat_id=chat_id)
        await self._send_post(target, text_html, image, filename="global.jpg")

        if not dry_run:
            await self.storage.mark_published("global", chosen.key, chosen.title)
        logger.info(
            "Мировая новость опубликована: %s [%s] (%s)",
            chosen.title,
            chosen.source,
            "с фото" if image else "без фото",
        )
        source_note = f"источник: {chosen.source}"
        return PublishResult(
            "published",
            "global",
            chosen.title,
            f"{source_note}, {'с картинкой' if image else 'без картинки'}",
        )

    # ------------------------------------------------------------------ memes
    async def publish_memes(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("memes", self._publish_memes, dry_run=dry_run, chat_id=chat_id)

    async def _publish_memes(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        exclude = await self.storage.published_keys("memes")
        items = await sources.get_memes(self.http, exclude_keys=exclude, attempts=8)
        if not items:
            return PublishResult("skipped", "memes", detail="meme-api не вернул новых мемов")

        target = self._target(dry_run=dry_run, chat_id=chat_id)
        for item in items:
            image = await self._safe_download(item.image, referer="https://www.reddit.com/")
            if not image:
                continue
            ai_text = await self.ai.generate_meme(item)
            if not ai_text:
                await self._notify_ai_fallback("мем")
                ai_text = fallbacks.fallback_meme(item)
            text_html = append_tag(escaped_prefix(ai_text, 800), self.settings.channel_tag)
            await self._send_post(target, text_html, image, filename="meme.jpg")
            if not dry_run:
                await self.storage.mark_published("memes", item.key, item.title)
            logger.info("Мем опубликован: %s", item.title)
            return PublishResult("published", "memes", item.title)

        return PublishResult("skipped", "memes", detail="не удалось скачать ни один мем")

    # ------------------------------------------------------------------ Telegram channel news
    async def publish_tg(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("tg", self._publish_tg, dry_run=dry_run, chat_id=chat_id)

    async def _publish_tg(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        channel = sources.channel_for_weekday(self._now_local().weekday())
        items = await sources.get_telegram_news(self.http, channel, limit=4)
        if not items:
            return PublishResult("skipped", "tg", detail=f"нет постов в @{channel}")

        unseen = [item for item in items if not await self.storage.is_published("tg", item.key)]
        if not unseen:
            return PublishResult("skipped", "tg", detail=f"все посты из @{channel} уже публиковались")

        chosen, image = await self._choose_news_with_image(unseen, referer="https://t.me/")
        if chosen is None:
            chosen = unseen[0]

        ai_text = await self.ai.generate_news(chosen)
        text_html = await self._build_news_text(chosen, ai_text, kind="новость из Telegram")
        target = self._target(dry_run=dry_run, chat_id=chat_id)
        await self._send_post(target, text_html, image, filename="tg.jpg")

        if not dry_run:
            await self.storage.mark_published("tg", chosen.key, chosen.title)
        logger.info("Новость из @%s опубликована: %s (%s)", channel, chosen.title, "с фото" if image else "без фото")
        return PublishResult("published", "tg", chosen.title, f"@{channel}, {'с картинкой' if image else 'без картинки'}")

    # ------------------------------------------------------------------ breaking news
    async def check_breaking(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("breaking", self._check_breaking, dry_run=dry_run, chat_id=chat_id)

    async def _check_breaking(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        items = await sources.get_breaking_candidates(self.http, limit=8)
        if not items:
            return PublishResult("skipped", "breaking", detail="срочных новостей нет")

        chosen: NewsItem | None = None
        for item in items:
            if await self.storage.is_published("breaking", item.key):
                continue
            if await self.storage.is_published("news", item.key):
                continue
            chosen = item
            break
        if chosen is None:
            return PublishResult("skipped", "breaking", detail="все срочные новости уже публиковались")

        ai_text = await self.ai.generate_breaking(chosen)
        text_html = await self._build_news_text(chosen, ai_text, kind="срочная новость")
        # Для срочных картинка необязательна: если не скачалась — публикуем текст
        image = await self._safe_download(chosen.image, referer="https://dtf.ru/") if chosen.image else None
        target = self._target(dry_run=dry_run, chat_id=chat_id)
        await self._send_post(target, text_html, image, filename="breaking.jpg")

        if not dry_run:
            await self.storage.mark_published("breaking", chosen.key, chosen.title)
        logger.info("Срочная новость опубликована: %s (%s)", chosen.title, "с фото" if image else "без фото")
        return PublishResult("published", "breaking", chosen.title, "с картинкой" if image else "без картинки")

    # ------------------------------------------------------------------ discounts (Steam album)
    async def publish_discounts(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("discounts", self._publish_discounts, dry_run=dry_run, chat_id=chat_id)

    def _build_discount_card(self, details: SteamDetails) -> str:
        meta = f"{details.meta}/100" if details.meta is not None else "Нет данных"
        return (
            "<b>📊 Карточка игры:</b>\n"
            f"⭐ Metacritic: {escape_html(meta)}\n"
            f"🎮 Жанр: {escape_html(details.genres)}\n"
            f"📅 Релиз: {escape_html(details.release)}\n"
            f"🛠 Разработчик: {escape_html(details.developers)}"
        )

    def _discount_keyboard(self, steam_link: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🛒 Купить в Steam", url=steam_link)],
                [InlineKeyboardButton(text="🔥 Больше скидок", url=self.channel_url)],
            ]
        )

    async def _send_discount_post(
        self,
        target: int | str,
        caption_html: str,
        images: list[bytes],
        follow_html: str,
        keyboard: InlineKeyboardMarkup,
    ) -> None:
        try:
            media = [
                InputMediaPhoto(
                    media=BufferedInputFile(file=images[0], filename="steam_0.jpg"),
                    caption=caption_html,
                    parse_mode="HTML",
                )
            ]
            for index, image in enumerate(images[1:], start=1):
                media.append(
                    InputMediaPhoto(media=BufferedInputFile(file=image, filename=f"steam_{index}.jpg"))
                )
            await self.bot.send_media_group(chat_id=target, media=media)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Медиагруппа не отправилась (%s), пробуем одно фото", exc)
            await self.bot.send_photo(
                chat_id=target,
                photo=BufferedInputFile(file=images[0], filename="steam.jpg"),
                caption=caption_html,
                parse_mode="HTML",
            )

        # Сообщение с карточкой, ссылкой, тегом и кнопками
        last_exc: Exception | None = None
        for attempt in range(1, 3):
            try:
                await self.bot.send_message(
                    chat_id=target,
                    text=follow_html,
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
                return
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                await asyncio.sleep(1.5 * attempt)
        assert last_exc is not None
        raise last_exc

    async def _publish_discounts(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        discounts = await sources.get_discounts(self.http, limit=40)
        if not discounts:
            return PublishResult("skipped", "discounts", detail="Steam не вернул скидок")

        history = await self.storage.discounts_snapshot()
        fresh = [d for d in discounts if d.app_id not in history]
        if not fresh:
            return PublishResult("skipped", "discounts", detail="все текущие скидки уже публиковались")
        fresh.sort(key=lambda d: (-d.discount_percent, d.title.lower()))

        target = self._target(dry_run=dry_run, chat_id=chat_id)
        for discount in fresh[:DISCOUNT_MAX_ATTEMPTS]:
            if discount.discount_percent < DISCOUNT_MIN_PERCENT:
                continue
            details = await sources.get_steam_details(self.http, discount.app_id)
            if not details or details.type != "game" or details.is_free:
                continue
            # Только известные игры с нормальным рейтингом/отзывами; Warhammer и мелкие игры — мимо
            if not sources.is_popular_discount(discount.title, details):
                logger.info("Пропускаем скидку «%s»: неизвестная или неинтересная игра", discount.title)
                continue

            image_urls = [discount.image] + details.screenshots[:2]
            downloaded = await asyncio.gather(
                *(self._safe_download(url, "https://store.steampowered.com/") for url in image_urls)
            )
            images = [image for image in downloaded if image]
            if len(images) < 2:
                logger.info("Пропускаем скидку «%s»: недостаточно картинок", discount.title)
                continue

            ai_text = await self.ai.generate_discount(discount)
            if not ai_text:
                await self._notify_ai_fallback("скидка")
                ai_text = fallbacks.fallback_discount(discount)

            caption_html = escaped_prefix(ai_text, CAPTION_LIMIT)
            card_html = self._build_discount_card(details)
            steam_link = escape_html_attr(discount.steam_link)
            follow_html = append_tag(
                f"{card_html}\n\n🛒 <a href=\"{steam_link}\">Купить в Steam</a>",
                self.settings.channel_tag,
            )
            keyboard = self._discount_keyboard(discount.steam_link)

            try:
                await self._send_discount_post(target, caption_html, images, follow_html, keyboard)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось отправить скидку «%s»: %s", discount.title, exc)
                await self.notify_error(f"discounts: не удалось отправить «{discount.title}»: {exc}")
                continue

            if not dry_run:
                await self.storage.mark_discount(discount.app_id, discount.title)
            logger.info(
                "Скидка опубликована: %s (-%s%%, %s фото)", discount.title, discount.discount_percent, len(images)
            )
            return PublishResult(
                "published",
                "discounts",
                discount.title,
                f"-{discount.discount_percent}%, фото: {len(images)}",
            )

        return PublishResult("skipped", "discounts", detail="не нашлось подходящей новой скидки с картинками")

    # ------------------------------------------------------------------ Epic free games
    async def publish_free_games(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("free_games", self._publish_free_games, dry_run=dry_run, chat_id=chat_id)

    def _build_free_game_html(self, game: FreeGameItem, ai_text_html: str) -> str:
        """Собирает HTML поста. ai_text_html — уже экранированный и обрезанный текст нейросети."""
        meta_lines: list[str] = []
        if game.genres and game.genres != "Не указано":
            meta_lines.append(f"🎭 Жанр: {escape_html(game.genres)}")
        if game.developer and game.developer != "Не указан":
            meta_lines.append(f"🛠 Разработчик: {escape_html(game.developer)}")
        if game.days_left is not None and game.days_left > 0:
            meta_lines.append(f"⏰ Осталось: {game.days_left} дн.")
        else:
            meta_lines.append("⏰ Забирайте прямо сейчас!")

        parts = [
            "🎁 <b>БЕСПЛАТНО В EPIC GAMES!</b>",
            f"🎮 <b>{escape_html(game.title)}</b>",
            ai_text_html,
            "\n".join(meta_lines),
        ]
        return append_tag("\n\n".join(parts), self.settings.channel_tag)

    async def _publish_free_games(
        self, *, dry_run: bool = False, chat_id: int | str | None = None
    ) -> PublishResult:
        games = await sources.get_epic_free_games(self.http)
        if not games:
            return PublishResult("skipped", "free_games", detail="активных раздач Epic Games нет")

        target = self._target(dry_run=dry_run, chat_id=chat_id)
        published = 0
        last_title = ""

        for game in games:
            if await self.storage.is_free_game_published(game.key):
                continue

            ai_text = await self.ai.generate_free_game(game)
            if not ai_text:
                await self._notify_ai_fallback("бесплатная игра")
                ai_text = fallbacks.fallback_free_game(game)
            ai_text = truncate_text(ai_text, 2000)

            image = await self._safe_download(game.image, "https://store.epicgames.com/") if game.image else None
            ai_limit = 900
            ai_html = escaped_prefix(ai_text, ai_limit)
            text_html = self._build_free_game_html(game, ai_html)
            if image:
                # Если текст с фото не влезает в подпись Telegram (1024) — аккуратно укорачиваем текст ИИ
                for _ in range(8):
                    if len(text_html) <= CAPTION_LIMIT or ai_limit <= 60:
                        break
                    overflow = len(text_html) - CAPTION_LIMIT + 5
                    ai_limit = max(60, ai_limit - overflow)
                    ai_html = escaped_prefix(ai_text, ai_limit)
                    text_html = self._build_free_game_html(game, ai_html)

            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🎁 Забрать бесплатно", url=game.game_url)],
                    [InlineKeyboardButton(text="🔥 Больше раздач", url=self.channel_url)],
                ]
            )
            await self._send_post(target, text_html, image, reply_markup=keyboard, filename="epic.jpg")

            if not dry_run:
                await self.storage.mark_free_game(game.key, game.title)
            published += 1
            last_title = game.title
            logger.info("Бесплатная игра опубликована: %s", game.title)
            await asyncio.sleep(2)

        if published == 0:
            return PublishResult("skipped", "free_games", detail="все активные раздачи уже публиковались")
        return PublishResult("published", "free_games", last_title, f"опубликовано: {published}")

    # ------------------------------------------------------------------ weekly poll
    async def send_weekly_poll(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("poll", self._publish_poll, dry_run=dry_run, chat_id=chat_id)

    async def _publish_poll(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        recent = await self.storage.recent_polls()
        poll = pick_poll(recent)
        question = str(poll["question"])
        options = [str(option) for option in poll["options"]]  # type: ignore[union-attr]
        target = self._target(dry_run=dry_run, chat_id=chat_id)

        await self.bot.send_poll(
            chat_id=target,
            question=question,
            options=options,
            is_anonymous=True,
            type="regular",
        )
        if not dry_run:
            await self.storage.mark_poll(question)
        logger.info("Опрос опубликован: %s", question)
        return PublishResult("published", "poll", question)

    # ------------------------------------------------------------------ weekly report (admin DM only)
    async def send_weekly_report(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        async with self._publish_lock:
            return await self._guarded("report", self._publish_report, dry_run=dry_run, chat_id=chat_id)

    async def _publish_report(self, *, dry_run: bool = False, chat_id: int | str | None = None) -> PublishResult:
        members = await self.bot.get_chat_member_count(self.settings.channel_chat_id)
        chat = await self.bot.get_chat(self.settings.channel_chat_id)
        history = await self.storage.stats_history()

        prev = int(history[-1]["subscribers"]) if history and "subscribers" in history[-1] else None
        growth: int | None = members - prev if prev is not None else None
        pct: float | None = (growth / prev * 100) if prev and growth is not None else None

        counts = await self.storage.published_counts_since(Storage.utc_iso_days_ago(7))
        if not dry_run:
            await self.storage.add_stats(members)

        now = self._now_local()
        lines = [
            "<b>📊 Еженедельный отчёт</b>",
            f"📅 {now.strftime('%d.%m.%Y')}",
            "",
            f"👥 <b>Подписчики:</b> {members}",
        ]
        if growth is not None:
            arrow = "📈" if growth >= 0 else "📉"
            pct_text = f" ({pct:+.1f}%)" if pct is not None else ""
            lines.append(f"{arrow} <b>Прирост за неделю:</b> {growth:+d}{pct_text}")
            lines.append(f"📊 <b>Было неделю назад:</b> {prev}")
        else:
            lines.append("📊 <b>Прирост:</b> нет данных (первый отчёт)")

        lines.extend(["", f"📝 <b>Канал:</b> {escape_html(chat.title or self.settings.channel_id)}", "", "🗂 <b>Постов за неделю:</b>"])
        labels = {
            "news": "Свежие новости",
            "global": "Мировые новости",
            "breaking": "Срочные новости",
            "memes": "Мемы",
            "tg": "Новости из Telegram",
            "discounts": "Скидки",
            "free_games": "Бесплатные игры",
        }
        total_posts = 0
        for kind, label in labels.items():
            count = counts.get(kind, 0)
            total_posts += count
            if count:
                lines.append(f"• {label}: {count}")
        if total_posts == 0:
            lines.append("• пока нет данных за последние 7 дней")
        else:
            lines.append(f"<b>Всего:</b> {total_posts}")

        lines.extend(["", "💡 <b>Рекомендации:</b>"])
        if growth is None:
            lines.append("ℹ️ Это первый отчёт — динамика появится через неделю.")
        elif growth >= 20:
            lines.append("✅ Отличный рост! Продолжай в том же духе.")
        elif growth >= 0:
            lines.append("⚠️ Стабильный рост. Попробуй вовлекающие опросы и посты.")
        else:
            lines.append("🚨 Отток подписчиков! Проверь контент и частоту публикаций.")
        lines.append("📈 Просмотры смотри в Telegram Analytics или TGStat.ru")

        # Отчёт уходит ТОЛЬКО админу в личку, никогда в канал
        await self.bot.send_message(
            chat_id=self.settings.admin_id,
            text="\n".join(lines),
            parse_mode="HTML",
        )
        logger.info("Еженедельный отчёт отправлен админу (подписчиков: %s)", members)
        return PublishResult("published", "report", detail=f"подписчиков: {members}, прирост: {growth:+d}" if growth is not None else f"подписчиков: {members}")
