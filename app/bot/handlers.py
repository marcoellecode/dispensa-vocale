"""Handler di messaggi e comandi (§9.1)."""

from __future__ import annotations

import json
import logging
from html import escape

from rapidfuzz import fuzz, process
from telegram import Update
from telegram.ext import ContextTypes

from app import clock
from app.bot import flows, render
from app.bot.common import restricted, safe_edit
from app.bot.flows import AWAITING
from app.config import get_settings
from app.db.models import Product
from app.db.session import session_scope
from app.services import drafts, inventory, reports, settings_store
from app.services.dates import MONTH_NAMES, format_alert_days, parse_alert_days
from app.services.inventory import InventoryError
from app.services.reconcile import search_products

log = logging.getLogger(__name__)


# ---------- messaggi ----------

def _reply_to_draft(update: Update) -> str | None:
    """Se il messaggio risponde alla bozza in revisione, ne restituisce l'id."""
    reply = update.effective_message.reply_to_message
    if reply is None:
        return None
    with session_scope() as s:
        d = drafts.current_review(s)
        if d and d.telegram_message_id == reply.message_id:
            return d.id
    return None


def _awaiting_fix(context: ContextTypes.DEFAULT_TYPE) -> str | None:
    aw = context.chat_data.get(AWAITING)
    return aw[1] if aw and aw[0] == "fix" else None


@restricted
async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    media = msg.voice or msg.audio
    if media is None:
        return
    if flows.awaiting_item(context):
        # un vocale qui annullerebbe la bozza in corso: nome e scadenza della voce si scrivono
        await msg.reply_text("✍️ Per modificare la voce <b>scrivi</b> il testo. "
                             "Per una correzione a voce torna alla bozza (↩️) e usa ✏️ Correggi.")
        return
    limit = get_settings().max_audio_minutes
    if media.duration and media.duration > limit * 60:
        await msg.reply_text(f"⏱ Il vocale è troppo lungo: il limite è {limit} minuti.")
        return
    tg_file = await media.get_file()
    draft_id = _awaiting_fix(context) or _reply_to_draft(update)
    if draft_id:
        await flows.correction(context, msg, draft_id, tg_file=tg_file)
    else:
        context.chat_data.pop(AWAITING, None)
        await flows.new_input(context, msg, tg_file=tg_file)


@restricted
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    text = (msg.text or "").strip()
    if not text:
        return
    aw = context.chat_data.get(AWAITING)
    if aw and aw[0] == "alert":
        await _set_product_alert_text(update, context, aw[1], text)
        return
    if aw and aw[0] == "rename":
        await _rename_product(update, context, aw[1], text)
        return
    item = flows.awaiting_item(context)
    if item:
        await flows.edit_item(context, msg, *item, text)
        return
    draft_id = _awaiting_fix(context) or _reply_to_draft(update)
    if draft_id:
        await flows.correction(context, msg, draft_id, text=text)
    else:
        await flows.new_input(context, msg, text=text)


async def _set_product_alert_text(update: Update, context: ContextTypes.DEFAULT_TYPE, pid: int, text: str) -> None:
    msg = update.effective_message
    try:
        days = parse_alert_days(text)
    except ValueError as exc:
        await msg.reply_text(f"⚠️ {escape(str(exc))}. Scrivi i giorni separati da virgola, es. <code>3,1</code>.")
        return
    context.chat_data.pop(AWAITING, None)
    with session_scope() as s:
        p = s.get(Product, pid)
        if p is None:
            await msg.reply_text("Prodotto non trovato.")
            return
        p.alert_days = json.dumps(days)
        s.flush()
        text_out, kb = render.product_card(s, p, clock.today())
    await msg.reply_text(text_out, reply_markup=kb)


async def _rename_product(update: Update, context: ContextTypes.DEFAULT_TYPE, pid: int, text: str) -> None:
    msg = update.effective_message
    context.chat_data.pop(AWAITING, None)
    try:
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                await msg.reply_text("Prodotto non trovato.")
                return
            inventory.rename_product(s, p, text)
            text_out, kb = render.product_card(s, p, clock.today())
    except InventoryError as exc:
        await msg.reply_text(f"⚠️ {escape(str(exc))}")
        return
    await msg.reply_text(text_out, reply_markup=kb)


# ---------- comandi ----------

@restricted
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(render.HELP)


@restricted
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(render.HELP)


@restricted
async def cmd_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with session_scope() as s:
        messages = render.stock_messages(s, clock.today())
    for text, kb in messages:
        await update.effective_message.reply_text(text, reply_markup=kb)


@restricted
async def cmd_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with session_scope() as s:
        messages = render.order_messages(s, clock.today())
    for text, kb in messages:
        await update.effective_message.reply_text(text, reply_markup=kb)


@restricted
async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/storico, /storico 30 (giorni) oppure /storico latte (tutto lo storico di un prodotto)."""
    args = context.args or []
    today = clock.today()
    with session_scope() as s:
        if not args:
            texts = render.history_messages(s, today, 7)
        elif len(args) == 1 and args[0].isdigit():
            texts = render.history_messages(s, today, max(1, min(int(args[0]), 3650)))
        else:
            found = search_products(s, " ".join(args), limit=1)
            if not found:
                texts = [f"🔍 Nessun prodotto trovato per «{escape(' '.join(args))}»."]
            else:
                texts = render.history_messages(s, today, None, product=found[0][0])
    for text in texts:
        await update.effective_message.reply_text(text)


@restricted
async def cmd_expiring(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    days = 7
    if context.args:
        try:
            days = max(0, min(int(context.args[0]), 3650))
        except ValueError:
            await update.effective_message.reply_text("Uso: <code>/scadenze 7</code>")
            return
    with session_scope() as s:
        text, kb = render.expiring_message(s, clock.today(), days)
    await update.effective_message.reply_text(text, reply_markup=kb)


@restricted
async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args or []).strip()
    if not query:
        await update.effective_message.reply_text("Uso: <code>/cerca latte</code>")
        return
    with session_scope() as s:
        results = search_products(s, query)
        if len(results) == 1 or (results and results[0][1] >= 95 and (len(results) == 1 or results[1][1] < 95)):
            text, kb = render.product_card(s, results[0][0], clock.today())
        else:
            text, kb = render.search_results(results)
    await update.effective_message.reply_text(text, reply_markup=kb)


@restricted
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.chat_data.pop(AWAITING, None)
    with session_scope() as s:
        d = drafts.current_review(s)
        if d is None:
            await update.effective_message.reply_text("Non c'è nessuna bozza in corso.")
            return
        drafts.cancel(d)
        mid = d.telegram_message_id
    await safe_edit(context, update.effective_chat.id, mid, "❌ Bozza annullata.")
    await update.effective_message.reply_text("❌ Bozza annullata.")


@restricted
async def cmd_thresholds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    args = context.args or []
    with session_scope() as s:
        if not args:
            await msg.reply_text(render.thresholds_message(s))
            return
        if len(args) < 2:
            await msg.reply_text("Uso: <code>/soglie default 3,1</code> oppure <code>/soglie latticini 5,2</code>")
            return
        target, value = " ".join(args[:-1]), args[-1]
        try:
            days = parse_alert_days(value)
        except ValueError as exc:
            await msg.reply_text(f"⚠️ {escape(str(exc))}")
            return
        if target.lower() == "default":
            settings_store.set_(s, settings_store.DEFAULT_ALERT_DAYS, format_alert_days(days))
            await msg.reply_text(f"✅ Preavviso di default: <b>{format_alert_days(days)}</b> giorni.")
            return
        cats = inventory.categories(s)
        best = process.extractOne(target, {c.id: c.name for c in cats}, scorer=fuzz.WRatio)
        if not best or best[1] < 60:
            await msg.reply_text("⚠️ Categoria non trovata. Elenco con /soglie")
            return
        cat = next(c for c in cats if c.id == best[2])
        cat.alert_days = json.dumps(days)
        await msg.reply_text(f"✅ {cat.icon} {escape(cat.name)}: preavviso <b>{format_alert_days(days)}</b> giorni.")


@restricted
async def cmd_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from app.bot import jobs

    msg = update.effective_message
    if not context.args:
        with session_scope() as s:
            t = settings_store.notify_time(s)
        await msg.reply_text(f"⏰ Riepilogo giornaliero alle <b>{t:%H:%M}</b>. Modifica: <code>/orario 08:45</code>")
        return
    try:
        t = settings_store.parse_time(context.args[0])
    except ValueError as exc:
        await msg.reply_text(f"⚠️ {escape(str(exc))}")
        return
    with session_scope() as s:
        settings_store.set_(s, settings_store.NOTIFY_TIME, f"{t:%H:%M}")
    jobs.schedule_digest(context.application, t)
    await msg.reply_text(f"✅ Riepilogo giornaliero alle <b>{t:%H:%M}</b>.")


@restricted
async def cmd_costs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    now = clock.naive_now()
    with session_scope() as s:
        total, count = reports.month_cost(s, now)
    await update.effective_message.reply_text(
        f"💰 Spesa API stimata di {MONTH_NAMES[now.month - 1]}: <b>{total:.4f} $</b> ({count} elaborazioni)"
    )


@restricted
async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with session_scope() as s:
        data, rows = reports.inventory_csv(s)
    name = f"dispensa-{clock.today():%Y%m%d}.csv"
    await update.effective_message.reply_document(document=data, filename=name,
                                                  caption=f"📄 {rows} lotti attivi")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Errore non gestito: %s", context.error, exc_info=context.error)
