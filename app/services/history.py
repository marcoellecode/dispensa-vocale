"""Storico dei movimenti: registrazione, lettura e ricostruzione del passato (dalla 1.4).

Ogni modifica alle quantità passa da `inventory`, che chiama `record`. La provenienza
(Telegram, sito, API) viene dal contesto: il bot la imposta in `@restricted`, il web con un
middleware. Così nessuna funzione di `inventory` deve ricevere un parametro in più.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.db.models import Batch, Draft, Movement, Product, ProductAlias
from app.services import settings_store
from app.services.dates import fmt_short
from app.services.text import normalize

ADDED = "aggiunto"
CONSUMED = "consumato"
DISCARDED = "buttato"
EDITED = "modificato"
DELETED = "eliminato"
KINDS = (ADDED, CONSUMED, DISCARDED, EDITED, DELETED)
KIND_ICON = {ADDED: "➕", CONSUMED: "✅", DISCARDED: "🗑", EDITED: "✏️", DELETED: "❌"}
KIND_PLURAL = {ADDED: "aggiunti", CONSUMED: "consumati", DISCARDED: "buttati", EDITED: "modificati",
               DELETED: "eliminati"}

TELEGRAM = "telegram"
WEB = "web"
API = "api"
SOURCE_LABEL = {TELEGRAM: "Telegram", WEB: "sito", API: "API"}

RECONSTRUCTED_KEY = "history_reconstructed"
# Una bozza si conferma entro 24 ore: le chiusure di lotti in quella finestra sono già
# spiegate dalle voci "consuma/butta" della bozza e non vanno contate due volte.
DRAFT_WINDOW = timedelta(hours=25)

_source: ContextVar[str | None] = ContextVar("movement_source", default=None)


@contextmanager
def source(name: str | None) -> Iterator[None]:
    token = _source.set(name)
    try:
        yield
    finally:
        _source.reset(token)


def current_source() -> str | None:
    return _source.get()


def record(
    session: Session,
    kind: str,
    product: Product,
    batch: Batch | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    expiry: date | None = None,
    note: str | None = None,
) -> Movement:
    m = Movement(
        at=clock.naive_now(), kind=kind, product_id=product.id, product_name=product.display_name,
        batch_id=batch.id if batch is not None else None, quantity=quantity, unit=unit, expiry_date=expiry,
        source=current_source(), note=note, reconstructed=False,
    )
    session.add(m)
    return m


def kind_for_status(status: str) -> str:
    return DISCARDED if status == "discarded" else CONSUMED


# ---------- lettura ----------

def movements(
    session: Session,
    since: datetime | None = None,
    product_id: int | None = None,
    kind: str | None = None,
    limit: int | None = None,
) -> list[Movement]:
    """Movimenti dal più recente al più vecchio."""
    stmt = select(Movement)
    if since is not None:
        stmt = stmt.where(Movement.at >= since)
    if product_id is not None:
        stmt = stmt.where(Movement.product_id == product_id)
    if kind is not None:
        stmt = stmt.where(Movement.kind == kind)
    stmt = stmt.order_by(Movement.at.desc(), Movement.id.desc())
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt))


def since_days(days: int | None, today: date) -> datetime | None:
    """Inizio del periodo "ultimi N giorni" (oggi compreso); None = tutto."""
    if not days:
        return None
    return datetime.combine(today - timedelta(days=days - 1), time())


def counts(items: list[Movement]) -> dict[str, int]:
    out = {k: 0 for k in KINDS}
    for m in items:
        out[m.kind] = out.get(m.kind, 0) + 1
    return out


def name_of(m: Movement) -> str:
    """Nome attuale del prodotto se esiste ancora, altrimenti quello registrato."""
    return m.product.display_name if m.product is not None else m.product_name


def describe(m: Movement) -> str:
    """Testo semplice del movimento, senza nome: «aggiunto 2 pz · scad. 20/12/26»."""
    from app.services.inventory import fmt_qty

    if m.kind == EDITED:
        return m.note or "modificato"
    if m.kind == DELETED:
        return "eliminato" + (f" ({m.note})" if m.note else "")
    text = m.kind
    if m.quantity is not None and m.unit:
        text += f" {fmt_qty(m.quantity)} {m.unit}"
    if m.kind == ADDED and m.expiry_date:
        text += f" · scad. {fmt_short(m.expiry_date)}"
    if m.note:
        text += f" ({m.note})"
    return text


def time_known(m: Movement) -> bool:
    """I movimenti ricostruiti dalla sola data d'acquisto non hanno un orario."""
    return not (m.reconstructed and m.at.time() == time())


# ---------- ricostruzione del passato ----------

def ensure_reconstructed(session: Session) -> int:
    """Alla prima partenza della 1.4 ricostruisce lo storico dai dati esistenti. Ritorna i movimenti creati."""
    if settings_store.get(session, RECONSTRUCTED_KEY):
        return 0
    created = reconstruct(session)
    settings_store.set_(session, RECONSTRUCTED_KEY, clock.naive_now().isoformat(timespec="seconds"))
    return created


def reconstruct(session: Session) -> int:
    """Storico approssimativo da bozze confermate (con quantità) e lotti (date d'acquisto e chiusura).

    - Ogni voce di una bozza confermata su Telegram diventa un movimento, all'ora del messaggio.
    - I lotti aggiunti dal sito o dalle API: aggiunta alla data d'acquisto, quantità attuale se
      ancora attivi, sconosciuta se chiusi.
    - I lotti chiusi: consumo o scarto all'ora di chiusura, senza quantità, salvo che lo spieghi già
      una bozza confermata nelle 25 ore precedenti.
    I consumi parziali fatti con "−1" non sono ricostruibili.
    """
    from app.services.drafts import CONFIRMED

    products = {p.id: p for p in session.scalars(select(Product))}
    by_name = {p.name: p for p in products.values()}
    aliases = {a.alias: a.product_id for a in session.scalars(select(ProductAlias))}

    def find(item: dict) -> Product | None:
        if item.get("product_id") in products:
            return products[item["product_id"]]
        key = normalize(item.get("name") or "")
        return by_name.get(key) or products.get(aliases.get(key))

    new: list[Movement] = []
    explained: list[tuple[int, datetime]] = []
    for d in session.scalars(select(Draft).where(Draft.status == CONFIRMED).order_by(Draft.created_at)):
        for item in d.items_list:
            action = item.get("action")
            product = find(item)
            if action == "add":
                kind = ADDED
            elif action in ("consume", "discard") and product is not None:
                kind = CONSUMED if action == "consume" else DISCARDED
                explained.append((product.id, d.created_at))
            else:
                continue  # consumo di un prodotto sconosciuto: non era stato applicato
            try:
                expiry = date.fromisoformat(item["expiry_date"]) if item.get("expiry_date") else None
            except ValueError:
                expiry = None
            new.append(Movement(
                at=d.created_at, kind=kind, product_id=product.id if product else None,
                product_name=product.display_name if product else (item.get("display_name") or item.get("name") or "?"),
                quantity=item.get("quantity"), unit=item.get("unit"), expiry_date=expiry,
                source=TELEGRAM, reconstructed=True,
            ))

    for b in session.scalars(select(Batch).order_by(Batch.id)):
        product = products[b.product_id]
        if b.draft_id is None:
            active = b.status == "active"
            new.append(Movement(
                at=datetime.combine(b.purchased_at, time()), kind=ADDED, product_id=product.id,
                product_name=product.display_name, batch_id=b.id, quantity=b.quantity if active else None,
                unit=b.unit, expiry_date=b.expiry_date, reconstructed=True,
                note="quantità rimasta oggi" if active else None,
            ))
        if b.status != "active" and b.closed_at is not None:
            if any(pid == b.product_id and t <= b.closed_at <= t + DRAFT_WINDOW for pid, t in explained):
                continue
            new.append(Movement(
                at=b.closed_at, kind=kind_for_status(b.status), product_id=product.id,
                product_name=product.display_name, batch_id=b.id, unit=b.unit, expiry_date=b.expiry_date,
                reconstructed=True,
            ))
    session.add_all(new)
    session.flush()
    return len(new)
