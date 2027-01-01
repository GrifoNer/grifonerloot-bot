"""Расписание задач APScheduler."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import Settings
from .publisher import Publisher

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class JobSpec:
    job_id: str
    name: str
    method: str
    trigger_kwargs: dict[str, Any]
    description: str

    def trigger(self, timezone: str) -> CronTrigger:
        return CronTrigger(timezone=timezone, **self.trigger_kwargs)


JOB_SPECS: tuple[JobSpec, ...] = (
    JobSpec(
        "news",
        "Новости DTF",
        "publish_news",
        {"hour": 12, "minute": 0},
        "Ежедневно 12:00 — новости DTF",
    ),
    JobSpec(
        "global",
        "Мировые новости (r/Games)",
        "publish_global",
        {"hour": 14, "minute": 0},
        "Ежедневно 14:00 — мировые новости (r/Games)",
    ),
    JobSpec(
        "memes",
        "Мемы",
        "publish_memes",
        {"day_of_week": "mon,wed,fri", "hour": 15, "minute": 0},
        "Пн / Ср / Пт 15:00 — игровые мемы",
    ),
    JobSpec(
        "tg",
        "Новости из Telegram",
        "publish_tg",
        {"hour": 16, "minute": 0},
        "Ежедневно 16:00 — новости из Telegram-каналов (ротация)",
    ),
    JobSpec(
        "free_games",
        "Бесплатные игры Epic Games",
        "publish_free_games",
        {"day_of_week": "thu", "hour": 18, "minute": 0},
        "Чт 18:00 — бесплатные игры Epic Games",
    ),
    JobSpec(
        "report",
        "Еженедельный отчёт админу",
        "send_weekly_report",
        {"day_of_week": "fri", "hour": 18, "minute": 0},
        "Пт 18:00 — еженедельный отчёт (только админу в личку)",
    ),
    JobSpec(
        "discounts",
        "Скидки Steam",
        "publish_discounts",
        {"hour": 19, "minute": 0},
        "Ежедневно 19:00 — скидки Steam (альбом + карточка игры)",
    ),
    JobSpec(
        "poll",
        "Еженедельный опрос",
        "send_weekly_poll",
        {"day_of_week": "fri", "hour": 20, "minute": 0},
        "Пт 20:00 — анонимный опрос в канале",
    ),
    JobSpec(
        "breaking",
        "Срочные новости",
        "check_breaking",
        {"minute": "5,35"},
        "Каждый час в :05 и :35 — срочные новости",
    ),
)

JOB_SPECS_BY_ID = {spec.job_id: spec for spec in JOB_SPECS}


def describe_schedule() -> list[str]:
    return [spec.description for spec in JOB_SPECS]


async def run_job(publisher: Publisher, spec: JobSpec, settings: Settings) -> None:
    """Обёртка для плановых задач: лог, dry-run при POSTING_ENABLED=false, уведомление об ошибке."""
    dry_run = not settings.posting_enabled
    logger.info("▶ Задача «%s» (dry_run=%s)", spec.name, dry_run)
    method = getattr(publisher, spec.method)
    try:
        result = await method(dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Задача %s упала: %s", spec.job_id, exc)
        await publisher.notify_error(f"Задача {spec.job_id}: {exc}")
        return
    logger.info("✓ Задача %s: %s", spec.job_id, result.short())


def build_scheduler(publisher: Publisher, settings: Settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(
        timezone=ZoneInfo(settings.timezone),
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 600},
    )
    for spec in JOB_SPECS:
        scheduler.add_job(
            partial(run_job, publisher, spec, settings),
            trigger=spec.trigger(settings.timezone),
            id=spec.job_id,
            name=spec.name,
            replace_existing=True,
        )
    return scheduler


def get_next_runs(scheduler: AsyncIOScheduler | None, timezone: str) -> list[tuple[str, str]]:
    """Список (название задачи, время следующего запуска) по возрастанию времени."""
    if scheduler is None:
        return []
    tz = ZoneInfo(timezone)
    rows: list[tuple[Any, str, str]] = []
    for job in scheduler.get_jobs():
        next_run = getattr(job, "next_run_time", None)
        if next_run is None:
            continue
        rows.append((next_run, job.name or job.id, next_run.astimezone(tz).strftime("%d.%m %H:%M")))
    rows.sort(key=lambda row: row[0])
    return [(name, when) for _, name, when in rows]
