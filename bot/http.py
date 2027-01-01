"""Асинхронный HTTP-клиент с повторами, таймаутами и ограничением размера ответа."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    """Ошибка HTTP-запроса."""

    def __init__(self, message: str, *, status: int | None = None, url: str | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.url = url
        self.body = body


@dataclass(slots=True)
class BinaryResponse:
    data: bytes
    content_type: str
    status: int
    url: str


class HttpClient:
    """Одна aiohttp-сессия на всё время работы бота."""

    def __init__(
        self,
        *,
        timeout: float = 25.0,
        max_retries: int = 3,
        backoff: float = 1.5,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff = backoff
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout, connect=10),
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            },
            connector=aiohttp.TCPConnector(limit=20),
        )

    async def close(self) -> None:
        await self._session.close()

    async def __aenter__(self) -> "HttpClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def _sleep_before_retry(self, attempt: int, response: aiohttp.ClientResponse | None = None) -> None:
        retry_after = None
        if response is not None:
            raw = response.headers.get("Retry-After")
            if raw:
                try:
                    retry_after = float(raw)
                except ValueError:
                    retry_after = None
        delay = retry_after if retry_after is not None else self._backoff ** attempt
        await asyncio.sleep(min(max(delay, 0.5), 15.0))

    async def _request_bytes(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
        max_bytes: int | None = None,
    ) -> tuple[bytes, str, int, str]:
        attempts = retries if retries is not None else self._max_retries
        attempts = max(1, attempts)
        request_timeout = aiohttp.ClientTimeout(total=timeout or self._timeout, connect=10)
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            try:
                async with self._session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    timeout=request_timeout,
                ) as response:
                    if response.status in RETRY_STATUSES and attempt < attempts:
                        logger.warning(
                            "HTTP %s от %s (попытка %s/%s), повторяем", response.status, url, attempt, attempts
                        )
                        await self._sleep_before_retry(attempt, response)
                        continue

                    if response.status >= 400:
                        body = (await response.text(errors="replace"))[:500]
                        raise HttpError(
                            f"HTTP {response.status} для {url}",
                            status=response.status,
                            url=url,
                            body=body,
                        )

                    if max_bytes is not None:
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.content.iter_chunked(65536):
                            total += len(chunk)
                            if total > max_bytes:
                                raise HttpError(
                                    f"Ответ превысил лимит {max_bytes} байт", status=response.status, url=url
                                )
                            chunks.append(chunk)
                        data = b"".join(chunks)
                    else:
                        data = await response.read()

                    return data, response.headers.get("Content-Type", ""), response.status, str(response.url)
            except HttpError as exc:
                # 4xx (кроме 429) повторять бессмысленно
                if exc.status is not None and exc.status < 500 and exc.status != 429:
                    raise
                last_error = exc
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_error = exc

            if attempt < attempts:
                await self._sleep_before_retry(attempt)
            else:
                break

        if isinstance(last_error, HttpError):
            raise last_error
        raise HttpError(f"Не удалось выполнить запрос к {url}: {last_error}", url=url)

    async def get_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
        max_bytes: int | None = None,
    ) -> BinaryResponse:
        data, content_type, status, final_url = await self._request_bytes(
            "GET",
            url,
            headers=headers,
            params=params,
            retries=retries,
            timeout=timeout,
            max_bytes=max_bytes,
        )
        return BinaryResponse(data=data, content_type=content_type, status=status, url=final_url)

    async def get_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> str:
        data, _, _, _ = await self._request_bytes(
            "GET",
            url,
            headers=headers,
            params=params,
            retries=retries,
            timeout=timeout,
            max_bytes=25 * 1024 * 1024,
        )
        return data.decode("utf-8", errors="replace")

    async def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> Any:
        import json as _json

        text = await self.get_text(url, headers=headers, params=params, retries=retries, timeout=timeout)
        try:
            return _json.loads(text)
        except ValueError as exc:
            raise HttpError(f"Некорректный JSON от {url}: {text[:120]!r}", url=url) from exc

    async def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> Any:
        import json as _json

        data, _, _, _ = await self._request_bytes(
            "POST",
            url,
            headers=headers,
            json_body=payload,
            retries=retries,
            timeout=timeout,
            max_bytes=5 * 1024 * 1024,
        )
        text = data.decode("utf-8", errors="replace")
        try:
            return _json.loads(text)
        except ValueError as exc:
            raise HttpError(f"Некорректный JSON от {url}: {text[:120]!r}", url=url) from exc
