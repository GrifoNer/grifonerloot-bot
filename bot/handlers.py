"""Админ-команды бота (только для ADMIN_ID)."""

from __future__ import annotations

import logging
from collections.abc import Callable

from aiogram import Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .config import Settings
from .publisher import PublishResult, Publisher
from .schedule import get_next_runs
from .text_utils import escape_html, truncate_text

logger = logging.getLogger(__name__)

POST_ALIASES: dict[str, str] = {
    "news": "publish_news",
    "global": "publish_global",
    "global_news": "publish_global",
    "world": "publish_global",
    "memes": "publish_memes",
    "meme": "publish_memes",
    "tg": "publish_tg",
    "tg_news": "publish_tg",
    "discounts": "publish_discounts",
    "discount": "publish_discounts",
    "sale": "publish_discounts",
    "free": "publish_free_games",
    "free_games": "publish_free_games",
    "epic": "publish_free_games",
    "breaking": "check_breaking",
    "breaking_news": "check_breaking",
    "poll": "send_weekly_poll",
    "report": "send_weekly_report",
}

ADMIN_HELP = """<b>Команды администратора</b>

<b>Публикация сейчас</b>
/post_now &lt;тип&gt; — опубликовать пост в канал
/preview &lt;тип&gt; — сгенерировать пост и прислать вам в личку (без публикации)

<b>Типы постов</b>
<code>news</code> — новости DTF
<code>global</code> — мировые новости (r/Games)
<code>memes</code> — мемы
<code>tg</code> — новости из Telegram-каналов
<code>discounts</code> — скидки Steam
<code>free</code> — бесплатные игры Epic Games
<code>breaking</code> — срочные новости
<code>poll</code> — еженедельный опрос
<code>report</code> — еженедельный отчёт

<b>Прочее</b>
/status — режим работы и ближайшие запуски
/stats — статистика канала (отчёт в личку, без сохранения)
/report — полный отчёт с сохранением статистики
/help — эта справка

Например: <code>/preview discounts</code> или <code>/post_now news</code>
"""


def _types_help() -> str:
    return ", ".join(sorted({"news", "global", "memes", "tg", "discounts", "free", "breaking", "poll", "report"}))


def _result_line(result: PublishResult) -> str:
    icons = {"published": "✅", "skipped": "⏭", "error": "❌"}
    icon = icons.get(result.status, "ℹ️")
    title = f" «{escape_html(truncate_text(result.title, 80))}»" if result.title else ""
    detail = f" — {escape_html(result.detail)}" if result.detail else ""
    return f"{icon} <b>{escape_html(result.post_type)}</b>{title}{detail}"


def setup_handlers(
    dp: Dispatcher,
    settings: Settings,
    publisher: Publisher,
    get_scheduler: Callable[[], AsyncIOScheduler | None],
) -> None:
    def is_admin(message: Message) -> bool:
        return bool(message.from_user and message.from_user.id == settings.admin_id)

    async def deny(message: Message) -> None:
        await message.answer("⛔ Команда доступна только администратору канала.")

    @dp.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        if is_admin(message):
            await message.answer(ADMIN_HELP, parse_mode="HTML")
        else:
            await message.answer(
                "Привет! Я бот-автопостер игрового канала @grifonerloot. "
                "Новости, скидки, мемы, раздачи и срочные новости выходят автоматически."
            )

    @dp.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if is_admin(message):
            await message.answer(ADMIN_HELP, parse_mode="HTML")
        else:
            await message.answer("Бот публикует посты в канале @grifonerloot. Команды доступны только администратору.")

    @dp.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if not is_admin(message):
            return await deny(message)
        scheduler = get_scheduler()
        running = bool(scheduler and scheduler.running)
        mode = "боевой (посты идут в канал)" if settings.posting_enabled else "безопасный (посты идут вам в личку)"
        lines = [
            "<b>⚙️ Статус бота</b>",
            f"Режим: {mode}",
            f"Планировщик: {'запущен' if running else 'остановлен'}",
            f"Часовой пояс: {escape_html(settings.timezone)}",
            f"Канал: <code>{escape_html(settings.channel_id)}</code>",
            f"Админ: <code>{settings.admin_id}</code>",
            "",
            "<b>Ближайшие запуски:</b>",
        ]
        next_runs = get_next_runs(scheduler, settings.timezone)
        if next_runs:
            for name, when in next_runs[:6]:
                lines.append(f"• {escape_html(name)} — <code>{escape_html(when)}</code>")
        else:
            lines.append("• нет данных (планировщик ещё не запущен)")
        await message.answer("\n".join(lines), parse_mode="HTML")

    @dp.message(Command("post_now"))
    async def cmd_post_now(message: Message, command: CommandObject) -> None:
        if not is_admin(message):
            return await deny(message)
        raw_type = (command.args or "").strip().lower()
        if not raw_type:
            await message.answer(f"Укажите тип поста: <code>/post_now news</code>\nДоступно: {_types_help()}", parse_mode="HTML")
            return
        method_name = POST_ALIASES.get(raw_type)
        if not method_name:
            await message.answer(f"Неизвестный тип «{escape_html(raw_type)}». Доступно: {_types_help()}", parse_mode="HTML")
            return
        await message.answer(f"⏳ Публикую <code>{escape_html(raw_type)}</code>…", parse_mode="HTML")
        method = getattr(publisher, method_name)
        result = await method(dry_run=False, chat_id=settings.channel_chat_id)
        await message.answer(_result_line(result), parse_mode="HTML")

    @dp.message(Command("preview"))
    async def cmd_preview(message: Message, command: CommandObject) -> None:
        if not is_admin(message):
            return await deny(message)
        raw_type = (command.args or "").strip().lower()
        if not raw_type:
            await message.answer(f"Укажите тип поста: <code>/preview discounts</code>\nДоступно: {_types_help()}", parse_mode="HTML")
            return
        method_name = POST_ALIASES.get(raw_type)
        if not method_name:
            await message.answer(f"Неизвестный тип «{escape_html(raw_type)}». Доступно: {_types_help()}", parse_mode="HTML")
            return
        await message.answer(f"🧪 Генерирую предпросмотр <code>{escape_html(raw_type)}</code>…", parse_mode="HTML")
        method = getattr(publisher, method_name)
        result = await method(dry_run=True, chat_id=settings.admin_id)
        await message.answer(_result_line(result), parse_mode="HTML")

    @dp.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not is_admin(message):
            return await deny(message)
        result = await publisher.send_weekly_report(dry_run=True)
        if result.status != "published":
            await message.answer(_result_line(result), parse_mode="HTML")

    @dp.message(Command("report"))
    async def cmd_report(message: Message) -> None:
        if not is_admin(message):
            return await deny(message)
        result = await publisher.send_weekly_report(dry_run=False)
        await message.answer(_result_line(result), parse_mode="HTML")
