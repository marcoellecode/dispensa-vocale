import json
from datetime import date

from app.db.models import Batch
from app.db.session import session_scope
from app.services import inventory, settings_store
from tests.conftest import TODAY


def _product(s, name="latte intero", cat="Latticini e formaggi", unit="pz"):
    return inventory.get_or_create_product(s, name, cat, unit)


def test_add_and_merge_same_expiry(db):
    with session_scope() as s:
        p = _product(s)
        b1, merged1 = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 14), False, TODAY)
        b2, merged2 = inventory.add_batch(s, p, 2, "pz", date(2026, 10, 14), False, TODAY)
        b3, merged3 = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 18), False, TODAY)
        assert (merged1, merged2, merged3) == (False, True, False)
        assert b1.id == b2.id and b1.quantity == 3
        assert len(inventory.active_batches(s, p.id)) == 2


def test_fefo_consume(db):
    # Criterio "FEFO": consumo 1 latte con lotti 14/10 e 18/10 → scala il 14/10
    with session_scope() as s:
        p = _product(s)
        old, _ = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 18), False, TODAY)
        new, _ = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 14), False, TODAY)
        affected = inventory.remove_from_product(s, p.id, 1, "pz", None, inventory.CONSUMED)
        assert [b.id for b, _ in affected] == [new.id]
        assert new.status == inventory.CONSUMED and new.quantity == 0
        assert old.status == inventory.ACTIVE


def test_consume_across_batches_and_specific_lot(db):
    with session_scope() as s:
        p = _product(s, "yogurt")
        a, _ = inventory.add_batch(s, p, 2, "pz", date(2026, 10, 14), False, TODAY)
        b, _ = inventory.add_batch(s, p, 2, "pz", date(2026, 10, 20), False, TODAY)
        inventory.remove_from_product(s, p.id, 3, "pz", None, inventory.CONSUMED)
        assert a.status == inventory.CONSUMED and b.quantity == 1
        c, _ = inventory.add_batch(s, p, 1, "pz", date(2026, 10, 25), False, TODAY)
        inventory.remove_from_product(s, p.id, 1, "pz", date(2026, 10, 25), inventory.DISCARDED)
        assert c.status == inventory.DISCARDED and b.quantity == 1


def test_unit_mismatch_closes_whole_batch(db):
    with session_scope() as s:
        p = _product(s, "latte", unit="l")
        b, _ = inventory.add_batch(s, p, 1, "l", date(2026, 10, 20), False, TODAY)
        inventory.remove_from_product(s, p.id, 1, "pz", None, inventory.CONSUMED)
        assert b.status == inventory.CONSUMED


def test_nothing_to_consume(db):
    with session_scope() as s:
        p = _product(s, "pane")
        assert inventory.remove_from_product(s, p.id, 1, "pz", None, inventory.CONSUMED) == []


def test_threshold_priority(db):
    with session_scope() as s:
        p = _product(s, "mozzarella")
        assert inventory.effective_thresholds(s, p) == [3, 1]  # categoria Latticini
        p.category.alert_days = json.dumps([5, 2])
        assert inventory.effective_thresholds(s, p) == [5, 2]
        p.alert_days = json.dumps([2])
        assert inventory.effective_thresholds(s, p) == [2]
        assert inventory.threshold_source(p) == "prodotto"
        settings_store.set_(s, settings_store.DEFAULT_ALERT_DAYS, "4")
        assert settings_store.default_alert_days(s) == [4]


def test_status_badge():
    th = [3, 1]
    assert inventory.status_badge(None, th, TODAY) == "⚪"
    assert inventory.status_badge(date(2026, 10, 11), th, TODAY) == "⛔"
    assert inventory.status_badge(date(2026, 10, 13), th, TODAY) == "🔴"
    assert inventory.status_badge(date(2026, 10, 15), th, TODAY) == "🟡"
    assert inventory.status_badge(date(2026, 10, 20), th, TODAY) == "🟢"


def test_rename_keeps_old_name_as_alias(db):
    with session_scope() as s:
        p = _product(s, "latte p.s.")
        inventory.rename_product(s, p, "Latte parzialmente scremato")
        assert p.display_name == "Latte parzialmente scremato"
        assert [a.alias for a in p.aliases] == ["latte p s"]


def test_check_constraint_and_decrement(db):
    with session_scope() as s:
        p = _product(s, "uova")
        b, _ = inventory.add_batch(s, p, 6, "pz", date(2026, 11, 1), False, TODAY)
        inventory.decrement_batch(b, 1)
        assert b.quantity == 5 and b.status == inventory.ACTIVE
    with session_scope() as s:
        assert s.get(Batch, b.id).quantity == 5
