"""Модели данных источников."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .text_utils import normalize_key, normalize_url


@dataclass(slots=True)
class NewsItem:
    title: str
    summary: str
    link: str
    image: str | None = None
    source: str = ""
    dedup_key: str | None = None
    published_at: datetime | None = None
    full_text: str = ""
    score: float = 0.0

    @property
    def key(self) -> str:
        if self.dedup_key:
            return self.dedup_key
        return normalize_key(self.title) or normalize_url(self.link)


@dataclass(slots=True)
class DiscountItem:
    app_id: str
    title: str
    sale_price: str
    normal_price: str
    discount_percent: int
    steam_link: str
    image: str


@dataclass(slots=True)
class SteamDetails:
    meta: int | None
    genres: str
    release: str
    developers: str
    publishers: str = ""
    screenshots: list[str] = field(default_factory=list)
    type: str = ""
    recommendations: int = 0
    is_free: bool = False
    short_description: str = ""


@dataclass(slots=True)
class FreeGameItem:
    title: str
    description: str
    game_url: str
    image: str | None
    genres: str
    developer: str
    days_left: int | None
    end_date: str | None = None

    @property
    def key(self) -> str:
        return normalize_key(self.title)


@dataclass(slots=True)
class MemeItem:
    title: str
    link: str
    image: str

    @property
    def key(self) -> str:
        return normalize_url(self.link) or normalize_url(self.image) or normalize_key(self.title)
