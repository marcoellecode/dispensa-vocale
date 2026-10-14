"""Stadio 2: strutturazione della trascrizione con un LLM via /chat/completions."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

import openai
from openai import AsyncOpenAI
from pydantic import ValidationError

from app.ai.client import AIError, extract_cost, extract_tokens, with_retry
from app.ai.prompts import RETRY_TEMPLATE, ExtractionContext, correction_prompt, system_prompt
from app.ai.schemas import Extraction, json_schema

log = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass
class StructuringResult:
    extraction: Extraction
    cost_usd: float


class Structurer:
    def __init__(self, client: AsyncOpenAI, model: str, price_in_per_m: float, price_out_per_m: float):
        self.client = client
        self.model = model
        self.price_in = price_in_per_m
        self.price_out = price_out_per_m
        self._structured_supported = True

    async def extract(self, text: str, ctx: ExtractionContext) -> StructuringResult:
        messages = [
            {"role": "system", "content": system_prompt(ctx)},
            {"role": "user", "content": text},
        ]
        return await self._run(messages, ctx)

    async def correct(self, draft_items: list[dict], correction: str, ctx: ExtractionContext) -> StructuringResult:
        messages = [
            {"role": "system", "content": system_prompt(ctx)},
            {"role": "user", "content": correction_prompt(draft_items, correction)},
        ]
        return await self._run(messages, ctx)

    async def _run(self, messages: list[dict], ctx: ExtractionContext) -> StructuringResult:
        total_cost = 0.0
        last_error = ""
        for attempt in range(2):  # 1 tentativo + 1 con l'errore nel prompt (§5.1 punto 5)
            response = await self._complete(messages, ctx.categories)
            total_cost += self._cost(response)
            content = (response.choices[0].message.content or "") if response.choices else ""
            try:
                extraction = parse_extraction(content)
                return StructuringResult(extraction=extraction, cost_usd=total_cost)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = _error_text(exc)
                log.warning("Output LLM non valido (tentativo %d): %s", attempt + 1, last_error)
                messages = messages + [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": RETRY_TEMPLATE.format(error=last_error)},
                ]
        raise AIError(f"L'LLM non ha restituito un JSON valido ({last_error})")

    async def _complete(self, messages: list[dict], categories: list[str]):
        async def call(structured: bool):
            kwargs = {"model": self.model, "messages": messages, "temperature": 0}
            if structured:
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "dispensa", "strict": True, "schema": json_schema(categories)},
                }
            else:
                kwargs["response_format"] = {"type": "json_object"}
            return await self.client.chat.completions.create(**kwargs)

        if self._structured_supported:
            try:
                return await with_retry(lambda: call(True), "Strutturazione")
            except AIError as exc:
                cause = exc.__cause__
                if isinstance(cause, openai.BadRequestError):
                    log.warning("Il modello non accetta json_schema, uso json_object")
                    self._structured_supported = False
                else:
                    raise
        return await with_retry(lambda: call(False), "Strutturazione")

    def _cost(self, response) -> float:
        cost = extract_cost(response)
        if cost is not None:
            return cost
        tin, tout = extract_tokens(response)
        return round(tin / 1e6 * self.price_in + tout / 1e6 * self.price_out, 6)


def parse_extraction(content: str) -> Extraction:
    text = _FENCE_RE.sub("", (content or "").strip()).strip()
    data = json.loads(text)
    if isinstance(data, list):  # tolleranza: lista nuda
        data = {"items": data}
    return Extraction.model_validate(data)


def _error_text(exc: Exception) -> str:
    text = str(exc).replace("\n", " ")
    return text[:300]
