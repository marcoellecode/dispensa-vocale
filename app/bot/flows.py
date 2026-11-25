"""Orchestrazione: nuovi messaggi → bozza, correzioni, nuovi tentativi."""

from __future__ import annotations

import logging
import uuid
from html import escape
from pathlib import Path

from telegram import Message
from telegram.ext import ContextTypes

from app import clock
from app.ai.client import AIError
from app.bot import render
from app.bot.common import safe_edit, show
from app.config import get_settings
from app.db.models import Draft
from app.db.session import session_scope
from app.services import drafts
from app.services.audio import AudioError
from app.services.drafts import DraftError
from app.services.ingest import EmptyInput, Pipeline, build_context

log = logging.getLogger(__name__)

AWAITING = "awaiting"
ITEM_FIELD = "item"  # chat_data[AWAITING] = (ITEM_FIELD, draft_id, indice, "name" | "date")


def awaiting_item(context: ContextTypes.DEFAULT_TYPE) -> tuple[str, int, str] | None:
    aw = context.chat_data.get(AWAITING)
    return (aw[1], aw[2], aw[3]) if aw and aw[0] == ITEM_FIELD else None


def pipeline(context: ContextTypes.DEFAULT_TYPE) -> Pipeline:
    return context.bot_data["pipeline"]


async def new_input(context: ContextTypes.DEFAULT_TYPE, message: Message, *, text: str | None = None,
                    tg_file=None) -> None:
    """Nuovo vocale o testo: crea una bozza ed elabora."""
    settings = get_settings()
    chat_id = message.chat_id
    status = await message.reply_text("⏳ Elaboro…")
    with session_scope() as s:
        superseded = [(d.telegram_message_id) for d in drafts.supersede_reviews(s)]
        draft = drafts.new_draft(
            s, "voice" if tg_file else "text",
            settings.stt_model if tg_file else None, settings.llm_model,
        )
        draft.telegram_message_id = status.message_id
        if text is not None:
            draft.transcript = text
        draft_id = draft.id
    context.chat_data.pop(AWAITING, None)
    for mid in superseded:
        await safe_edit(context, chat_id, mid, "❌ Bozza annullata: sostituita da un nuovo messaggio.")

    if tg_file is not None:
        settings.audio_dir.mkdir(parents=True, exist_ok=True)
        path = settings.audio_dir / f"{draft_id}.oga"
        await tg_file.download_to_drive(custom_path=path)
        with session_scope() as s:
            s.get(Draft, draft_id).audio_path = str(path)

    await run_draft(context, chat_id, draft_id)


async def run_draft(context: ContextTypes.DEFAULT_TYPE, chat_id: int, draft_id: str) -> None:
    """Esegue trascrizione (se serve) e strutturazione, poi mostra la bozza."""
    settings = get_settings()
    pipe = pipeline(context)
    with session_scope() as s:
        draft = s.get(Draft, draft_id)
        ictx = build_context(s, clock.today(), settings.tz)
        transcript, audio_path, message_id = draft.transcript, draft.audio_path, draft.telegram_message_id

    try:
        if transcript is None:
            if not audio_path:
                raise AudioError("Audio non più disponibile, rimanda il vocale")
            transcript, cost, _ = await pipe.transcribe(Path(audio_path), ictx)
            with session_scope() as s:
                d = s.get(Draft, draft_id)
                d.transcript = transcript
                drafts.add_cost(d, cost)
        items, cost = await pipe.structure(transcript, ictx)
    except EmptyInput:
        with session_scope() as s:
            drafts.cancel(s.get(Draft, draft_id))
        await show(context, chat_id, message_id, "🤷 Non ho sentito nulla, riprova.")
        return
    except (AIError, AudioError) as exc:
        await _fail(context, chat_id, draft_id, str(exc))
        return
    except Exception:
        log.exception("Errore imprevisto nell'elaborazione", extra={"draft_id": draft_id})
        await _fail(context, chat_id, draft_id, "Errore interno, controlla i log del container.")
        return

    with session_scope() as s:
        d = s.get(Draft, draft_id)
        drafts.add_cost(d, cost)
        if not items:
            drafts.cancel(d)
            text = ("🤔 Non ho trovato prodotti nel messaggio:\n"
                    f"<i>«{escape(transcript[:render.MAX_TRANSCRIPT])}»</i>\nProva a riformulare.")
            markup = None
        else:
            drafts.set_review(d, items, transcript)
            text, markup = render.draft_message(s, d, clock.today())
        new_id = await show(context, chat_id, message_id, text, markup)
        d.telegram_message_id = new_id


async def _fail(context: ContextTypes.DEFAULT_TYPE, chat_id: int, draft_id: str, error: str) -> None:
    with session_scope() as s:
        d = s.get(Draft, draft_id)
        drafts.set_error(d, error)
        text, markup = render.draft_error(d)
        d.telegram_message_id = await show(context, chat_id, d.telegram_message_id, text, markup)


async def edit_item(context: ContextTypes.DEFAULT_TYPE, message: Message, draft_id: str, index: int,
                    field: str, text: str) -> None:
    """Applica il nome o la scadenza scritti per una voce e ripropone la bozza aggiornata."""
    chat_id = message.chat_id
    today = clock.today()
    with session_scope() as s:
        d = s.get(Draft, draft_id)
        if d is None or d.status != drafts.REVIEW:
            context.chat_data.pop(AWAITING, None)
            await message.reply_text("Questa bozza non è più attiva.")
            return
        try:
            if field == "name":
                drafts.rename_item(s, d, index, text, today)
            else:
                drafts.set_item_expiry(d, index, text, today)
        except DraftError as exc:
            # resta in attesa: il prossimo messaggio è un nuovo tentativo
            await message.reply_text(f"⚠️ {escape(str(exc))}. Riprova, oppure torna alla bozza con ↩️.")
            return
        context.chat_data.pop(AWAITING, None)
        old_id = d.telegram_message_id
        text_out, markup = render.draft_message(s, d, today)
        d.telegram_message_id = (await message.reply_text(text_out, reply_markup=markup)).message_id
    await safe_edit(context, chat_id, old_id, "✏️ Bozza aggiornata ↓")


async def correction(context: ContextTypes.DEFAULT_TYPE, message: Message, draft_id: str, *,
                     text: str | None = None, tg_file=None) -> None:
    """Applica una correzione in linguaggio naturale alla bozza (RF-08)."""
    settings = get_settings()
    chat_id = message.chat_id
    context.chat_data.pop(AWAITING, None)
    status = await message.reply_text("⏳ Aggiorno la bozza…")
    pipe = pipeline(context)

    with session_scope() as s:
        draft = s.get(Draft, draft_id)
        if draft is None or draft.status != drafts.REVIEW:
            await show(context, chat_id, status.message_id, "Questa bozza non è più attiva.")
            return
        items = draft.items_list
        ictx = build_context(s, clock.today(), settings.tz)

    cost = 0.0
    try:
        if tg_file is not None:
            settings.audio_dir.mkdir(parents=True, exist_ok=True)
            tmp = settings.audio_dir / f"{draft_id}-fix-{uuid.uuid4().hex[:8]}.oga"
            await tg_file.download_to_drive(custom_path=tmp)
            try:
                text, cost, processed = await pipe.transcribe(tmp, ictx)
            finally:
                tmp.unlink(missing_ok=True)
                tmp.with_suffix(".mp3").unlink(missing_ok=True)
        new_items, c2 = await pipe.correct(items, text or "", ictx)
        cost += c2
    except EmptyInput:
        await show(context, chat_id, status.message_id, "🤷 Non ho sentito nulla. La bozza resta invariata.")
        return
    except (AIError, AudioError) as exc:
        await show(context, chat_id, status.message_id,
                   f"⚠️ Non sono riuscito ad applicare la correzione: {escape(str(exc))}\n"
                   "La bozza precedente resta valida.")
        return
    except Exception:
        log.exception("Errore imprevisto nella correzione", extra={"draft_id": draft_id})
        await show(context, chat_id, status.message_id,
                   "⚠️ Errore interno. La bozza precedente resta valida.")
        return

    with session_scope() as s:
        d = s.get(Draft, draft_id)
        if d.status != drafts.REVIEW:
            await show(context, chat_id, status.message_id, "Questa bozza non è più attiva.")
            return
        drafts.add_cost(d, cost)
        drafts.set_review(d, new_items, None)
        old_id = d.telegram_message_id
        text_out, markup = render.draft_message(s, d, clock.today())
        d.telegram_message_id = await show(context, chat_id, status.message_id, text_out, markup)
    await safe_edit(context, chat_id, old_id, "✏️ Bozza aggiornata ↓")
