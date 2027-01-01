"""Точка сборки приложения: бот, планировщик, зависимости."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .ai import AIClient
from .config import ConfigError, Settings, load_settings
from .handlers import setup_handlers
from .http import HttpClient
from .logging_setup import setup_logging
from .publisher import Publisher
from .schedule import build_scheduler, describe_schedule
from .storage import Storage
from .text_utils import escape_html

logger = logging.getLogger("grifonerloot")


async def _check_channel(bot: Bot, settings: Settings) -> list[str]:
    """Проверяет доступ к каналу и права бота. Возвращает список предупреждений для админа."""
    warnings: list[str] = []
    try:
        chat = await bot.get_chat(settings.channel_chat_id)
        logger.info("Канал: %s (id=%s)", chat.title, chat.id)
    except TelegramAPIError as exc:
        warnings.append(
            f"Не удалось получить информацию о канале {settings.channel_id}: {exc}. "
            "Проверьте CHANNEL_ID и что бот добавлен в канал."
        )
        return warnings

    try:
        member = await bot.get_chat_member(settings.channel_chat_id, bot.id)
        if member.status not in ("administrator", "creator"):
            warnings.append(
                "Бот не является администратором канала — публикации не будут работать. "
                "Добавьте бота в администраторы канала с правом публикации."
            )
    except TelegramAPIError as exc:
        logger.warning("Не удалось проверить права бота в канале: %s", exc)
    return warnings


async def _send_startup_message(
    bot: Bot,
    settings: Settings,
    scheduler: AsyncIOScheduler,
    *,
    username: str | None,
    warnings: list[str],
) -> None:
    mode = "боевой (посты идут в канал)" if settings.posting_enabled else "безопасный (посты приходят вам в личку)"
    lines = [
        "🚀 <b>Бот запущен</b>",
        f"Бот: @{escape_html(username or '')}",
        f"Канал: <code>{escape_html(settings.channel_id)}</code>",
        f"Часовой пояс: {escape_html(settings.timezone)}",
        f"Режим: {mode}",
        "",
        "<b>Расписание:</b>",
    ]
    lines.extend(f"• {escape_html(line)}" for line in describe_schedule(settings))
    if warnings:
        lines.extend(["", "<b>⚠️ Предупреждения:</b>"])
        lines.extend(f"• {escape_html(w)}" for w in warnings)
    try:
        await bot.send_message(chat_id=settings.admin_id, text="\n".join(lines), parse_mode="HTML")
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить стартовое сообщение админу: %s", exc)


async def run_bot(env_file: str = ".env") -> None:
    settings: Settings = load_settings(env_file)
    setup_logging(settings.log_level)
    logger.info("Запуск бота @grifonerloot (часовой пояс %s)", settings.timezone)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=None, link_preview_is_disabled=True),
    )
    dp = Dispatcher()
    http = HttpClient()

    scheduler: AsyncIOScheduler | None = None
    try:
        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError as exc:
            raise ConfigError("BOT_TOKEN неверный или отозван. Проверьте токен в BotFather.") from exc

        storage = Storage(settings.data_dir)
        ai = AIClient(http, settings)
        publisher = Publisher(bot=bot, settings=settings, http=http, storage=storage, ai=ai)

        scheduler_holder: dict[str, AsyncIOScheduler | None] = {"scheduler": None}
        setup_handlers(dp, settings, publisher, lambda: scheduler_holder["scheduler"])

        scheduler = build_scheduler(publisher, settings)
        scheduler_holder["scheduler"] = scheduler

        warnings = await _check_channel(bot, settings)
        scheduler.start()
        logger.info("Планировщик запущен, задач: %s", len(scheduler.get_jobs()))
        for line in describe_schedule(settings):
            logger.info("  • %s", line)

        await _send_startup_message(bot, settings, scheduler, username=me.username, warnings=warnings)
        logger.info("Бот запущен: https://t.me/%s", me.username)

        await dp.start_polling(bot)
    finally:
        if scheduler is not None and scheduler.running:
            scheduler.shutdown(wait=False)
        await http.close()
        await bot.session.close()
        logger.info("Бот остановлен, ресурсы освобождены")
