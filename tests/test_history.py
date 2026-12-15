"""Storico dei movimenti (v1.4): registrazione, provenienza, ricostruzione, Telegram, sito e API."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.bot import callbacks, handlers, render
from app.db.models import Batch, Draft, Movement, Product
from app.db.session import session_scope
from app.services import history, inventory, settings_store
from app.web.server import create_app
from tests.conftest import TODAY
from tests.fakes import FakeBot, FakeMessage, FakeQuery, make_context, make_update

CHAT = 4242
NOW = datetime(2026, 10, 12, 10, 0)


def _moves(**filters):
    with session_scope() as s:
        return [(m.kind, m.product_name, m.quantity, m.unit, m.source, m.note)
                for m in reversed(history.movements(s, **filters))]


def _product(name, cat="Latticini e formaggi", unit="pz"):
    with session_scope() as s:
        return inventory.get_or_create_product(s, name, cat, unit).id


def _add(pid, qty, expiry, unit="pz"):
    with session_scope() as s:
        b, _ = inventory.add_batch(s, s.get(Product, pid), qty, unit, expiry, False, TODAY)
        return b.id


# ---------- registrazione ----------

def test_every_inventory_change_is_recorded(db, today):
    moz = _product("mozzarella")
    b1 = _add(moz, 2, date(2026, 10, 15))
    _add(moz, 1, date(2026, 10, 15))           # stesso lotto: unito, ma registrato
    b2 = _add(moz, 3, date(2026, 10, 20))
    with session_scope() as s:
        inventory.decrement_batch(s.get(Batch, b1), 1)                           # −1
        inventory.remove_from_product(s, moz, 3, "pz", None, inventory.CONSUMED)  # FEFO su due lotti
        inventory.update_batch(s, s.get(Batch, b2), 4, "pz", date(2026, 10, 25))
        inventory.close_batch(s.get(Batch, b2), inventory.DISCARDED)
    assert _moves() == [
        ("aggiunto", "Mozzarella", 2, "pz", None, None),
        ("aggiunto", "Mozzarella", 1, "pz", None, None),
        ("aggiunto", "Mozzarella", 3, "pz", None, None),
        ("consumato", "Mozzarella", 1, "pz", None, None),
        ("consumato", "Mozzarella", 2, "pz", None, None),
        ("consumato", "Mozzarella", 1, "pz", None, None),
        ("modificato", "Mozzarella", 4, "pz", None, "scadenza 20/10/26 → 25/10/26, quantità 2 → 4"),
        ("buttato", "Mozzarella", 4, "pz", None, None),
    ]
    with session_scope() as s:
        [m] = history.movements(s, kind=history.ADDED, limit=1)
        assert m.expiry_date == date(2026, 10, 20) and m.batch_id == b2 and m.at == NOW


def test_edit_to_zero_counts_as_finished(db, today):
    pid = _product("yogurt")
    bid = _add(pid, 3, date(2026, 10, 20))
    with session_scope() as s:
        inventory.update_batch(s, s.get(Batch, bid), 0, "pz", date(2026, 10, 20))
    assert _moves()[-1] == ("consumato", "Yogurt", 3, "pz", None, None)


def test_rename_and_delete_keep_history(db, today):
    pid = _product("mozarella")
    _add(pid, 2, date(2026, 10, 15))
    with session_scope() as s:
        inventory.rename_product(s, s.get(Product, pid), "Mozzarella")
    with session_scope() as s:
        inventory.delete_product(s, s.get(Product, pid))
    with session_scope() as s:
        items = list(reversed(history.movements(s)))
        assert [(m.kind, m.note) for m in items] == [
            ("aggiunto", None), ("modificato", "nome: Mozarella → Mozzarella"),
            ("eliminato", "in dispensa c'erano 2 pz")]
        assert all(m.product_id is None and m.batch_id is None for m in items)  # restano, senza collegamenti
        assert history.name_of(items[-1]) == "Mozzarella" and history.name_of(items[0]) == "Mozarella"


# ---------- provenienza ----------

def test_source_web_api_and_telegram(db, today):
    pid = _product("latte", unit="l")
    bid = _add(pid, 3, date(2026, 10, 20), "l")
    client = TestClient(create_app(), follow_redirects=False)
    client.post(f"/lotto/{bid}/meno")
    client.post(f"/api/v1/prodotti/{pid}/consuma", json={"quantita": 1})

    bot = FakeBot()
    ctx = make_context(bot)
    q = FakeQuery(bot, FakeMessage(bot, CHAT, text="", message_id=1), f"b:dec:{bid}")

    import asyncio
    asyncio.run(callbacks.on_callback(make_update(CHAT, query=q), ctx))
    assert [m[4] for m in _moves()] == [None, "web", "api", "telegram"]
    assert history.current_source() is None  # il contesto non resta impostato


# ---------- ricostruzione ----------

def _old_data():
    """Dati come li lascia la 1.3: lotti e bozze confermate, nessun movimento."""
    moz = _product("mozzarella")
    latte = _product("latte", unit="l")
    yogurt = _product("yogurt")
    panna = _product("panna")
    with session_scope() as s:
        d = Draft(id="d1", status="confirmed", input_type="voice", created_at=datetime(2026, 10, 1, 9, 0),
                  cost_usd=0)
        d.items_list = [
            {"action": "add", "name": "mozzarella", "display_name": "Mozzarella", "product_id": moz,
             "quantity": 2, "unit": "pz", "expiry_date": "2026-10-08"},
            {"action": "add", "name": "pizzette", "display_name": "Pizzette", "product_id": None,
             "quantity": 4, "unit": "pz", "expiry_date": None},
            {"action": "consume", "name": "latte", "display_name": "Latte", "product_id": latte,
             "quantity": 1, "unit": "l", "expiry_date": None},
            {"action": "consume", "name": "boh", "display_name": "Boh", "product_id": None,
             "quantity": 1, "unit": "pz", "expiry_date": None},
        ]
        s.add(d)
        s.add(Draft(id="d2", status="cancelled", input_type="text", created_at=datetime(2026, 10, 2, 9, 0),
                    items='[{"action": "add", "name": "pane", "quantity": 1, "unit": "pz"}]'))
        s.flush()  # le bozze prima dei lotti che le citano
        s.add_all([
            Batch(product_id=moz, quantity=2, unit="pz", expiry_date=date(2026, 10, 8),
                  purchased_at=date(2026, 10, 1), status="active", draft_id="d1"),
            Batch(product_id=latte, quantity=0, unit="l", purchased_at=date(2026, 9, 28), status="consumed",
                  closed_at=datetime(2026, 10, 1, 9, 5)),
            Batch(product_id=yogurt, quantity=3, unit="pz", expiry_date=date(2026, 10, 20),
                  purchased_at=date(2026, 9, 30), status="active"),
            Batch(product_id=panna, quantity=0, unit="pz", purchased_at=date(2026, 9, 25), status="discarded",
                  closed_at=datetime(2026, 10, 5, 18, 30)),
        ])
        s.flush()
        s.execute(delete(Movement))


def test_reconstruct_from_drafts_and_batches(db, today):
    _old_data()
    with session_scope() as s:
        assert history.ensure_reconstructed(s) == 7
        assert settings_store.get(s, history.RECONSTRUCTED_KEY)
    with session_scope() as s:
        got = [(m.at, m.kind, m.product_name, m.quantity, m.unit, m.source, m.note, m.product_id is None)
               for m in sorted(s.scalars(select(Movement)), key=lambda m: (m.at, m.id))]
        assert all(m.reconstructed for m in s.scalars(select(Movement)))
    assert got == [
        (datetime(2026, 9, 25), "aggiunto", "Panna", None, "pz", None, None, False),
        (datetime(2026, 9, 28), "aggiunto", "Latte", None, "l", None, None, False),
        (datetime(2026, 9, 30), "aggiunto", "Yogurt", 3, "pz", None, "quantità rimasta oggi", False),
        (datetime(2026, 10, 1, 9), "aggiunto", "Mozzarella", 2, "pz", "telegram", None, False),
        (datetime(2026, 10, 1, 9), "aggiunto", "Pizzette", 4, "pz", "telegram", None, True),
        (datetime(2026, 10, 1, 9), "consumato", "Latte", 1, "l", "telegram", None, False),
        # la chiusura del lotto di latte è già spiegata dalla bozza; quella della panna no
        (datetime(2026, 10, 5, 18, 30), "buttato", "Panna", None, "pz", None, None, False),
    ]
    with session_scope() as s:
        assert history.ensure_reconstructed(s) == 0  # una volta sola
        assert s.query(Movement).count() == 7


def test_reconstruct_empty_database(db, today):
    with session_scope() as s:
        assert history.ensure_reconstructed(s) == 0
        assert settings_store.get(s, history.RECONSTRUCTED_KEY) == "2026-10-12T10:00:00"


def test_prepare_database_reconstructs_once(db, today, monkeypatch):
    from app.config import get_settings
    from app.main import prepare_database

    prepare_database(get_settings())
    _product("latte")
    with session_scope() as s:
        s.execute(delete(Movement))
    prepare_database(get_settings())
    with session_scope() as s:
        assert s.query(Movement).count() == 0


# ---------- Telegram ----------

@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
def ctx(bot):
    return make_context(bot)


async def _cmd(bot, ctx, args):
    ctx.args = args
    msg = FakeMessage(bot, CHAT, text="/storico " + " ".join(args))
    await handlers.cmd_history(make_update(CHAT, message=msg), ctx)
    return [r["text"] for r in msg.replies]


async def test_history_command(db, today, bot, ctx):
    assert await _cmd(bot, ctx, []) == ["🕘 <b>Storico · ultimi 7 giorni</b>\n\nNessun movimento in questo periodo."]
    moz = _product("mozzarella")
    bid = _add(moz, 2, date(2026, 10, 20))
    today["now"] = today["now"] + timedelta(hours=8)
    with session_scope() as s, history.source(history.WEB):
        inventory.decrement_batch(s.get(Batch, bid), 1)
    with session_scope() as s:
        s.add(Movement(at=datetime(2026, 10, 1), kind="buttato", product_name="Panna", unit="pz",
                       reconstructed=True))

    [text] = await _cmd(bot, ctx, [])
    assert text.split("\n") == [
        "🕘 <b>Storico · ultimi 7 giorni</b>",
        "1 aggiunti · 1 consumati",
        "",
        "<b>Oggi</b>",
        "✅ 18:00 Mozzarella · consumato 1 pz · sito",
        "➕ 10:00 Mozzarella · aggiunto 2 pz · scad. 20/10/26",
    ]
    [text] = await _cmd(bot, ctx, ["30"])
    assert "<b>Giovedì 1 ottobre</b>" in text and "≈ 🗑 Panna · buttato" in text
    assert "ricostruito dai dati salvati prima della versione 1.4" in text

    [text] = await _cmd(bot, ctx, ["mozzarela"])  # ricerca fuzzy del prodotto, tutto lo storico
    assert text.startswith("🕘 <b>Storico di Mozzarella</b>") and "✅ 18:00 · consumato 1 pz · sito" in text
    assert "Panna" not in text
    assert await _cmd(bot, ctx, ["detersivo"]) == ["🔍 Nessun prodotto trovato per «detersivo»."]


async def test_history_command_splits_long_output(db, today, bot, ctx):
    pid = _product("prodotto con un nome abbastanza lungo da riempire")
    with session_scope() as s:
        p = s.get(Product, pid)
        for i in range(350):
            s.add(Movement(at=NOW - timedelta(minutes=i), kind="aggiunto", product_id=pid, product_name=p.display_name,
                           quantity=1, unit="pz"))
    texts = await _cmd(bot, ctx, ["1"])
    assert len(texts) > 1 and all(len(t) <= 4096 for t in texts)
    assert sum(t.count("➕") for t in texts) == render.MAX_HISTORY
    assert "Mostro gli ultimi 300 movimenti" in texts[-1]


async def test_product_card_history_button(db, today, bot, ctx):
    pid = _product("mozzarella")
    _add(pid, 2, date(2026, 10, 20))
    with session_scope() as s:
        text, kb = render.product_card(s, s.get(Product, pid), TODAY)
    assert f"p:hist:{pid}" in [b.callback_data for row in kb.inline_keyboard for b in row]

    q = FakeQuery(bot, FakeMessage(bot, CHAT, text="", message_id=1), f"p:hist:{pid}")
    await callbacks.on_callback(make_update(CHAT, query=q), ctx)
    edited = q.edited[-1]
    assert edited["text"] == "🕘 <b>Storico di Mozzarella</b>\n\n➕ 12/10/26 10:00 · aggiunto 2 pz · scad. 20/10/26"
    assert [b.callback_data for row in edited["markup"].inline_keyboard for b in row] == [f"p:show:{pid}"]


# ---------- sito ----------

@pytest.fixture
def client(db, today):
    return TestClient(create_app(), follow_redirects=False)


def test_history_page_filters(client, today):
    moz = _product("mozzarella")
    bid = _add(moz, 2, date(2026, 10, 20))
    pasta = _product("pasta", "Pasta, riso e cereali")
    _add(pasta, 1, date(2027, 3, 1))
    client.post(f"/lotto/{bid}/buttato")
    with session_scope() as s:
        s.add(Movement(at=datetime(2026, 8, 1), kind="aggiunto", product_name="Vecchio", reconstructed=True))

    html = client.get("/storico").text
    assert 'href="/storico"' in html and "aria-current=page" in html
    assert "<h2>Oggi</h2>" in html and "Mozzarella</a> · buttato 2 pz" in html
    assert '<small class="h-src">sito</small>' in html and "Vecchio" not in html
    assert "<b>2</b> aggiunti" in html and "<b>1</b> buttati" in html

    html = client.get("/storico?giorni=0").text
    assert "<b>Vecchio</b>" in html and "ricostruito dai dati salvati" in html
    html = client.get("/storico?tipo=buttato").text
    assert "Pasta" not in html and "buttato 2 pz" in html
    html = client.get(f"/storico?prodotto={pasta}").text
    assert "Storico di Pasta" in html and "Mozzarella" not in html and "Tutti i prodotti" in html
    assert "Nessun movimento" in client.get("/storico?giorni=7&tipo=eliminato").text
    assert client.get("/storico?tipo=boh&giorni=99999").status_code == 200


def test_product_page_history(client):
    pid = _product("mozzarella")
    for _ in range(12):
        _add(pid, 1, date(2026, 10, 20))
    html = client.get(f"/prodotto/{pid}").text
    assert "<h2>Storico</h2>" in html and html.count('class="h-aggiunto"') == 10
    assert f'href="/storico?giorni=0&prodotto={pid}">Tutto lo storico' in html


# ---------- API ----------

def test_history_api(client, today):
    pid = _product("latte", unit="l")
    _add(pid, 2, date(2026, 10, 20), "l")
    client.post(f"/api/v1/prodotti/{pid}/consuma")
    rows = client.get("/api/v1/storico").json()
    assert rows[0] == {"id": rows[0]["id"], "quando": "2026-10-12T10:00:00", "tipo": "consumato", "prodotto_id": pid,
                       "prodotto": "Latte", "lotto_id": rows[1]["lotto_id"], "quantita": 1.0, "unita": "l",
                       "scadenza": "2026-10-20", "origine": "api", "nota": None, "ricostruito": False}
    assert rows[1]["tipo"] == "aggiunto" and rows[1]["origine"] is None
    assert [r["tipo"] for r in client.get("/api/v1/storico", params={"tipo": "aggiunto"}).json()] == ["aggiunto"]
    assert len(client.get("/api/v1/storico", params={"limite": 1}).json()) == 1
    assert client.get("/api/v1/storico", params={"prodotto_id": 999}).json() == []
    assert client.get("/api/v1/storico", params={"tipo": "boh"}).status_code == 422
