from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.triggers.interval import IntervalTrigger

from bot import fallbacks, polls, prompts
from bot.models import DiscountItem, FreeGameItem, MemeItem, NewsItem
from bot.schedule import JOB_SPECS, JOB_SPECS_BY_ID, describe_schedule

MSK = ZoneInfo("Europe/Moscow")


def _next(spec_id: str, start: datetime) -> datetime:
    spec = JOB_SPECS_BY_ID[spec_id]
    result = spec.trigger("Europe/Moscow").get_next_fire_time(None, start)
    assert result is not None
    return result.astimezone(MSK)


def test_schedule_expected_jobs():
    # Мемы, пересказ Telegram-каналов, Reddit-дайджест и отдельные «срочные» слоты
    # убраны из авто-расписания: свежие новости теперь ловит частый опрос лент.
    assert {spec.job_id for spec in JOB_SPECS} == {
        "news",
        "free_games",
        "report",
        "discounts",
        "poll",
    }


def test_news_job_is_frequent_interval():
    spec = JOB_SPECS_BY_ID["news"]
    trigger = spec.trigger("Europe/Moscow")
    assert isinstance(trigger, IntervalTrigger)
    assert trigger.interval.total_seconds() == 15 * 60
    assert spec.interval_minutes == 15


def test_schedule_next_fire_times():
    friday_10 = datetime(2027, 1, 1, 10, 0, tzinfo=MSK)  # пятница
    assert _next("report", friday_10) == datetime(2027, 1, 1, 18, 0, tzinfo=MSK)
    assert _next("free_games", friday_10) == datetime(2027, 1, 1, 10, 10, tzinfo=MSK)
    assert _next("discounts", friday_10) == datetime(2027, 1, 1, 19, 0, tzinfo=MSK)
    assert _next("poll", friday_10) == datetime(2027, 1, 1, 20, 0, tzinfo=MSK)

    # Скидки выходят только по понедельникам, средам и пятницам
    tuesday_10 = datetime(2027, 1, 5, 10, 0, tzinfo=MSK)
    assert _next("discounts", tuesday_10) == datetime(2027, 1, 6, 19, 0, tzinfo=MSK)
    assert "Пн, Ср, Пт" in describe_schedule()[list(JOB_SPECS_BY_ID).index("discounts")]


def test_describe_schedule_mentions_news_limits():
    from bot.config import Settings

    settings = Settings(
        bot_token="1:T",
        channel_id="@c",
        admin_id=1,
        yandex_api_key="k",
        yandex_folder_id="f",
        news_poll_minutes=20,
        news_min_interval_minutes=30,
        news_max_per_day=6,
        news_quiet_start=22,
        news_quiet_end=9,
    )
    lines = describe_schedule(settings)
    assert any("Каждые 20 мин." in line and "6/день" in line and "30 мин." in line for line in lines)
    assert any("22:00–09:00" in line for line in lines)
    assert not any("мем" in line.lower() for line in lines)


def test_prompts_contain_lengths_and_no_share_bait():
    news = NewsItem(title="Заголовок", summary="Описание", link="https://example.com")
    discount = DiscountItem(
        app_id="1",
        title="Игра",
        sale_price="100",
        normal_price="200",
        discount_percent=50,
        steam_link="https://store.steampowered.com/app/1/",
        image="https://example.com/img.jpg",
    )
    free = FreeGameItem(
        title="Игра",
        description="Описание",
        game_url="https://store.epicgames.com/ru/p/game",
        image=None,
        genres="Action",
        developer="Студия",
        days_left=3,
    )
    meme = MemeItem(title="Мем", link="https://reddit.com/x", image="https://i.redd.it/x.png")

    news_system, news_user = prompts.build_news_prompt(news)
    assert "45–75" in news_system
    assert "2–3 коротких абзаца" in news_system
    assert "Заголовок" in news_user and "Описание" in news_user
    assert "своими словами" in news_system
    assert "не копируй" in news_system.lower()

    # Полный текст статьи передаётся в промпт и не теряется
    full_news = NewsItem(
        title="Заголовок",
        summary="Краткое описание",
        link="https://example.com",
        full_text="Полный текст статьи с подробностями события.",
    )
    _, full_user = prompts.build_news_prompt(full_news)
    assert "Полный текст статьи с подробностями события." in full_user
    strict_system, _ = prompts.build_news_prompt(full_news, strict_rewrite=True)
    assert "слишком близка" in strict_system

    breaking_system, _ = prompts.build_breaking_prompt(news)
    assert "35–60" in breaking_system
    assert "Не используй слова «срочно», «важно», «только что»" in breaking_system

    discount_system, discount_user = prompts.build_discount_prompt(discount)
    assert "40–65" in discount_system
    assert "2 коротких абзаца" in discount_system
    assert "процентах" in discount_system and "цену" in discount_system
    assert "50%" in discount_user and "100 ₽" in discount_user and "200 ₽" in discount_user

    free_system, _ = prompts.build_free_game_prompt(free)
    assert "35–60" in free_system

    meme_system, _ = prompts.build_meme_prompt(meme)
    assert "20–50" in meme_system

    for system in (news_system, breaking_system, discount_system, free_system, meme_system):
        assert "Не добавляй @grifonerloot" in system
        assert "Скинь ему" not in system
        assert "рад это узнать" not in system
        assert "Намёк" not in system


def test_polls_have_valid_structure():
    assert len(polls.WEEKLY_POLLS) == 10
    for poll in polls.WEEKLY_POLLS:
        assert poll["question"]
        options = poll["options"]
        assert 2 <= len(options) <= 10
        assert len({str(option) for option in options}) == len(options)


def test_pick_poll_avoids_recent():
    all_questions = [str(poll["question"]) for poll in polls.WEEKLY_POLLS]
    recent = all_questions[:-1]
    for _ in range(20):
        chosen = polls.pick_poll(recent)
        assert chosen["question"] == all_questions[-1]
    # если все вопросы недавние — всё равно возвращаем опрос
    assert polls.pick_poll(all_questions) in polls.WEEKLY_POLLS


def test_fallbacks_are_not_empty_and_have_no_links():
    news = NewsItem(title="Заголовок", summary="Текст новости", link="https://example.com")
    items = [
        fallbacks.fallback_news(news),
        fallbacks.fallback_breaking(news),
        fallbacks.fallback_discount(
            DiscountItem("1", "Игра", "100", "200", 50, "https://store.steampowered.com/app/1/", "x")
        ),
        fallbacks.fallback_free_game(
            FreeGameItem("Игра", "Описание", "https://store.epicgames.com/ru/p/game", None, "Action", "Студия", 2)
        ),
        fallbacks.fallback_meme(MemeItem("Мем", "https://reddit.com/x", "https://i.redd.it/x.png")),
    ]
    for text in items:
        assert text.strip()
        assert "http" not in text
        assert "**" not in text
