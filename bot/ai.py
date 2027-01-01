"""Клиент YandexGPT (асинхронный, с повторами и очисткой ответа)."""

from __future__ import annotations

import asyncio
import logging

from . import prompts
from .config import Settings
from .http import HttpClient, HttpError
from .models import DiscountItem, FreeGameItem, MemeItem, NewsItem
from .text_utils import clean_ai_text, is_too_similar, similarity_ratio, trim_to_sentences

logger = logging.getLogger(__name__)

YANDEX_GPT_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"

# Жёсткие ограничители длины: пост должен оставаться коротким, даже если модель не послушалась промпт.
NEWS_MAX_CHARS = 600
FACTS_MAX_CHARS = 600
DISCOUNT_MAX_CHARS = 500
FREE_GAME_MAX_CHARS = 450
BREAKING_MAX_CHARS = 500
MEME_MAX_CHARS = 250


class AIClient:
    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_retries: int = 3,
        temperature: float | None = None,
    ) -> str | None:
        payload = {
            "modelUri": self._settings.yandex_model_uri,
            "completionOptions": {
                "stream": False,
                "temperature": self._settings.yandex_temperature if temperature is None else temperature,
                "maxTokens": self._settings.yandex_max_tokens,
            },
            "messages": [
                {"role": "system", "text": system_prompt},
                {"role": "user", "text": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Api-Key {self._settings.yandex_api_key}",
        }

        last_error: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                data = await self._http.post_json(YANDEX_GPT_URL, payload, headers=headers, retries=1, timeout=45)
                alternatives = (((data or {}).get("result") or {}).get("alternatives") or [])
                if not alternatives:
                    logger.error("YandexGPT вернул пустой ответ: %s", str(data)[:300])
                    return None
                text = str(((alternatives[0].get("message") or {}).get("text")) or "").strip()
                return text or None
            except HttpError as exc:
                last_error = exc
                if exc.status in (400, 401, 403, 404):
                    logger.error("YandexGPT отклонил запрос (HTTP %s): %s", exc.status, exc.body[:300])
                    return None
                if attempt < max_retries:
                    await asyncio.sleep(2.0 * attempt)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < max_retries:
                    await asyncio.sleep(2.0 * attempt)

        logger.error("YandexGPT недоступен после %s попыток: %s", max_retries, last_error)
        return None

    async def _generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        breaking: bool = False,
        temperature: float | None = None,
        max_chars: int | None = None,
    ) -> str | None:
        raw = await self.complete(system_prompt, user_prompt, temperature=temperature)
        if not raw:
            return None
        cleaned = clean_ai_text(raw, breaking=breaking)
        if max_chars and len(cleaned) > max_chars:
            cleaned = trim_to_sentences(cleaned, max_chars)
        if len(cleaned) < 15:
            logger.warning("YandexGPT вернул слишком короткий текст, считаем неудачей: %r", cleaned)
            return None
        return cleaned

    @staticmethod
    def _log_too_similar(item: NewsItem, text: str, source_material: str, stage: str) -> None:
        ratio4 = similarity_ratio(text, source_material, shingle_size=4)
        ratio6 = similarity_ratio(text, source_material, shingle_size=6)
        logger.warning(
            "YandexGPT слишком близко пересказал источник (%s, 4-граммы %.2f, 6-граммы %.2f): %s",
            stage,
            ratio4,
            ratio6,
            item.title,
        )

    async def _extract_news_facts(self, item: NewsItem) -> str | None:
        system, user = prompts.build_news_facts_prompt(item)
        facts = await self._generate(system, user, temperature=0.3, max_chars=FACTS_MAX_CHARS)
        if not facts or len(facts) < 20:
            return None
        return facts

    async def generate_news(self, item: NewsItem) -> str | None:
        source_material = "\n".join(part for part in (item.title, item.summary, item.full_text) if part)

        # Шаг 1: обычный пересказ. Если модель пишет достаточно самостоятельно — на этом всё.
        system, user = prompts.build_news_prompt(item)
        text = await self._generate(system, user, max_chars=NEWS_MAX_CHARS)
        if not text:
            return None
        if not is_too_similar(text, source_material):
            return text
        self._log_too_similar(item, text, source_material, "прямой пересказ")

        # Шаг 2: просим выписать голые факты своими словами, а пост пишем уже только по ним —
        # исходный текст статьи на этом этапе модель не видит и копировать его не может.
        facts = await self._extract_news_facts(item)
        if facts:
            base_temperature = self._settings.yandex_temperature
            for attempt in range(2):
                system, user = prompts.build_news_from_facts_prompt(
                    item.title, facts, strict_rewrite=attempt > 0
                )
                temperature = min(1.0, base_temperature + (0.25 if attempt else 0.05))
                text = await self._generate(
                    system, user, temperature=temperature, max_chars=NEWS_MAX_CHARS
                )
                if not text:
                    return None
                if not is_too_similar(text, source_material):
                    logger.info("Новость переписана по фактам (попытка %s): %s", attempt + 1, item.title)
                    return text
                self._log_too_similar(item, text, source_material, f"пересказ по фактам, попытка {attempt + 1}")
            return None

        # Если не удалось выписать факты — последняя попытка прямого переписывания
        logger.warning("Не удалось выписать факты для новости, пробуем строгий пересказ: %s", item.title)
        system, user = prompts.build_news_prompt(item, strict_rewrite=True)
        text = await self._generate(system, user, max_chars=NEWS_MAX_CHARS)
        if not text:
            return None
        if is_too_similar(text, source_material):
            self._log_too_similar(item, text, source_material, "строгий пересказ")
            logger.error("Не удалось получить оригинальный текст новости: %s", item.title)
            return None
        return text

    async def generate_breaking(self, item: NewsItem) -> str | None:
        system, user = prompts.build_breaking_prompt(item)
        return await self._generate(system, user, breaking=True, max_chars=BREAKING_MAX_CHARS)

    async def generate_discount(self, item: DiscountItem) -> str | None:
        system, user = prompts.build_discount_prompt(item)
        return await self._generate(system, user, max_chars=DISCOUNT_MAX_CHARS)

    async def generate_free_game(self, item: FreeGameItem) -> str | None:
        system, user = prompts.build_free_game_prompt(item)
        return await self._generate(system, user, max_chars=FREE_GAME_MAX_CHARS)

    async def generate_meme(self, item: MemeItem) -> str | None:
        system, user = prompts.build_meme_prompt(item)
        return await self._generate(system, user, max_chars=MEME_MAX_CHARS)
