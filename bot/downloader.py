"""Загрузка изображений с ретраями, проверкой формата и прокси-фолбэком (wsrv.nl)."""

from __future__ import annotations

import asyncio
import logging
import urllib.parse

from .http import HttpClient, HttpError

logger = logging.getLogger(__name__)

MAX_PHOTO_SIZE = 10 * 1024 * 1024  # ограничение Telegram — 10 МБ
MIN_PHOTO_SIZE = 1000

IMAGE_ACCEPT = "image/jpeg,image/png,image/webp,image/gif,image/*;q=0.8"


def is_supported_image(data: bytes) -> bool:
    """Проверяет сигнатуру файла: JPEG / PNG / GIF / WEBP (то, что Telegram покажет как фото)."""
    if not data:
        return False
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def proxy_image_url(url: str) -> str:
    """Прокси wsrv.nl для картинок, которые могут быть недоступны с зарубежных серверов."""
    return f"https://wsrv.nl/?url={urllib.parse.quote(url, safe='')}"


def _needs_proxy_first(url: str) -> bool:
    host = urllib.parse.urlparse(url).netloc.lower()
    return any(domain in host for domain in ("osnova.io", "dtf.ru"))


async def download_image(
    http: HttpClient,
    url: str | None,
    *,
    referer: str = "https://dtf.ru/",
    max_bytes: int = MAX_PHOTO_SIZE,
    timeout: float = 25.0,
) -> bytes | None:
    """Скачивает картинку. Возвращает bytes или None, если скачать не удалось."""
    if not url or not url.startswith(("http://", "https://")):
        return None

    candidates = [proxy_image_url(url), url] if _needs_proxy_first(url) else [url, proxy_image_url(url)]

    for target in candidates:
        for attempt in range(1, 4):
            try:
                response = await http.get_bytes(
                    target,
                    headers={"Referer": referer, "Accept": IMAGE_ACCEPT},
                    retries=1,  # повторы контролируем сами, чтобы успеть сменить прокси
                    timeout=timeout,
                    max_bytes=max_bytes,
                )
                data = response.data
                if len(data) < MIN_PHOTO_SIZE:
                    logger.warning("Картинка слишком маленькая (%s байт): %s", len(data), url)
                    break
                if not is_supported_image(data):
                    logger.warning(
                        "Ответ не является поддерживаемым изображением (Content-Type=%s): %s",
                        response.content_type,
                        url,
                    )
                    break
                return data
            except HttpError as exc:
                if exc.status in (400, 401, 403, 404, 410, 415):
                    break  # пробуем следующий вариант (прокси/оригинал)
                if attempt < 3:
                    await asyncio.sleep(1.0 * attempt)
            except Exception:  # noqa: BLE001
                logger.exception("Неожиданная ошибка при скачивании %s", url)
                break
    logger.info("Не удалось скачать картинку: %s", url)
    return None
