"""Расписание задач APScheduler."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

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
    interval_minutes: int | None = None

    def trigger(self, timezone: str) -> CronTrigger | IntervalTrigger:
        if self.interval_minutes is not None:
            return IntervalTrigger(minutes=self.interval_minutes, timezone=timezone)
        return CronTrigger(timezone=timezone, **self.trigger_kwargs)


JOB_SPECS: tuple[JobSpec, ...] = (
    JobSpec(
        "news",
        "Свежие новости (авто)",
        "publish_news",
        {},
        "Каждые 15 минут — автопостинг свежих новостей",
        interval_minutes=15,
    ),
    JobSpec(
        "free_games",
        "Бесплатные игры Epic Games",
        "publish_free_games",
        {"minute": 10},
        "Каждый час в :10 — проверка бесплатных раздач Epic Games",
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
        {"day_of_week": "mon,wed,fri", "hour": 19, "minute": 0},
        "Пн, Ср, Пт 19:00 — скидки Steam на известные игры (альбом + карточка)",
    ),
    JobSpec(
        "poll",
        "Еженедельный опрос",
        "send_weekly_poll",
        {"day_of_week": "fri", "hour": 20, "minute": 0},
        "Пт 20:00 — анонимный опрос в канале",
    ),
)

JOB_SPECS_BY_ID = {spec.job_id: spec for spec in JOB_SPECS}


def describe_schedule(settings: Settings | None = None) -> list[str]:
    lines: list[str] = []
    for spec in JOB_SPECS:
        if spec.job_id == "news":
            interval = settings.news_poll_minutes if settings else (spec.interval_minutes or 15)
            if settings:
                limits = (
                    f"лимит {settings.news_max_per_day}/день, интервал {settings.news_min_interval_minutes} мин., "
                    f"тихие часы {settings.news_quiet_start:02d}:00–{settings.news_quiet_end:02d}:00"
                )
            else:
                limits = "лимит 4/день, интервал 210 мин., тихие часы 23:00–09:00"
            lines.append(f"Каждые {interval} мин. — свежие новости из игровых лент ({limits})")
        else:
            lines.append(spec.description)
    return lines


async def run_job(publisher: Publisher, spec: JobSpec, settings: Settings) -> None:
    """Обёртка для плановых задач: лог, dry-run при POSTING_ENABLED=false, уведомление об ошибке."""
    dry_run = not settings.posting_enabled
    logger.info("▶ Задача «%s» (dry_run=%s)", spec.name, dry_run)
    method = getattr(publisher, spec.method)
    try:
        if spec.job_id == "news":
            result = await publisher.publish_news(dry_run=dry_run, scheduled=True)
        else:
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
        trigger: CronTrigger | IntervalTrigger
        if spec.job_id == "news":
            trigger = IntervalTrigger(minutes=settings.news_poll_minutes, timezone=ZoneInfo(settings.timezone))
        else:
            trigger = spec.trigger(settings.timezone)
        scheduler.add_job(
            partial(run_job, publisher, spec, settings),
            trigger=trigger,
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
