"""Autorizzazione e utilità condivise dagli handler."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable

from telegram import InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from app.config import get_settings
from app.services import history

log = logging.getLogger(__name__)

Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]

_warned_chats: set[int] = set()


async def is_authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if chat is None:
        return False
    allowed = get_settings().telegram_allowed_chat_id
    if allowed is None:
        # Modalità configurazione: nessuna chat autorizzata ancora.
        log.warning("TELEGRAM_ALLOWED_CHAT_ID non impostato. Messaggio dalla chat_id=%s", chat.id,
                    extra={"chat_id": chat.id, "event": "setup"})
        if update.effective_message:
            await update.effective_message.reply_text(
                f"👋 Il tuo chat_id è <code>{chat.id}</code>.\n"
                "Inseriscilo in TELEGRAM_ALLOWED_CHAT_ID nel file .env e riavvia il container."
            )
        return False
    if chat.id != allowed:
        if chat.id not in _warned_chats:
            _warned_chats.add(chat.id)
            log.warning("Messaggio ignorato da chat non autorizzata chat_id=%s", chat.id,
                        extra={"chat_id": chat.id, "event": "unauthorized"})
        if update.callback_query:
            await update.callback_query.answer()
        return False
    return True


def restricted(fn: Handler) -> Handler:
    @functools.wraps(fn)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await is_authorized(update, context):
            return
        with history.source(history.TELEGRAM):  # i movimenti registrati vengono da Telegram
            await fn(update, context)

    return wrapper


async def show(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    message_id: int | None,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
) -> int:
    """Aggiorna un messaggio esistente; se non è possibile ne invia uno nuovo. Ritorna l'id."""
    if message_id:
        try:
            await context.bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
            return message_id
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return message_id
            log.info("Modifica messaggio non riuscita (%s), ne invio uno nuovo", exc)
    msg = await context.bot.send_message(chat_id, text, reply_markup=markup)
    return msg.message_id


async def safe_edit(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int | None, text: str) -> None:
    """Modifica un messaggio ignorando gli errori (messaggio troppo vecchio, già modificato…)."""
    if not message_id:
        return
    try:
        await context.bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=None)
    except BadRequest as exc:
        log.debug("safe_edit ignorato: %s", exc)
