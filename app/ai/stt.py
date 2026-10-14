"""Stadio 1: trascrizione via endpoint /audio/transcriptions (OpenRouter o OpenAI)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from openai import AsyncOpenAI

from app.ai.client import extract_cost, with_retry

log = logging.getLogger(__name__)


@dataclass
class Transcription:
    text: str
    cost_usd: float


class Transcriber:
    def __init__(self, client: AsyncOpenAI, model: str, price_per_min: float):
        self.client = client
        self.model = model
        self.price_per_min = price_per_min

    async def transcribe(self, audio_path: Path, duration_s: float, prompt: str) -> Transcription:
        data = audio_path.read_bytes()

        async def call():
            return await self.client.audio.transcriptions.create(
                model=self.model,
                file=(audio_path.name, data, "audio/mpeg"),
                language="it",
                prompt=prompt,
            )

        response = await with_retry(call, "Trascrizione")
        text = response if isinstance(response, str) else getattr(response, "text", "") or ""
        cost = extract_cost(response)
        if cost is None:
            cost = round(max(duration_s, 1) / 60 * self.price_per_min, 6)
        log.info("Trascrizione completata: %d caratteri, %.1fs audio", len(text), duration_s)
        return Transcription(text=text.strip(), cost_usd=cost)
