import asyncio
import json
from pathlib import Path

from bot.storage import Storage


def run(coro):
    return asyncio.run(coro)


def test_state_created_and_persisted(tmp_path: Path):
    storage = Storage(tmp_path)
    assert (tmp_path / "state.json").exists() is False  # файл создаётся при первой записи

    run(storage.mark_published("news", "ключ1", "Заголовок 1"))
    assert run(storage.is_published("news", "ключ1")) is True
    assert run(storage.is_published("news", "ключ2")) is False

    reloaded = Storage(tmp_path)
    assert run(reloaded.is_published("news", "ключ1")) is True
    data = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert data["published"]["news"]["ключ1"]["title"] == "Заголовок 1"


def test_discount_history_and_trim(tmp_path: Path):
    storage = Storage(tmp_path)
    run(storage.mark_discount("10", "Игра 10"))
    snap = run(storage.discounts_snapshot())
    assert "10" in snap and snap["10"]["title"] == "Игра 10"

    # Проверяем ограничение размера истории
    for index in range(1, 110):
        run(storage.mark_discount(str(index), f"Игра {index}"))
    # Повторная публикация той же игры делает запись свежей
    run(storage.mark_discount("10", "Игра 10"))
    snap = run(storage.discounts_snapshot())
    assert len(snap) == 100
    assert "10" in snap
    assert "1" not in snap  # самые старые записи вытеснены
    assert snap["10"]["title"] == "Игра 10"


def test_free_games_and_polls(tmp_path: Path):
    storage = Storage(tmp_path)
    assert run(storage.is_free_game_published("payday 3")) is False
    run(storage.mark_free_game("payday 3", "PAYDAY 3"))
    assert run(storage.is_free_game_published("payday 3")) is True
    assert run(storage.is_free_game_published("другая")) is False

    run(storage.mark_poll("Вопрос 1"))
    run(storage.mark_poll("Вопрос 2"))
    run(storage.mark_poll("Вопрос 3"))
    run(storage.mark_poll("Вопрос 4"))
    run(storage.mark_poll("Вопрос 5"))
    run(storage.mark_poll("Вопрос 6"))
    recent = run(storage.recent_polls())
    assert len(recent) == 5
    assert "Вопрос 1" not in recent
    assert recent[-1] == "Вопрос 6"


def test_stats_and_counts(tmp_path: Path):
    storage = Storage(tmp_path)
    run(storage.add_stats(100))
    run(storage.add_stats(120))
    history = run(storage.stats_history())
    assert [item["subscribers"] for item in history] == [100, 120]

    run(storage.mark_published("news", "a", "A"))
    run(storage.mark_published("news", "b", "B"))
    run(storage.mark_published("breaking", "c", "C"))
    run(storage.mark_discount("42", "Game"))
    run(storage.mark_free_game("game", "Game"))

    counts = run(storage.published_counts_since(Storage.utc_iso_days_ago(1)))
    assert counts["news"] == 2
    assert counts["breaking"] == 1
    assert counts["discounts"] == 1
    assert counts["free_games"] == 1

    old = run(storage.published_counts_since("2999-01-01T00:00:00+00:00"))
    assert all(value == 0 for value in old.values())


def test_corrupt_state_is_backed_up(tmp_path: Path):
    (tmp_path / "state.json").write_text("{невалидный json", encoding="utf-8")
    storage = Storage(tmp_path)
    assert run(storage.is_published("news", "x")) is False
    backups = list(tmp_path.glob("state.corrupt-*.json"))
    assert len(backups) == 1
