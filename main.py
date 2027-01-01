"""Точка входа для Bothost / локального запуска / Docker: `python main.py`."""

from __future__ import annotations

import asyncio
import sys

from bot.app import run_bot
from bot.config import ConfigError
from bot.logging_setup import setup_logging


def main() -> int:
    setup_logging("INFO")
    try:
        asyncio.run(run_bot())
    except ConfigError as exc:
        print(f"❌ Ошибка конфигурации: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Бот остановлен.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
