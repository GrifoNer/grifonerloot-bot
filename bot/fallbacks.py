"""Текстовые заготовки на случай недоступности YandexGPT."""

from __future__ import annotations

from .models import DiscountItem, FreeGameItem, MemeItem, NewsItem


def fallback_news(item: NewsItem) -> str:
    if item.summary and len(item.summary) > 40:
        return f"📰 {item.title}\n\n{item.summary}"
    return f"📰 {item.title}"


def fallback_breaking(item: NewsItem) -> str:
    return fallback_news(item)


def fallback_discount(item: DiscountItem) -> str:
    return (
        f"🔥 {item.title} — скидка {item.discount_percent}%!\n\n"
        f"Сейчас игру можно купить за {item.sale_price} ₽ вместо {item.normal_price} ₽. "
        "Предложение действует ограниченное время."
    )


def fallback_free_game(item: FreeGameItem) -> str:
    return (
        f"🎁 {item.title} временно доступна бесплатно в Epic Games Store.\n\n"
        "Успейте добавить игру в библиотеку, пока идёт раздача."
    )


def fallback_meme(item: MemeItem) -> str:
    return f"😂 {item.title}"
