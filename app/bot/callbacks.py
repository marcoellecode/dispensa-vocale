"""Pulsanti inline: bozza (d:), prodotto (p:), lotto (b:), avvisi (n:), elenchi (l:)."""

from __future__ import annotations

import json
import logging
from html import escape

from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from app import clock
from app.bot import flows, render
from app.bot.common import restricted
from app.bot.flows import AWAITING
from app.db.models import Batch, Category, Draft, Product
from app.db.session import session_scope
from app.services import drafts, inventory, notifier
from app.services.drafts import DraftError

log = logging.getLogger(__name__)


@restricted
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    prefix = data.split(":", 1)[0]
    try:
        if prefix == "d":
            await _draft(update, context, data.split(":"))
        elif prefix == "p":
            await _product(update, context, data.split(":"))
        elif prefix == "b":
            await _batch(update, context, data.split(":"))
        elif prefix == "n":
            await _notification(update, context, data.split(":"))
        elif prefix == "l":
            await _lists(update, data.split(":"))
        else:
            await query.answer()
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            await _safe_answer(query)
        else:
            raise


async def _safe_answer(query, text: str | None = None, alert: bool = False) -> None:
    try:
        await query.answer(text, show_alert=alert)
    except BadRequest:
        pass


# ---------- bozza ----------

async def _draft(update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]) -> None:
    query = update.callback_query
    action, draft_id = parts[1], parts[2]
    chat_id = query.message.chat_id

    with session_scope() as s:
        draft = s.get(Draft, draft_id)
        if draft is None or draft.status not in (drafts.REVIEW, drafts.ERROR):
            await _safe_answer(query, "Questa bozza non è più attiva.")
            await query.edit_message_reply_markup(None)
            return

        if action == "save":
            if draft.status != drafts.REVIEW:
                await _safe_answer(query, "Questa bozza non è più attiva.")
                return
            try:
                summary = drafts.confirm(s, draft, clock.today())
            except DraftError as exc:
                await _safe_answer(query, str(exc), alert=True)
                return
            await _safe_answer(query, "Salvato")
            await query.edit_message_text(render.draft_confirmed(summary), reply_markup=None)
            context.chat_data.pop(AWAITING, None)
            return

        if action == "cancel":
            drafts.cancel(draft)
            context.chat_data.pop(AWAITING, None)
            await _safe_answer(query, "Annullata")
            await query.edit_message_text("❌ Bozza annullata.", reply_markup=None)
            return

        if action == "fix":
            if draft.status != drafts.REVIEW:
                await _safe_answer(query, "Questa bozza non è più attiva.")
                return
            context.chat_data[AWAITING] = ("fix", draft_id)
            await _safe_answer(query)
            await context.bot.send_message(
                chat_id,
                "✏️ Scrivi o detta la correzione, ad esempio:\n"
                "<i>«la mozzarella scade il 18, togli le banane»</i>",
            )
            return

        if action in ("yes", "no"):
            try:
                drafts.resolve(draft, int(parts[3]), accept=(action == "yes"))
            except (DraftError, ValueError, IndexError) as exc:
                await _safe_answer(query, str(exc))
                return
            text, kb = render.draft_message(s, draft, clock.today())
            await _safe_answer(query)
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action in ITEM_ACTIONS:
            await _draft_item(query, context, s, draft, action, parts)
            return

        if action == "retry":
            if draft.status != drafts.ERROR:
                await _safe_answer(query)
                return
            draft.status = drafts.PROCESSING
            draft.error = None
            draft.telegram_message_id = query.message.message_id

    if action == "retry":
        await _safe_answer(query, "Riprovo…")
        await query.edit_message_text("⏳ Riprovo…", reply_markup=None)
        await flows.run_draft(context, chat_id, draft_id)


ITEM_ACTIONS = ("item", "back", "name", "date", "cat", "setcat")


async def _draft_item(query, context: ContextTypes.DEFAULT_TYPE, s, draft: Draft, action: str,
                      parts: list[str]) -> None:
    """Modifica di una singola voce: nome e scadenza per iscritto, categoria con i pulsanti."""
    today = clock.today()
    if draft.status != drafts.REVIEW:
        await _safe_answer(query, "Questa bozza non è più attiva.")
        return
    if action in ("item", "back") and flows.awaiting_item(context):
        context.chat_data.pop(AWAITING, None)

    if action == "back":
        text, kb = render.draft_message(s, draft, today)
        await _safe_answer(query)
        await query.edit_message_text(text, reply_markup=kb)
        return

    try:
        index = int(parts[3])
        _, it = drafts.editable_item(draft, index)
        if action == "setcat":
            it = drafts.set_item_category(s, draft, index, int(parts[4]), today)
    except (DraftError, ValueError, IndexError) as exc:
        await _safe_answer(query, str(exc), alert=isinstance(exc, DraftError))
        return

    if action == "item":
        text, kb = render.draft_item(s, draft, index, today)
        await _safe_answer(query)
        await query.edit_message_text(text, reply_markup=kb)
    elif action == "cat":
        if it["action"] != "add" or it["match"] != "new":
            await _safe_answer(query, "Il prodotto è già in dispensa: la categoria si cambia dalla sua scheda",
                               alert=True)
            return
        await _safe_answer(query)
        await query.edit_message_reply_markup(render.draft_category_picker(draft, index, inventory.categories(s)))
    elif action == "setcat":
        text, kb = render.draft_message(s, draft, today)
        await _safe_answer(query, f"Categoria: {it['category']}")
        await query.edit_message_text(text, reply_markup=kb)
    else:  # name / date: la risposta arriva come messaggio di testo
        field = "name" if action == "name" else "date"
        if field == "date" and it["action"] != "add":
            await _safe_answer(query)
            return
        context.chat_data[AWAITING] = (flows.ITEM_FIELD, draft.id, index, field)
        await _safe_answer(query)
        await query.message.reply_text(render.draft_item_prompt(it, index, field))


# ---------- prodotto ----------

async def _product(update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]) -> None:
    query = update.callback_query
    action, pid = parts[1], int(parts[2])
    today = clock.today()
    with session_scope() as s:
        product = s.get(Product, pid)
        if product is None:
            await _safe_answer(query, "Prodotto non trovato.")
            return

        if action == "open":  # da elenchi: apre la scheda in un nuovo messaggio
            text, kb = render.product_card(s, product, today)
            await _safe_answer(query)
            await query.message.reply_text(text, reply_markup=kb)
            return

        if action == "show":  # ritorno alla scheda nello stesso messaggio
            text, kb = render.product_card(s, product, today)
            await _safe_answer(query)
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action == "cat":
            await _safe_answer(query)
            await query.edit_message_reply_markup(render.category_picker(product, inventory.categories(s)))
            return

        if action == "setcat":
            cat = s.get(Category, int(parts[3]))
            if cat:
                product.category_id = cat.id
                s.flush()
                s.refresh(product)
            text, kb = render.product_card(s, product, today)
            await _safe_answer(query, f"Categoria: {cat.name}" if cat else None)
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action == "alert":
            await _safe_answer(query)
            await query.edit_message_reply_markup(render.alert_picker(product))
            return

        if action == "setalert":
            value = parts[3]
            product.alert_days = None if value == "inh" else json.dumps([int(value)])
            s.flush()
            text, kb = render.product_card(s, product, today)
            await _safe_answer(query, "Preavviso aggiornato")
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action == "alerttext":
            context.chat_data[AWAITING] = ("alert", pid)
            await _safe_answer(query)
            await query.message.reply_text(
                f"⏱ Scrivi i giorni di preavviso per <b>{escape(product.display_name)}</b>, "
                "separati da virgola (es. <code>3,1</code>)."
            )
            return

        if action == "ren":
            context.chat_data[AWAITING] = ("rename", pid)
            await _safe_answer(query)
            await query.message.reply_text(f"✏️ Scrivi il nuovo nome per <b>{escape(product.display_name)}</b>.")
            return

        if action == "hist":
            text, kb = render.product_history(s, product)
            await _safe_answer(query)
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action == "syn":
            text, kb = render.synonym_picker(product, inventory.aliases(s, pid))
            await _safe_answer(query)
            await query.edit_message_text(text, reply_markup=kb)
            return

        if action == "unal":
            synonyms = inventory.aliases(s, pid)
            try:
                alias = synonyms[int(parts[3])]
            except (ValueError, IndexError):
                await _safe_answer(query, "Sinonimo non trovato.")
                return
            inventory.remove_alias(s, pid, alias)
            synonyms.remove(alias)
            if synonyms:
                text, kb = render.synonym_picker(product, synonyms)
            else:
                text, kb = render.product_card(s, product, today)
            await _safe_answer(query, f"«{alias}» non è più un sinonimo di {product.display_name}")
            await query.edit_message_text(text, reply_markup=kb)
            return
    await _safe_answer(query)


# ---------- elenchi ----------

async def _lists(update: Update, parts: list[str]) -> None:
    """Elenchi /scorte e /ordine.

    l:ord / l:cat: l'altra vista, in nuovi messaggi.
    l:pick:{vista}:{pagina}: nello stesso messaggio, i pulsanti dei prodotti; l:close:{vista} li richiude.
    """
    query = update.callback_query
    if parts[1] in ("pick", "close"):
        view = parts[2] if len(parts) > 2 and parts[2] in render.LIST_SWITCH else "cat"
        if parts[1] == "pick":
            with session_scope() as s:
                kb = render.product_picker(s, clock.today(), view, int(parts[3]) if len(parts) > 3 else 0)
        else:
            kb = render.list_buttons(view)
        await _safe_answer(query)
        try:
            await query.edit_message_reply_markup(kb)
        except BadRequest as exc:  # stessa pagina premuta di nuovo
            if "not modified" not in str(exc).lower():
                raise
        return
    with session_scope() as s:
        if parts[1] == "ord":
            messages = render.order_messages(s, clock.today())
        else:
            messages = render.stock_messages(s, clock.today())
    await _safe_answer(query)
    for text, kb in messages:
        await query.message.reply_text(text, reply_markup=kb)


# ---------- lotto (scheda prodotto) ----------

async def _batch(update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]) -> None:
    query = update.callback_query
    action, bid = parts[1], int(parts[2])
    with session_scope() as s:
        batch = s.get(Batch, bid)
        if batch is None:
            await _safe_answer(query, "Lotto non trovato.")
            return
        if batch.status != inventory.ACTIVE:
            await _safe_answer(query, "Già aggiornato.")
        elif action == "dec":
            inventory.decrement_batch(batch, 1)
            await _safe_answer(query, "−1")
        elif action == "fin":
            inventory.close_batch(batch, inventory.CONSUMED)
            await _safe_answer(query, "Segnato come finito")
        elif action == "dis":
            inventory.close_batch(batch, inventory.DISCARDED)
            await _safe_answer(query, "Segnato come buttato")
        s.flush()
        text, kb = render.product_card(s, batch.product, clock.today())
    await query.edit_message_text(text, reply_markup=kb)


# ---------- avvisi ----------

async def _notification(update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]) -> None:
    query = update.callback_query
    action, bid, n = parts[1], int(parts[2]), int(parts[3])
    mark = ""
    with session_scope() as s:
        batch = s.get(Batch, bid)
        if batch is None or batch.status != inventory.ACTIVE:
            await _safe_answer(query, "Già aggiornato.")
            mark = "✔️"
        elif action == "c":
            inventory.close_batch(batch, inventory.CONSUMED)
            mark = "✅ consumato"
            await _safe_answer(query, "Segnato come consumato")
        elif action == "d":
            inventory.close_batch(batch, inventory.DISCARDED)
            mark = "🗑 buttato"
            await _safe_answer(query, "Segnato come buttato")
        elif action == "s":
            notifier.snooze(s, bid, clock.today())
            mark = "⏰ domani"
            await _safe_answer(query, "Te lo ricordo domani")
    msg = query.message
    text = render.strike_digest_line(msg.text_html, n, mark)
    markup = render.drop_digest_row(msg.reply_markup, n)
    await query.edit_message_text(text, reply_markup=markup)
