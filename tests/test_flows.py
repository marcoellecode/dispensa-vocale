"""Test end-to-end degli handler Telegram con bot e AI simulati."""

from __future__ import annotations

import subprocess
from datetime import date, timedelta
from html.parser import HTMLParser

import pytest

from app.ai.client import AIError
from app.bot import callbacks, handlers, jobs
from app.db.models import Batch, Category, Draft, Product
from app.db.session import session_scope
from app.services import drafts, inventory
from app.services.ingest import Pipeline
from tests.conftest import TODAY
from tests.fakes import (
    FakeBot,
    FakeMessage,
    FakeQuery,
    FakeStructurer,
    FakeTranscriber,
    FakeVoice,
    item,
    make_context,
    make_update,
)

CHAT = 4242
ALLOWED_TAGS = {"b", "i", "s", "code"}


class _TagChecker(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        assert tag in ALLOWED_TAGS, f"tag non ammesso: {tag}"
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack.pop() == tag, f"tag non bilanciato: {tag}"


def assert_valid_html(text: str):
    p = _TagChecker()
    p.feed(text)
    p.close()
    assert not p.stack, f"tag non chiusi: {p.stack}"
    assert len(text) <= 4096


@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
def ctx(bot):
    structurer = FakeStructurer()
    transcriber = FakeTranscriber()
    pipe = Pipeline(transcriber, structurer, 0.7, 600)
    return make_context(bot, pipe)


def all_texts(bot):
    return [e["text"] for e in bot.edits] + [s["text"] for s in bot.sent]


def last_markup_callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def current_draft():
    with session_scope() as s:
        d = drafts.current_review(s)
        return (d.id, d.telegram_message_id) if d else (None, None)


async def send_text(bot, ctx, text, reply_to=None, chat=CHAT):
    msg = FakeMessage(bot, chat, text=text, reply_to=reply_to)
    await handlers.on_text(make_update(chat, message=msg), ctx)
    return msg


async def press(bot, ctx, data, message=None):
    message = message or FakeMessage(bot, CHAT, text="", message_id=1)
    q = FakeQuery(bot, message, data)
    await callbacks.on_callback(make_update(CHAT, query=q), ctx)
    return q


# ---------- inserimento e conferma ----------

async def test_text_to_draft_to_save(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[
        item("mozzarella", "2026-10-15", 2, category="Latticini e formaggi"),
        item("banana", None, 4, category="Frutta e verdura"),
    ]]
    await send_text(bot, ctx, "mozzarella due pezzi al 15, quattro banane")
    draft_id, mid = current_draft()
    assert draft_id
    edit = bot.edits[-1]
    assert edit["message_id"] == mid
    assert "Bozza spesa (2 voci)" in edit["text"]
    assert "🆕 Mozzarella · 2 pz · 15/10/26 · Latticini e formaggi" in edit["text"]
    assert "17/10/26 (stimata)" in edit["text"]
    assert last_markup_callbacks(edit["markup"])[:3] == [f"d:save:{draft_id}", f"d:fix:{draft_id}",
                                                         f"d:cancel:{draft_id}"]

    q = await press(bot, ctx, f"d:save:{draft_id}")
    assert "Salvati 2 lotti" in q.edited[-1]["text"]
    with session_scope() as s:
        assert s.query(Batch).count() == 2
        assert s.get(Draft, draft_id).status == drafts.CONFIRMED
        assert s.get(Draft, draft_id).cost_usd > 0

    q = await press(bot, ctx, f"d:save:{draft_id}")
    assert q.answers[-1][0] == "Questa bozza non è più attiva."
    for t in all_texts(bot):
        assert_valid_html(t)


async def test_voice_pipeline_with_real_ffmpeg(db, today, bot, ctx, tmp_path):
    src = tmp_path / "voice.ogg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:a", "libopus", str(src)], check=True)
    pipe = ctx.bot_data["pipeline"]
    pipe.structurer.extractions = [[item("mozzarella", "2026-10-15", 2, category="Latticini e formaggi")]]
    msg = FakeMessage(bot, CHAT, voice=FakeVoice(src, duration=3))
    await handlers.on_voice(make_update(CHAT, message=msg), ctx)

    assert len(pipe.transcriber.calls) == 1
    path, seconds, prompt = pipe.transcriber.calls[0]
    assert path.suffix == ".mp3" and 2.5 < seconds < 3.5
    assert pipe.structurer.seen_text == ["mozzarella due pezzi scade il quindici"]
    draft_id, _ = current_draft()
    with session_scope() as s:
        d = s.get(Draft, draft_id)
        assert d.input_type == "voice" and d.transcript.startswith("mozzarella")
        audio = d.audio_path
    assert "🗣" in bot.edits[-1]["text"]

    await press(bot, ctx, f"d:save:{draft_id}")
    from pathlib import Path

    assert not Path(audio).exists() and not Path(audio).with_suffix(".mp3").exists()


async def test_voice_too_long_rejected(db, today, bot, ctx, tmp_path):
    msg = FakeMessage(bot, CHAT, voice=FakeVoice(tmp_path / "x.ogg", duration=11 * 60))
    await handlers.on_voice(make_update(CHAT, message=msg), ctx)
    assert "troppo lungo" in msg.replies[-1]["text"]
    assert current_draft() == (None, None)


async def test_silent_voice(db, today, bot, ctx, tmp_path):
    src = tmp_path / "silence.ogg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                    "-t", "3", "-c:a", "libopus", str(src)], check=True)
    msg = FakeMessage(bot, CHAT, voice=FakeVoice(src, duration=3))
    await handlers.on_voice(make_update(CHAT, message=msg), ctx)
    assert "Non ho sentito nulla" in bot.edits[-1]["text"]
    assert ctx.bot_data["pipeline"].transcriber.calls == []


async def test_new_message_supersedes_draft(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pane", None, category="Pane e prodotti da forno")],
                                                        [item("latte", None, category="Latticini e formaggi")]]
    await send_text(bot, ctx, "pane")
    first, first_mid = current_draft()
    await send_text(bot, ctx, "latte")
    second, _ = current_draft()
    assert first != second
    assert any(e["message_id"] == first_mid and "sostituita" in e["text"] for e in bot.edits)


async def test_no_items_found(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[]]
    await send_text(bot, ctx, "che bella giornata")
    assert "Non ho trovato prodotti" in bot.edits[-1]["text"]
    assert current_draft() == (None, None)


# ---------- correzioni ----------

async def test_correction_via_button(db, today, bot, ctx):
    st = ctx.bot_data["pipeline"].structurer
    st.extractions = [[item("mozzarella", "2026-10-15", 2, category="Latticini e formaggi"),
                       item("banana", None, 4, category="Frutta e verdura")]]
    st.corrections = [[item("mozzarella", "2026-10-18", 2, category="Latticini e formaggi")]]
    await send_text(bot, ctx, "spesa")
    draft_id, old_mid = current_draft()

    await press(bot, ctx, f"d:fix:{draft_id}")
    assert ctx.chat_data["awaiting"] == ("fix", draft_id)
    assert "Scrivi o detta la correzione" in bot.sent[-1]["text"]

    await send_text(bot, ctx, "la mozzarella scade il 18, togli le banane")
    sent_items, correction = st.seen_corrections[0]
    assert correction == "la mozzarella scade il 18, togli le banane"
    assert [i["name"] for i in sent_items] == ["mozzarella", "banana"]
    assert sent_items[1]["expiry_date"] is None  # stimata → null per l'LLM

    same_id, new_mid = current_draft()
    assert same_id == draft_id and new_mid != old_mid
    assert any(e["message_id"] == old_mid and "aggiornata" in e["text"] for e in bot.edits)
    new_text = [e["text"] for e in bot.edits if e["message_id"] == new_mid][-1]
    assert "Bozza spesa (1 voce)" in new_text and "18/10/26" in new_text
    assert "awaiting" not in ctx.chat_data


async def test_correction_via_reply(db, today, bot, ctx):
    st = ctx.bot_data["pipeline"].structurer
    st.extractions = [[item("pane", None, category="Pane e prodotti da forno")]]
    st.corrections = [[item("pane", None, 2, category="Pane e prodotti da forno")]]
    await send_text(bot, ctx, "pane")
    draft_id, mid = current_draft()
    reply_to = FakeMessage(bot, CHAT, text="bozza", message_id=mid)
    await send_text(bot, ctx, "sono due", reply_to=reply_to)
    assert st.seen_corrections and st.seen_corrections[0][1] == "sono due"


async def test_correction_error_keeps_draft(db, today, bot, ctx):
    st = ctx.bot_data["pipeline"].structurer
    st.extractions = [[item("pane", None, category="Pane e prodotti da forno")]]

    async def boom(*a, **k):
        raise AIError("Strutturazione: errore 500")

    st.correct = boom
    await send_text(bot, ctx, "pane")
    draft_id, _ = current_draft()
    ctx.chat_data["awaiting"] = ("fix", draft_id)
    await send_text(bot, ctx, "togli tutto")
    assert "La bozza precedente resta valida" in bot.edits[-1]["text"]
    assert current_draft()[0] == draft_id


# ---------- match probabili ----------

async def test_probable_buttons(db, today, bot, ctx):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, "latte intero", "Latticini e formaggi", "pz")
        inventory.add_batch(s, p, 2, "pz", date(2026, 10, 14), False, TODAY)
    ctx.bot_data["pipeline"].structurer.extractions = [[item("latte", "2026-10-22", category="Latticini e formaggi")]]
    await send_text(bot, ctx, "latte al 22")
    draft_id, _ = current_draft()
    text, markup = bot.edits[-1]["text"], bot.edits[-1]["markup"]
    assert "≈ Latte intero?" in text
    assert f"d:yes:{draft_id}:0" in last_markup_callbacks(markup)

    q = await press(bot, ctx, f"d:save:{draft_id}")
    assert q.answers[-1][1] is True  # alert: rispondi prima

    q = await press(bot, ctx, f"d:yes:{draft_id}:0")
    assert "➕ Latte intero" in q.edited[-1]["text"]
    assert "già presenti: 2 pz (14/10/26) → totale 3" in q.edited[-1]["text"]
    q = await press(bot, ctx, f"d:save:{draft_id}")
    assert "Salvati 1 lotto" in q.edited[-1]["text"]
    with session_scope() as s:
        assert s.query(Product).count() == 1


async def test_consume_by_voice_text(db, today, bot, ctx):
    # Criterio 10: "ho finito il latte" → consumo FEFO dopo conferma
    with session_scope() as s:
        p = inventory.get_or_create_product(s, "latte intero", "Latticini e formaggi", "pz")
        a, _ = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 18), False, TODAY)
        b, _ = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 14), False, TODAY)
    ctx.bot_data["pipeline"].structurer.extractions = [[item("latte intero", None, action="consume",
                                                             category="Latticini e formaggi")]]
    await send_text(bot, ctx, "ho finito il latte")
    assert "➖ Consumo: Latte intero · 1 pz (lotto 14/10/26)" in bot.edits[-1]["text"]
    assert bot.edits[-1]["text"].startswith("<b>📝 Bozza (1 voce)</b>")
    draft_id, _ = current_draft()
    await press(bot, ctx, f"d:save:{draft_id}")
    with session_scope() as s:
        assert s.get(Batch, b.id).status == inventory.CONSUMED
        assert s.get(Batch, a.id).status == inventory.ACTIVE


# ---------- modifica di una singola voce ----------

def category_id(name):
    with session_scope() as s:
        return s.query(Category).filter_by(name=name).one().id


async def test_edit_item_name_category_and_date(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[
        item("mozarela", None, 2, category="Altro"),
        item("banana", None, 4, category="Frutta e verdura"),
    ]]
    await send_text(bot, ctx, "mozarela due pezzi, quattro banane")
    draft_id, mid = current_draft()
    text, markup = bot.edits[-1]["text"], bot.edits[-1]["markup"]
    assert "senza scadenza" in text
    assert [f"d:item:{draft_id}:0", f"d:item:{draft_id}:1"] == last_markup_callbacks(markup)[-2:]

    # scheda della voce
    draft_msg = FakeMessage(bot, CHAT, text=text, message_id=mid)
    q = await press(bot, ctx, f"d:item:{draft_id}:0", message=draft_msg)
    assert "Modifica voce 1" in q.edited[-1]["text"]
    assert last_markup_callbacks(q.edited[-1]["markup"]) == [
        f"d:name:{draft_id}:0", f"d:cat:{draft_id}:0", f"d:date:{draft_id}:0", f"d:back:{draft_id}"]

    # nome scritto
    await press(bot, ctx, f"d:name:{draft_id}:0", message=draft_msg)
    assert ctx.chat_data["awaiting"] == ("item", draft_id, 0, "name")
    assert "nome corretto per la voce 1" in bot.sent[-1]["text"]
    await send_text(bot, ctx, "Mozzarella di bufala")
    assert "awaiting" not in ctx.chat_data
    same_id, new_mid = current_draft()
    assert same_id == draft_id and new_mid != mid
    assert "1. ⚠️ Mozzarella di bufala · 2 pz · senza data · Altro — senza scadenza" in bot.sent[-1]["text"]
    assert any(e["message_id"] == mid and "aggiornata" in e["text"] for e in bot.edits)

    # categoria con i pulsanti: la scadenza mancante viene stimata dalla nuova categoria (7 giorni)
    draft_msg = FakeMessage(bot, CHAT, text=bot.sent[-1]["text"], message_id=new_mid)
    q = await press(bot, ctx, f"d:cat:{draft_id}:0", message=draft_msg)
    cat_id = category_id("Latticini e formaggi")
    assert f"d:setcat:{draft_id}:0:{cat_id}" in last_markup_callbacks(q.edited[-1]["markup"])
    q = await press(bot, ctx, f"d:setcat:{draft_id}:0:{cat_id}", message=draft_msg)
    assert "Mozzarella di bufala · 2 pz · 19/10/26 (stimata) · Latticini e formaggi" in q.edited[-1]["text"]

    # scadenza scritta: prima un testo non valido (resta in attesa), poi la data
    await press(bot, ctx, f"d:date:{draft_id}:0", message=draft_msg)
    assert ctx.chat_data["awaiting"] == ("item", draft_id, 0, "date")
    await send_text(bot, ctx, "boh")
    assert "Data non riconosciuta «boh»" in bot.sent[-1]["text"]
    assert ctx.chat_data["awaiting"] == ("item", draft_id, 0, "date")
    await send_text(bot, ctx, "15/12/27")
    assert "Mozzarella di bufala · 2 pz · 15/12/27 · Latticini e formaggi" in bot.sent[-1]["text"]

    final_id = current_draft()[1]
    await press(bot, ctx, f"d:save:{draft_id}", message=FakeMessage(bot, CHAT, text="", message_id=final_id))
    with session_scope() as s:
        p = s.query(Product).filter_by(name="mozzarella di bufala").one()
        assert p.display_name == "Mozzarella di bufala" and p.category.name == "Latticini e formaggi"
        assert [b.expiry_date for b in p.batches] == [date(2027, 12, 15)]
        assert not any(b.expiry_estimated for b in p.batches)
    for t in all_texts(bot):
        assert_valid_html(t)


async def test_edit_item_name_links_existing_product(db, today, bot, ctx):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, "latte intero", "Latticini e formaggi", "pz")
        inventory.add_batch(s, p, 2, "pz", date(2026, 10, 14), False, TODAY)
    ctx.bot_data["pipeline"].structurer.extractions = [[item("lattina", "2026-10-22", category="Bevande")]]
    await send_text(bot, ctx, "lattina al 22")
    draft_id, _ = current_draft()
    assert "1. 🆕 Lattina · 1 pz · 22/10/26 · Bevande" in bot.edits[-1]["text"]  # capito male

    await press(bot, ctx, f"d:name:{draft_id}:0")
    await send_text(bot, ctx, "latte intero")
    text = bot.sent[-1]["text"]
    assert "1. ➕ Latte intero · 1 pz · 22/10/26" in text and "già presenti" in text

    # categoria: è quella del prodotto esistente, non si cambia dalla bozza
    q = await press(bot, ctx, f"d:item:{draft_id}:0")
    assert "(del prodotto già in dispensa)" in q.edited[-1]["text"]
    assert f"d:cat:{draft_id}:0" not in last_markup_callbacks(q.edited[-1]["markup"])
    q = await press(bot, ctx, f"d:setcat:{draft_id}:0:{category_id('Bevande')}")
    assert q.answers[-1][1] is True

    await press(bot, ctx, f"d:save:{draft_id}")
    with session_scope() as s:
        assert s.query(Product).count() == 1
        assert s.query(Batch).count() == 2


async def test_edit_item_date_none_and_past(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pasta", None, category="Pasta, riso e cereali")]]
    await send_text(bot, ctx, "pasta")
    draft_id, _ = current_draft()
    assert "12/10/27 (stimata)" in bot.edits[-1]["text"]

    await press(bot, ctx, f"d:date:{draft_id}:0")
    await send_text(bot, ctx, "1/10/26")
    assert "⚠️ Pasta · 1 pz · 01/10/26" in bot.sent[-1]["text"] and "data passata, verifica" in bot.sent[-1]["text"]

    await press(bot, ctx, f"d:date:{draft_id}:0")
    await send_text(bot, ctx, "nessuna")
    assert "Pasta · 1 pz · senza data" in bot.sent[-1]["text"]
    assert "data passata" not in bot.sent[-1]["text"]

    # «nessuna» scritta dall'utente: cambiando categoria non si stima di nuovo
    with session_scope() as s:
        d = s.get(Draft, draft_id)
        drafts.set_item_category(s, d, 0, category_id("Uova"), TODAY)
        assert d.items_list[0]["expiry_date"] is None


async def test_voice_while_editing_item_keeps_draft(db, today, bot, ctx, tmp_path):
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pane", None, category="Pane e prodotti da forno")]]
    await send_text(bot, ctx, "pane")
    draft_id, _ = current_draft()
    await press(bot, ctx, f"d:name:{draft_id}:0")
    msg = FakeMessage(bot, CHAT, voice=FakeVoice(tmp_path / "x.ogg", duration=3))
    await handlers.on_voice(make_update(CHAT, message=msg), ctx)
    assert "scrivi" in msg.replies[-1]["text"]
    assert current_draft()[0] == draft_id
    assert ctx.chat_data["awaiting"] == ("item", draft_id, 0, "name")

    # tornando alla bozza l'attesa del testo si annulla
    await press(bot, ctx, f"d:back:{draft_id}")
    assert "awaiting" not in ctx.chat_data


async def test_edit_item_on_closed_draft(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pane", None, category="Pane e prodotti da forno")]]
    await send_text(bot, ctx, "pane")
    draft_id, _ = current_draft()
    await press(bot, ctx, f"d:name:{draft_id}:0")
    await press(bot, ctx, f"d:save:{draft_id}")
    q = await press(bot, ctx, f"d:item:{draft_id}:0")
    assert q.answers[-1][0] == "Questa bozza non è più attiva."
    q = await press(bot, ctx, f"d:item:{draft_id}:7")
    assert q.answers[-1][0] == "Questa bozza non è più attiva."


# ---------- lista per scadenza ----------

async def test_order_list_by_expiry(db, today, bot, ctx):
    with session_scope() as s:
        moz = inventory.get_or_create_product(s, "mozzarella", "Latticini e formaggi", "pz")
        inventory.add_batch(s, moz, 1, "pz", date(2026, 10, 20), False, TODAY)
        inventory.add_batch(s, moz, 2, "pz", date(2026, 10, 13), False, TODAY)
        panna = inventory.get_or_create_product(s, "panna", "Latticini e formaggi", "pz")
        inventory.add_batch(s, panna, 1, "pz", date(2026, 10, 10), False, TODAY)
        pasta = inventory.get_or_create_product(s, "pasta", "Pasta, riso e cereali", "conf")
        inventory.add_batch(s, pasta, 2, "conf", date(2027, 3, 15), True, TODAY)
        sale = inventory.get_or_create_product(s, "sale", "Condimenti e salse", "conf")
        inventory.add_batch(s, sale, 1, "conf", None, False, TODAY)
        ids = [panna.id, moz.id, pasta.id, sale.id]

    msg = FakeMessage(bot, CHAT, text="/ordine")
    await handlers.cmd_order(make_update(CHAT, message=msg), ctx)
    [reply] = msg.replies
    lines = reply["text"].split("\n")
    assert lines[0] == "<b>📅 Dispensa per scadenza</b>"
    assert lines[2:] == [
        "⛔ 10/10/26 · Panna · 1 pz",
        "🔴 13/10/26 · Mozzarella · 2 pz",
        "🟢 20/10/26 · Mozzarella · 1 pz",
        "🟢 15/03/27 (stimata) · Pasta · 2 conf",
        "",
        "<b>Senza scadenza</b>",
        "⚪ Sale · 1 conf",
    ]
    # nessun pulsante per prodotto: solo ✏️ Modifica e il cambio di vista
    assert last_markup_callbacks(reply["markup"]) == ["l:pick:ord:0", "l:cat"]
    assert_valid_html(reply["text"])

    # ✏️ Modifica apre i prodotti nello stesso messaggio, nello stesso ordine della lista
    q = await press(bot, ctx, "l:pick:ord:0")
    labels = [b.text for row in q.edited[-1]["markup"].inline_keyboard for b in row]
    assert labels == ["⛔ Panna", "🔴 Mozzarella", "🟢 Pasta", "⚪ Sale", "✖️ Chiudi"]
    assert last_markup_callbacks(q.edited[-1]["markup"]) == [f"p:open:{i}" for i in ids] + ["l:close:ord"]
    q = await press(bot, ctx, "l:close:ord", message=q.message)
    assert last_markup_callbacks(q.edited[-1]["markup"]) == ["l:pick:ord:0", "l:cat"]
    assert len(bot.sent) == 1 and len(msg.replies) == 1  # solo la lista: la conversazione non si allunga

    # da /ordine a /scorte e ritorno, con i pulsanti in fondo
    q = await press(bot, ctx, "l:cat")
    assert "<b>📦 Dispensa</b>" in bot.sent[-1]["text"]
    assert last_markup_callbacks(bot.sent[-1]["markup"])[-1] == "l:ord"
    await press(bot, ctx, "l:ord")
    assert bot.sent[-1]["text"].startswith("<b>📅 Dispensa per scadenza</b>")


async def test_order_list_empty_and_long(db, today, bot, ctx):
    msg = FakeMessage(bot, CHAT, text="/ordine")
    await handlers.cmd_order(make_update(CHAT, message=msg), ctx)
    assert "La dispensa è vuota" in msg.replies[-1]["text"]

    with session_scope() as s:
        for i in range(150):
            p = inventory.get_or_create_product(s, f"prodotto numero {i:03d} con un nome lungo", "Altro", "pz")
            inventory.add_batch(s, p, 1, "pz", TODAY + timedelta(days=i), False, TODAY)
    msg = FakeMessage(bot, CHAT, text="/ordine")
    await handlers.cmd_order(make_update(CHAT, message=msg), ctx)
    assert len(msg.replies) > 1
    shown = sum(r["text"].count("Prodotto numero") for r in msg.replies)
    assert shown == 150
    for r in msg.replies[:-1]:
        assert_valid_html(r["text"])
        assert r["markup"] is None
    assert last_markup_callbacks(msg.replies[-1]["markup"]) == ["l:pick:ord:0", "l:cat"]

    # 150 prodotti: pulsanti a pagine da 30, con ◀️ ▶️
    q = await press(bot, ctx, "l:pick:ord:0")
    kb = q.edited[-1]["markup"].inline_keyboard
    assert sum(len(r) for r in kb[:-2]) == 30
    assert [b.callback_data for b in kb[-2]] == ["l:pick:ord:0", "l:pick:ord:1"] and kb[-2][0].text == "1/5"
    q = await press(bot, ctx, "l:pick:ord:4", message=q.message)
    kb = q.edited[-1]["markup"].inline_keyboard
    assert [b.text for b in kb[-2]] == ["◀️", "5/5"]
    assert kb[0][0].text == "🟢 Prodotto numero 120 con un n"  # nome tagliato a 28 caratteri
    assert sum(len(r) for r in kb) <= 100
    q = await press(bot, ctx, "l:pick:ord:99", message=q.message)  # pagina oltre la fine: l'ultima
    assert q.edited[-1]["markup"].inline_keyboard[-2][-1].text == "5/5"


# ---------- nomi personalizzati e sinonimi ----------

async def test_quoted_name_is_kept_even_if_llm_merges_it(db, today, bot, ctx):
    with session_scope() as s:
        pizza = inventory.get_or_create_product(s, "pizza", "Surgelati", "pz")
        inventory.add_batch(s, pizza, 1, "pz", date(2027, 1, 10), False, TODAY)
        pizza_id = pizza.id
    # l'LLM "aggancia" le pizzette alla pizza già in dispensa
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pizza", "2026-10-20", 2, category="Surgelati")]]
    await send_text(bot, ctx, '2 "pizzette" al 20')
    draft_id, _ = current_draft()
    assert "1. 🆕 Pizzette · 2 pz · 20/10/26 · Surgelati" in bot.edits[-1]["text"]

    await press(bot, ctx, f"d:save:{draft_id}")
    with session_scope() as s:
        p = s.query(Product).filter_by(name="pizzette").one()
        assert p.id != pizza_id and p.batches[0].quantity == 2
        assert s.get(Product, pizza_id).batches[0].quantity == 1


async def test_quoted_name_beats_learned_synonym(db, today, bot, ctx):
    with session_scope() as s:
        pizza = inventory.get_or_create_product(s, "pizza", "Surgelati", "pz")
        inventory.add_alias(s, pizza.id, "pizzette")  # imparato per errore con «✔ è lui»
        pizza_id = pizza.id
    st = ctx.bot_data["pipeline"].structurer
    st.extractions = [[item("pizzette", None, category="Surgelati"), item("pane", None, category="Altro")]]
    await send_text(bot, ctx, "pizzette e pane")
    draft_id, _ = current_draft()
    assert "➕ Pizza" in bot.edits[-1]["text"]  # senza virgolette vale il sinonimo

    # correzione con le virgolette: la voce diventa un prodotto separato
    st.corrections = [[item("pizzette", None, category="Surgelati"), item("pane", None, category="Altro")]]
    ctx.chat_data["awaiting"] = ("fix", draft_id)
    await send_text(bot, ctx, 'le "pizzette" sono un prodotto a parte')
    new_mid = current_draft()[1]
    text = [e["text"] for e in bot.edits if e["message_id"] == new_mid][-1]
    assert "🆕 Pizzette" in text and "Pizza ·" not in text

    await press(bot, ctx, f"d:save:{draft_id}")
    with session_scope() as s:
        p = s.query(Product).filter_by(name="pizzette").one()
        assert p.id != pizza_id
        assert inventory.aliases(s, pizza_id) == []  # il sinonimo sbagliato è stato tolto


async def test_edit_item_name_ignores_synonyms(db, today, bot, ctx):
    with session_scope() as s:
        pizza = inventory.get_or_create_product(s, "pizza", "Surgelati", "pz")
        inventory.add_alias(s, pizza.id, "pizzette")
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pizza", None, category="Surgelati")]]
    await send_text(bot, ctx, "pizzette")
    draft_id, _ = current_draft()
    await press(bot, ctx, f"d:name:{draft_id}:0")
    await send_text(bot, ctx, "Pizzette")
    assert "1. 🆕 Pizzette" in bot.sent[-1]["text"]
    await press(bot, ctx, f"d:save:{draft_id}")
    with session_scope() as s:
        assert s.query(Product).count() == 2


async def test_synonyms_on_product_card(db, today, bot, ctx):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, "pizza", "Surgelati", "pz")
        inventory.add_batch(s, p, 1, "pz", date(2027, 1, 10), False, TODAY)
        inventory.add_alias(s, p.id, "pizzette")
        inventory.add_alias(s, p.id, "focaccia")
        pid = p.id
    ctx.args = ["pizza"]
    msg = FakeMessage(bot, CHAT, text="/cerca pizza")
    await handlers.cmd_search(make_update(CHAT, message=msg), ctx)
    card, markup = msg.replies[-1]["text"], msg.replies[-1]["markup"]
    assert "Riconosciuto anche come: focaccia, pizzette" in card
    assert f"p:syn:{pid}" in last_markup_callbacks(markup)

    q = await press(bot, ctx, f"p:syn:{pid}")
    assert last_markup_callbacks(q.edited[-1]["markup"]) == [f"p:unal:{pid}:0", f"p:unal:{pid}:1", f"p:show:{pid}"]
    q = await press(bot, ctx, f"p:unal:{pid}:1", message=q.message)
    assert q.answers[-1][0] == "«pizzette» non è più un sinonimo di Pizza"
    assert last_markup_callbacks(q.edited[-1]["markup"]) == [f"p:unal:{pid}:0", f"p:show:{pid}"]
    q = await press(bot, ctx, f"p:unal:{pid}:0", message=q.message)
    assert "Riconosciuto anche come" not in q.edited[-1]["text"]  # nessun sinonimo: torna la scheda
    assert f"p:syn:{pid}" not in last_markup_callbacks(q.edited[-1]["markup"])
    q = await press(bot, ctx, f"p:unal:{pid}:0")
    assert q.answers[-1][0] == "Sinonimo non trovato."
    with session_scope() as s:
        assert inventory.aliases(s, pid) == []


# ---------- errori e nuovo tentativo ----------

async def test_error_then_retry(db, today, bot, ctx):
    st = ctx.bot_data["pipeline"].structurer
    calls = {"n": 0}
    original = st.extract

    async def flaky(text, c):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AIError("Strutturazione: servizio non raggiungibile (APIConnectionError)")
        return await original(text, c)

    st.extract = flaky
    st.extractions = [[item("pane", None, category="Pane e prodotti da forno")]]
    await send_text(bot, ctx, "pane")
    assert "Non sono riuscito" in bot.edits[-1]["text"]
    with session_scope() as s:
        d = s.query(Draft).one()
        assert d.status == drafts.ERROR
        draft_id = d.id
    assert last_markup_callbacks(bot.edits[-1]["markup"]) == [f"d:retry:{draft_id}", f"d:cancel:{draft_id}"]

    await press(bot, ctx, f"d:retry:{draft_id}")
    with session_scope() as s:
        assert s.get(Draft, draft_id).status == drafts.REVIEW
    assert "Bozza spesa" in bot.edits[-1]["text"]


async def test_cancel_button_and_command(db, today, bot, ctx):
    ctx.bot_data["pipeline"].structurer.extractions = [[item("pane", None, category="Pane e prodotti da forno")]] * 2
    await send_text(bot, ctx, "pane")
    draft_id, _ = current_draft()
    q = await press(bot, ctx, f"d:cancel:{draft_id}")
    assert q.edited[-1]["text"] == "❌ Bozza annullata."
    await send_text(bot, ctx, "pane")
    msg = FakeMessage(bot, CHAT, text="/annulla")
    await handlers.cmd_cancel(make_update(CHAT, message=msg), ctx)
    assert msg.replies[-1]["text"] == "❌ Bozza annullata."
    assert current_draft() == (None, None)


# ---------- sicurezza ----------

async def test_unauthorized_chat_ignored(db, today, bot, ctx):
    # Criterio 16
    msg = FakeMessage(bot, 999, text="latte")
    await handlers.on_text(make_update(999, message=msg), ctx)
    assert bot.sent == [] and bot.edits == []
    with session_scope() as s:
        assert s.query(Draft).count() == 0


async def test_setup_mode_replies_chat_id(db, today, bot, ctx, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", "")
    get_settings.cache_clear()
    msg = FakeMessage(bot, 777, text="/start")
    await handlers.cmd_start(make_update(777, message=msg), ctx)
    assert "<code>777</code>" in msg.replies[-1]["text"]


# ---------- avvisi ----------

def _stock(name, cat, expiry, qty=1):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, name, cat, "pz")
        b, _ = inventory.add_batch(s, p, qty, "pz", expiry, False, TODAY)
        return b.id


async def test_digest_job_and_buttons(db, today, bot, ctx):
    b1 = _stock("panna", "Latticini e formaggi", TODAY - timedelta(days=1))
    b2 = _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1), 2)
    b3 = _stock("yogurt greco", "Latticini e formaggi", TODAY + timedelta(days=3), 4)
    await jobs.digest_job(ctx)
    sent = bot.sent[-1]
    text = sent["text"]
    assert text.startswith("<b>🛒 Scadenze — lunedì 12 ottobre</b>")
    assert "⛔ Scaduti" in text and "1. Panna · 1 pz · ieri" in text
    assert "2. Mozzarella · 2 pz · domani (13/10/26)" in text
    assert "3. Yogurt greco · 4 pz · 15/10/26" in text
    assert_valid_html(text)
    assert last_markup_callbacks(sent["markup"])[:3] == [f"n:c:{b1}:1", f"n:d:{b1}:1", f"n:s:{b1}:1"]

    # nessun duplicato nello stesso giorno
    await jobs.digest_job(ctx)
    assert len(bot.sent) == 1

    m = sent["message"]
    q = await press(bot, ctx, f"n:d:{b1}:1", message=m)
    assert "<s>1. Panna · 1 pz · ieri</s> 🗑 buttato" in q.edited[-1]["text"]
    assert f"n:c:{b1}:1" not in last_markup_callbacks(q.edited[-1]["markup"])
    q = await press(bot, ctx, f"n:s:{b2}:2", message=m)
    assert "⏰ domani" in q.edited[-1]["text"]
    q = await press(bot, ctx, f"n:c:{b3}:3", message=m)
    with session_scope() as s:
        assert s.get(Batch, b1).status == inventory.DISCARDED
        assert s.get(Batch, b3).status == inventory.CONSUMED
    q = await press(bot, ctx, f"n:c:{b3}:3", message=m)
    assert q.answers[-1][0] == "Già aggiornato."

    today["now"] += timedelta(days=1)
    await jobs.digest_job(ctx)
    assert "Mozzarella" in bot.sent[-1]["text"] and "oggi" in bot.sent[-1]["text"]


async def test_digest_without_items_sends_nothing(db, today, bot, ctx):
    _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=200))
    await jobs.digest_job(ctx)
    assert bot.sent == []
    from app.services import settings_store

    with session_scope() as s:
        assert settings_store.get(s, settings_store.LAST_DIGEST_DATE) == "2026-10-12"


async def test_digest_limit(db, today, bot, ctx):
    for i in range(25):
        _stock(f"prodotto {i}", "Latticini e formaggi", TODAY + timedelta(days=1))
    await jobs.digest_job(ctx)
    text = bot.sent[-1]["text"]
    assert "20. " in text and "21. " not in text and "altre 5 voci" in text
    assert len(bot.sent[-1]["markup"].inline_keyboard) == 20


# ---------- consultazione e scheda prodotto ----------

async def test_commands_and_product_card(db, today, bot, ctx, monkeypatch):
    b_old = _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1))
    b_new = _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=6), 2)
    _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=200))

    msg = FakeMessage(bot, CHAT, text="/scorte")
    await handlers.cmd_stock(make_update(CHAT, message=msg), ctx)
    text = msg.replies[-1]["text"]
    assert "🧀 <b>Latticini e formaggi</b>" in text and "🔴 Mozzarella · 3 pz · 13/10/26" in text
    assert "🟢 Pasta · 1 pz" in text
    with session_scope() as s:
        pid = s.query(Product).filter_by(name="mozzarella").one().id
    assert last_markup_callbacks(msg.replies[-1]["markup"]) == ["l:pick:cat:0", "l:ord"]
    q = await press(bot, ctx, "l:pick:cat:0")
    assert f"p:open:{pid}" in last_markup_callbacks(q.edited[-1]["markup"])

    msg = FakeMessage(bot, CHAT, text="/scadenze")
    await handlers.cmd_expiring(make_update(CHAT, message=msg), ctx)
    assert "Mozzarella · 1 pz · domani (13/10/26)" in msg.replies[-1]["text"]
    assert "Pasta" not in msg.replies[-1]["text"]

    ctx.args = ["mozzarella"]
    msg = FakeMessage(bot, CHAT, text="/cerca mozzarella")
    await handlers.cmd_search(make_update(CHAT, message=msg), ctx)
    card = msg.replies[-1]["text"]
    assert "🧀 <b>Mozzarella</b> — Latticini e formaggi" in card
    assert "Totale: 3 pz · preavviso: 3,1 gg (da categoria)" in card
    assert "a) 1 pz · 13/10/26 🔴" in card and "b) 2 pz · 18/10/26 🟢" in card
    cbs = last_markup_callbacks(msg.replies[-1]["markup"])
    assert f"b:dec:{b_old}" not in cbs and f"b:dec:{b_new}" in cbs  # −1 solo se quantità > 1

    card_msg = FakeMessage(bot, CHAT, text=card, message_id=555)
    q = await press(bot, ctx, f"b:dec:{b_new}", message=card_msg)
    assert "b) 1 pz · 18/10/26" in q.edited[-1]["text"]
    q = await press(bot, ctx, f"b:fin:{b_old}", message=card_msg)
    assert "Totale: 1 pz" in q.edited[-1]["text"]

    q = await press(bot, ctx, f"p:cat:{pid}", message=card_msg)
    cat_cbs = last_markup_callbacks(q.edited[-1]["markup"])
    assert f"p:show:{pid}" in cat_cbs
    with session_scope() as s:
        salumi = inventory.category_by_name(s, "Salumi").id
    q = await press(bot, ctx, f"p:setcat:{pid}:{salumi}", message=card_msg)
    assert "— Salumi" in q.edited[-1]["text"]

    q = await press(bot, ctx, f"p:setalert:{pid}:5", message=card_msg)
    assert "preavviso: 5 gg (da prodotto)" in q.edited[-1]["text"]
    await press(bot, ctx, f"p:alerttext:{pid}", message=card_msg)
    assert ctx.chat_data["awaiting"] == ("alert", pid)
    await send_text(bot, ctx, "boh")
    assert "Scrivi i giorni" in bot.sent[-1]["text"]
    await send_text(bot, ctx, "4, 1")
    assert "preavviso: 4,1 gg (da prodotto)" in bot.sent[-1]["text"]
    q = await press(bot, ctx, f"p:setalert:{pid}:inh", message=card_msg)
    assert "(da categoria)" in q.edited[-1]["text"]

    await press(bot, ctx, f"p:ren:{pid}", message=card_msg)
    await send_text(bot, ctx, "Mozzarella di bufala")
    assert "<b>Mozzarella di bufala</b>" in bot.sent[-1]["text"]
    for t in all_texts(bot):
        assert_valid_html(t)


async def test_settings_commands(db, today, bot, ctx, monkeypatch):
    scheduled = []
    monkeypatch.setattr(jobs, "schedule_digest", lambda app, t: scheduled.append(t))

    ctx.args = ["latticini", "5,2"]
    msg = FakeMessage(bot, CHAT)
    await handlers.cmd_thresholds(make_update(CHAT, message=msg), ctx)
    assert "Latticini e formaggi: preavviso <b>5,2</b>" in msg.replies[-1]["text"]

    ctx.args = ["default", "2"]
    await handlers.cmd_thresholds(make_update(CHAT, message=msg), ctx)
    assert "default: <b>2</b>" in msg.replies[-1]["text"]

    ctx.args = []
    await handlers.cmd_thresholds(make_update(CHAT, message=msg), ctx)
    assert "Default: <b>2</b>" in msg.replies[-1]["text"]
    assert "🧀 Latticini e formaggi: 5,2" in msg.replies[-1]["text"]
    assert_valid_html(msg.replies[-1]["text"])

    ctx.args = ["7:30"]
    await handlers.cmd_time(make_update(CHAT, message=msg), ctx)
    assert scheduled and scheduled[0].hour == 7 and scheduled[0].minute == 30
    ctx.args = ["25:00"]
    await handlers.cmd_time(make_update(CHAT, message=msg), ctx)
    assert "⚠️" in msg.replies[-1]["text"]


async def test_costs_and_export(db, today, bot, ctx):
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=3), 2)
    with session_scope() as s:
        d = drafts.new_draft(s, "voice", "stt", "llm")
        d.cost_usd = 0.0042
        d.created_at = today["now"].replace(tzinfo=None)
    msg = FakeMessage(bot, CHAT)
    await handlers.cmd_costs(make_update(CHAT, message=msg), ctx)
    assert "ottobre: <b>0.0042 $</b> (1 elaborazioni)" in msg.replies[-1]["text"]

    await handlers.cmd_export(make_update(CHAT, message=msg), ctx)
    doc = msg.replies[-1]
    assert doc["filename"] == "dispensa-20261012.csv"
    content = doc["document"].decode("utf-8-sig").splitlines()
    assert content[0] == "prodotto;categoria;quantità;unità;scadenza;stimata;acquistato_il"
    assert content[1] == "Mozzarella;Latticini e formaggi;2;pz;2026-10-15;no;2026-10-12"
