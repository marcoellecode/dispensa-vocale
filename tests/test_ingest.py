from datetime import date

import pytest

from app.ai.client import AIError, with_retry
from app.ai.llm import Structurer, parse_extraction
from app.ai.prompts import ExtractionContext, stt_vocabulary, system_prompt
from app.ai.schemas import Extraction
from app.db.models import Draft, Product
from app.db.session import session_scope
from app.services import drafts, inventory
from app.services.drafts import DraftError
from app.services.ingest import build_context, finalize_items, items_for_llm, quoted_names
from tests.conftest import TODAY
from tests.fakes import FakeChatClient, bad_request, connection_error, item


def _finalize(items, previous=None):
    with session_scope() as s:
        ictx = build_context(s, TODAY, "Europe/Rome")
        return finalize_items(Extraction.model_validate({"items": items}), ictx, 0.7, previous)


def _add_stock(name, cat, expiries, unit="pz", qty=1):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, name, cat, unit)
        for e in expiries:
            inventory.add_batch(s, p, qty, unit, e, False, TODAY)
        return p.id


# ---------- post-processing ----------

def test_basic_item(db):
    # Criterio 1
    [it] = _finalize([item("latte intero", "2026-10-20", category="Latticini e formaggi")])
    assert it["action"] == "add" and it["expiry_date"] == "2026-10-20"
    assert it["category"] == "Latticini e formaggi" and it["match"] == "new" and not it["warnings"]


def test_estimated_expiry(db):
    # Criterio 7: "quattro banane" → stimata 17/10
    [it] = _finalize([item("banana", None, 4, category="Frutta e verdura")])
    assert it["expiry_date"] == "2026-10-17" and it["expiry_estimated"] is True


def test_no_estimate_for_altro(db):
    [it] = _finalize([item("candele", None, category="Altro")])
    assert it["expiry_date"] is None and "senza scadenza" in it["warnings"]


def test_non_iso_date_and_unparseable(db):
    a, b = _finalize([item("biscotti", "marzo", category="Dolci e snack"),
                      item("cracker", "boh", category="Dolci e snack")])
    assert a["expiry_date"] == "2027-03-31"
    assert b["expiry_date"] is None and any("non riconosciuta" in w for w in b["warnings"])


def test_past_date_and_low_confidence(db):
    [it] = _finalize([item("biscotti", "2026-09-12", category="Dolci e snack", confidence=0.4, notes="data dubbia")])
    assert "data passata, verifica" in it["warnings"]
    assert "riconoscimento incerto" in it["warnings"] and "data dubbia" in it["warnings"]


def test_merge_identical_and_two_lots(db):
    # Criterio 3: "due mozzarelle al 14 e una al 18" → 2 voci
    items = _finalize([
        item("mozzarella", "2026-10-14", 1, category="Latticini e formaggi"),
        item("mozzarella", "2026-10-14", 1, category="Latticini e formaggi"),
        item("mozzarella", "2026-10-18", 1, category="Latticini e formaggi"),
    ])
    assert [(i["expiry_date"], i["quantity"]) for i in items] == [("2026-10-14", 2), ("2026-10-18", 1)]


def test_unknown_category_falls_back(db):
    [a] = _finalize([item("sapone", None, category="Igiene")])
    assert a["category"] == "Altro"
    [b] = _finalize([item("prosciutto", "2026-10-20", category="salumi")])
    assert b["category"] == "Salumi"


def test_existing_product_sure_match_keeps_product_category(db):
    # Criterio 8: prodotto già presente → voce ➕
    pid = _add_stock("latte intero", "Latticini e formaggi", [date(2026, 10, 14), date(2026, 10, 18)])
    [it] = _finalize([item("latte intero", "2026-10-25", category="Bevande")])
    assert it["match"] == "sure" and it["product_id"] == pid
    assert it["category"] == "Latticini e formaggi"


def test_consume_unknown_product_warns(db):
    [it] = _finalize([item("pane", None, action="consume", category="Pane e prodotti da forno")])
    assert it["match"] == "new" and "non presente in dispensa" in it["warnings"]


def test_items_for_llm_hides_estimated_dates(db):
    items = _finalize([item("banana", None, 4, category="Frutta e verdura")])
    assert items_for_llm(items)[0]["expiry_date"] is None
    assert set(items_for_llm(items)[0]) == {"action", "name", "quantity", "unit", "expiry_date",
                                            "category", "confidence", "notes"}


# ---------- bozza: risoluzione e conferma ----------

def _draft_with(items):
    with session_scope() as s:
        d = drafts.new_draft(s, "text", None, "m")
        drafts.set_review(d, items, "testo")
        return d.id


def test_confirm_full_flow(db):
    pid = _add_stock("latte intero", "Latticini e formaggi", [date(2026, 10, 14)])
    _add_stock("pane", "Pane e prodotti da forno", [date(2026, 10, 13)])
    items = _finalize([
        item("mozzarella", "2026-10-15", 2, category="Latticini e formaggi"),
        item("latte intero", "2026-10-14", category="Latticini e formaggi"),
        item("latte intero", "2026-10-22", category="Latticini e formaggi"),
        item("pane", None, action="consume", category="Pane e prodotti da forno"),
        item("yogurt", None, action="consume", category="Latticini e formaggi"),
    ])
    did = _draft_with(items)
    with session_scope() as s:
        summary = drafts.confirm(s, s.get(Draft, did), TODAY)
    assert (summary.added, summary.merged, summary.consumed) == (2, 1, 1)
    assert summary.skipped == ["Yogurt"]
    assert "Salvati 2 lotti" in summary.text()
    with session_scope() as s:
        latte = inventory.active_batches(s, pid)
        assert [(b.expiry_date, b.quantity) for b in latte] == [(date(2026, 10, 14), 2), (date(2026, 10, 22), 1)]
        assert s.get(Draft, did).status == drafts.CONFIRMED
        with pytest.raises(DraftError):
            drafts.confirm(s, s.get(Draft, did), TODAY)


def test_probable_requires_resolution_and_saves_alias(db):
    pid = _add_stock("latte p.s.", "Latticini e formaggi", [date(2026, 10, 14)])
    items = _finalize([item("latte parzialmente scremato", "2026-10-25", category="Latticini e formaggi")])
    assert items[0]["match"] == "probable"
    did = _draft_with(items)
    with session_scope() as s:
        d = s.get(Draft, did)
        with pytest.raises(DraftError):
            drafts.confirm(s, d, TODAY)
        drafts.resolve(d, 0, accept=True)
        drafts.confirm(s, d, TODAY)
    with session_scope() as s:
        p = s.get(Product, pid)
        assert [a.alias for a in p.aliases] == ["latte parzialmente scremato"]
        assert len(inventory.active_batches(s, pid)) == 2


def test_reject_probable_creates_new_product(db):
    _add_stock("latte intero", "Latticini e formaggi", [date(2026, 10, 14)])
    items = _finalize([item("latte", "2026-10-25", category="Latticini e formaggi")])
    did = _draft_with(items)
    with session_scope() as s:
        d = s.get(Draft, did)
        drafts.resolve(d, 0, accept=False)
        drafts.confirm(s, d, TODAY)
    with session_scope() as s:
        assert {p.name for p in s.query(Product)} == {"latte intero", "latte"}


def test_correction_keeps_previous_decisions(db):
    _add_stock("latte intero", "Latticini e formaggi", [date(2026, 10, 14)])
    first = _finalize([item("latte", "2026-10-25", category="Latticini e formaggi"),
                       item("banana", None, 4, category="Frutta e verdura")])
    did = _draft_with(first)
    with session_scope() as s:
        d = s.get(Draft, did)
        drafts.resolve(d, 0, accept=True)
        previous = d.items_list
    # Criterio 11: "togli le banane" → resta solo il latte, ancora risolto
    corrected = _finalize([item("latte", "2026-10-18", category="Latticini e formaggi")], previous)
    assert len(corrected) == 1 and corrected[0]["match"] == "sure" and corrected[0]["save_alias"]
    assert corrected[0]["expiry_date"] == "2026-10-18"


# ---------- nomi tra virgolette ----------

def test_quoted_names():
    assert quoted_names('2 "pizzette" al 20, «grana padano» e “olio  nuovo”') == [
        "pizzette", "grana padano", "olio nuovo"]
    assert quoted_names("l'olio e un po' di pane") == []  # gli apostrofi non contano
    assert quoted_names('"   " e basta') == [] and quoted_names(None) == []


def _finalize_literal(items, names, previous=None):
    with session_scope() as s:
        ictx = build_context(s, TODAY, "Europe/Rome")
        return finalize_items(Extraction.model_validate({"items": items}), ictx, 0.7, previous,
                              literal_names=names)


def test_quoted_name_maps_to_closest_item(db):
    _add_stock("pizza", "Surgelati", [date(2027, 1, 10)])
    # l'LLM ha volto al singolare / agganciato a un nome esistente: vince il testo dell'utente
    a, b, c = _finalize_literal([item("pane", None, category="Altro"),
                                 item("pizzetta", "2026-10-20", 2, category="Surgelati"),
                                 item("pizza", None, category="Surgelati")],
                                ["Pizzette", "Pizza"])
    assert (b["name"], b["display_name"], b["literal"], b["match"]) == ("pizzette", "Pizzette", True, "new")
    assert (c["name"], c["literal"], c["match"]) == ("pizza", True, "sure")  # stesso nome esatto: è lei
    assert a["literal"] is False and a["name"] == "pane"


def test_quoted_name_without_matching_item_is_ignored(db):
    [it] = _finalize_literal([item("latte", None, category="Latticini e formaggi")], ["detersivo"])
    assert it["name"] == "latte" and it["literal"] is False


def test_literal_flag_survives_correction(db):
    _add_stock("pizza", "Surgelati", [date(2027, 1, 10)])
    first = _finalize_literal([item("pizza", None, category="Surgelati")], ["pizzette"])
    assert first[0]["name"] == "pizzette" and first[0]["match"] == "new"
    # nella correzione l'LLM riceve "pizzette" e lo rimanda: resta un nome scelto dall'utente
    again = _finalize([item("pizzette", "2026-10-25", category="Surgelati")], first)
    assert again[0]["literal"] is True and again[0]["match"] == "new"


def test_supersede_and_expire(db, today):
    from datetime import datetime

    a = _draft_with([])
    b = _draft_with([])
    with session_scope() as s:
        cancelled = drafts.supersede_reviews(s, keep_id=b)
        assert [d.id for d in cancelled] == [a]
        s.get(Draft, b).created_at = datetime(2026, 10, 10, 9, 0)
    with session_scope() as s:
        expired = drafts.expire_stale(s, datetime(2026, 10, 12, 10, 0))
        assert [d.id for d in expired] == [b]


def test_fail_interrupted(db):
    with session_scope() as s:
        d = drafts.new_draft(s, "voice", "stt", "llm")
        did = d.id
    with session_scope() as s:
        assert [x.id for x in drafts.fail_interrupted(s)] == [did]
        assert s.get(Draft, did).status == drafts.ERROR


# ---------- LLM e prompt ----------

CTX = ExtractionContext(today=TODAY, tz="Europe/Rome", categories=["Latticini e formaggi", "Altro"],
                        existing_names=["latte intero", "mozzarella"])


def test_system_prompt_contents():
    p = system_prompt(CTX)
    assert "2026-10-12 (lunedì)" in p and "latte intero, mozzarella" in p and "Latticini e formaggi, Altro" in p
    assert '"pizzette" non è "pizza"' in p and "tra virgolette" in p


def test_stt_vocabulary_limit():
    names = [f"prodotto numero {i}" for i in range(200)]
    vocab = stt_vocabulary(names)
    assert len(vocab.split()) <= 160


def test_parse_extraction_tolerant():
    ex = parse_extraction('```json\n{"items":[{"name":"Latte","quantity":"2","unit":"litri","category":"Altro",'
                          '"expiry_date":"null","confidence":"x","action":"add","notes":""}]}\n```')
    it = ex.items[0]
    assert (it.quantity, it.unit, it.expiry_date, it.confidence, it.notes) == (2.0, "l", None, 1.0, None)
    assert len(parse_extraction('[{"name":"pane"}]').items) == 1


async def test_structurer_valid_json_schema():
    client = FakeChatClient([{"items": [item("latte intero", "2026-10-20", category="Latticini e formaggi")]}])
    s = Structurer(client, "model-x", 0.10, 0.40)
    res = await s.extract("latte intero scade il 20 ottobre", CTX)
    assert res.extraction.items[0].name == "latte intero"
    call = client.calls[0]
    assert call["response_format"]["type"] == "json_schema" and call["temperature"] == 0
    assert call["response_format"]["json_schema"]["schema"]["properties"]["items"]["items"]["properties"][
        "category"]["enum"] == CTX.categories
    assert res.cost_usd == pytest.approx(3000 / 1e6 * 0.10 + 1000 / 1e6 * 0.40)


async def test_structurer_retries_invalid_json():
    client = FakeChatClient(["non è json", {"items": []}])
    res = await Structurer(client, "m", 0.1, 0.4).extract("x", CTX)
    assert res.extraction.items == []
    assert "non era valida" in client.calls[1]["messages"][-1]["content"]


async def test_structurer_gives_up_after_two_invalid():
    client = FakeChatClient(["no", "ancora no"])
    with pytest.raises(AIError):
        await Structurer(client, "m", 0.1, 0.4).extract("x", CTX)


async def test_structurer_falls_back_to_json_object():
    client = FakeChatClient([bad_request(), {"items": []}, {"items": []}])
    s = Structurer(client, "m", 0.1, 0.4)
    await s.extract("x", CTX)
    assert client.calls[1]["response_format"] == {"type": "json_object"}
    await s.extract("y", CTX)
    assert client.calls[2]["response_format"] == {"type": "json_object"}


async def test_with_retry_backoff():
    delays = []

    async def fake_sleep(d):
        delays.append(d)

    attempts = {"n": 0}

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise connection_error()
        return "ok"

    assert await with_retry(flaky, "test", sleep=fake_sleep) == "ok"
    assert delays == [2, 4]

    async def always_down():
        raise connection_error()

    delays.clear()
    with pytest.raises(AIError):
        await with_retry(always_down, "test", sleep=fake_sleep)
    assert delays == [2, 4, 8]
