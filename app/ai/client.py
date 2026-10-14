"""Client OpenAI-compatibile, retry con backoff e lettura del costo."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

import openai
from openai import AsyncOpenAI

log = logging.getLogger(__name__)

T = TypeVar("T")

RETRY_DELAYS: Sequence[float] = (2, 4, 8)

RETRYABLE = (
    openai.APIConnectionError,
    openai.APITimeoutError,
    openai.RateLimitError,
    openai.InternalServerError,
)


class AIError(Exception):
    """Errore definitivo di un servizio AI (dopo i tentativi)."""


def make_client(base_url: str, api_key: str) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=base_url,
        api_key=api_key or "missing-key",
        max_retries=0,  # i tentativi li gestiamo noi (§14)
        timeout=120,
        default_headers={"X-Title": "Dispensa Vocale"},
    )


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    what: str,
    delays: Sequence[float] = RETRY_DELAYS,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> T:
    """Esegue `fn`; su errori temporanei riprova dopo 2, 4, 8 secondi."""
    attempt = 0
    while True:
        try:
            return await fn()
        except RETRYABLE as exc:
            if attempt >= len(delays):
                raise AIError(f"{what}: servizio non raggiungibile ({type(exc).__name__})") from exc
            delay = delays[attempt]
            attempt += 1
            log.warning("%s fallito (%s), nuovo tentativo tra %ss", what, type(exc).__name__, delay)
            await sleep(delay)
        except openai.APIStatusError as exc:
            raise AIError(f"{what}: errore {exc.status_code} – {_short(exc)}") from exc


def _short(exc: Exception, limit: int = 200) -> str:
    text = str(exc)
    return text if len(text) <= limit else text[:limit] + "…"


def extract_cost(response: Any) -> float | None:
    """Costo riportato dall'API (OpenRouter lo include in `usage.cost`)."""
    usage = getattr(response, "usage", None)
    if usage is None:
        extra = getattr(response, "model_extra", None) or {}
        usage = extra.get("usage")
    if usage is None:
        return None
    cost = usage.get("cost") if isinstance(usage, dict) else getattr(usage, "cost", None)
    if cost is None and not isinstance(usage, dict):
        cost = (getattr(usage, "model_extra", None) or {}).get("cost")
    try:
        return float(cost) if cost is not None else None
    except (TypeError, ValueError):
        return None


def extract_tokens(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(getattr(usage, "completion_tokens", 0) or 0)
