"""Testi e tastiere dei messaggi Telegram (HTML)."""

from __future__ import annotations

import string
from collections import OrderedDict
from datetime import date
from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session
from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Kb

from app.db.models import Category, Draft, Product
from app.services import inventory, notifier, settings_store
from app.services.dates import fmt_long, fmt_short, fmt_when, format_alert_days
from app.services.drafts import ConfirmSummary
from app.services.inventory import fmt_qty, fmt_totals

MAX_MESSAGE = 3800
MAX_TRANSCRIPT = 300
MAX_DIGEST_ITEMS = 20
MAX_BUTTONS = 90
EDIT_PER_ROW = 5

HELP = """<b>🛒 Dispensa Vocale</b>

<b>Aggiungere la spesa</b>
Mandami un <b>vocale</b> (o un messaggio di testo) con prodotti e scadenze, per esempio:
<i>«mozzarella due pezzi scade il 15, latte intero al 22 ottobre, quattro banane»</i>
Ti mostro una bozza: <b>Salva</b>, <b>Correggi</b> o <b>Annulla</b>.
Per correggere scrivi o detta cosa cambiare: <i>«la mozzarella scade il 18, togli le banane»</i>.
Oppure tocca <b>✏️ 1, 2…</b> per cambiare a mano nome, categoria o scadenza di una singola voce.

<b>Nomi personalizzati</b>
Scrivi il nome tra virgolette e lo uso così com'è: <i>«2 "pizzette" al 20»</i>.
Vale anche nelle correzioni: <i>«la terza si chiama "pizzette"»</i>. Lo stesso per il nome scritto con ✏️.
I sinonimi che ho imparato sono nella scheda del prodotto (🏷), dove puoi toglierli.

<b>Togliere prodotti</b>
<i>«ho finito il latte»</i>, <i>«ho buttato lo yogurt»</i>, oppure i pulsanti della scheda prodotto.

<b>Comandi</b>
/scorte – cosa c'è in dispensa, per categoria
/ordine – tutto in ordine di scadenza: cosa consumare prima
/scadenze [giorni] – cosa scade a breve (default 7)
/cerca testo – scheda di un prodotto
/annulla – annulla la bozza in corso
/soglie – preavvisi; <code>/soglie default 3,1</code> · <code>/soglie latticini 5,2</code>
/orario HH:MM – ora del riepilogo giornaliero
/costi – spesa API del mese
/export – file CSV dell'inventario

<b>Interfaccia web</b>
Dal browser, in casa o via Tailscale: <code>http://IP-DEL-SERVER:8080</code>"""


def letter(i: int) -> str:
    return string.ascii_lowercase[i] if i < 26 else str(i + 1)


def _qty(item: dict) -> str:
    return f"{fmt_qty(item['quantity'])} {item['unit']}"


def _date_label(item: dict) -> str:
    if not item.get("expiry_date"):
        return "senza data"
    label = fmt_short(date.fromisoformat(item["expiry_date"]))
    return f"{label} (stimata)" if item.get("expiry_estimated") else label


# ---------- bozza ----------

def draft_message(session: Session, draft: Draft, today: date) -> tuple[str, Kb]:
    items = draft.items_list
    all_add = all(it["action"] == "add" for it in items)
    title = "📝 Bozza spesa" if all_add else "📝 Bozza"
    lines = [f"<b>{title} ({len(items)} {'voce' if len(items) == 1 else 'voci'})</b>", ""]
    for i, it in enumerate(items, start=1):
        lines.append(_draft_line(session, i, it, today))
    if draft.transcript and draft.input_type == "voice":
        t = draft.transcript
        if len(t) > MAX_TRANSCRIPT:
            t = t[:MAX_TRANSCRIPT].rsplit(" ", 1)[0] + "…"
        lines += ["", f"🗣 <i>«{escape(t)}»</i>"]
    lines += ["", "<i>✏️ 1, 2… per modificare nome, categoria o scadenza di una voce</i>"]
    text = _fit("\n".join(lines))

    rows = [[
        Btn("✅ Salva", callback_data=f"d:save:{draft.id}"),
        Btn("✏️ Correggi", callback_data=f"d:fix:{draft.id}"),
        Btn("❌ Annulla", callback_data=f"d:cancel:{draft.id}"),
    ]]
    for i, it in enumerate(items):
        if it["match"] == "probable":
            rows.append([
                Btn(f"{i + 1} ✔ è lui", callback_data=f"d:yes:{draft.id}:{i}"),
                Btn(f"{i + 1} 🆕 nuovo", callback_data=f"d:no:{draft.id}:{i}"),
            ])
    room = MAX_BUTTONS - sum(len(r) for r in rows)
    edit = [Btn(f"✏️ {i + 1}", callback_data=f"d:item:{draft.id}:{i}") for i in range(min(len(items), room))]
    rows += [edit[i:i + EDIT_PER_ROW] for i in range(0, len(edit), EDIT_PER_ROW)]
    return text, Kb(rows)


def draft_item(session: Session, draft: Draft, index: int, today: date) -> tuple[str, Kb]:
    """Scheda di una voce della bozza con i pulsanti di modifica."""
    it = draft.items_list[index]
    did = draft.id
    lines = [f"<b>✏️ Modifica voce {index + 1}</b>", "", _draft_line(session, index + 1, it, today)]
    buttons = [Btn("✏️ Nome", callback_data=f"d:name:{did}:{index}")]
    if it["action"] == "add":
        cat = session.scalar(select(Category).where(Category.name == it["category"]))
        icon = f"{cat.icon} " if cat else ""
        if it["match"] == "new":
            lines.append(f"Categoria: {icon}{escape(it['category'])}")
            buttons.append(Btn("📂 Categoria", callback_data=f"d:cat:{did}:{index}"))
        else:
            lines.append(f"Categoria: {icon}{escape(it['category'])} <i>(del prodotto già in dispensa)</i>")
        buttons.append(Btn("📅 Scadenza", callback_data=f"d:date:{did}:{index}"))
    lines += ["", "Cosa vuoi modificare?"]
    return "\n".join(lines), Kb([buttons, [Btn("↩️ Torna alla bozza", callback_data=f"d:back:{did}")]])


def draft_category_picker(draft: Draft, index: int, categories: list[Category]) -> Kb:
    current = draft.items_list[index]["category"]
    buttons = [
        Btn(f"{'• ' if c.name == current else ''}{c.icon} {c.name}", callback_data=f"d:setcat:{draft.id}:{index}:{c.id}")
        for c in categories
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([Btn("↩️ Indietro", callback_data=f"d:item:{draft.id}:{index}")])
    return Kb(rows)


def draft_item_prompt(it: dict, index: int, field: str) -> str:
    name = escape(it.get("matched_name") if it["match"] == "sure" and it.get("matched_name") else it["display_name"])
    if field == "name":
        return (f"✏️ Scrivi il nome corretto per la voce {index + 1} (ora: <b>{name}</b>).\n"
                "Se è un prodotto già in dispensa, usa lo stesso nome.")
    current = _date_label(it)
    return (f"📅 Scrivi la scadenza di <b>{name}</b> (ora: {current}).\n"
            "Esempi: <i>15/12/26</i>, <i>15 dicembre</i>, <i>fine marzo 2027</i>, <i>tra 10 giorni</i>, "
            "<i>nessuna</i>.")


def _draft_line(session: Session, n: int, it: dict, today: date) -> str:
    warnings = it.get("warnings") or []
    name = escape(it["display_name"])
    if it["match"] == "probable":
        name = f"{escape(it['matched_name'])}? <i>(detto: «{escape(it['name'])}»)</i>"
    elif it["match"] == "sure" and it.get("matched_name"):
        name = escape(it["matched_name"])

    extra = ""
    if it["action"] == "add":
        icon = {"new": "🆕", "sure": "➕", "probable": "≈"}[it["match"]]
        body = f"{name} · {_qty(it)} · {_date_label(it)}"
        if it["match"] == "new":
            body += f" · {escape(it['category'])}"
        elif it["match"] == "sure" and it.get("product_id"):
            extra = _existing_note(session, it)
    else:
        verb = "Consumo" if it["action"] == "consume" else "Buttato"
        icon = "≈" if it["match"] == "probable" else ("➖" if it["action"] == "consume" else "🗑")
        body = f"{verb}: {name} · {_qty(it)}"
        if it.get("product_id") and it["match"] == "sure":
            batches = inventory.active_batches(session, it["product_id"])
            if batches:
                first = batches[0]
                if it.get("expiry_date"):
                    target = date.fromisoformat(it["expiry_date"])
                    first = next((b for b in batches if b.expiry_date == target), first)
                body += f" (lotto {fmt_short(first.expiry_date)})"
            elif "nessun lotto attivo" not in warnings:
                warnings = [*warnings, "nessun lotto attivo"]
    if warnings and it["match"] != "probable":
        icon = "⚠️"
    line = f"{n}. {icon} {body}"
    if warnings:
        line += " — " + escape("; ".join(warnings))
    return line + extra


def _existing_note(session: Session, it: dict) -> str:
    batches = inventory.active_batches(session, it["product_id"])
    if not batches:
        return ""
    same_unit = [b for b in batches if b.unit == it["unit"]]
    qty = sum(b.quantity for b in same_unit)
    dates = ", ".join(fmt_short(b.expiry_date) for b in batches)
    totals = fmt_totals(inventory.ProductStock(batches[0].product, batches).totals())
    note = f"\n      già presenti: {escape(totals)} ({dates})"
    if same_unit:
        note += f" → totale {fmt_qty(qty + it['quantity'])}"
    return note


def draft_error(draft: Draft) -> tuple[str, Kb]:
    text = f"⚠️ <b>Non sono riuscito a elaborare il messaggio</b>\n{escape(draft.error or 'errore sconosciuto')}"
    if draft.transcript:
        text += f"\n\n🗣 <i>«{escape(draft.transcript[:MAX_TRANSCRIPT])}»</i>"
    kb = Kb([[Btn("🔁 Riprova", callback_data=f"d:retry:{draft.id}"),
              Btn("❌ Annulla", callback_data=f"d:cancel:{draft.id}")]])
    return text, kb


def draft_confirmed(summary: ConfirmSummary) -> str:
    return escape(summary.text())


# ---------- scheda prodotto ----------

def product_card(session: Session, product: Product, today: date) -> tuple[str, Kb]:
    cat = product.category
    thresholds = inventory.effective_thresholds(session, product)
    source = inventory.threshold_source(product)
    batches = inventory.active_batches(session, product.id)
    totals = inventory.ProductStock(product, batches).totals()
    synonyms = inventory.aliases(session, product.id)
    lines = [
        f"{cat.icon} <b>{escape(product.display_name)}</b> — {escape(cat.name)}",
        f"Totale: {escape(fmt_totals(totals))} · preavviso: {format_alert_days(thresholds)} gg (da {source})",
    ]
    if synonyms:
        lines.append(f"Riconosciuto anche come: {escape(', '.join(synonyms))}")
    lines.append("")
    rows: list[list[Btn]] = []
    if not batches:
        lines.append("<i>Nessun lotto attivo</i>")
    for i, b in enumerate(batches):
        l = letter(i)
        badge = inventory.status_badge(b.expiry_date, thresholds, today)
        stima = " (stimata)" if b.expiry_estimated else ""
        lines.append(f"{l}) {fmt_qty(b.quantity)} {b.unit} · {fmt_short(b.expiry_date)}{stima} {badge}")
        row = []
        if b.unit in inventory.COUNTABLE_UNITS and b.quantity > 1:
            row.append(Btn(f"{l} −1", callback_data=f"b:dec:{b.id}"))
        row += [Btn(f"{l} ✅ Finito", callback_data=f"b:fin:{b.id}"),
                Btn(f"{l} 🗑", callback_data=f"b:dis:{b.id}")]
        rows.append(row)
    rows.append([
        Btn("📂 Categoria", callback_data=f"p:cat:{product.id}"),
        Btn("⏱ Preavviso", callback_data=f"p:alert:{product.id}"),
        Btn("✏️ Rinomina", callback_data=f"p:ren:{product.id}"),
    ])
    if synonyms:
        rows.append([Btn(f"🏷 Sinonimi ({len(synonyms)})", callback_data=f"p:syn:{product.id}")])
    return "\n".join(lines), Kb(rows)


def synonym_picker(product: Product, synonyms: list[str]) -> tuple[str, Kb]:
    text = (f"🏷 <b>Sinonimi di {escape(product.display_name)}</b>\n\n"
            "Quando dici uno di questi nomi intendo questo prodotto. "
            "Tocca un sinonimo per toglierlo se l'abbinamento è sbagliato.")
    rows = [[Btn(f"❌ {a[:40]}", callback_data=f"p:unal:{product.id}:{i}")] for i, a in enumerate(synonyms[:MAX_BUTTONS])]
    rows.append([Btn("↩️ Indietro", callback_data=f"p:show:{product.id}")])
    return text, Kb(rows)


def category_picker(product: Product, categories: list[Category]) -> Kb:
    rows, row = [], []
    for c in categories:
        mark = "• " if c.id == product.category_id else ""
        row.append(Btn(f"{mark}{c.icon} {c.name}", callback_data=f"p:setcat:{product.id}:{c.id}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([Btn("↩️ Indietro", callback_data=f"p:show:{product.id}")])
    return Kb(rows)


def alert_picker(product: Product) -> Kb:
    pid = product.id
    return Kb([
        [Btn("Eredita dalla categoria", callback_data=f"p:setalert:{pid}:inh")],
        [Btn(f"{d} gg", callback_data=f"p:setalert:{pid}:{d}") for d in (1, 2, 3, 5, 7)],
        [Btn("✍️ Scrivi (es. 3,1)", callback_data=f"p:alerttext:{pid}")],
        [Btn("↩️ Indietro", callback_data=f"p:show:{pid}")],
    ])


# ---------- elenchi ----------

def stock_messages(session: Session, today: date) -> list[tuple[str, Kb | None]]:
    stocks = inventory.stock(session)
    if not stocks:
        return [("📭 La dispensa è vuota. Mandami un vocale con la spesa!", None)]
    by_cat: "OrderedDict[int, list[inventory.ProductStock]]" = OrderedDict()
    cats = {c.id: c for c in inventory.categories(session)}
    for s in sorted(stocks, key=lambda s: (s.product.category_id, s.product.display_name.lower())):
        by_cat.setdefault(s.product.category_id, []).append(s)

    messages: list[tuple[str, Kb | None]] = []
    lines: list[str] = ["<b>📦 Dispensa</b>"]
    buttons: list[Btn] = []

    def flush():
        if len(lines) > 1 or buttons:
            messages.append(("\n".join(lines), _grid(buttons)))

    for cid, items in by_cat.items():
        cat = cats[cid]
        block = ["", f"{cat.icon} <b>{escape(cat.name)}</b>"]
        block_buttons = []
        for s in items:
            th = inventory.effective_thresholds(session, s.product)
            badge = inventory.status_badge(s.nearest_expiry, th, today)
            block.append(f"{badge} {escape(s.product.display_name)} · {escape(fmt_totals(s.totals()))} · "
                         f"{fmt_short(s.nearest_expiry)}")
            block_buttons.append(Btn(s.product.display_name[:30], callback_data=f"p:open:{s.product.id}"))
        if len("\n".join(lines + block)) > MAX_MESSAGE or len(buttons) + len(block_buttons) > MAX_BUTTONS:
            flush()
            lines, buttons = [], []
            block = block[1:]
        lines += block
        buttons += block_buttons
    flush()
    return _with_last_row(messages, [Btn("📅 Per scadenza", callback_data="l:ord")])


def order_messages(session: Session, today: date) -> list[tuple[str, Kb | None]]:
    """Tutti i lotti dal più vicino alla scadenza: cosa consumare prima."""
    batches = inventory.batches_by_expiry(session)
    if not batches:
        return [("📭 La dispensa è vuota. Mandami un vocale con la spesa!", None)]
    messages: list[tuple[str, Kb | None]] = []
    lines: list[str] = ["<b>📅 Dispensa per scadenza</b>", ""]
    buttons: list[Btn] = []
    seen: set[int] = set()
    undated_header = False
    for b in batches:
        name = escape(b.product.display_name)
        qty = f"{fmt_qty(b.quantity)} {b.unit}"
        if b.expiry_date is None:
            line = f"⚪ {name} · {qty}"
            block = [line] if undated_header else ["", "<b>Senza scadenza</b>", line]
            undated_header = True
        else:
            badge = inventory.status_badge(b.expiry_date, inventory.effective_thresholds(session, b.product), today)
            stima = " (stimata)" if b.expiry_estimated else ""
            block = [f"{badge} {fmt_short(b.expiry_date)}{stima} · {name} · {qty}"]
        new_button = b.product_id not in seen
        if len("\n".join(lines + block)) > MAX_MESSAGE or (new_button and len(buttons) >= MAX_BUTTONS):
            messages.append(("\n".join(lines), _grid(buttons)))
            lines, buttons = [], []
            block = [line for line in block if line]
        lines += block
        if new_button:
            seen.add(b.product_id)
            buttons.append(Btn(b.product.display_name[:30], callback_data=f"p:open:{b.product_id}"))
    messages.append(("\n".join(lines), _grid(buttons)))
    return _with_last_row(messages, [Btn("📂 Per categoria", callback_data="l:cat")])


def _with_last_row(messages: list[tuple[str, Kb | None]], row: list[Btn]) -> list[tuple[str, Kb | None]]:
    text, kb = messages[-1]
    rows = [list(r) for r in kb.inline_keyboard] if kb else []
    messages[-1] = (text, Kb([*rows, row]))
    return messages


def expiring_message(session: Session, today: date, days: int) -> tuple[str, Kb | None]:
    batches = notifier.upcoming(session, today, days)
    if not batches:
        return f"✅ Niente in scadenza nei prossimi {days} giorni.", None
    lines = [f"<b>📅 In scadenza entro {days} giorni</b>", ""]
    seen: dict[int, Btn] = {}
    for b in batches:
        th = inventory.effective_thresholds(session, b.product)
        badge = inventory.status_badge(b.expiry_date, th, today)
        lines.append(f"{badge} {escape(b.product.display_name)} · {fmt_qty(b.quantity)} {b.unit} · "
                     f"{fmt_when(b.expiry_date, today)}")
        seen.setdefault(b.product_id, Btn(b.product.display_name[:30], callback_data=f"p:open:{b.product_id}"))
    return _fit("\n".join(lines)), _grid(list(seen.values())[:MAX_BUTTONS])


def search_results(results: list[tuple[Product, float]]) -> tuple[str, Kb | None]:
    if not results:
        return "🔍 Nessun prodotto trovato.", None
    return "🔍 Risultati:", _grid([Btn(p.display_name[:30], callback_data=f"p:open:{p.id}") for p, _ in results])


GROUP_TITLES = OrderedDict([("expired", "⛔ Scaduti"), ("urgent", "🔴 Oggi / domani"), ("upcoming", "🟡 Prossimi giorni")])


def digest(due: list[notifier.DueItem], today: date) -> tuple[str, Kb]:
    shown = due[:MAX_DIGEST_ITEMS]
    lines = [f"<b>🛒 Scadenze — {fmt_long(today)}</b>"]
    rows = []
    n = 0
    for group, title in GROUP_TITLES.items():
        members = [d for d in shown if d.group == group]
        if not members:
            continue
        lines += ["", f"<b>{title}</b>"]
        for d in members:
            n += 1
            qty = f"{fmt_qty(d.quantity)} {d.unit}"
            if d.product_total > d.quantity:
                qty += f" (di {fmt_qty(d.product_total)})"
            lines.append(f"{n}. {escape(d.name)} · {qty} · {fmt_when(d.expiry, today)}")
            rows.append([
                Btn(f"{n} ✅", callback_data=f"n:c:{d.batch_id}:{n}"),
                Btn(f"{n} 🗑", callback_data=f"n:d:{d.batch_id}:{n}"),
                Btn(f"{n} ⏰", callback_data=f"n:s:{d.batch_id}:{n}"),
            ])
    if len(due) > len(shown):
        lines += ["", f"…e altre {len(due) - len(shown)} voci: usa /scadenze"]
    return _fit("\n".join(lines)), Kb(rows)


def thresholds_message(session: Session) -> str:
    default = settings_store.default_alert_days(session)
    lines = ["<b>⏱ Preavvisi (giorni prima della scadenza)</b>", "",
             f"Default: <b>{format_alert_days(default)}</b>", ""]
    for c in inventory.categories(session):
        lines.append(f"{c.icon} {escape(c.name)}: {format_alert_days(c.alert_days_list)}")
    overrides = list(session.scalars(select(Product).where(Product.alert_days.is_not(None))))
    if overrides:
        lines += ["", "<b>Prodotti con preavviso personalizzato</b>"]
        for p in overrides:
            lines.append(f"• {escape(p.display_name)}: {format_alert_days(p.alert_days_list)}")
    lines += ["", "Modifica: <code>/soglie default 3,1</code> · <code>/soglie latticini 5,2</code>",
              "Per un singolo prodotto usa ⏱ nella sua scheda."]
    return "\n".join(lines)


# ---------- utilità ----------

def _grid(buttons: list[Btn], per_row: int = 2) -> Kb | None:
    if not buttons:
        return None
    return Kb([buttons[i:i + per_row] for i in range(0, len(buttons), per_row)])


def _fit(text: str) -> str:
    if len(text) <= MAX_MESSAGE:
        return text
    cut = text[:MAX_MESSAGE].rsplit("\n", 1)[0]
    return cut + "\n…"


def strike_digest_line(html_text: str, n: int, mark: str) -> str:
    out = []
    for line in html_text.split("\n"):
        if line.startswith(f"{n}. ") and not line.startswith("<s>"):
            line = f"<s>{line}</s> {mark}"
        out.append(line)
    return "\n".join(out)


def drop_digest_row(markup: Kb | None, n: int) -> Kb | None:
    if markup is None:
        return None
    rows = [
        list(row) for row in markup.inline_keyboard
        if not any((b.callback_data or "").endswith(f":{n}") and (b.callback_data or "").startswith("n:")
                   for b in row)
    ]
    return Kb(rows) if rows else None
