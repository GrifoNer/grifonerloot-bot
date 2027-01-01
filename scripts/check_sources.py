"""Диагностика источников без публикации в канал и без обращения к Telegram API.

Запуск:  python scripts/check_sources.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import sources  # noqa: E402
from bot.http import HttpClient  # noqa: E402


def _line(text: str = "") -> None:
    print(text)


async def main() -> int:
    _line("=" * 72)
    _line("ПРОВЕРКА ИСТОЧНИКОВ (без публикации в канал)")
    _line("=" * 72)

    async with HttpClient() as client:
        # ---------------- DTF
        _line("\n📰 DTF RSS (новости):")
        try:
            news = await sources.get_dtf_news(client, limit=6)
            _line(f"  Найдено: {len(news)}")
            for item in news[:3]:
                _line(f"   • {item.title[:90]}")
                _line(f"     фото: {'да' if item.image else 'нет'} | {item.link[:80]}")
            breaking = sources.select_breaking_candidates(news)
            _line(f"  Кандидатов в срочные: {len(breaking)}")
            for item in breaking[:2]:
                _line(f"   ⚡ {item.title[:90]}")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

        # ---------------- Мировые новости (Reddit + резервные RSS)
        _line("\n🌍 Мировые новости (r/Games, при недоступности — резервные RSS):")
        try:
            reddit = await sources.get_global_news(client, limit=5)
            _line(f"  Найдено: {len(reddit)}")
            for item in reddit[:3]:
                _line(f"   • [{item.source}] {item.title[:90]}")
                _line(f"     фото: {'да' if item.image else 'нет'} | {item.link[:80]}")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

        # ---------------- Telegram channels
        _line("\n📱 Telegram-каналы:")
        for channel in ("igromania", "playground_ru", "steam_news_ru"):
            try:
                items = await sources.get_telegram_news(client, channel, limit=2)
                _line(f"  @{channel}: постов {len(items)}")
                for item in items[:1]:
                    _line(f"   • {item.title[:90]}")
                    _line(f"     фото: {'да' if item.image else 'нет'} | {item.link}")
            except Exception as exc:  # noqa: BLE001
                _line(f"  @{channel}: ❌ {exc}")

        # ---------------- Steam discounts
        _line("\n💸 Steam скидки:")
        try:
            discounts = await sources.get_discounts(client, limit=30)
            _line(f"  Найдено скидок: {len(discounts)}")
            for discount in sorted(discounts, key=lambda d: -d.discount_percent)[:5]:
                details = await sources.get_steam_details(client, discount.app_id)
                if details:
                    _line(
                        f"   • {discount.title[:50]} — -{discount.discount_percent}% "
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

        # ---------------- Memes
        _line("\n😂 Мемы (meme-api):")
        try:
            memes = await sources.get_memes(client, attempts=4)
            _line(f"  Получено: {len(memes)}")
            for meme in memes[:3]:
                _line(f"   • {meme.title[:80]}")
                _line(f"     {meme.image[:90]}")
        except Exception as exc:  # noqa: BLE001
            _line(f"  ❌ Ошибка: {exc}")

    _line("\n" + "=" * 72)
    _line("ГОТОВО. В канал ничего не отправлялось.")
    _line("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
