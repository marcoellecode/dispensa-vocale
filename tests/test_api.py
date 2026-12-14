"""Test delle API JSON (/api/v1) e della pagina che le spiega (/api)."""

from __future__ import annotations

import tomllib
import typing
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.ai.schemas import UNITS
from app.db.models import Batch, Category, Product
from app.db.session import session_scope
from app.services import inventory
from app.web import api as api_module
from app.web.server import create_app
from tests.conftest import TODAY

API = "/api/v1"


@pytest.fixture
def client(db, today):
    return TestClient(create_app(), follow_redirects=False)


def _stock(name, cat, expiry, qty=1, unit="pz"):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, name, cat, unit)
        b, _ = inventory.add_batch(s, p, qty, unit, expiry, False, TODAY)
        return p.id, b.id


def _category_id(name):
    with session_scope() as s:
        return s.query(Category).filter_by(name=name).one().id


def test_version_and_units_in_sync():
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]
    assert list(typing.get_args(api_module.Unita)) == UNITS


def test_info_and_categories(client):
    _stock("panna", "Latticini e formaggi", TODAY - timedelta(days=1))
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1), 2)
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=9))
    info = client.get(f"{API}/info").json()
    assert info == {"app": "Dispensa Vocale", "versione": __version__, "oggi": "2026-10-12",
                    "prodotti": 2, "lotti": 3, "scaduti": 1, "da_consumare_subito": 1}
    cats = client.get(f"{API}/categorie").json()
    latticini = next(c for c in cats if c["nome"] == "Latticini e formaggi")
    assert latticini == {"id": latticini["id"], "nome": "Latticini e formaggi", "icona": "🧀",
                         "preavviso": [3, 1], "durata_tipica_giorni": 7}


def test_products_list_filters_and_order(client):
    _stock("yogurt greco", "Latticini e formaggi", TODAY + timedelta(days=2), 4)
    pasta, _ = _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=300), 2, "conf")
    _stock("sale", "Condimenti e salse", None)
    with session_scope() as s:
        inventory.get_or_create_product(s, "farina", "Pasta, riso e cereali", "kg")  # senza lotti

    names = [p["nome"] for p in client.get(f"{API}/prodotti").json()]
    assert names == ["Pasta", "Sale", "Yogurt greco"]
    by_date = [p["nome"] for p in client.get(f"{API}/prodotti", params={"ordine": "scadenza"}).json()]
    assert by_date == ["Yogurt greco", "Pasta", "Sale"]
    assert len(client.get(f"{API}/prodotti", params={"tutti": "true"}).json()) == 4
    assert [p["nome"] for p in client.get(f"{API}/prodotti", params={"q": "yogurt"}).json()] == ["Yogurt greco"]
    cat = _category_id("Pasta, riso e cereali")
    assert [p["id"] for p in client.get(f"{API}/prodotti", params={"categoria_id": cat}).json()] == [pasta]

    p = client.get(f"{API}/prodotti/{pasta}").json()
    assert p["quantita"] == {"conf": 2} and p["scadenza_piu_vicina"] == "2027-08-08" and p["stato"] == "ok"
    assert p["preavviso"] == [30] and p["preavviso_personalizzato"] is False and p["sinonimi"] == []
    assert p["lotti"][0]["giorni_alla_scadenza"] == 300 and p["lotti"][0]["stato_lotto"] == "attivo"
    assert client.get(f"{API}/prodotti/999").status_code == 404
    assert client.get(f"{API}/prodotti/999").json() == {"detail": "Prodotto non trovato"}


def test_add_batch_new_existing_and_merge(client):
    cat = _category_id("Latticini e formaggi")
    r = client.post(f"{API}/lotti", json={"nome": "mozzarella", "quantita": 2, "scadenza": "2026-10-20",
                                          "categoria_id": cat})
    assert r.status_code == 201
    body = r.json()
    assert body["prodotto_creato"] is True and body["unito_a_lotto_esistente"] is False
    assert body["lotto"]["prodotto"] == "Mozzarella" and body["lotto"]["categoria"] == "Latticini e formaggi"

    r = client.post(f"{API}/lotti", json={"nome": "Mozzarella", "quantita": 1, "scadenza": "2026-10-20"})
    assert r.json()["prodotto_creato"] is False and r.json()["unito_a_lotto_esistente"] is True
    assert r.json()["lotto"]["quantita"] == 3

    # senza scadenza: stimata dalla categoria, oppure no se richiesto
    r = client.post(f"{API}/lotti", json={"nome": "banane", "categoria_id": _category_id("Frutta e verdura")})
    assert r.json()["lotto"]["scadenza"] == "2026-10-17" and r.json()["lotto"]["scadenza_stimata"] is True
    r = client.post(f"{API}/lotti", json={"nome": "candele", "stima_scadenza": False})
    assert r.json()["lotto"]["scadenza"] is None and r.json()["lotto"]["categoria"] == "Altro"


def test_add_batch_validation(client):
    assert client.post(f"{API}/lotti", json={"quantita": 1}).status_code == 422
    assert client.post(f"{API}/lotti", json={"nome": "latte", "quantita": 0}).status_code == 422
    assert client.post(f"{API}/lotti", json={"nome": "latte", "unita": "bottiglie"}).status_code == 422
    assert client.post(f"{API}/lotti", json={"nome": "latte", "scadenza": "31/12/2026"}).status_code == 422
    assert client.post(f"{API}/lotti", json={"nome": "latte", "colore": "blu"}).status_code == 422
    r = client.post(f"{API}/lotti", json={"nome": "latte", "categoria_id": 999})
    assert r.status_code == 400 and r.json()["detail"] == "Categoria inesistente"
    with session_scope() as s:
        assert s.query(Product).count() == 0


def test_batches_list_and_filters(client):
    _stock("panna", "Latticini e formaggi", TODAY - timedelta(days=1))
    pid, _ = _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=9))
    _stock("mozzarella", "Latticini e formaggi", TODAY + timedelta(days=1), 2)
    _stock("pasta", "Pasta, riso e cereali", TODAY + timedelta(days=300))
    _stock("sale", "Condimenti e salse", None)

    rows = client.get(f"{API}/lotti").json()
    assert [(r["prodotto"], r["scadenza"]) for r in rows] == [
        ("Panna", "2026-10-11"), ("Mozzarella", "2026-10-13"), ("Mozzarella", "2026-10-21"),
        ("Pasta", "2027-08-08"), ("Sale", None)]
    assert [r["stato"] for r in rows] == ["scaduto", "urgente", "ok", "ok", "senza_data"]
    assert len(client.get(f"{API}/lotti", params={"entro_giorni": 9}).json()) == 3
    assert len(client.get(f"{API}/lotti", params={"prodotto_id": pid}).json()) == 2
    assert [r["prodotto"] for r in client.get(f"{API}/lotti", params={"stato": "scaduto"}).json()] == ["Panna"]
    assert len(client.get(f"{API}/scadenze", params={"giorni": 1}).json()) == 2
    assert client.get(f"{API}/lotti", params={"stato": "boh"}).status_code == 422


def test_batch_edit_consume_discard(client):
    pid, bid = _stock("yogurt", "Latticini e formaggi", TODAY + timedelta(days=5), 4)

    r = client.patch(f"{API}/lotti/{bid}", json={"scadenza": "2026-10-30"})
    assert r.json()["scadenza"] == "2026-10-30" and r.json()["quantita"] == 4
    r = client.patch(f"{API}/lotti/{bid}", json={"quantita": 3})
    assert r.json()["scadenza"] == "2026-10-30" and r.json()["quantita"] == 3
    assert client.patch(f"{API}/lotti/{bid}", json={"scadenza": None}).json()["scadenza"] is None

    r = client.post(f"{API}/lotti/{bid}/consuma", json={"quantita": 1})
    assert r.json()["quantita_tolta"] == 1 and r.json()["lotti"][0]["quantita"] == 2
    r = client.post(f"{API}/lotti/{bid}/butta")
    assert r.json()["quantita_tolta"] == 2 and r.json()["lotti"][0]["stato_lotto"] == "buttato"

    assert client.post(f"{API}/lotti/{bid}/consuma").status_code == 409
    assert client.patch(f"{API}/lotti/{bid}", json={"quantita": 1}).status_code == 409
    assert client.get(f"{API}/lotti/{bid}").json()["stato_lotto"] == "buttato"
    assert client.get(f"{API}/lotti/999").status_code == 404
    assert client.get(f"{API}/lotti").json() == []


def test_product_consume_fefo(client):
    pid, late = _stock("latte", "Latticini e formaggi", TODAY + timedelta(days=8))
    _, early = _stock("latte", "Latticini e formaggi", TODAY + timedelta(days=2))
    r = client.post(f"{API}/prodotti/{pid}/consuma")
    assert r.json()["quantita_tolta"] == 1 and [b["id"] for b in r.json()["lotti"]] == [early]
    with session_scope() as s:
        assert s.get(Batch, early).status == inventory.CONSUMED
        assert s.get(Batch, late).status == inventory.ACTIVE
    r = client.post(f"{API}/prodotti/{pid}/butta", json={"quantita": 1})
    assert r.json()["lotti"][0]["stato_lotto"] == "buttato"
    assert client.post(f"{API}/prodotti/{pid}/consuma").status_code == 409


def test_product_edit_and_delete(client):
    pid, _ = _stock("mozzarela", "Altro", TODAY + timedelta(days=3))
    other, _ = _stock("burro", "Latticini e formaggi", TODAY + timedelta(days=30))
    cat = _category_id("Latticini e formaggi")
    r = client.patch(f"{API}/prodotti/{pid}", json={"nome": "Mozzarella", "categoria_id": cat, "preavviso": [2, 1]})
    p = r.json()
    assert p["nome"] == "Mozzarella" and p["categoria"] == "Latticini e formaggi"
    assert p["preavviso"] == [2, 1] and p["preavviso_personalizzato"] is True
    assert p["sinonimi"] == ["mozzarela"]  # il vecchio nome resta riconosciuto

    assert client.patch(f"{API}/prodotti/{pid}", json={"preavviso": None}).json()["preavviso"] == [3, 1]
    r = client.patch(f"{API}/prodotti/{pid}", json={"preavviso": [999]})
    assert r.status_code == 400 and "Preavviso non valido" in r.json()["detail"]
    r = client.patch(f"{API}/prodotti/{pid}", json={"nome": "burro"})
    assert r.status_code == 400 and "Esiste già" in r.json()["detail"]
    with session_scope() as s:
        assert s.get(Product, pid).display_name == "Mozzarella"  # niente salvato a metà

    assert client.delete(f"{API}/prodotti/{pid}/sinonimi/mozzarela").status_code == 204
    assert client.delete(f"{API}/prodotti/{pid}/sinonimi/mozzarela").status_code == 404
    assert client.delete(f"{API}/prodotti/{pid}").status_code == 204
    assert client.get(f"{API}/prodotti/{pid}").status_code == 404
    assert client.get(f"{API}/prodotti/{other}").status_code == 200


def test_openapi_and_docs(client):
    spec = client.get(f"{API}/openapi.json").json()
    assert spec["info"]["version"] == __version__
    assert "/prodotti" in spec["paths"] and "/lotti/{bid}/consuma" in spec["paths"]
    assert client.get(f"{API}/docs").status_code == 200


def test_api_page_documents_every_endpoint(client):
    page = client.get("/api")
    assert page.status_code == 200
    html = page.text
    assert f"http://testserver{API}" in html and "non aprire la porta 8080" in html
    assert "🧀 Latticini e formaggi" in html  # elenco categorie con id
    spec = client.get(f"{API}/openapi.json").json()
    for path, methods in spec["paths"].items():
        documented = path.replace("{pid}", "{id}").replace("{bid}", "{id}").replace("{alias}", "{nome}")
        for method in methods:
            assert f"<b>{method.upper()}</b> {documented}" in html, f"{method.upper()} {path} non documentato"
    assert 'href="/api"' in client.get("/impostazioni").text
