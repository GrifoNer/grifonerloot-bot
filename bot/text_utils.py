"""Утилиты для работы с текстом постов."""

from __future__ import annotations

import html
import re

URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
MARKDOWN_RE = re.compile(r"\*\*|__|~~|`+")
HEADING_RE = re.compile(r"(?m)^#{1,6}\s*")
HASHTAG_RE = re.compile(r"(?<!\w)#[A-Za-zА-Яа-яЁё_][\w]*")
SOURCE_LINE_RE = re.compile(r"(?im)^\s*(?:источник|source|steam|ссылка)\s*:.*$")
URGENCY_PREFIX_RE = re.compile(
    r"^\s*(?:[⚡🔥❗️!]+\s*)*(?:срочно|важно|только\s+что)\s*[:!—–\-]*\s*",
    re.IGNORECASE,
)
TRAILING_TAG_RE = re.compile(r"(?:\s*@grifonerloot\s*)+$", re.IGNORECASE)
LEADING_URGENCY_EMOJI_RE = re.compile(r"^\s*(?:[🔥❗⚡]\ufe0f?\s*)+")
BREAKING_EMOJI_RE = re.compile(r"[🔥❗❕‼]\ufe0f?")
SHARE_BAIT_RE = re.compile(
    r"(?:"
    r"подел(?:ись|итесь)\s+(?:этим\s+)?(?:постом\s+)?с\s+(?:друз|близк|подписчик)"
    r"|скин(?:ь|ьте)\s+(?:пост\s+)?(?:друзь|знаком)"
    r"|перешл(?:и|ите)\s+(?:пост\s+)?(?:друзь|знаком)"
    r"|расскаж(?:и|ите)\s+(?:о\s+(?:посте|канале|новости)\s+)?(?:друзь|знаком)"
    r"|подпиш(?:ись|итесь)|подписыва(?:йся|йтесь)|подписывайтесь"
    r"|ставь(?:те)?\s+лайк|жми(?:те)?\s+на\s+колокольчик"
    r")",
    re.IGNORECASE,
)


def escape_html(text: str) -> str:
    """Экранирует HTML-спецсимволы для parse_mode=HTML."""
    return html.escape(text or "", quote=False)


def escape_html_attr(text: str) -> str:
    return html.escape(text or "", quote=True)


def escaped_prefix(text: str, limit: int) -> str:
    """Экранирует HTML и при необходимости обрезает так, чтобы итоговая HTML-строка с «…» влезала в limit.

    В отличие от truncate_text(escape_html(text), limit) никогда не разрывает HTML-сущность (&amp; и т.п.).
    """
    text = text or ""
    if limit <= 0:
        return ""
    escaped = escape_html(text)
    if len(escaped) <= limit:
        return escaped
    if limit == 1:
        return "…"

    target = limit - 1  # оставляем место под «…»
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(escape_html(text[:mid])) <= target:
            lo = mid
        else:
            hi = mid - 1

    cut = text[:lo]
    min_pos = int(len(cut) * 0.6)
    for sep in ("\n", ". ", "! ", "? ", " "):
        pos = cut.rfind(sep)
        if pos >= min_pos:
            cut = cut[: pos + (1 if sep == "\n" else 0)]
            break
    return escape_html(cut.rstrip(" ,;:—-")) + "…"


def clean_html(text: str, *, keep_newlines: bool = False) -> str:
    """Убирает HTML-теги и сущности, нормализует пробелы."""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n" if keep_newlines else " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "" if keep_newlines else " ", text)
    text = html.unescape(text)
    text = text.replace("\u200b", "").replace("\ufeff", "")
    if keep_newlines:
        lines = [" ".join(line.split()) for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
    return " ".join(text.split())


def clean_ai_text(text: str, *, breaking: bool = False) -> str:
    """Чистит ответ нейросети: убирает ссылки, markdown, хэштеги, служебные приставки."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = URL_RE.sub("", text)
    text = MARKDOWN_RE.sub("", text)
    text = HEADING_RE.sub("", text)
    text = HASHTAG_RE.sub("", text)
    text = SOURCE_LINE_RE.sub("", text)
    text = TRAILING_TAG_RE.sub("", text)

    # Убираем "СРОЧНО:", "ВАЖНО:", "ТОЛЬКО ЧТО" в начале (в несколько проходов)
    for _ in range(3):
        stripped = text.lstrip()
        new_text = URGENCY_PREFIX_RE.sub("", stripped)
        if new_text == stripped:
            text = stripped
            break
        text = new_text

    if breaking:
        text = LEADING_URGENCY_EMOJI_RE.sub("", text.lstrip())
        # Для срочных новостей убираем 🔥❗ полностью — тон должен быть спокойным
        text = BREAKING_EMOJI_RE.sub("", text)
        text = re.sub(r"[ \t]{2,}", " ", text)

    text = _strip_share_bait(text)

    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _strip_share_bait(text: str) -> str:
    """Удаляет предложения-призывы «поделись с друзьями», «подпишись на канал» и т.п."""
    if not text or not SHARE_BAIT_RE.search(text):
        return text
    result_lines: list[str] = []
    for line in text.split("\n"):
        if not line.strip() or not SHARE_BAIT_RE.search(line):
            result_lines.append(line)
            continue
        sentences = re.split(r"(?<=[.!?…])\s+", line)
        kept = [sentence for sentence in sentences if not SHARE_BAIT_RE.search(sentence)]
        cleaned = " ".join(kept).strip()
        if cleaned:
            result_lines.append(cleaned)
    return "\n".join(result_lines)


def append_tag(text: str, tag: str) -> str:
    """Добавляет тег канала в конец текста, если его там ещё нет."""
    body = (text or "").rstrip()
    tag = (tag or "").strip()
    if not tag:
        return body
    if body.lower().endswith(tag.lower()):
        return body
    if not body:
        return tag
    return f"{body}\n\n{tag}"


def truncate_text(text: str, limit: int, ellipsis: str = "…") -> str:
    """Аккуратно обрезает текст до limit символов по границе предложения или слова."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(ellipsis):
        return text[:limit]

    budget = limit - len(ellipsis)
    candidate = text[:budget]
    min_sentence_pos = int(budget * 0.55)
    sentence_end = max(candidate.rfind("."), candidate.rfind("!"), candidate.rfind("?"), candidate.rfind("\n"))
    if sentence_end >= min_sentence_pos:
        cut = candidate[: sentence_end + 1].rstrip()
        if cut:
            return cut + ellipsis

    space_pos = candidate.rfind(" ")
    if space_pos >= int(budget * 0.5):
        cut = candidate[:space_pos].rstrip(" ,;:—-")
        if cut:
            return cut + ellipsis
    return candidate.rstrip() + ellipsis


def fit_with_tag(text: str, tag: str, limit: int) -> str:
    """Обрезает текст и добавляет тег так, чтобы итоговая длина не превышала limit."""
    tag = (tag or "").strip()
    if not tag:
        return truncate_text(text, limit)
    if text.lower().rstrip().endswith(tag.lower()):
        text = text[: -len(tag)].rstrip()
    suffix = f"\n\n{tag}"
    if len(suffix) >= limit:
        return tag[:limit]
    return append_tag(truncate_text(text, limit - len(suffix)), tag)


def normalize_key(value: str) -> str:
    """Ключ для дедупликации по заголовку: нижний регистр, без пунктуации, ё → е."""
    if not value:
        return ""
    value = value.lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def normalize_url(url: str) -> str:
    """Нормализует URL для дедупликации: без query/fragment и завершающего слэша."""
    if not url:
        return ""
    url = url.strip()
    url = re.sub(r"^https?://", "", url, flags=re.IGNORECASE)
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    return url.rstrip("/").lower()


def format_number(value: str | float | int) -> str:
    """Форматирует цену: 1499 → «1 499»."""
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return str(value)
    if abs(number - round(number)) < 1e-9:
        return f"{int(round(number)):,}".replace(",", " ")
    return f"{number:,.2f}".replace(",", " ").replace(".", ",")
