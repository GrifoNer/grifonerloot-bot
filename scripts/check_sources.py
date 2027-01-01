"""Диагностика источников без публикации в канал и без обращения к Telegram API.

Запуск:  python scripts/check_sources.py
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import sources  # noqa: E402
from bot.http import HttpClient  # noqa: E402


def _line(text: str = "") -> None:
    print(text)


def _age(published_at: datetime | None, now: datetime) -> str:
    if published_at is None:
        return "нет даты"
    minutes = max(0, int((now - published_at).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин. назад"
    return f"{minutes // 60} ч. {minutes % 60} мин. назад"


async def main() -> int:
    now = datetime.now(timezone.utc)
    _line("=" * 72)
    _line("ПРОВЕРКА ИСТОЧНИКОВ (без публикации в канал)")
    _line("=" * 72)

    async with HttpClient() as client:
        # ---------------- Ленты новостей по отдельности
        _line("\n📰 Свежие новости — ленты по отдельности:")
        for feed in sources.NEWS_FEEDS:
            try:
                items = await sources._fetch_feed_items(client, feed, 8)
                fresh = [item for item in items if item.published_at]
                newest = max((item.published_at for item in fresh if item.published_at), default=None)
                _line(f"  {feed.name}: записей {len(items)}, с датой {len(fresh)}, свежайшая: {_age(newest, now)}")
                for item in fresh[:2]:
                    if sources.is_low_value_news(item):
                        reason = "шум"
                    elif not sources.is_interesting_news(item):
                        reason = "не широкая тема"
                    else:
                        reason = ""
                    mark = "⏭" if reason else "•"
                    _line(f"   {mark} [{_age(item.published_at, now)}] {item.title[:80]}")
                    _line(
                        f"       фото: {'да' if item.image else 'нет'} | "
                        f"{('отсев: ' + reason + ' | ') if reason else ''}{item.link[:80]}"
                    )
            except Exception as exc:  # noqa: BLE001
                _line(f"  {feed.name}: ❌ {exc}")

        # ---------------- Итоговый отбор
        _line("\n🏆 Итоговый список свежих кандидатов (как для публикации):")
        try:
            news = await sources.get_fresh_news(client, max_age_hours=12, limit=10)
            _line(f"  Кандидатов: {len(news)}")
            for item in news:
                _line(
                    f"   • [{item.source}] {item.title[:85]}\n"
                    f"     {_age(item.published_at, now)} | score={item.score} | "
                    f"фото: {'да' if item.image else 'нет'}"
                )
            _line("\n📄 Проверка полного текста статей (первые 3):")
            for item in news[:3]:
                text, image = await sources.fetch_article_content(client, item)
                _line(
                    f"   • [{item.source}] {item.title[:60]}: текста {len(text)} симв., "
                    f"og:image {'есть' if image else 'нет'}"
                )
                if text:
                    _line(f"     {text[:160].replace(chr(10), ' ')}…")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

        # ---------------- Steam discounts
        _line("\n💸 Steam скидки:")
        try:
            discounts = await sources.get_discounts(client, limit=30)
            _line(f"  Найдено скидок: {len(discounts)}")
            for discount in sorted(discounts, key=lambda d: -d.discount_percent)[:8]:
                details = await sources.get_steam_details(client, discount.app_id)
                if details:
                    ok = sources.is_popular_discount(discount.title, details)
                    _line(
                        f"   {'✅' if ok else '⏭'} {discount.title[:50]} — -{discount.discount_percent}% "
                        f"({discount.sale_price} ₽), {details.type}, "
                        f"Metacritic: {details.meta if details.meta is not None else 'нет'}, "
                        f"скриншотов: {len(details.screenshots)}, отзывов: {details.recommendations}"
                    )
                else:
                    _line(f"   • {discount.title[:50]} — -{discount.discount_percent}% (детали не получены)")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

        # ---------------- Epic free games
        _line("\n🎁 Epic Games (бесплатные игры):")
        try:
            games = await sources.get_epic_free_games(client)
            _line(f"  Активных раздач: {len(games)}")
            for game in games:
                _line(f"   • {game.title} | осталось дней: {game.days_left} | {game.game_url}")
                _line(f"     жанр: {game.genres} | разработчик: {game.developer}")
                _line(f"     фото: {'да' if game.image else 'нет'}")
            if not games:
                _line("  (сейчас активных раздач нет — это нормально)")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

    _line("\n" + "=" * 72)
    _line("ГОТОВО. В канал ничего не отправлялось.")
    _line("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
