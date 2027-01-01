import asyncio

import pytest

from bot.ai import AIClient
from bot.config import ConfigError, Settings, load_settings
from bot.downloader import download_image, is_supported_image, proxy_image_url
from bot.http import BinaryResponse, HttpError
from bot.models import NewsItem

JPEG = b"\xff\xd8\xff" + b"0" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 2000
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000


def make_settings(**overrides):
    data = dict(
        bot_token="123:TEST",
        channel_id="@grifonerloot",
        admin_id=42,
        yandex_api_key="test-key",
        yandex_folder_id="folder",
    )
    data.update(overrides)
    return Settings(**data)


def test_load_settings_requires_vars(monkeypatch):
    for name in ("BOT_TOKEN", "API_TOKEN", "CHANNEL_ID", "ADMIN_ID", "YANDEX_GPT_API_KEY", "FOLDER_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError) as exc:
        load_settings(env_file=None)
    assert "BOT_TOKEN" in str(exc.value)


def test_load_settings_accepts_api_token_alias(monkeypatch):
    for name in ("BOT_TOKEN", "API_TOKEN", "CHANNEL_ID", "ADMIN_ID", "YANDEX_GPT_API_KEY", "FOLDER_ID"):
        monkeypatch.delenv(name, raising=False)
    env = {
        "API_TOKEN": "123:ALIAS",
        "CHANNEL_ID": "@grifonerloot",
        "ADMIN_ID": "42",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings = load_settings(env_file=None)
    assert settings.bot_token == "123:ALIAS"


def test_load_settings_parses(monkeypatch):
    env = {
        "BOT_TOKEN": "123:TEST",
        "CHANNEL_ID": "-1001234567890",
        "ADMIN_ID": "42",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
        "YANDEX_GPT_MODEL": "yandexgpt",
        "YANDEX_GPT_MAX_TOKENS": "900",
        "YANDEX_GPT_TEMPERATURE": "0,5",
        "POSTING_ENABLED": "false",
        "CHANNEL_TAG": "grifonerloot",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings = load_settings(env_file=None)
    assert settings.channel_chat_id == -1001234567890
    assert settings.admin_id == 42
    assert settings.yandex_model_uri == "gpt://folder/yandexgpt"
    assert settings.yandex_max_tokens == 900
    assert settings.yandex_temperature == 0.5
    assert settings.posting_enabled is False
    assert settings.channel_tag == "@grifonerloot"


def test_load_settings_rejects_bad_admin(monkeypatch):
    env = {
        "BOT_TOKEN": "123:TEST",
        "CHANNEL_ID": "@grifonerloot",
        "ADMIN_ID": "not-a-number",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        load_settings(env_file=None)


def test_load_settings_news_pipeline_vars(monkeypatch):
    env = {
        "BOT_TOKEN": "123:TEST",
        "CHANNEL_ID": "@grifonerloot",
        "ADMIN_ID": "42",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
        "NEWS_POLL_MINUTES": "20",
        "NEWS_MIN_INTERVAL_MINUTES": "60",
        "NEWS_MAX_AGE_HOURS": "6",
        "NEWS_MAX_PER_DAY": "5",
        "NEWS_QUIET_START": "22",
        "NEWS_QUIET_END": "9",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings = load_settings(env_file=None)
    assert settings.news_poll_minutes == 20
    assert settings.news_min_interval_minutes == 60
    assert settings.news_max_age_hours == 6
    assert settings.news_max_per_day == 5
    assert settings.news_quiet_start == 22
    assert settings.news_quiet_end == 9


def test_news_pipeline_defaults():
    settings = make_settings()
    assert settings.news_poll_minutes == 15
    assert settings.news_min_interval_minutes == 210
    assert settings.news_max_age_hours == 12
    assert settings.news_max_per_day == 4
    assert settings.news_quiet_start == 23
    assert settings.news_quiet_end == 9


def test_load_settings_rejects_bad_news_values(monkeypatch):
    base = {
        "BOT_TOKEN": "123:TEST",
        "CHANNEL_ID": "@grifonerloot",
        "ADMIN_ID": "42",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
    }
    for name, value in base.items():
        monkeypatch.setenv(name, value)
    for env_name, bad_value in (
        ("NEWS_POLL_MINUTES", "0"),
        ("NEWS_MAX_PER_DAY", "0"),
        ("NEWS_QUIET_START", "24"),
        ("NEWS_QUIET_END", "-1"),
    ):
        monkeypatch.setenv(env_name, bad_value)
        with pytest.raises(ConfigError) as exc:
            load_settings(env_file=None)
        assert env_name in str(exc.value)
        monkeypatch.delenv(env_name, raising=False)


def test_load_settings_rejects_bad_timezone(monkeypatch):
    env = {
        "BOT_TOKEN": "123:TEST",
        "CHANNEL_ID": "@grifonerloot",
        "ADMIN_ID": "42",
        "YANDEX_GPT_API_KEY": "key",
        "FOLDER_ID": "folder",
        "TZ": "Mars/Olympus",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as exc:
        load_settings(env_file=None)
    assert "TZ" in str(exc.value)


def test_is_supported_image():
    assert is_supported_image(JPEG)
    assert is_supported_image(PNG)
    assert is_supported_image(b"GIF89a" + b"0" * 100)
    assert is_supported_image(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"0" * 100)
    assert not is_supported_image(MP4)
    assert not is_supported_image(b"<html>error</html>")
    assert not is_supported_image(b"")


def test_proxy_image_url_quotes():
    url = "https://leonardo.osnova.io/abc/-/resize/1300/?x=1"
    proxied = proxy_image_url(url)
    assert proxied.startswith("https://wsrv.nl/?url=https%3A%2F%2Fleonardo.osnova.io")
    assert "x%3D1" in proxied


class _FakeHttp:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def get_bytes(self, url, **kwargs):
        self.calls.append(url)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return BinaryResponse(data=item, content_type="image/jpeg", status=200, url=url)


def test_download_image_uses_proxy_first_for_dtf():
    fake = _FakeHttp([JPEG])
    result = asyncio.run(download_image(fake, "https://leonardo.osnova.io/pic.jpg"))
    assert result == JPEG
    assert fake.calls[0].startswith("https://wsrv.nl/?url=")


def test_download_image_rejects_non_image():
    fake = _FakeHttp([MP4, MP4])
    result = asyncio.run(download_image(fake, "https://example.com/video.mp4"))
    assert result is None


def test_download_image_falls_back_to_proxy_after_403():
    fake = _FakeHttp([HttpError("403", status=403), JPEG])
    result = asyncio.run(download_image(fake, "https://example.com/pic.jpg"))
    assert result == JPEG
    assert len(fake.calls) == 2
    assert fake.calls[1].startswith("https://wsrv.nl/?url=")


class _FakeAiHttp:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def post_json(self, url, payload, **kwargs):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_ai_cleans_response_and_sends_payload():
    http = _FakeAiHttp(
        [
            {
                "result": {
                    "alternatives": [
                        {"message": {"text": "СРОЧНО: **Отличная новость!** https://example.com #игры"}}
                    ]
                }
            }
        ]
    )
    settings = make_settings()
    ai = AIClient(http, settings)
    item = NewsItem(title="Заголовок", summary="Описание", link="https://example.com")
    text = asyncio.run(ai.generate_news(item))
    assert text == "Отличная новость!"
    assert http.calls == 1


def test_ai_returns_none_on_auth_error_without_retry():
    http = _FakeAiHttp([HttpError("401", status=401, body="Unauthorized")])
    ai = AIClient(http, make_settings())
    item = NewsItem(title="Заголовок", summary="Описание", link="https://example.com")
    assert asyncio.run(ai.generate_news(item)) is None
    assert http.calls == 1
