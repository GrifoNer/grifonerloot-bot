"""Персистентное хранилище истории публикаций (data/state.json)."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_STATE: dict[str, Any] = {
    "published": {},
    "discounts": {},
    "free_games": {},
    "stats": [],
    "polls": {"recent": []},
}

# Сколько записей хранить по каждому типу постов
PUBLISHED_LIMITS = {
    "news": 400,
    "global": 400,
    "breaking": 600,
    "memes": 300,
    "tg": 300,
}
DISCOUNTS_LIMIT = 100
FREE_GAMES_LIMIT = 100
STATS_LIMIT = 12
RECENT_POLLS_LIMIT = 5


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Storage:
    """JSON-хранилище с атомарной записью и asyncio-локом."""

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "state.json"
        self._lock = asyncio.Lock()
        self._state: dict[str, Any] = self._load()

    # ------------------------------------------------------------------ load/save
    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return copy.deepcopy(DEFAULT_STATE)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("state.json должен содержать объект")
        except Exception as exc:  # noqa: BLE001
            backup = self.path.with_name(f"state.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
            try:
                os.replace(self.path, backup)
                logger.error("Повреждён %s (%s). Резервная копия: %s", self.path, exc, backup)
            except OSError:
                logger.exception("Не удалось сохранить резервную копию повреждённого state.json")
            return copy.deepcopy(DEFAULT_STATE)

        state = copy.deepcopy(DEFAULT_STATE)
        for key in ("published", "discounts", "free_games", "polls"):
            if isinstance(raw.get(key), dict):
                state[key] = raw[key]
        if isinstance(raw.get("stats"), list):
            state["stats"] = raw["stats"]
        if not isinstance(state["polls"].get("recent"), list):
            state["polls"]["recent"] = []
        return state

    def _save_sync(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    async def _save(self) -> None:
        await asyncio.to_thread(self._save_sync)

    # ------------------------------------------------------------------ published
    async def is_published(self, kind: str, key: str) -> bool:
        if not key:
            return False
        return key in (self._state["published"].get(kind) or {})

    async def mark_published(self, kind: str, key: str, title: str = "") -> None:
        if not key:
            return
        limit = PUBLISHED_LIMITS.get(kind, 300)
        async with self._lock:
            bucket = self._state["published"].setdefault(kind, {})
            # Перезаписываем, чтобы запись считалась самой свежей
            bucket.pop(key, None)
            bucket[key] = {"title": title[:300], "published_at": _utc_now_iso()}
            if len(bucket) > limit:
                # dict сохраняет порядок вставки — удаляем самые старые
                for old_key in list(bucket.keys())[: len(bucket) - limit]:
                    bucket.pop(old_key, None)
            await self._save()

    async def published_keys(self, kind: str) -> set[str]:
        return set((self._state["published"].get(kind) or {}).keys())

    async def recent_titles(self, kinds: tuple[str, ...] | None = None, per_kind: int = 120) -> list[str]:
        """Заголовки последних публикаций — для нечёткой проверки дублей между источниками."""
        selected = kinds or ("news", "global", "breaking", "tg")
        titles: list[str] = []
        for kind in selected:
            bucket = self._state["published"].get(kind) or {}
            for entry in list(bucket.values())[-per_kind:]:
                title = str(entry.get("title") or "").strip()
                if title:
                    titles.append(title)
        return titles

    async def last_published_at(self, kind: str) -> datetime | None:
        """Время последней публикации указанного типа (UTC) или None."""
        bucket = self._state["published"].get(kind) or {}
        latest: datetime | None = None
        for entry in bucket.values():
            raw = entry.get("published_at")
            if not raw:
                continue
            try:
                parsed = datetime.fromisoformat(str(raw))
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            parsed = parsed.astimezone(timezone.utc)
            if latest is None or parsed > latest:
                latest = parsed
        return latest

    # ------------------------------------------------------------------ discounts
    async def discounts_snapshot(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._state.get("discounts") or {})

    async def mark_discount(self, app_id: str, title: str) -> None:
        async with self._lock:
            discounts = self._state.setdefault("discounts", {})
            discounts.pop(str(app_id), None)
            discounts[str(app_id)] = {"title": title[:300], "published_at": _utc_now_iso()}
            if len(discounts) > DISCOUNTS_LIMIT:
                ordered = sorted(discounts.items(), key=lambda kv: kv[1].get("published_at", ""))
                self._state["discounts"] = dict(ordered[-DISCOUNTS_LIMIT:])
            await self._save()

    # ------------------------------------------------------------------ free games
    async def is_free_game_published(self, key: str) -> bool:
        return key in (self._state.get("free_games") or {})

    async def mark_free_game(self, key: str, title: str) -> None:
        if not key:
            return
        async with self._lock:
            games = self._state.setdefault("free_games", {})
            games.pop(key, None)
            games[key] = {"title": title[:300], "published_at": _utc_now_iso()}
            if len(games) > FREE_GAMES_LIMIT:
                ordered = sorted(games.items(), key=lambda kv: kv[1].get("published_at", ""))
                self._state["free_games"] = dict(ordered[-FREE_GAMES_LIMIT:])
            await self._save()

    # ------------------------------------------------------------------ stats
    async def stats_history(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._state.get("stats") or [])

    async def add_stats(self, subscribers: int) -> None:
        async with self._lock:
            history = self._state.setdefault("stats", [])
            history.append(
                {
                    "date": datetime.now().strftime("%Y-%m-%d"),
                    "subscribers": int(subscribers),
                    "recorded_at": _utc_now_iso(),
                }
            )
            self._state["stats"] = history[-STATS_LIMIT:]
            await self._save()

    async def published_counts_since(self, since_utc_iso: str) -> dict[str, int]:
        """Сколько постов каждого типа вышло с указанного момента (UTC ISO)."""
        counts: dict[str, int] = {}
        for kind, bucket in (self._state.get("published") or {}).items():
            counts[kind] = counts.get(kind, 0) + sum(
                1 for entry in bucket.values() if str(entry.get("published_at", "")) >= since_utc_iso
            )
        for kind in ("discounts", "free_games"):
            bucket = self._state.get(kind) or {}
            counts[kind] = counts.get(kind, 0) + sum(
                1 for entry in bucket.values() if str(entry.get("published_at", "")) >= since_utc_iso
            )
        return counts

    # ------------------------------------------------------------------ polls
    async def recent_polls(self) -> list[str]:
        return list((self._state.get("polls") or {}).get("recent") or [])

    async def mark_poll(self, question: str) -> None:
        async with self._lock:
            recent = self._state.setdefault("polls", {}).setdefault("recent", [])
            if question in recent:
                recent.remove(question)
            recent.append(question)
            self._state["polls"]["recent"] = recent[-RECENT_POLLS_LIMIT:]
            await self._save()

    @staticmethod
    def utc_iso_days_ago(days: int) -> str:
        return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
