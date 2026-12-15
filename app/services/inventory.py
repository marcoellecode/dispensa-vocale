"""Inventario: prodotti, lotti, consumo FEFO, soglie e stato."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app import clock
from app.db.models import Batch, Category, Product, ProductAlias
from app.db.seed import DEFAULT_CATEGORY
from app.services import history, settings_store
from app.services.dates import fmt_short
from app.services.text import display_name as make_display_name
from app.services.text import normalize

ACTIVE = "active"
CONSUMED = "consumed"
DISCARDED = "discarded"
COUNTABLE_UNITS = ("pz", "conf")


class InventoryError(Exception):
    pass


# ---------- categorie e prodotti ----------

def categories(session: Session) -> list[Category]:
    return list(session.scalars(select(Category).order_by(Category.id)))


def category_by_name(session: Session, name: str) -> Category:
    cat = session.scalar(select(Category).where(Category.name == name))
    if cat is None:
        cat = session.scalar(select(Category).where(Category.name == DEFAULT_CATEGORY))
    if cat is None:
        raise InventoryError("Categorie non inizializzate")
    return cat


def get_or_create_product(session: Session, name: str, category_name: str, unit: str,
                          literal: bool = False) -> Product:
    """Prodotto con quel nome (o sinonimo), creato se manca.

    Con `literal` (nome scritto tra virgolette o con ✏️ Nome) i sinonimi non valgono: se il nome
    era un sinonimo di un altro prodotto, il sinonimo viene tolto e nasce un prodotto nuovo.
    """
    key = normalize(name)
    if not key:
        raise InventoryError("Nome prodotto vuoto")
    product = session.scalar(select(Product).where(Product.name == key))
    if product:
        return product
    alias = session.get(ProductAlias, key)
    if alias and literal:
        session.delete(alias)
        session.flush()
    elif alias:
        return session.get(Product, alias.product_id)
    product = Product(
        name=key,
        display_name=make_display_name(name),
        category_id=category_by_name(session, category_name).id,
        default_unit=unit,
    )
    session.add(product)
    session.flush()
    return product


def add_alias(session: Session, product_id: int, spoken_name: str) -> None:
    key = normalize(spoken_name)
    product = session.get(Product, product_id)
    if not key or product is None or key == product.name:
        return
    if session.get(ProductAlias, key) is None and session.scalar(select(Product).where(Product.name == key)) is None:
        session.add(ProductAlias(alias=key, product_id=product_id))


def aliases(session: Session, product_id: int) -> list[str]:
    """Sinonimi imparati (con ✔ è lui o con una rinomina), in ordine alfabetico."""
    return sorted(session.scalars(select(ProductAlias.alias).where(ProductAlias.product_id == product_id)))


def remove_alias(session: Session, product_id: int, alias: str) -> bool:
    row = session.get(ProductAlias, alias)
    if row is None or row.product_id != product_id:
        return False
    session.delete(row)
    session.flush()
    return True


def rename_product(session: Session, product: Product, new_name: str) -> None:
    key = normalize(new_name)
    if not key:
        raise InventoryError("Nome vuoto")
    clash = session.scalar(select(Product).where(Product.name == key, Product.id != product.id))
    if clash:
        raise InventoryError(f"Esiste già un prodotto chiamato «{clash.display_name}»")
    old = product.name
    old_display = product.display_name
    product.name = key
    product.display_name = make_display_name(new_name)
    if old_display != product.display_name:
        history.record(session, history.EDITED, product, note=f"nome: {old_display} → {product.display_name}")
    alias_row = session.get(ProductAlias, key)
    if alias_row:
        session.delete(alias_row)
    session.flush()
    if old != key:
        add_alias(session, product.id, old)


# ---------- lotti ----------

def active_batches(session: Session, product_id: int | None = None) -> list[Batch]:
    stmt = select(Batch).where(Batch.status == ACTIVE)
    if product_id is not None:
        stmt = stmt.where(Batch.product_id == product_id)
    batches = list(session.scalars(stmt))
    return sort_fefo(batches)


def sort_fefo(batches: list[Batch]) -> list[Batch]:
    """First-expired-first-out: scadenza più vicina prima, lotti senza data in fondo."""
    return sorted(batches, key=lambda b: (b.expiry_date is None, b.expiry_date or date.max, b.id or 0))


def batches_by_expiry(session: Session) -> list[Batch]:
    """Tutti i lotti attivi dal più vicino alla scadenza; a parità di data in ordine di nome."""
    return sorted(active_batches(session), key=lambda b: (
        b.expiry_date is None, b.expiry_date or date.max, b.product.display_name.lower(), b.id))


def add_batch(
    session: Session,
    product: Product,
    quantity: float,
    unit: str,
    expiry: date | None,
    estimated: bool,
    today: date,
    draft_id: str | None = None,
) -> tuple[Batch, bool]:
    """Crea un lotto o lo unisce a uno attivo con stessa scadenza e unità. Ritorna (lotto, unito)."""
    for b in active_batches(session, product.id):
        if b.expiry_date == expiry and b.unit == unit:
            b.quantity += quantity
            b.expiry_estimated = b.expiry_estimated and estimated
            history.record(session, history.ADDED, product, b, quantity, unit, expiry)
            return b, True
    batch = Batch(
        product_id=product.id,
        quantity=quantity,
        unit=unit,
        expiry_date=expiry,
        expiry_estimated=estimated,
        purchased_at=today,
        status=ACTIVE,
        draft_id=draft_id,
    )
    session.add(batch)
    session.flush()
    history.record(session, history.ADDED, product, batch, quantity, unit, expiry)
    return batch, False


def _record_removal(batch: Batch, status: str, quantity: float) -> None:
    session = object_session(batch)
    if session is not None:
        history.record(session, history.kind_for_status(status), batch.product, batch, quantity, batch.unit,
                       batch.expiry_date)


def _close(batch: Batch, status: str) -> None:
    batch.quantity = 0
    batch.status = status
    batch.closed_at = clock.naive_now()


def close_batch(batch: Batch, status: str) -> None:
    """Chiude il lotto (finito o buttato) con tutta la quantità rimasta."""
    _record_removal(batch, status, batch.quantity)
    _close(batch, status)


def decrement_batch(batch: Batch, amount: float, close_status: str = CONSUMED) -> float:
    """Toglie `amount` dal lotto; a zero lo chiude. Ritorna la quantità tolta."""
    if batch.status != ACTIVE:
        raise InventoryError("Lotto già chiuso")
    taken = min(amount, batch.quantity)
    _record_removal(batch, close_status, taken)
    batch.quantity = round(batch.quantity - taken, 6)
    if batch.quantity <= 0:
        _close(batch, close_status)
    return taken


def remove_from_product(
    session: Session,
    product_id: int,
    quantity: float,
    unit: str,
    expiry: date | None,
    status: str,
) -> list[tuple[Batch, float]]:
    """Consuma o butta `quantity` dai lotti del prodotto in ordine FEFO.

    Se viene indicata una scadenza si parte dal lotto con quella data.
    Se l'unità detta è diversa da quella del lotto, ogni unità detta chiude un lotto intero
    (es. "ho finito il latte" su un lotto da 1 l).
    """
    batches = active_batches(session, product_id)
    if expiry:
        batches.sort(key=lambda b: b.expiry_date != expiry)
    affected: list[tuple[Batch, float]] = []
    remaining = quantity
    for b in batches:
        if remaining <= 0:
            break
        if b.unit == unit:
            taken = decrement_batch(b, remaining, status)
            remaining -= taken
        else:
            taken = b.quantity
            close_batch(b, status)
            remaining -= 1
        affected.append((b, taken))
    return affected


def update_batch(session: Session, batch: Batch, quantity: float, unit: str, expiry: date | None) -> None:
    """Modifica manuale di un lotto. Se cambia la scadenza gli avvisi ripartono da capo."""
    from app.db.models import NotificationLog, Snooze

    if batch.status != ACTIVE:
        raise InventoryError("Lotto già chiuso")
    if quantity < 0:
        raise InventoryError("La quantità non può essere negativa")
    changes = []
    if expiry != batch.expiry_date:
        changes.append(f"scadenza {fmt_short(batch.expiry_date)} → {fmt_short(expiry)}")
    if unit != batch.unit:
        changes.append(f"unità {batch.unit} → {unit}")
    if quantity and quantity != batch.quantity:
        changes.append(f"quantità {fmt_qty(batch.quantity)} → {fmt_qty(quantity)}")
    if quantity == 0:
        close_batch(batch, CONSUMED)  # quantità 0 = finito (registrato con la quantità che c'era)
    if expiry != batch.expiry_date:
        session.query(NotificationLog).filter(NotificationLog.batch_id == batch.id).delete()
        session.query(Snooze).filter(Snooze.batch_id == batch.id).delete()
        batch.expiry_date = expiry
        batch.expiry_estimated = False
    batch.unit = unit
    if quantity:
        batch.quantity = quantity
    if changes:
        history.record(session, history.EDITED, batch.product, batch, batch.quantity or None, unit, expiry,
                       note=", ".join(changes))
    session.flush()


def delete_product(session: Session, product: Product) -> None:
    """Elimina un prodotto con tutti i suoi lotti (per correggere errori).

    Lo storico resta, con il nome del prodotto e un movimento "eliminato".
    """
    left = fmt_totals(ProductStock(product, active_batches(session, product.id)).totals())
    history.record(session, history.DELETED, product, note=None if left == "0" else f"in dispensa c'erano {left}")
    session.flush()
    for b in list(session.scalars(select(Batch).where(Batch.product_id == product.id))):
        session.delete(b)
    session.flush()
    session.delete(product)
    session.flush()


@dataclass
class ManualAddResult:
    product: Product
    batch: Batch
    merged: bool
    created_product: bool
    estimated: bool


def add_manual(
    session: Session,
    name: str,
    quantity: float,
    unit: str,
    expiry: date | None,
    category_name: str,
    today: date,
    estimate_if_missing: bool = True,
) -> ManualAddResult:
    """Aggiunta dal web: riusa il prodotto se il nome corrisponde con certezza, altrimenti lo crea."""
    from datetime import timedelta

    from app.services.reconcile import load_catalog, match_name

    if quantity <= 0:
        raise InventoryError("La quantità deve essere maggiore di zero")
    m = match_name(name, load_catalog(session))
    created = False
    if m.kind == "sure" and m.product_id:
        product = session.get(Product, m.product_id)
    else:
        before = session.scalar(select(Product.id).where(Product.name == normalize(name)))
        product = get_or_create_product(session, name, category_name, unit)
        created = before is None
    estimated = False
    if expiry is None and estimate_if_missing:
        shelf = product.category.default_shelf_days if product.category else None
        if shelf:
            expiry = today + timedelta(days=shelf)
            estimated = True
    batch, merged = add_batch(session, product, quantity, unit, expiry, estimated, today)
    return ManualAddResult(product, batch, merged, created, estimated)


# ---------- soglie e stato ----------

def effective_thresholds(session: Session, product: Product) -> list[int]:
    """Soglie esplicite: prodotto > categoria > default globale."""
    if product.alert_days:
        return json.loads(product.alert_days)
    if product.category and product.category.alert_days:
        return json.loads(product.category.alert_days)
    return settings_store.default_alert_days(session)


def threshold_source(product: Product) -> str:
    if product.alert_days:
        return "prodotto"
    return "categoria"


def status_badge(expiry: date | None, thresholds: list[int], today: date) -> str:
    if expiry is None:
        return "⚪"
    d = (expiry - today).days
    if d < 0:
        return "⛔"
    if thresholds and d <= min(thresholds):
        return "🔴"
    if thresholds and d <= max(thresholds):
        return "🟡"
    return "🟢"


@dataclass
class ProductStock:
    product: Product
    batches: list[Batch]

    @property
    def nearest_expiry(self) -> date | None:
        dates = [b.expiry_date for b in self.batches if b.expiry_date]
        return min(dates) if dates else None

    def totals(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for b in self.batches:
            out[b.unit] = out.get(b.unit, 0) + b.quantity
        return out


def stock(session: Session) -> list[ProductStock]:
    by_product: dict[int, list[Batch]] = {}
    for b in active_batches(session):
        by_product.setdefault(b.product_id, []).append(b)
    result = []
    for pid, batches in by_product.items():
        result.append(ProductStock(product=session.get(Product, pid), batches=sort_fefo(batches)))
    return result


def fmt_qty(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:.2f}".rstrip("0").rstrip(".")


def fmt_totals(totals: dict[str, float]) -> str:
    return " + ".join(f"{fmt_qty(q)} {u}" for u, q in totals.items()) or "0"
