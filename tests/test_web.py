"""Test dell'interfaccia web (FastAPI TestClient, database reale in una cartella temporanea)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app.db.models import Batch, NotificationLog, Product
from app.db.session import session_scope
from app.services import inventory, notifier, settings_store
from app.web.server import create_app, relative, stamp
from tests.conftest import TODAY


@pytest.fixture
def client(db, today):
    return TestClient(create_app(), follow_redirects=False)


def _stock(name, cat, expiry, qty=1, unit="pz"):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, name, cat, unit)
        b, _ = inventory.add_batch(s, p, qty, unit, expiry, False, TODAY)
        return p.id, b.id


def _flash(resp):
    raw = resp.cookies.get("flash")
    return json.loads(unquote(raw)) if raw else None


def test_filters():
    assert stamp(date(2026, 10, 15)) == "15.10.26"
    assert stamp(None) == "--.--.--"
    assert relative(TODAY, TODAY) == "scade oggi"
    assert relative(TODAY + timedelta(days=1), TODAY) == "scade domani"
    assert relative(TODAY - timedelta(days=3), TODAY) == "scaduto da 3 giorni"
    assert relative(TODAY + timedelta(days=200), TODAY) == "tra 7 mesi"


def test_empty_pages(client):
    for url in ("/", "/aggiungi", "/scadenze", "/impostazioni", "/health"):
        assert client.get(url).status_code == 200, url
    assert "La dispensa è vuota" in client.get("/").text
    assert client.get("/prodotto/999").status_code == 404
    assert "Questa pagina non esiste" in client.get("/prodotto/999").text


def test_stock_page_groups_and_status(client):
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1), 2)
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=8))
    _stock("panna", "Latticini e formaggi", TODAY - timedelta(days=1))
    _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=300))
    html = client.get("/").text
    assert "Latticini e formaggi" in html and "Pasta, riso e cereali" in html
    assert "3 pz in 2 lotti" in html
    assert 's-urgente' in html and 's-scaduto' in html and 's-ok' in html
    assert "<b>1</b> prodotto scaduto" in html and "<b>1</b> da consumare subito" in html
    assert 'aria-label="2 da controllare"' in html  # contatore nella barra


def test_search_and_category_filter(client):
    _stock("latte intero", "Latticini e formaggi", TODAY + timedelta(days=5))
    pid, _ = _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=300))
    html = client.get("/?q=latte").text
    assert "Latte intero" in html and "Pasta</span>" not in html
    with session_scope() as s:
        cat_id = s.get(Product, pid).category_id
    html = client.get(f"/?cat={cat_id}").text
    assert "Pasta" in html and "Latte intero" not in html
    html = client.get("/?q=biscotti").text
    assert "Nessun prodotto trovato" in html and "/aggiungi?nome=biscotti" in html


def test_product_synonyms_panel_and_removal(client):
    pid, _ = _stock("pizza", "Surgelati", TODAY + timedelta(days=60))
    with session_scope() as s:
        inventory.add_alias(s, pid, "pizzette")
    html = client.get(f"/prodotto/{pid}").text
    assert "Riconosciuto anche come" in html and "<span>pizzette</span>" in html
    r = client.post(f"/prodotto/{pid}/sinonimo/elimina", data={"alias": "pizzette"})
    assert r.status_code == 303 and _flash(r)["text"] == "«pizzette» non è più un sinonimo"
    assert "Riconosciuto anche come" not in client.get(f"/prodotto/{pid}").text
    r = client.post(f"/prodotto/{pid}/sinonimo/elimina", data={"alias": "pizzette"})
    assert _flash(r)["kind"] == "error"


def test_batch_actions(client):
    pid, bid = _stock("yogurt", "Latticini e formaggi", TODAY + timedelta(days=2), 3)
    r = client.post(f"/lotto/{bid}/meno", data={"next": "/scadenze"})
    assert r.status_code == 303 and r.headers["location"] == "/scadenze"
    assert _flash(r)["text"] == "Yogurt: tolto 1 pz"
    with session_scope() as s:
        assert s.get(Batch, bid).quantity == 2
    r = client.post(f"/lotto/{bid}/finito", data={"next": "//evil.example"})
    assert r.headers["location"] == f"/prodotto/{pid}"  # redirect esterni ignorati
    with session_scope() as s:
        assert s.get(Batch, bid).status == inventory.CONSUMED
    r = client.post(f"/lotto/{bid}/buttato")
    assert "già aggiornato" in _flash(r)["text"]
    _, bid2 = _stock("yogurt", "Latticini e formaggi", TODAY + timedelta(days=9))
    client.post(f"/lotto/{bid2}/buttato")
    with session_scope() as s:
        assert s.get(Batch, bid2).status == inventory.DISCARDED


def test_edit_batch_resets_alerts(client):
    pid, bid = _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1), 2)
    with session_scope() as s:
        assert notifier.compute_due(s, TODAY)
        assert s.query(NotificationLog).filter_by(batch_id=bid).count() > 0
    r = client.post(f"/lotto/{bid}/modifica", data={"quantity": "1,5", "unit": "pz", "expiry": "2026-10-20"})
    assert _flash(r)["text"] == "Lotto aggiornato"
    with session_scope() as s:
        b = s.get(Batch, bid)
        assert (b.quantity, b.expiry_date) == (1.5, date(2026, 10, 20))
        assert s.query(NotificationLog).filter_by(batch_id=bid).count() == 0
    r = client.post(f"/lotto/{bid}/modifica", data={"quantity": "abc", "unit": "pz", "expiry": ""})
    assert _flash(r)["kind"] == "error"
    r = client.post(f"/lotto/{bid}/modifica", data={"quantity": "0", "unit": "pz", "expiry": "2026-10-20"})
    with session_scope() as s:
        assert s.get(Batch, bid).status == inventory.CONSUMED


def test_product_page_and_edit(client):
    pid, _ = _stock("latte p.s.", "Altro", TODAY + timedelta(days=4))
    html = client.get(f"/prodotto/{pid}").text
    assert "Latte p.s." in html and "16.10.26" in html and "tra 4 giorni" in html
    with session_scope() as s:
        latticini = inventory.category_by_name(s, "Latticini e formaggi").id
    r = client.post(f"/prodotto/{pid}/modifica", data={
        "name": "Latte parzialmente scremato", "category_id": latticini,
        "alert_mode": "custom", "alert_days": "5, 2"})
    assert _flash(r)["text"] == "Prodotto aggiornato"
    with session_scope() as s:
        p = s.get(Product, pid)
        assert p.display_name == "Latte parzialmente scremato" and p.category_id == latticini
        assert p.alert_days_list == [5, 2]
        assert [a.alias for a in p.aliases] == ["latte p s"]
    client.post(f"/prodotto/{pid}/modifica", data={
        "name": "Latte parzialmente scremato", "category_id": latticini, "alert_mode": "inherit", "alert_days": "9"})
    with session_scope() as s:
        assert s.get(Product, pid).alert_days is None
    r = client.post(f"/prodotto/{pid}/modifica", data={
        "name": "Latte", "category_id": latticini, "alert_mode": "custom", "alert_days": "boh"})
    assert _flash(r)["kind"] == "error"
    with session_scope() as s:
        assert s.get(Product, pid).display_name == "Latte parzialmente scremato"  # niente salvato


def test_add_batch_to_product(client):
    pid, _ = _stock("uova", "Uova", date(2026, 11, 1), 6)
    r = client.post(f"/prodotto/{pid}/lotto", data={"quantity": "6", "unit": "pz", "expiry": "2026-11-01"})
    assert "lotto esistente" in _flash(r)["text"]
    client.post(f"/prodotto/{pid}/lotto", data={"quantity": "4", "unit": "pz", "expiry": "2026-11-10"})
    with session_scope() as s:
        assert [(b.quantity, b.expiry_date) for b in inventory.active_batches(s, pid)] == [
            (12, date(2026, 11, 1)), (4, date(2026, 11, 10))]
    r = client.post(f"/prodotto/{pid}/lotto", data={"quantity": "0", "unit": "pz", "expiry": ""})
    assert _flash(r)["kind"] == "error"


def test_delete_product(client):
    pid, bid = _stock("candele", "Altro", TODAY - timedelta(days=1))
    with session_scope() as s:
        notifier.compute_due(s, TODAY)
        notifier.snooze(s, bid, TODAY)
    r = client.post(f"/prodotto/{pid}/elimina")
    assert r.headers["location"] == "/" and _flash(r)["text"] == "Candele eliminato"
    with session_scope() as s:
        assert s.get(Product, pid) is None and s.get(Batch, bid) is None


def test_add_manual_new_and_existing(client):
    with session_scope() as s:
        frutta = inventory.category_by_name(s, "Frutta e verdura").id
        latticini = inventory.category_by_name(s, "Latticini e formaggi").id
    # nuovo prodotto senza data → stimata dalla categoria
    r = client.post("/aggiungi", data={"name": "banane", "quantity": "6", "unit": "pz", "expiry": "",
                                       "category_id": frutta})
    assert r.status_code == 303
    assert _flash(r)["text"] == "Banane aggiunto alla dispensa (scadenza stimata 17.10.26)"
    # prodotto esistente (plurale/singolare) → nuovo lotto dello stesso prodotto
    client.post("/aggiungi", data={"name": "Mozzarella", "quantity": "1", "unit": "pz", "expiry": "2026-10-15",
                                   "category_id": latticini})
    r = client.post("/aggiungi", data={"name": "mozzarelle", "quantity": "2", "unit": "pz",
                                       "expiry": "2026-10-20", "category_id": latticini, "another": "1"})
    assert r.headers["location"] == "/aggiungi?altro=1"
    assert _flash(r)["text"] == "Mozzarella: nuovo lotto aggiunto"
    with session_scope() as s:
        assert s.query(Product).count() == 2
    # errori: nessun nome, quantità non valida
    r = client.post("/aggiungi", data={"name": " ", "quantity": "1", "unit": "pz", "category_id": frutta})
    assert r.status_code == 400 and "Scrivi il nome del prodotto" in r.text
    r = client.post("/aggiungi", data={"name": "kiwi", "quantity": "x", "unit": "pz", "category_id": frutta})
    assert r.status_code == 400 and "Quantità non valida" in r.text and 'value="kiwi"' in r.text


def test_add_page_lists_known_products(client):
    _stock("latte intero", "Latticini e formaggi", TODAY + timedelta(days=5), 1, "l")
    html = client.get("/aggiungi?nome=latte").text
    assert '<option value="Latte intero">' in html and 'value="latte"' in html
    assert '"unit": "l"' in html


def test_expiring_page(client):
    _stock("pollo", "Carne e pesce freschi", TODAY)
    _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=20))
    html = client.get("/scadenze").text
    assert "Pollo" in html and "Pasta" not in html and "scade oggi" in html
    assert "Pasta" in client.get("/scadenze?giorni=30").text


def test_settings_page_and_updates(client, monkeypatch):
    html = client.get("/impostazioni").text
    assert 'value="08:45"' in html and "Latticini e formaggi" in html and "0.0000 $" in html

    scheduled = []
    from app.bot import jobs

    monkeypatch.setattr(jobs, "schedule_digest", lambda app, t: scheduled.append(t))
    app_with_tg = create_app(telegram_app=type("T", (), {"job_queue": object()})())
    c2 = TestClient(app_with_tg, follow_redirects=False)
    r = c2.post("/impostazioni/orario", data={"notify_time": "07:30"})
    assert _flash(r)["text"] == "Riepilogo giornaliero alle 07:30"
    assert scheduled and scheduled[0].hour == 7
    with session_scope() as s:
        assert settings_store.get(s, settings_store.NOTIFY_TIME) == "07:30"
    r = client.post("/impostazioni/orario", data={"notify_time": "25:00"})
    assert _flash(r)["kind"] == "error"

    with session_scope() as s:
        cats = {c.name: c.id for c in inventory.categories(s)}
    form = {f"cat_{cid}": "3" for cid in cats.values()}
    form[f"cat_{cats['Latticini e formaggi']}"] = "5,2"
    r = client.post("/impostazioni/soglie", data=form)
    assert _flash(r)["text"] == "Preavvisi salvati"
    with session_scope() as s:
        assert inventory.category_by_name(s, "Latticini e formaggi").alert_days_list == [5, 2]
    form[f"cat_{cats['Uova']}"] = "mai"
    r = client.post("/impostazioni/soglie", data=form)
    assert _flash(r)["kind"] == "error" and "Uova" in _flash(r)["text"]
    with session_scope() as s:
        assert inventory.category_by_name(s, "Uova").alert_days_list == [3]  # niente salvato


def test_export_csv(client):
    _stock("mozzarella", "Latticini e formaggi", date(2026, 10, 15), 2)
    r = client.get("/export.csv")
    assert r.headers["content-disposition"] == 'attachment; filename="dispensa-20261012.csv"'
    lines = r.content.decode("utf-8-sig").splitlines()
    assert lines[1] == "Mozzarella;Latticini e formaggi;2;pz;2026-10-15;no;2026-10-12"


def test_flash_cookie_shown_once(client):
    _, bid = _stock("pane", "Pane e prodotti da forno", TODAY + timedelta(days=1), 2)
    r = client.post(f"/lotto/{bid}/meno")
    client.cookies.set("flash", r.cookies.get("flash"))
    page = client.get("/")
    assert "Pane: tolto 1 pz" in page.text
    assert 'flash=""' in page.headers.get("set-cookie", "") or "Max-Age=0" in page.headers.get("set-cookie", "")


def test_static_assets(client):
    assert client.get("/static/style.css").status_code == 200
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200 and json.loads(manifest.text)["display"] == "standalone"
    for f in ("icon-180.png", "icon-512.png", "fonts/doto-800.woff2", "fonts/atkinson-400.woff2", "app.js"):
        assert client.get(f"/static/{f}").status_code == 200, f
