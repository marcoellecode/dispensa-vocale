"""Finti client AI e finti oggetti Telegram per i test."""

from __future__ import annotations

import json
from types import SimpleNamespace

import openai

try:  # l'SDK openai 3.x usa httpx2
    import httpx2 as hx
except ImportError:  # pragma: no cover
    import httpx as hx

from app.ai.llm import StructuringResult
from app.ai.schemas import Extraction
from app.ai.stt import Transcription


def item(name, expiry=None, quantity=1, unit="pz", category="Altro", action="add", confidence=0.95, notes=None):
    return {"action": action, "name": name, "quantity": quantity, "unit": unit, "expiry_date": expiry,
            "category": category, "confidence": confidence, "notes": notes}


def bad_request():
    req = hx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return openai.BadRequestError("response_format non supportato",
                                  response=hx.Response(400, request=req), body=None)


def connection_error():
    return openai.APIConnectionError(request=hx.Request("POST", "https://openrouter.ai/api/v1/x"))


class FakeChatClient:
    """Simula /chat/completions: restituisce i contenuti in coda o solleva eccezioni."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        content = out if isinstance(out, str) else json.dumps(out)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=3000, completion_tokens=1000, cost=None),
        )


class FakeTranscriber:
    def __init__(self, text="mozzarella due pezzi scade il quindici"):
        self.text = text
        self.calls = []

    async def transcribe(self, path, duration_s, prompt):
        self.calls.append((path, duration_s, prompt))
        return Transcription(text=self.text, cost_usd=0.003)


class FakeStructurer:
    """Restituisce estrazioni predefinite; registra testo e correzioni ricevute."""

    def __init__(self, extractions=None, corrections=None):
        self.extractions = list(extractions or [])
        self.corrections = list(corrections or [])
        self.seen_text: list[str] = []
        self.seen_corrections: list[tuple[list, str]] = []

    async def extract(self, text, ctx):
        self.seen_text.append(text)
        return StructuringResult(Extraction.model_validate({"items": self.extractions.pop(0)}), 0.0007)

    async def correct(self, draft_items, correction, ctx):
        self.seen_corrections.append((draft_items, correction))
        return StructuringResult(Extraction.model_validate({"items": self.corrections.pop(0)}), 0.0007)


# ---------- Telegram ----------

class FakeBot:
    def __init__(self):
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self._next_id = 1000

    def _id(self):
        self._next_id += 1
        return self._next_id

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        m = FakeMessage(self, chat_id, text=text, reply_markup=reply_markup, message_id=self._id())
        self.sent.append({"chat_id": chat_id, "text": text, "markup": reply_markup, "message": m})
        return m

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **kw):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text, "markup": reply_markup})
        return True

    def last_text(self):
        events = [(e["text"], e["markup"]) for e in self.edits] + [(s["text"], s["markup"]) for s in self.sent]
        return events


class FakeFile:
    def __init__(self, source_path):
        self.source_path = source_path

    async def download_to_drive(self, custom_path):
        import shutil

        shutil.copy(self.source_path, custom_path)
        return custom_path


class FakeVoice:
    def __init__(self, source_path, duration=5):
        self.duration = duration
        self._file = FakeFile(source_path)

    async def get_file(self):
        return self._file


class FakeMessage:
    def __init__(self, bot, chat_id, text=None, voice=None, reply_to=None, reply_markup=None, message_id=None,
                 text_html=None):
        self.bot = bot
        self.chat_id = chat_id
        self.chat = SimpleNamespace(id=chat_id)
        self.text = text
        self.text_html = text_html if text_html is not None else text
        self.voice = voice
        self.audio = None
        self.reply_to_message = reply_to
        self.reply_markup = reply_markup
        self.message_id = message_id or bot._id()
        self.replies: list[dict] = []

    async def reply_text(self, text, reply_markup=None, **kw):
        m = await self.bot.send_message(self.chat_id, text, reply_markup=reply_markup)
        self.replies.append({"text": text, "markup": reply_markup})
        return m

    async def reply_document(self, document, filename, caption=None, **kw):
        self.replies.append({"document": document, "filename": filename, "caption": caption})


class FakeQuery:
    def __init__(self, bot, message, data):
        self.bot = bot
        self.message = message
        self.data = data
        self.answers: list[tuple] = []
        self.edited: list[dict] = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, reply_markup=None, **kw):
        self.edited.append({"text": text, "markup": reply_markup})
        self.message.text = text
        self.message.text_html = text
        self.message.reply_markup = reply_markup

    async def edit_message_reply_markup(self, reply_markup=None, **kw):
        self.edited.append({"markup": reply_markup})
        self.message.reply_markup = reply_markup


class FakeApplication:
    def __init__(self):
        self.job_queue = None


def make_context(bot, pipeline=None, args=None, chat_data=None):
    return SimpleNamespace(
        bot=bot,
        bot_data={"pipeline": pipeline},
        chat_data=chat_data if chat_data is not None else {},
        args=args or [],
        application=FakeApplication(),
    )


def make_update(chat_id=4242, message=None, query=None):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=message if message is not None else (query.message if query else None),
        callback_query=query,
    )
