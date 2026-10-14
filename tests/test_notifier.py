from datetime import date, timedelta

from app.db.models import NotificationLog
from app.db.session import session_scope
from app.services import inventory, notifier
from tests.conftest import TODAY


def _batch(expiry, name="mozzarella", cat="Latticini e formaggi"):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, name, cat, "pz")
        b, _ = inventory.add_batch(s, p, 1, "pz", expiry, False, TODAY)
        return b.id


def _run(day):
    with session_scope() as s:
        return [(d.batch_id, d.days) for d in notifier.compute_due(s, day)]


def test_each_threshold_once(db):
    # Criterio 12: lotto a 3 giorni, soglie 3,1 → oggi, a 1 giorno, poi 0 e −1; mai duplicati
    bid = _batch(TODAY + timedelta(days=3))
    results = {}
    for offset in range(0, 6):
        results[offset] = _run(TODAY + timedelta(days=offset))
    assert results[0] == [(bid, 3)]
    assert results[1] == []
    assert results[2] == [(bid, 1)]
    assert results[3] == [(bid, 0)]
    assert results[4] == [(bid, -1)]
    assert results[5] == []


def test_missed_days_single_alert(db):
    # Criterio 13: server spento, lotto passato da 5 a 1 giorno → un solo avviso
    bid = _batch(TODAY + timedelta(days=5))
    assert _run(TODAY) == []
    assert _run(TODAY + timedelta(days=4)) == [(bid, 1)]
    with session_scope() as s:
        sent = {r.threshold for r in s.query(NotificationLog).filter_by(batch_id=bid)}
    assert sent == {3, 1}
    assert _run(TODAY + timedelta(days=4)) == []


def test_snooze(db):
    # Criterio 14: ⏰ → assente oggi, presente domani
    bid = _batch(TODAY + timedelta(days=1))
    assert _run(TODAY) == [(bid, 1)]
    with session_scope() as s:
        notifier.snooze(s, bid, TODAY)
    assert _run(TODAY) == []
    assert _run(TODAY + timedelta(days=1)) == [(bid, 0)]


def test_snooze_same_threshold_reappears(db):
    bid = _batch(TODAY + timedelta(days=3))
    assert _run(TODAY) == [(bid, 3)]
    with session_scope() as s:
        notifier.snooze(s, bid, TODAY)
    assert _run(TODAY + timedelta(days=1)) == [(bid, 2)]


def test_closed_and_undated_batches_ignored(db):
    bid = _batch(TODAY)
    _batch(None, name="sale", cat="Condimenti e salse")
    with session_scope() as s:
        inventory.close_batch(s.get(inventory.Batch, bid), inventory.CONSUMED)
    assert _run(TODAY) == []


def test_category_thresholds_applied(db):
    # Criterio 15: /soglie latticini 5,2 → applicate dal job successivo
    import json

    bid = _batch(TODAY + timedelta(days=5))
    assert _run(TODAY) == []
    with session_scope() as s:
        cat = inventory.category_by_name(s, "Latticini e formaggi")
        cat.alert_days = json.dumps([5, 2])
    assert _run(TODAY) == [(bid, 5)]


def test_digest_groups(db):
    with session_scope() as s:
        p = inventory.get_or_create_product(s, "latte intero", "Latticini e formaggi", "pz")
        inventory.add_batch(s, p, 1, "pz", TODAY + timedelta(days=3), False, TODAY)
        inventory.add_batch(s, p, 2, "pz", TODAY + timedelta(days=10), False, TODAY)
        p2 = inventory.get_or_create_product(s, "panna", "Latticini e formaggi", "pz")
        inventory.add_batch(s, p2, 1, "pz", TODAY - timedelta(days=1), False, TODAY)
    with session_scope() as s:
        due = notifier.compute_due(s, TODAY)
    assert [d.group for d in due] == ["expired", "upcoming"]
    assert due[1].product_total == 3


def test_upcoming(db):
    _batch(TODAY + timedelta(days=2))
    _batch(TODAY + timedelta(days=30), name="pasta", cat="Pasta, riso e cereali")
    with session_scope() as s:
        assert len(notifier.upcoming(s, TODAY, 7)) == 1
        assert len(notifier.upcoming(s, TODAY, 30)) == 2
