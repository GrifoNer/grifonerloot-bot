"""Загрузка и валидация настроек из переменных окружения."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    """Ошибка конфигурации (не заданы или некорректны обязательные переменные)."""


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on", "да", "вкл"}


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"Переменная {name} должна быть целым числом, получено: {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw.replace(",", "."))
    except ValueError as exc:
        raise ConfigError(f"Переменная {name} должна быть числом, получено: {raw!r}") from exc


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    channel_id: str
    admin_id: int
    yandex_api_key: str
    yandex_folder_id: str
    channel_tag: str = "@grifonerloot"
    timezone: str = "Europe/Moscow"
    data_dir: Path = Path("data")
    yandex_model: str = "yandexgpt-lite"
    yandex_max_tokens: int = 800
    yandex_temperature: float = 0.7
    posting_enabled: bool = True
    log_level: str = "INFO"

    @property
    def channel_chat_id(self) -> int | str:
        """Числовой ID канала — int, @username — строка."""
        raw = self.channel_id.strip()
        try:
            return int(raw)
        except ValueError:
            return raw

    @property
    def yandex_model_uri(self) -> str:
        return f"gpt://{self.yandex_folder_id}/{self.yandex_model}"


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    """Читает .env (если есть) и переменные окружения, валидирует обязательные поля."""
    if env_file is not None:
        path = Path(env_file)
        if path.exists():
            load_dotenv(path, override=False)

    # На Bothost токен может приходить как BOT_TOKEN или как API_TOKEN — поддерживаем оба имени
    bot_token = _env("BOT_TOKEN") or _env("API_TOKEN")
    missing: list[str] = []
    if not bot_token:
        missing.append("BOT_TOKEN")
    missing.extend(
        name for name in ("CHANNEL_ID", "ADMIN_ID", "YANDEX_GPT_API_KEY", "FOLDER_ID") if not _env(name)
    )
    if missing:
        raise ConfigError(
            "Не заданы обязательные переменные окружения: "
            + ", ".join(missing)
            + ". Скопируйте .env.example в .env и заполните значения "
            "(или добавьте переменные в панели Bothost)."
        )

    admin_raw = _env("ADMIN_ID")
    try:
        admin_id = int(admin_raw)
    except ValueError as exc:
        raise ConfigError(f"ADMIN_ID должен быть числом (ваш Telegram ID), получено: {admin_raw!r}") from exc

    channel_id = _env("CHANNEL_ID")
    if not (channel_id.startswith("@") or channel_id.lstrip("-").isdigit()):
        raise ConfigError("CHANNEL_ID должен быть @username канала или числовым ID вида -1001234567890")

    data_dir = Path(_env("DATA_DIR", "data") or "data").expanduser()
    timezone = _env("TZ", "Europe/Moscow") or "Europe/Moscow"
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(
            f"Неизвестный часовой пояс TZ={timezone!r}. Пример правильного значения: Europe/Moscow"
        ) from exc
    channel_tag = _env("CHANNEL_TAG", "@grifonerloot") or "@grifonerloot"
    if channel_tag and not channel_tag.startswith("@"):
        channel_tag = "@" + channel_tag

    return Settings(
        bot_token=bot_token,
        channel_id=channel_id,
        admin_id=admin_id,
        yandex_api_key=_env("YANDEX_GPT_API_KEY"),
        yandex_folder_id=_env("FOLDER_ID"),
        channel_tag=channel_tag,
        timezone=timezone,
        data_dir=data_dir,
        yandex_model=_env("YANDEX_GPT_MODEL", "yandexgpt-lite") or "yandexgpt-lite",
        yandex_max_tokens=_env_int("YANDEX_GPT_MAX_TOKENS", 800),
        yandex_temperature=_env_float("YANDEX_GPT_TEMPERATURE", 0.7),
        posting_enabled=_env_bool("POSTING_ENABLED", True),
        log_level=_env("LOG_LEVEL", "INFO").upper() or "INFO",
    )
