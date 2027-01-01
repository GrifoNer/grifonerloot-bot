from datetime import datetime
from zoneinfo import ZoneInfo

from bot import fallbacks, polls, prompts
from bot.models import DiscountItem, FreeGameItem, MemeItem, NewsItem
from bot.schedule import JOB_SPECS, JOB_SPECS_BY_ID

MSK = ZoneInfo("Europe/Moscow")


def _next(spec_id: str, start: datetime) -> datetime:
    spec = JOB_SPECS_BY_ID[spec_id]
    result = spec.trigger("Europe/Moscow").get_next_fire_time(None, start)
    assert result is not None
    return result.astimezone(MSK)


def test_schedule_expected_jobs():
    assert {spec.job_id for spec in JOB_SPECS} == {
        "news",
        "global",
        "memes",
        "tg",
        "free_games",
        "report",
        "discounts",
        "poll",
        "breaking",
    }


def test_schedule_next_fire_times():
    friday_10 = datetime(2027, 1, 1, 10, 0, tzinfo=MSK)  # пятница
    assert _next("news", friday_10) == datetime(2027, 1, 1, 12, 0, tzinfo=MSK)
    assert _next("global", friday_10) == datetime(2027, 1, 1, 14, 0, tzinfo=MSK)
    assert _next("memes", friday_10) == datetime(2027, 1, 1, 15, 0, tzinfo=MSK)
    assert _next("tg", friday_10) == datetime(2027, 1, 1, 16, 0, tzinfo=MSK)
    assert _next("report", friday_10) == datetime(2027, 1, 1, 18, 0, tzinfo=MSK)
    assert _next("free_games", friday_10) == datetime(2027, 1, 7, 18, 0, tzinfo=MSK)
    assert _next("discounts", friday_10) == datetime(2027, 1, 1, 19, 0, tzinfo=MSK)
    assert _next("poll", friday_10) == datetime(2027, 1, 1, 20, 0, tzinfo=MSK)
    assert _next("breaking", friday_10) == datetime(2027, 1, 1, 10, 5, tzinfo=MSK)


def test_breaking_avoids_main_post_minutes():
    # :05/:35 не пересекаются с основным расписанием (все основные посты в :00)
    spec = JOB_SPECS_BY_ID["breaking"]
    assert spec.trigger_kwargs == {"minute": "5,35"}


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
    assert "150–250" in news_system
    assert "Заголовок" in news_user and "Описание" in news_user

    breaking_system, _ = prompts.build_breaking_prompt(news)
    assert "80–120" in breaking_system
    assert "Не используй слова «срочно», «важно», «только что»" in breaking_system

    discount_system, discount_user = prompts.build_discount_prompt(discount)
    assert "100–140" in discount_system
    assert "процентах" in discount_system and "цену" in discount_system
    assert "50%" in discount_user and "100 ₽" in discount_user and "200 ₽" in discount_user

    free_system, _ = prompts.build_free_game_prompt(free)
    assert "80–120" in free_system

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
